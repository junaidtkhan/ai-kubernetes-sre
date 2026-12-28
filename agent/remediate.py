"""Roll back a Deployment after a person approves the exact change.

This is a separate program on purpose. No model runs here, and the agent has
no way to start it. It uses your own kubeconfig, so Kubernetes checks your
permissions and records the change under your name.

Usage:
    python -m agent.remediate checkout-service -n demo
"""

import argparse
import getpass
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException

from agent.history import compare, get_revisions, revision_number

FIELD_MANAGER = "ai-sre-remediation"
ROLLOUT_TIMEOUT_SECONDS = 180
# A pod that crashes on startup can look available for a moment.
STABLE_SECONDS = 30
POLL_SECONDS = 3


class RemediationError(RuntimeError):
    """The rollback was refused or did not work."""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(kubeconfig: str | None, context: str | None) -> tuple:
    """Return the Deployments API and the name of the cluster to change."""
    try:
        contexts, active = config.list_kube_config_contexts(kubeconfig)
        selected = context or active["name"]
        cluster = next(
            item["context"]["cluster"] for item in contexts if item["name"] == selected
        )
        api = config.new_client_from_config(kubeconfig, context=selected)
    except StopIteration:
        raise RemediationError(f"Context not found: {context}") from None
    except config.ConfigException as exc:
        raise RemediationError(f"Could not load the kubeconfig: {exc}") from None

    return client.AppsV1Api(api), cluster


def choose_target(replica_sets: list, revision: int | None):
    """Return the revision to go back to: the previous one by default."""
    earlier = replica_sets[1:]

    if not earlier:
        raise RemediationError("There is no earlier revision to roll back to.")

    if revision is None:
        return earlier[0]

    for replica_set in earlier:
        if revision_number(replica_set) == revision:
            return replica_set

    available = ", ".join(str(revision_number(item)) for item in earlier)
    raise RemediationError(f"Revision {revision} not found. Available: {available}")


def is_available(deployment) -> bool:
    status = deployment.status
    wanted = deployment.spec.replicas

    return (
        (status.observed_generation or 0) >= deployment.metadata.generation
        and (status.updated_replicas or 0) == wanted
        and (status.available_replicas or 0) == wanted
        and (status.replicas or 0) == wanted
    )


def ask_for_approval(name: str) -> bool:
    # Approval must come from a person, not from a script or another program.
    if not sys.stdin.isatty():
        raise RemediationError("Approval needs an interactive terminal.")

    return input(f'Type "{name}" to approve, or press Enter to cancel: ') == name


def write_audit(path: Path, entry: dict) -> None:
    with path.open("a") as file:
        file.write(json.dumps({"time": now(), **entry}) + "\n")


def roll_back(apps, deployment, target) -> None:
    template = client.ApiClient().sanitize_for_serialization(target.spec.template)
    template["metadata"]["labels"].pop("pod-template-hash", None)

    apps.patch_namespaced_deployment(
        name=deployment.metadata.name,
        namespace=deployment.metadata.namespace,
        field_manager=FIELD_MANAGER,
        body=[
            # Refuse if someone changed the Deployment after it was shown.
            {
                "op": "test",
                "path": "/metadata/generation",
                "value": deployment.metadata.generation,
            },
            {"op": "replace", "path": "/spec/template", "value": template},
        ],
    )


def wait_until_stable(apps, name: str, namespace: str) -> bool:
    """Wait until all replicas have stayed available for STABLE_SECONDS."""
    deadline = time.monotonic() + ROLLOUT_TIMEOUT_SECONDS
    available_since = None

    while time.monotonic() < deadline:
        if is_available(apps.read_namespaced_deployment(name, namespace)):
            available_since = available_since or time.monotonic()

            if time.monotonic() - available_since >= STABLE_SECONDS:
                return True
        else:
            available_since = None

        time.sleep(POLL_SECONDS)

    return False


def remediate(
    apps, cluster: str, name: str, namespace: str, revision: int | None, audit: Path
) -> bool:
    """Show the rollback, ask for approval, apply it, and check the result."""
    deployment = apps.read_namespaced_deployment(name, namespace)
    replica_sets = get_revisions(apps, deployment)
    target = choose_target(replica_sets, revision)
    current_number = revision_number(replica_sets[0])
    target_number = revision_number(target)
    changes = compare(deployment.spec.template, target.spec.template)

    print(f"Cluster:    {cluster}")
    print(f"Deployment: {namespace}/{name}")
    print(f"Roll back:  revision {current_number} -> {target_number}\n")

    if not changes:
        raise RemediationError("Both revisions have the same settings.")

    for change in changes:
        print(f"  {change['field']}")
        print(f"    now:   {change['before']}")
        print(f"    after: {change['after']}")

    if is_available(deployment):
        print("\nAll replicas are available now. Check that a rollback is still needed.")

    print()

    if not ask_for_approval(name):
        print("Cancelled. Nothing was changed.")
        return False

    entry = {
        "action": "rollback",
        "cluster": cluster,
        "deployment": f"{namespace}/{name}",
        "from_revision": current_number,
        "to_revision": target_number,
        "changes": changes,
        "approved_by": getpass.getuser(),
    }
    # Written first: if the approval cannot be recorded, nothing is changed.
    write_audit(audit, {**entry, "result": "approved"})

    try:
        roll_back(apps, deployment, target)
    except ApiException as exc:
        write_audit(audit, {**entry, "result": f"rejected (HTTP {exc.status})"})
        raise

    print(f"Rolling back. Checking that it stays up for {STABLE_SECONDS} seconds...")
    stable = wait_until_stable(apps, name, namespace)
    write_audit(audit, {**entry, "result": "stable" if stable else "not stable"})

    if not stable:
        raise RemediationError(
            "The rollback was applied, but the pods did not become stable. "
            "Nothing else was changed."
        )

    print("Done: all replicas are available and stayed up.")
    print("Run the agent again to confirm that requests succeed.")
    print("Also correct the manifest in Git, or the next deploy brings the fault back.")
    return True


def explain(exc: ApiException) -> str:
    if exc.status == 403:
        return (
            "Kubernetes refused: this account may not change Deployments. Use "
            "your own kubeconfig, not the agent's read-only one."
        )
    if exc.status == 404:
        return "Deployment not found."
    if exc.status in (409, 422):
        return "The Deployment changed after it was shown. Run the command again."

    return f"Kubernetes API error (HTTP {exc.status})."


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m agent.remediate",
        description="Roll back a Deployment after you approve the exact change.",
    )
    parser.add_argument("deployment")
    parser.add_argument("-n", "--namespace", default="demo")
    parser.add_argument("--revision", type=int, help="default: the previous revision")
    parser.add_argument("--kubeconfig", help="default: KUBECONFIG or ~/.kube/config")
    parser.add_argument("--context", help="default: the current context")
    parser.add_argument(
        "--audit-log", type=Path, default=Path("remediation-audit.jsonl")
    )
    args = parser.parse_args()

    try:
        apps, cluster = connect(args.kubeconfig, args.context)
        done = remediate(
            apps, cluster, args.deployment, args.namespace, args.revision, args.audit_log
        )
    except RemediationError as exc:
        sys.exit(f"Error: {exc}")
    except ApiException as exc:
        sys.exit(f"Error: {explain(exc)}")
    except OSError as exc:
        sys.exit(f"Error: could not write the audit log: {exc}")

    sys.exit(0 if done else 1)


if __name__ == "__main__":
    main()
