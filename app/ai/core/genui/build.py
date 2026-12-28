"""Build A2UI surfaces on the server, from data we trust.

Used for cards that must never depend on what the model typed: numbers read
from tools, quizzes whose answers stay on the server, approval cards. The
result is checked against the full Astra catalog and the same safety rules as
model-written UI, and an invalid surface becomes ``[]`` so the reply still
goes out as text.
"""

from __future__ import annotations

import logging
from typing import Any

from a2ui.core.validation.payload_validator import PayloadValidator

from app.ai.core.genui.engine import ASTRA_CATALOG_ID, server_catalogs
from app.ai.core.genui.sanitize import UnsafeUi, sanitize_message

logger = logging.getLogger(__name__)

_BASIC_ID = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"
_LAYOUT = frozenset({"Column", "Row", "Card"})


def _catalog_id(component: str) -> str:
    return _BASIC_ID if component in _LAYOUT else ASTRA_CATALOG_ID


def _validators() -> dict[str, PayloadValidator]:
    return {cat.catalog_id: PayloadValidator(cat) for cat in server_catalogs()}


def build_surface(surface_id: str, children: list[dict[str, Any]]) -> list[dict]:
    """A surface whose root is a Column of ``children`` (each has an ``id``).

    Returns the protocol messages, or ``[]`` when anything fails validation.
    """
    if not children:
        return []
    components: list[dict[str, Any]] = [
        {
            "id": "root",
            "component": "Column",
            "children": [str(child["id"]) for child in children],
        },
        *children,
    ]
    for component in components:
        component["@catalogId"] = _catalog_id(str(component["component"]))
    message: dict[str, Any] = {
        "version": "1.0",
        "createSurface": {"surfaceId": surface_id, "components": components},
    }
    try:
        validators = _validators()
        for component in components:
            validators[component["@catalogId"]].validate_component(component)
        return [sanitize_message(message)]
    except (UnsafeUi, Exception):  # noqa: BLE001 - never let a card break a reply
        logger.warning("server surface %s dropped", surface_id, exc_info=True)
        return []


def update_surface(surface_id: str, components: list[dict[str, Any]]) -> list[dict]:
    """A message that replaces components of a surface already on screen.

    The client applies it in place, so a card the student is looking at changes
    without being redrawn. Validated like ``build_surface``; ``[]`` on failure.
    """
    if not components:
        return []
    for component in components:
        component["@catalogId"] = _catalog_id(str(component["component"]))
    message: dict[str, Any] = {
        "version": "1.0",
        "updateComponents": {"surfaceId": surface_id, "components": components},
    }
    try:
        validators = _validators()
        for component in components:
            validators[component["@catalogId"]].validate_component(component)
        return [sanitize_message(message)]
    except Exception:  # noqa: BLE001 - never let a card update break a reply
        logger.warning("surface update for %s dropped", surface_id, exc_info=True)
        return []


class SurfaceCollector:
    """Server-built surfaces gathered during one reply.

    A tool may run twice in a turn; the same surface must not be created twice
    (the client would reject the second ``createSurface``).
    """

    def __init__(self) -> None:
        self.messages: list[dict] = []
        self._ids: set[str] = set()

    def add(self, messages: list[dict]) -> list[dict]:
        """Keep the messages not seen before; return just those."""
        fresh: list[dict] = []
        for message in messages:
            create = message.get("createSurface")
            sid = str(create.get("surfaceId")) if isinstance(create, dict) else ""
            if sid and sid in self._ids:
                continue
            if sid:
                self._ids.add(sid)
            fresh.append(message)
        self.messages.extend(fresh)
        return fresh
