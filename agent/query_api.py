import os

import requests


DEFAULT_TIMEOUT_SECONDS = 10.0


class QueryError(RuntimeError):
    """An observability backend could not answer a query."""


def get_query_result(service: str, default_url: str, path: str, params: dict) -> list:
    """Run a range query against Prometheus or Loki and return its result.

    The server is configured with <SERVICE>_URL and <SERVICE>_TIMEOUT_SECONDS.
    """
    prefix = service.upper()
    url = (os.getenv(f"{prefix}_URL") or default_url).rstrip("/")
    timeout_setting = os.getenv(f"{prefix}_TIMEOUT_SECONDS")

    try:
        timeout = float(timeout_setting or DEFAULT_TIMEOUT_SECONDS)
    except ValueError:
        raise QueryError(f"{prefix}_TIMEOUT_SECONDS must be a number.") from None

    try:
        response = requests.get(f"{url}{path}", params=params, timeout=timeout)
    except requests.Timeout:
        raise QueryError(
            f"{service} did not respond within {timeout:g} seconds."
        ) from None
    except requests.ConnectionError:
        raise QueryError(
            f"{service} is unreachable. Check {prefix}_URL and the port-forward."
        ) from None
    except requests.RequestException:
        raise QueryError(f"The request to {service} failed.") from None

    if response.status_code != 200:
        raise QueryError(
            f"{service} rejected the query (HTTP {response.status_code})."
        )

    try:
        return response.json()["data"]["result"]
    except (ValueError, KeyError, TypeError):
        raise QueryError(f"{service} returned an invalid response.") from None
