import os
import sys
from functools import cached_property

from kubernetes import client, config


def load_configuration() -> None:
    auth_mode = os.getenv("K8S_AUTH_MODE", "local")

    if auth_mode == "incluster":
        config.load_incluster_config()
        print("Loaded in-cluster Kubernetes configuration.", file=sys.stderr)

    elif auth_mode == "local":
        # The library reads KUBECONFIG only once, when it is first imported.
        config.load_kube_config(config_file=os.getenv("KUBECONFIG"))
        print("Loaded local Kubernetes configuration.", file=sys.stderr)

    else:
        raise ValueError(f"Unsupported K8S_AUTH_MODE: {auth_mode}")


class KubernetesClient:
    """Connects on first use, so importing the tools needs no cluster."""

    @cached_property
    def api(self) -> client.ApiClient:
        load_configuration()
        return client.ApiClient()

    @cached_property
    def core(self) -> client.CoreV1Api:
        return client.CoreV1Api(self.api)

    @cached_property
    def apps(self) -> client.AppsV1Api:
        return client.AppsV1Api(self.api)
