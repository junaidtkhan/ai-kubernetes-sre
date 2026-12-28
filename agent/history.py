"""Show what changed between the revisions of a Deployment.

Kubernetes keeps one ReplicaSet for each recent version of a Deployment's pod
template. Comparing them shows what was changed, without access to Git.
"""

from kubernetes.client import ApiClient

from agent.redact import redact_setting

REVISION = "deployment.kubernetes.io/revision"
REVISION_HISTORY = "deployment.kubernetes.io/revision-history"

MAX_REVISIONS = 5
MAX_VALUE_CHARS = 300

# Set by Kubernetes or by "kubectl rollout restart", not a configuration change.
IGNORED_FIELDS = (
    "metadata.labels.pod-template-hash",
    "metadata.annotations.kubectl.kubernetes.io/restartedAt",
    "metadata.creationTimestamp",
)


def flatten(value, path: str = "") -> dict[str, str]:
    """Turn nested settings into {"spec.containers.app.image": "app:2"}."""
    if isinstance(value, dict):
        items = value.items()
    elif isinstance(value, list):
        # Containers and environment variables are lists of named items.
        items = (
            (item.get("name", index) if isinstance(item, dict) else index, item)
            for index, item in enumerate(value)
        )
    else:
        return {path: str(value)}

    result = {}
    for key, item in items:
        if isinstance(value, list) and isinstance(item, dict):
            item = {k: v for k, v in item.items() if k != "name"}
        result.update(flatten(item, f"{path}.{key}" if path else str(key)))

    return result


def compare(old_template, new_template) -> list[dict]:
    """List the settings that differ between two pod templates."""
    serialize = ApiClient().sanitize_for_serialization
    old = flatten(serialize(old_template))
    new = flatten(serialize(new_template))
    changes = []

    for field in sorted(old.keys() | new.keys()):
        # Compare before redacting, so that a changed password is still listed.
        if field in IGNORED_FIELDS or old.get(field) == new.get(field):
            continue

        name = field.removeprefix("spec.").removesuffix(".value")
        changes.append({
            "field": name,
            "before": shown_value(name, old.get(field)),
            "after": shown_value(name, new.get(field)),
        })

    return changes


def shown_value(field: str, value: str | None) -> str | None:
    # Judge an environment variable by its own name, which may contain dots,
    # and any other setting by the last part of its path.
    _, is_env, name = field.partition(".env.")
    value = redact_setting(name if is_env else field.rsplit(".", 1)[-1], value)
    return value[:MAX_VALUE_CHARS] if value else value


def get_revisions(apps, deployment) -> list:
    """Return the Deployment's ReplicaSets, newest revision first."""
    labels = deployment.spec.selector.match_labels or {}
    replica_sets = apps.list_namespaced_replica_set(
        namespace=deployment.metadata.namespace,
        label_selector=",".join(f"{key}={value}" for key, value in labels.items()),
    ).items

    owned = [
        replica_set
        for replica_set in replica_sets
        if any(
            owner.uid == deployment.metadata.uid
            for owner in replica_set.metadata.owner_references or []
        )
        and REVISION in (replica_set.metadata.annotations or {})
    ]

    return sorted(owned, key=revision_number, reverse=True)


def revision_number(replica_set) -> int:
    return int(replica_set.metadata.annotations[REVISION])


def last_change(deployment) -> dict | None:
    """Say when, and with which program, the Deployment was last changed."""
    edits = [
        entry
        for entry in deployment.metadata.managed_fields or []
        # The controller only records its progress. Scaling has a subresource.
        if entry.manager != "kube-controller-manager"
        and not entry.subresource
        and entry.time
    ]

    if not edits:
        return None

    latest = max(edits, key=lambda entry: entry.time)

    return {
        "at": latest.time.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "by": latest.manager,
    }


def templates_by_revision(replica_sets: list) -> dict:
    """Map every known revision number to its pod template.

    Returning to an earlier version reuses its ReplicaSet under a new number,
    so one ReplicaSet can stand for several revisions.
    """
    templates = {}

    for replica_set in replica_sets:
        earlier = replica_set.metadata.annotations.get(REVISION_HISTORY)
        numbers = map(int, earlier.split(",")) if earlier else []
        for number in (revision_number(replica_set), *numbers):
            templates[number] = replica_set.spec.template

    return templates


def summarize_history(deployment, replica_sets: list) -> dict:
    templates = templates_by_revision(replica_sets)
    revisions = []

    for replica_set in replica_sets[:MAX_REVISIONS]:
        number = revision_number(replica_set)
        # A reused ReplicaSet was not created when this revision was rolled out.
        earlier = replica_set.metadata.annotations.get(REVISION_HISTORY)
        previous = max((other for other in templates if other < number), default=None)

        revisions.append({
            "revision": number,
            "created_at": (
                None
                if earlier
                else replica_set.metadata.creation_timestamp.strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
            ),
            "same_as_earlier_revision": earlier,
            "changes_from_previous": (
                None
                if previous is None
                else compare(templates[previous], replica_set.spec.template)
            ),
        })

    return {
        "name": deployment.metadata.name,
        "namespace": deployment.metadata.namespace,
        "last_change": last_change(deployment),
        "revisions": revisions,
        "total_revisions": len(replica_sets),
    }
