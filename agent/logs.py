import json
import re
import time
from datetime import datetime, timezone

from agent.query_api import get_query_result
from agent.redact import redact


DEFAULT_LOKI_URL = "http://localhost:3100"

MAX_LINE_CHARS = 1000


# Loki's default limit for one query. Lines are grouped after the scan, so a
# rare line is not hidden by a line that repeats thousands of times.
SCAN_LINES = 5000


def split_terms(contains: str) -> list[str]:
    """Split a search on "|", which separates alternatives."""
    return [term.strip() for term in contains.split("|") if term.strip()]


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
        # Match any of the terms as literal text, ignoring case.
        pattern = "|".join(
            re.sub(r"([\\.+*?()|\[\]{}^$])", r"\\\1", term)
            for term in split_terms(contains)
        )
        query += f" |~ {json.dumps(f'(?i)({pattern})', ensure_ascii=False)}"

    return query


def format_time(nanoseconds: int) -> str:
    return datetime.fromtimestamp(
        nanoseconds // 1_000_000_000, timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")


def shorten(line: str, max_chars: int = MAX_LINE_CHARS) -> str:
    if len(line) <= max_chars:
        return line

    return line[:max_chars] + "...[TRUNCATED]"


def line_pattern(line: str) -> str:
    """Lines that differ only in numbers or IDs belong to the same group."""
    return re.sub(r"[0-9a-f]{8,}|\d+", "#", line)


def group_lines(entries: list) -> list[dict]:
    """Merge repeated lines from the same container, keeping the newest one."""
    groups = {}

    for timestamp, labels, line in entries:
        key = (labels.get("pod"), labels.get("container"), line_pattern(line))
        group = groups.setdefault(key, {
            "first": timestamp,
            "last": timestamp,
            "count": 0,
            "pod": labels.get("pod"),
            "container": labels.get("container"),
            "line": line,
        })
        group["count"] += 1
        group["first"] = min(group["first"], timestamp)

        if timestamp >= group["last"]:
            group["last"] = timestamp
            group["line"] = line

    return list(groups.values())


def query_logs(
    namespace: str,
    pod_name: str | None = None,
    contains: str | None = None,
    minutes: int = 30,
    limit: int = 100,
) -> dict:
    """Return matching log lines, with repeated lines grouped.

    Groups are ordered by when they first appeared. If there are more than
    limit groups, the groups seen most recently are kept.
    """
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
            "limit": SCAN_LINES,
        },
    )

    entries = [
        (int(timestamp), stream["stream"], line)
        for stream in result
        for timestamp, line in stream["values"]
    ]

    groups = sorted(group_lines(entries), key=lambda group: group["last"])
    kept = sorted(groups[-limit:], key=lambda group: (group["first"], group["last"]))

    return {
        "namespace": namespace,
        "minutes": minutes,
        "scanned_lines": len(entries),
        # Loki returns the newest lines first, so older lines were not scanned.
        "scan_limit_reached": len(entries) >= SCAN_LINES,
        "oldest_line_at": (
            format_time(min(entry[0] for entry in entries)) if entries else None
        ),
        "groups": [
            {
                **group,
                "first": format_time(group["first"]),
                "last": format_time(group["last"]),
                "line": shorten(redact(group["line"])),
            }
            for group in kept
        ],
        "truncated": len(groups) > limit,
    }
