"""Keep secrets out of long-term memory.

Whatever a user types into a task ("deploy with token ghp_...") would otherwise be
saved word for word as a memory and pasted into the prompt of later runs. Before a
memory is stored, anything that looks like a credential is replaced with
"[redacted]". The patterns are deliberately specific (known key prefixes, and
"name = value" where the name says it is a secret) so ordinary text is left alone.
"""
from __future__ import annotations

import re

MARK = "[redacted]"

_PATTERNS: list[re.Pattern] = [
    # Provider keys with well-known prefixes.
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}"),                       # Groq
    re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}"),     # OpenAI / Anthropic style
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),                 # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"),               # GitHub fine-grained
    re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"),             # Slack
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),                # AWS access key id
    re.compile(r"\bAIza[A-Za-z0-9_\-]{35}\b"),                   # Google API key
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    # Credentials inside URLs: scheme://user:password@host
    re.compile(r"(?<=://)[^\s/:@]+:[^\s/@]+(?=@)"),
]

# "password = hunter2", "api_key: abc", "Authorization: Bearer abc", "token=abc"
_ASSIGN = re.compile(
    r"(?i)\b((?:api[_-]?key|secret|password|passwd|pwd|access[_-]?token|auth[_-]?token|token)"
    r"\s*[:=]\s*|bearer\s+)(['\"]?)([^\s'\",;]{4,})\2")


def redact(text: str) -> tuple[str, int]:
    """Return (text with secrets replaced, number of replacements)."""
    count = 0

    def sub(m: re.Match) -> str:
        nonlocal count
        count += 1
        return MARK

    for p in _PATTERNS:
        text = p.sub(sub, text)

    def sub_assign(m: re.Match) -> str:
        nonlocal count
        if m.group(3) == MARK:
            return m.group(0)
        count += 1
        return f"{m.group(1)}{m.group(2)}{MARK}{m.group(2)}"

    text = _ASSIGN.sub(sub_assign, text)
    return text, count
