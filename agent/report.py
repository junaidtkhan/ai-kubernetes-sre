"""Check that a final report uses the required sections."""

import re

SECTIONS = [
    "Incident", "Status", "Root Cause", "Evidence", "Impact",
    "Recommended Remediation", "Action Taken",
]

_NAMES = "|".join(re.escape(section) for section in SECTIONS)
# A Markdown heading may continue after the name ("## Root Cause Analysis").
# A bold or numbered heading must end at the name, or the line would match
# labels inside a section, such as "**Root Cause Fix:**".
HEADING = re.compile(
    rf"^[ \t]*(?:"
    rf"#{{1,6}}[ \t]*(?:\d+\.[ \t]*)?(?=(?:{_NAMES})\b)"
    rf"|(?:\*\*[ \t]*(?:\d+\.[ \t]*)?|\d+\.[ \t]*(?:\*\*)?)"
    rf"(?=(?:{_NAMES})[ \t]*(?:\*\*|:|$))"
    rf")({_NAMES})\b(.*)$",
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


def missing_sections(report: str) -> list[str]:
    """Return the required sections that are absent or empty."""
    return [name for name in SECTIONS if not find_section(report, name)]
