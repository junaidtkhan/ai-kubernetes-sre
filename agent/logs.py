import json
import re
import time
from datetime import datetime, timezone

from agent.query_api import get_query_result


DEFAULT_LOKI_URL = "http://localhost:3100"

MAX_LINE_CHARS = 1000


def build_query(
    namespace: str,
    pod_name: str | None,
    contains: str | None,
) -> str:
    """Build the LogQL query. The agent never supplies LogQL itself."""
    selector = f"namespace={json.dumps(namespace)}"

    if pod_name is not None:
        selector += f", pod={json.dumps(pod_name)}"

    query = f"{{{selector}}}"

    if contains is not None:
        # Match literal text, ignoring case.
        text = re.sub(r"([\\.+*?()|\[\]{}^$])", r"\\\1", contains)
        query += f" |~ {json.dumps(f'(?i){text}', ensure_ascii=False)}"

    return query


def format_time(nanoseconds: int) -> str:
    return datetime.fromtimestamp(
        nanoseconds // 1_000_000_000, timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")


def shorten(line: str) -> str:
    if len(line) <= MAX_LINE_CHARS:
        return line

    return line[:MAX_LINE_CHARS] + "...[TRUNCATED]"


def query_logs(
    namespace: str,
    pod_name: str | None = None,
    contains: str | None = None,
    minutes: int = 30,
    limit: int = 100,
) -> dict:
    """Return the most recent matching log lines, oldest first."""
    end = time.time_ns()

    result = get_query_result(
        "Loki",
        DEFAULT_LOKI_URL,
        "/loki/api/v1/query_range",
        {
            "query": build_query(namespace, pod_name, contains),
            "start": end - minutes * 60 * 1_000_000_000,
            "end": end,
            "direction": "backward",
            # One extra line shows whether older matches were left out.
            "limit": limit + 1,
        },
    )

    entries = sorted(
        (
            (int(timestamp), stream["stream"], line)
            for stream in result
            for timestamp, line in stream["values"]
        ),
        key=lambda entry: entry[0],
    )

    return {
        "namespace": namespace,
        "minutes": minutes,
        "lines": [
            {
                "time": format_time(timestamp),
                "pod": labels.get("pod"),
                "container": labels.get("container"),
                "line": shorten(line),
            }
            for timestamp, labels, line in entries[-limit:]
        ],
        "truncated": len(entries) > limit,
    }
