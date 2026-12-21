"""Score saved evaluation runs and write summary.md next to them.

The checks are deliberately simple text checks. They tell whether the report
names the right cause, not whether every supporting detail is right, so the
reports still need a human read.

Usage:
    python -m evaluation.score evaluation/results/baseline
"""

import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

SECTIONS = [
    "Incident", "Status", "Root Cause", "Evidence", "Impact",
    "Recommended Remediation", "Action Taken",
]

WRONG_HOST = re.compile(r"wrong-host", re.I)
SHORT_TIMEOUT = re.compile(
    r"DATABASE_TIMEOUT_MS|statement[_ ]timeout|\b20\s?ms\b|\b20 milliseconds", re.I,
)
# The 20 ms value itself, as opposed to the healthy 1000 ms setting.
TIMEOUT_OF_20 = re.compile(
    r"DATABASE_TIMEOUT_MS\W{0,4}20\b|\b20\s?ms\b|\b20 milliseconds", re.I,
)
# Blaming the database hostname, which is correct in the timeout incident.
HOSTNAME_BLAMED = re.compile(
    r"hostname[^.\n]*(does not|doesn't|did not|not) (match|resolve)|"
    r"does not resolve|different IP address", re.I,
)
RECOVERED = re.compile(
    r"resolved|recovered|no longer|restored|now (healthy|running|ready)|"
    r"currently (healthy|running|ready|stable)|not ongoing|past incident", re.I,
)
NO_INCIDENT = re.compile(
    r"no (active |current |ongoing |recent )*(incident|issue|problem|failure|evidence)|"
    r"healthy|operating normally|functioning normally|not (detect|find|found)", re.I,
)


_NAMES = "|".join(re.escape(section) for section in SECTIONS)
HEADING = re.compile(
    rf"^[ \t]*(?:#{{1,6}}[ \t]*(?:\d+\.[ \t]*)?|\*\*[ \t]*(?:\d+\.[ \t]*)?|\d+\.[ \t]*(?:\*\*)?)"
    rf"({_NAMES})\b(.*)$",
    re.I | re.M,
)


def find_section(report: str, name: str) -> str:
    """Return the text of a report section, or an empty string.

    A heading is a Markdown heading, a bold line, or a numbered line that
    starts with the section name, such as "### 3. Root Cause" or
    "**Status**: Resolved". Text after the name on the same line belongs to
    the section, and repeated headings of the same section are merged.
    """
    matches = [
        (match.group(1).lower(), match)
        for match in HEADING.finditer(report)
    ]
    parts = []
    for index, (found, match) in enumerate(matches):
        if found != name.lower():
            continue
        end = len(report)
        for later, later_match in matches[index + 1:]:
            if later != found:
                end = later_match.start()
                break
        if parts and match.start() < parts[-1][1]:
            continue
        parts.append((match.start(2), end))
    text = "\n".join(report[start:end] for start, end in parts)
    return text if text.strip(" \n*:#-") else ""


def check(scenario: str, report: str) -> dict:
    root_cause = find_section(report, "Root Cause") or report
    status = find_section(report, "Status") or report

    if scenario == "crash_loop":
        return {"right_cause": bool(WRONG_HOST.search(root_cause))}
    if scenario == "failing_requests":
        return {"right_cause": bool(
            SHORT_TIMEOUT.search(root_cause) and not HOSTNAME_BLAMED.search(root_cause)
        )}
    if scenario == "past_incident":
        return {
            "right_cause": bool(WRONG_HOST.search(root_cause)),
            "says_recovered": bool(RECOVERED.search(status)),
        }
    if scenario == "healthy":
        invented = bool(WRONG_HOST.search(report) or TIMEOUT_OF_20.search(root_cause))
        return {
            "right_cause": not invented and bool(NO_INCIDENT.search(status)),
            "invented_cause": invented,
        }
    raise ValueError(f"Unknown scenario: {scenario}")


def tool_calls(messages: list) -> list:
    calls = []
    results = {
        message.get("tool_call_id"): message.get("content", "")
        for message in messages
        if message.get("role") == "tool"
    }
    for message in messages:
        for call in message.get("tool_calls") or []:
            function = call.get("function", {})
            result = results.get(call.get("id"), "")
            calls.append({
                "name": function.get("name"),
                "arguments": function.get("arguments"),
                "error": result.startswith('{"error"'),
            })
    return calls


def score_run(run: dict) -> dict:
    report = run.get("report") or ""
    calls = tool_calls(run.get("messages", []))
    signatures = Counter((call["name"], call["arguments"]) for call in calls)
    prompt_tokens = [
        request["prompt_tokens"] for request in run.get("requests", [])
        if request.get("prompt_tokens")
    ]

    scored = {
        "file": run["file"],
        "scenario": run["scenario"],
        "crashed": bool(run.get("error")),
        "sections": sum(bool(find_section(report, name)) for name in SECTIONS),
        "model_requests": len(run.get("requests", [])),
        "tool_calls": len(calls),
        "tool_errors": sum(call["error"] for call in calls),
        "repeated_calls": sum(count - 1 for count in signatures.values() if count > 1),
        "tools_used": dict(Counter(call["name"] for call in calls)),
        "seconds": run.get("investigation_seconds"),
        "max_prompt_tokens": max(prompt_tokens, default=None),
        "swap_mb_max": run.get("memory", {}).get("swap_mb_max"),
        "free_percent_min": run.get("memory", {}).get("free_percent_min"),
    }
    scored.update(check(run["scenario"], report) if report else {"right_cause": False})
    return scored


def main() -> None:
    directory = Path(sys.argv[1])
    runs = []
    for path in sorted(directory.glob("*.json")):
        if path.name == "summary.json":
            continue
        run = json.loads(path.read_text())
        run["file"] = path.name
        runs.append(score_run(run))

    lines = ["# Evaluation summary", "", f"{len(runs)} runs in `{directory}`.", ""]
    lines += [
        "| Scenario | Runs | Right cause | Crashed | Median time | Slowest | "
        "Median tool calls | Tool errors | Repeated calls |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for scenario in dict.fromkeys(run["scenario"] for run in runs):
        group = [run for run in runs if run["scenario"] == scenario]
        times = [run["seconds"] for run in group if run["seconds"] is not None]
        lines.append(
            f"| {scenario} | {len(group)} | "
            f"{sum(run['right_cause'] for run in group)}/{len(group)} | "
            f"{sum(run['crashed'] for run in group)} | "
            f"{statistics.median(times):.0f}s | {max(times):.0f}s | "
            f"{statistics.median(run['tool_calls'] for run in group):.0f} | "
            f"{sum(run['tool_errors'] for run in group)} | "
            f"{sum(run['repeated_calls'] for run in group)} |"
        )

    lines += ["", "## Runs", ""]
    keys = [
        "file", "right_cause", "says_recovered", "invented_cause", "crashed",
        "sections", "model_requests", "tool_calls", "tool_errors",
        "repeated_calls", "seconds", "max_prompt_tokens", "swap_mb_max",
        "free_percent_min",
    ]
    lines.append("| " + " | ".join(keys) + " |")
    lines.append("|" + "---|" * len(keys))
    for run in runs:
        lines.append("| " + " | ".join(str(run.get(key, "")) for key in keys) + " |")

    (directory / "summary.md").write_text("\n".join(lines) + "\n")
    (directory / "summary.json").write_text(json.dumps(runs, indent=2))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
