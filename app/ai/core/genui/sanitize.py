"""Safety checks for model-written UI, applied after the A2UI SDK compiles it.

The catalog already limits which components exist. These checks add the rules
the schema cannot express: no answer-bearing keys at any depth, no HTML, and
hard size caps. A failure drops the whole surface, never part of it.
"""

from __future__ import annotations

import re
from typing import Any

FORBIDDEN_KEYS = frozenset(
    {
        "answer",
        "answers",
        "answerkey",
        "correct",
        "correctanswer",
        "explanation",
        "markscheme",
        "markingscheme",
        "solution",
    }
)
MAX_COMPONENTS = 80
MAX_STRING = 4000
MAX_MESSAGE_CHARS = 40_000
_TAG_RE = re.compile(r"<[^>]*>")


class UnsafeUi(ValueError):
    """The compiled UI broke a safety rule and must not reach the student."""


def has_forbidden_key(value: Any) -> bool:
    """True when any dict key, at any depth, would leak an answer."""
    if isinstance(value, dict):
        return any(
            str(key).lower() in FORBIDDEN_KEYS or has_forbidden_key(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(has_forbidden_key(item) for item in value)
    return False


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return _TAG_RE.sub("", value)[:MAX_STRING]
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    return value


def _size(value: Any) -> int:
    if isinstance(value, str):
        return len(value)
    if isinstance(value, list):
        return sum(_size(item) for item in value)
    if isinstance(value, dict):
        return sum(len(str(key)) + _size(item) for key, item in value.items())
    return 1


def sanitize_message(message: dict) -> dict:
    """Return the message with HTML stripped, or raise ``UnsafeUi``."""
    if has_forbidden_key(message):
        raise UnsafeUi("answer-bearing key in UI")
    for body in message.values():
        if isinstance(body, dict):
            components = body.get("components")
            if isinstance(components, list) and len(components) > MAX_COMPONENTS:
                raise UnsafeUi("too many components")
    if _size(message) > MAX_MESSAGE_CHARS:
        raise UnsafeUi("UI message too large")
    cleaned = _clean(message)
    assert isinstance(cleaned, dict)
    return cleaned
