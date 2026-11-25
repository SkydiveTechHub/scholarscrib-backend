"""A2UI (agent-to-UI) support shared by the Astra chats.

The model writes UI as A2UI Express between ``<a2ui>`` tags. ``A2uiTurn`` hides
those tags from the visible text, compiles the UI into protocol messages as the
tokens arrive, and drops anything that fails validation so the reply stays
plain text. Answers never travel in a surface (see ``sanitize``).
"""

from app.ai.core.genui.engine import (
    A2uiTurn,
    a2ui_prompt,
    has_a2ui_markup,
    reply_or_apology,
    strip_a2ui,
)

__all__ = [
    "A2uiTurn",
    "a2ui_prompt",
    "has_a2ui_markup",
    "reply_or_apology",
    "strip_a2ui",
]
