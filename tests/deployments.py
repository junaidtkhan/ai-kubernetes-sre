"""Build Deployments and ReplicaSets for the history and rollback tests."""

from datetime import datetime, timezone
from types import SimpleNamespace

from kubernetes import client

TIME = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)


def make_template(env: dict, image: str = "app:1", **annotations):
    return client.V1PodTemplateSpec(
        metadata=client.V1ObjectMeta(labels={"app": "web"}, annotations=annotations),
        spec=client.V1PodSpec(
            containers=[
                client.V1Container(
                    name="app",
                    image=image,
                    env=[client.V1EnvVar(name, value) for name, value in env.items()],
                )
            ]
        ),
    )


def make_replica_set(revision, template, owner="deployment-uid", earlier=None):
    template.metadata.labels = {"app": "web", "pod-template-hash": f"hash{revision}"}
    annotations = {"deployment.kubernetes.io/revision": str(revision)}
    if earlier:
        annotations["deployment.kubernetes.io/revision-history"] = earlier

    return client.V1ReplicaSet(
        metadata=client.V1ObjectMeta(
            name=f"web-{revision}",
            annotations=annotations,
            creation_timestamp=TIME,
            owner_references=[
                client.V1OwnerReference(
                    api_version="apps/v1", kind="Deployment", name="web", uid=owner
                )
            ],
        ),
        spec=client.V1ReplicaSetSpec(
            selector=client.V1LabelSelector(), template=template
        ),
    )


def make_deployment(template, available=1, generation=7):
    return client.V1Deployment(
        metadata=client.V1ObjectMeta(
            name="web", namespace="demo", uid="deployment-uid", generation=generation
        ),
        spec=client.V1DeploymentSpec(
            replicas=1,
            selector=client.V1LabelSelector(match_labels={"app": "web"}),
            template=template,
        ),
        status=client.V1DeploymentStatus(
            observed_generation=generation,
            replicas=1,
            updated_replicas=1,
            available_replicas=available,
        ),
    )


class FakeApps:
    """Records the patch, and becomes healthy after it unless told otherwise."""

    def __init__(self, deployment, replica_sets, recovers=True):
        self.deployment = deployment
        self.replica_sets = replica_sets
        self.recovers = recovers
        self.patches = []

    def read_namespaced_deployment(self, name, namespace):
        return self.deployment

    def list_namespaced_replica_set(self, namespace, label_selector):
        assert label_selector == "app=web"
        return SimpleNamespace(items=self.replica_sets)

    def patch_namespaced_deployment(self, **kwargs):
        self.patches.append(kwargs)
        self.deployment.status.available_replicas = 1 if self.recovers else 0
