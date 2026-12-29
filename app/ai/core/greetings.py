"""Messages that are only a greeting, so no model is needed to route them."""

from __future__ import annotations

import re

_GREETINGS = frozenset(
    {
        "hi",
        "hello",
        "hey",
        "hi astra",
        "hello astra",
        "hey astra",
        "hi there",
        "hello there",
        "thanks",
        "thank you",
        "good morning",
        "good afternoon",
        "good evening",
        "how are you",
    }
)


def is_greeting(text: str) -> bool:
    """True when the whole message is a greeting. "Hi, suspend Ada" is not."""
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split()) in _GREETINGS
