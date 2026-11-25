"""Decide whether a RAG answer should be offered the UI vocabulary at all.

The A2UI prompt costs thousands of tokens on every answer and most answers are
better as plain text. So the model is only taught the cards when the student's
message is the kind that benefits from one: a worked example, a practice
question, a step-by-step solution. Everything else is answered in text, which
is faster and cheaper. Progress and plan questions do not need this gate; their
cards are built from tool data on the action route.
"""

from __future__ import annotations

import re

_CUES = re.compile(
    r"\b("
    r"practice|practise|exercise|drill|"
    r"worked example|example|"
    r"step[- ]by[- ]step|walk me through|show me how|"
    r"solve|work out|calculate|compute|find the value|"
    r"give me (a|an|one|some) (question|problem|sum)|"
    r"test me|quiz|past question"
    r")\b",
    re.IGNORECASE,
)


def wants_ui(question: str) -> bool:
    """True when the message asks for something a card presents well."""
    return bool(_CUES.search(question or ""))
