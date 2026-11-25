"""Turn finished read tools into cards during a streamed reply.

The admin and center Astras share this. It watches graph events, builds a card
for each finished tool with that app's builder, and emits it once.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from app.ai.core.genui.build import SurfaceCollector

Builder = Callable[[str, Any], list[dict]]
Emit = Callable[..., Awaitable[None]]


class ToolSurfaces:
    def __init__(self, enabled: bool, builder: Builder) -> None:
        self.enabled = enabled
        self._builder = builder
        self._collector = SurfaceCollector()

    @property
    def messages(self) -> list[dict]:
        return list(self._collector.messages)

    def saved(self) -> list[dict] | None:
        """What to store on the finished message (None when there is nothing)."""
        return self.messages or None

    async def observe(self, event: dict, emit: Emit) -> None:
        """Call for every graph event; acts only on a finished tool."""
        if not self.enabled or event.get("event") != "on_tool_end":
            return
        output = (event.get("data") or {}).get("output")
        fresh = self._collector.add(self._builder(str(event.get("name") or ""), output))
        if fresh:
            await emit("a2ui", {"messages": fresh}, force=True)
