"""Read old chat messages that were saved before A2UI.

Those messages kept their cards in a ``ui`` column as ``{id, component, props}``
blocks. They are converted to A2UI surfaces when a message is read, so old
conversations keep their cards and the old pipeline can be removed. Nothing is
rewritten in the database.
"""

from __future__ import annotations

from typing import Any

from app.ai.core.genui.build import build_surface


def _card(block: dict) -> dict[str, Any] | None:
    props = block.get("props")
    if not isinstance(props, dict):
        return None
    kind = block.get("component")
    if kind == "worked_example":
        return {
            "id": "card",
            "component": "WorkedExample",
            "problem": props.get("problem"),
            "steps": props.get("steps"),
        }
    if kind == "practice_question":
        card: dict[str, Any] = {
            "id": "card",
            "component": "PracticeQuestion",
            "prompt": props.get("prompt"),
        }
        if props.get("choices"):
            card["choices"] = props["choices"]
        return card
    return None


def legacy_ui_to_a2ui(blocks: Any) -> list[dict]:
    """A2UI messages for old ``ui`` blocks. A block that does not convert is skipped."""
    messages: list[dict] = []
    for index, block in enumerate(blocks if isinstance(blocks, list) else [], 1):
        card = _card(block) if isinstance(block, dict) else None
        if card is not None:
            messages.extend(build_surface(f"legacy_{index}", [card]))
    return messages
