"""Hide credentials in text before the model sees it."""

import re

SENSITIVE_WORDS = ("password", "passwd", "secret", "token", "key", "credential")

# The password in a URL, such as postgresql://user:password@host.
URL_PASSWORD = re.compile(r"(://[^:/@\s]*:)[^\s\"'<>]+(@)")
# Settings written as text, such as --db-password=value.
ASSIGNED_SECRET = re.compile(
    r"((?:password|passwd|secret|token|api[_-]?key)=)[^\s\"'&,;]+", re.I
)


def redact(text: str) -> str:
    """Hide URL passwords and "password=value" settings in free text."""
    return ASSIGNED_SECRET.sub(r"\1***", URL_PASSWORD.sub(r"\1***\2", text))


def redact_setting(name: str, value: str | None) -> str | None:
    """Hide a setting's value if its name or its content is sensitive."""
    if not value:
        return value

    if any(word in name.lower() for word in SENSITIVE_WORDS):
        return "***"

    return redact(value)
