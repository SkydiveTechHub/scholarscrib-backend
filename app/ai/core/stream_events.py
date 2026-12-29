"""Translate graph callbacks into student-safe SSE payloads."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.ai.core.provenance import describe

_STATUS_NODES = frozenset(
    {
        "classify_intent",
        "chitchat",
        "sql_agent",
        "load_memory",
        "retrieve",
        "grade_documents",
        "rewrite_question",
        "rerank",
        "generate_answer",
        "ground_answer",
        "action_agent",
        "action_tools",
        "inspect_action_tools",
        "complete_card",
        "await_action_approval",
        "execute_action",
        "action_outcome",
    }
)

_TOOL_SUMMARIES = {
    "grade_documents": "Checking lesson notes…",
    "remember": "Checking what I can remember…",
    "list_memories": "Checking what I remember…",
    "get_study_plan": "Looking at your study plan…",
    "list_subjects": "Checking subjects…",
    "get_dashboard_summary": "Checking your dashboard…",
    "get_performance_summary": "Checking your progress…",
    "get_topic_standings": "Checking your topic standings…",
    "search_study_material": "Looking through lesson notes…",
    "create_quiz": "Writing your quiz…",
    "create_study_plan": "Preparing a study plan…",
    "update_study_plan": "Preparing a study plan change…",
    "delete_study_plan": "Preparing to archive a study plan…",
    "set_study_plan_positions": "Preparing a class update…",
    "set_study_plan_item_status": "Preparing a session update…",
    "list_curriculum_tables": "Looking up the catalogue…",
    "curriculum_table_schema": "Looking up the catalogue…",
    "run_readonly_sql": "Looking up the catalogue…",
}

# Nodes that also show on the tool channel. ``grade_documents`` is the
# contract example: a short line, with no retrieved text attached.
_NODE_TOOLS = frozenset({"grade_documents"})

_STALE_AFTER_SECONDS = 45


def tool_summary(name: str) -> str:
    return _TOOL_SUMMARIES.get(name, "Working on that…")


def tool_step(item: dict) -> dict:
    """One tool as the client and the saved message have it."""
    step = {key: item.get(key) for key in ("id", "name", "phase", "summary")}
    if isinstance(item.get("source"), dict):
        step["source"] = item["source"]
    return step


class ToolTracker:
    """Pair each running tool with a later done or failed event."""

    def __init__(self) -> None:
        self._n = 0
        self._open: dict[str, dict] = {}
        self.records: list[dict] = []

    def start(self, key: str, name: str) -> dict:
        self._n += 1
        payload = {
            "id": f"tool_{self._n}",
            "name": name,
            "phase": "running",
            "summary": tool_summary(name),
        }
        self._open[key] = payload
        self.records.append(payload)
        return dict(payload)

    def finish(self, key: str, phase: str, source: dict | None = None) -> dict | None:
        """Close a tool. ``source`` says what it read (see ``provenance``)."""
        payload = self._open.pop(key, None)
        if payload is None:
            return None
        payload["phase"] = phase
        if source:
            payload["source"] = source
        return tool_step(payload)

    def snapshot(self) -> list[dict]:
        """What to store on the finished message."""
        return [tool_step(item) for item in self.records]

    def close_remaining(self, phase: str) -> list[dict]:
        closed: list[dict] = []
        for key in list(self._open):
            frame = self.finish(key, phase)
            if frame:
                closed.append(frame)
        return closed


def _status_end(name: str, output: Any) -> dict | None:
    if not isinstance(output, dict):
        return None
    meta = output.get("decision_meta")
    if not isinstance(meta, dict):
        return None
    payload: dict[str, Any] = {"node": name}
    for key in ("route", "confidence", "source", "noul"):
        if meta.get(key) is not None:
            payload[key] = meta[key]
    if len(payload) == 1:
        return None
    return payload


def interpret_graph_event(event: Any, tools: ToolTracker) -> list[tuple[str, dict]]:
    """SSE pairs for one graph callback. Of a tool's input and output, only the
    readable source line leaves the server."""
    kind = event.get("event")
    name = str(event.get("name") or "")
    key = str(event.get("run_id") or name)
    frames: list[tuple[str, dict]] = []
    if kind == "on_chain_start" and name in _STATUS_NODES:
        frames.append(("status", {"node": name}))
        if name in _NODE_TOOLS:
            frames.append(("tool", tools.start(f"node:{key}", name)))
    elif kind == "on_chain_end" and name in _STATUS_NODES:
        extra = _status_end(name, (event.get("data") or {}).get("output"))
        if extra:
            frames.append(("status", extra))
        if name in _NODE_TOOLS:
            closed = tools.finish(f"node:{key}", "done")
            if closed:
                frames.append(("tool", closed))
        if name == "action_tools":
            # A lookup cut off by its time limit sends no end event of its own.
            frames.extend(("tool", frame) for frame in tools.close_remaining("failed"))
    elif kind == "on_chain_error" and name in _NODE_TOOLS:
        closed = tools.finish(f"node:{key}", "failed")
        if closed:
            frames.append(("tool", closed))
    elif kind == "on_tool_start":
        frames.append(("tool", tools.start(f"tool:{key}", name or "tool")))
    elif kind == "on_tool_end":
        data = event.get("data") or {}
        source = describe(name, data.get("input"), data.get("output"))
        closed = tools.finish(f"tool:{key}", "done", source)
        if closed:
            frames.append(("tool", closed))
    elif kind == "on_tool_error":
        closed = tools.finish(f"tool:{key}", "failed")
        if closed:
            frames.append(("tool", closed))
    return frames


def cursor_after(header: str | None, frames: list[dict]) -> int:
    """SSE resume cursor. A missing or unknown id replays from the start."""
    if header is None or not str(header).strip().isdigit():
        return 0
    value = int(str(header).strip())
    if value <= 0:
        return 0
    known = set()
    for frame in frames:
        raw = frame.get("id")
        if isinstance(raw, str) and raw.isdigit():
            known.add(int(raw))
        elif isinstance(raw, int):
            known.add(raw)
    if value not in known:
        return 0
    return value


def is_stale_run(active: dict | None, *, now: datetime | None = None) -> bool:
    """A running row with no recent heartbeat is no longer producing events."""
    if not isinstance(active, dict) or active.get("status") != "running":
        return False
    beat = active.get("beat")
    if not isinstance(beat, str) or not beat:
        return True
    try:
        seen = datetime.fromisoformat(beat)
    except ValueError:
        return True
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=UTC)
    current = now or datetime.now(UTC)
    return (current - seen).total_seconds() > _STALE_AFTER_SECONDS


def partial_from_events(frames: list) -> tuple[str, list]:
    """Rebuild the visible text and tool steps from a stored SSE log."""
    text_parts: list[str] = []
    final: str | None = None
    tools: dict[str, dict] = {}
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        raw_data = frame.get("data")
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        event = frame.get("event")
        if event == "token":
            text_parts.append(str(data.get("text") or ""))
        elif event == "assistantMessage":
            final = str(data.get("content") or "")
            if isinstance(data.get("tools"), list):
                for item in data["tools"]:
                    if isinstance(item, dict) and item.get("id"):
                        tools[str(item["id"])] = tool_step(item)
        elif event == "tool" and data.get("id"):
            tools[str(data["id"])] = tool_step(data)
    content = final if final is not None else "".join(text_parts).strip()
    return content, list(tools.values())


def a2ui_from_events(frames: list) -> list[dict]:
    """Rebuild a turn's A2UI messages from a stored SSE log, in order.

    The final ``assistantMessage`` is authoritative when it carries ``a2ui``
    (it is empty when the output guard replaced the reply).
    """
    messages: list[dict] = []
    for frame in frames:
        if not isinstance(frame, dict) or not isinstance(frame.get("data"), dict):
            continue
        data = frame["data"]
        event = frame.get("event")
        if event == "a2ui" and isinstance(data.get("messages"), list):
            messages.extend(m for m in data["messages"] if isinstance(m, dict))
        elif event == "assistantMessage" and "a2ui" in data:
            final = data.get("a2ui")
            messages = [m for m in final if isinstance(m, dict)] if final else []
    return messages
