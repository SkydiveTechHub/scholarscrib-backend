"""Center-scoped Tutor Astra chat. Token-metered; assignment-scoped tools."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from functools import partial
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.center_astra.context import (
    load_center_astra_context,
    reset_center_astra_context,
    set_center_astra_context,
)
from app.ai.center_astra.graph import (
    RECURSION_LIMIT,
    CenterAstraState,
    get_center_astra_graph,
)
from app.ai.center_astra.page import center_page
from app.ai.center_astra.prompts import TITLE_PROMPT
from app.ai.center_astra.proposals import public_proposal, resume_command
from app.ai.center_astra.runs import (
    CenterAstraRunLog,
    TutorRun,
    hub,
    should_clear_stored_run,
    visible_active_run,
)
from app.ai.center_astra.surfaces import center_surface_for_tool
from app.ai.core.action.tool_calls import tool_context
from app.ai.core.checkpointer import get_checkpointer
from app.ai.core.claims import (
    Claim,
    claim_thread,
    held_thread,
    is_busy,
    run_active,
)
from app.ai.core.conversation import (
    HISTORY_VERSION,
    last_answer,
    replace_last_answer,
    turn_messages,
)
from app.ai.core.genui.components import proposal_outcome, proposal_surface
from app.ai.core.genui.stream import ToolSurfaces
from app.ai.core.grounding import figure_notice
from app.ai.core.guardrails import (
    apply_output_guard,
    canned_reply,
    guard_input,
    guard_output,
)
from app.ai.core.llm import get_grader_model
from app.ai.core.message_text import visible_assistant_text
from app.ai.core.run_record import (
    current_record,
    failure_code,
    record_call,
    record_stream,
)
from app.ai.core.runs import KEY_EVENTS, grace_before_clear, replay_cursor
from app.ai.core.stream_control import (
    begin_stream,
    end_stream,
    request_stop,
    should_stop,
    watch_for_stop,
)
from app.ai.core.stream_events import (
    ToolTracker,
    a2ui_from_events,
    interpret_graph_event,
    is_stale_run,
    partial_from_events,
)
from app.ai.core.streaming import beat_loop, finish_regardless, spawn_run, within
from app.ai.core.titles import TitleWriter, needs_title
from app.api.schemas import (
    AstraPageIn,
    CenterAstraMessageIn,
    CenterAstraResumeIn,
    CenterAstraThreadCreateIn,
)
from app.core.config import settings
from app.core.errors import ApiError
from app.core.ids import cuid
from app.core.logger import logger
from app.core.timeutil import utcnow
from app.database.db import async_session
from app.database.models.center_chat import CenterChatMessage, CenterChatThread
from app.database.repositories.center_chat import (
    center_chat_messages_repository,
    center_chat_threads_repository,
)
from app.services.centers.access import load_staff_center
from app.services.centers.tokens import deduct_turn_tokens

_ANSWER_NODES = frozenset({"chitchat", "action_agent", "action_outcome"})
# ``check_figures`` replaces an answer it rewrote, without streaming it again.
_FINAL_NODES = _ANSWER_NODES | {"check_figures"}


def _thread_out(
    thread: CenterChatThread, messages: list[CenterChatMessage] | None = None
) -> dict:
    payload: dict[str, Any] = {
        "id": thread.id,
        "centerId": thread.center_id,
        "title": thread.title,
        "archived": thread.archived,
        "activeRun": visible_active_run(thread),
        "createdAt": thread.created_at.isoformat() if thread.created_at else None,
        "updatedAt": thread.updated_at.isoformat() if thread.updated_at else None,
    }
    if messages is not None:
        payload["messages"] = [_message_out(message) for message in messages]
    return payload


def _message_out(message: CenterChatMessage) -> dict:
    return {
        "id": message.id,
        "role": message.role,
        "content": message.content,
        "groundedOn": message.grounded_on or [],
        "a2ui": list(message.a2ui or []),
        "tools": list(message.tools or []),
        "createdAt": message.created_at.isoformat() if message.created_at else None,
    }


async def _auto_title(text_value: str) -> str:
    try:
        response = await get_grader_model().ainvoke(
            [{"role": "user", "content": TITLE_PROMPT.format(message=text_value[:500])}]
        )
        cleaned = visible_assistant_text(response.content).strip().strip('"')[:80]
        return cleaned or (text_value or "New chat")[:60]
    except Exception:
        logger.exception("center astra title failed")
        return (text_value or "New chat")[:60]


async def _ensure_thread_title(
    session: AsyncSession, thread: CenterChatThread, text_value: str
) -> None:
    if thread.title and thread.title.strip() and thread.title.strip() != "New chat":
        return
    thread.title = await _auto_title(text_value)
    thread.updated_at = utcnow()
    await session.flush()


async def _owned_thread(
    session: AsyncSession, center_id: str, tutor_id: str, thread_id: str
) -> CenterChatThread:
    thread = await center_chat_threads_repository.owned(
        session, center_id, tutor_id, thread_id
    )
    if thread is None:
        raise ApiError(404, "Thread not found")
    return thread


def _graph_config(thread: CenterChatThread) -> RunnableConfig:
    return {
        "configurable": {
            "thread_id": thread.id,
            "tutor_id": thread.tutor_id,
            "center_id": thread.center_id,
        },
        "recursion_limit": RECURSION_LIMIT,
    }


def _graph_input(messages: list, question: str) -> CenterAstraState:
    return {
        "messages": messages,
        "history_version": HISTORY_VERSION,
        "question": question,
        "route": None,
        "decision_meta": {},
        "pending_action": None,
        "action_decision": None,
        "action_result": None,
        "unverified": [],
    }


def _interrupt_value(snapshot: Any) -> dict | None:
    interrupts = getattr(snapshot, "interrupts", None) or ()
    if not interrupts:
        return None
    value = getattr(interrupts[0], "value", None)
    return value if isinstance(value, dict) else None


def _checkpoint_id(snapshot: Any) -> str | None:
    config = getattr(snapshot, "config", None) or {}
    configurable = config.get("configurable") or {}
    checkpoint_id = configurable.get("checkpoint_id")
    return str(checkpoint_id) if checkpoint_id else None


def _proposal_payload(pending: dict, checkpoint_id: str | None) -> dict:
    return public_proposal(pending, checkpoint_id)


def _settled_grounding(
    grounded_on: list | None, action_id: str, status: str
) -> list | None:
    if not isinstance(grounded_on, list):
        return None
    changed = False
    settled: list = []
    for item in grounded_on:
        if not isinstance(item, dict) or item.get("kind") != "actionProposal":
            settled.append(item)
            continue
        if item.get("status") not in (None, "pending"):
            settled.append(item)
            continue
        if action_id and item.get("actionId") not in (None, action_id):
            settled.append(item)
            continue
        updated = {key: value for key, value in item.items() if key != "kind"}
        updated["status"] = status
        settled.append(updated)
        changed = True
    return settled if changed else None


async def _settle_proposal_message(
    session: AsyncSession, thread_id: str, action_id: str, status: str
) -> CenterChatMessage | None:
    rows = await center_chat_messages_repository.for_thread(session, thread_id)
    for message in reversed(rows):
        grounded = _settled_grounding(message.grounded_on, action_id, status)
        if grounded is None:
            continue
        message.grounded_on = grounded
        return message
    return None


async def _assert_no_pending(graph: Any, config: RunnableConfig) -> dict:
    """The thread's current graph state, refused while an action waits."""
    snapshot = await graph.aget_state(config)
    if _interrupt_value(snapshot):
        raise ApiError(
            409,
            "Approve or dismiss the pending action before sending another message",
        )
    return snapshot.values or {}


def _reject_if_running(thread: CenterChatThread) -> None:
    if is_busy(hub, thread.id, thread.active_run):
        raise run_active()


@record_call("center", "message")
async def _run_graph_and_persist(
    session: AsyncSession,
    thread: CenterChatThread,
    question: CenterChatMessage,
    context: AstraPageIn | None = None,
) -> dict:
    user_text = question.content
    input_decision = await guard_input(user_text, audience="admin")
    if input_decision.action != "pass":
        current_record().finish("blocked")
        assistant = CenterChatMessage(
            id=cuid(),
            thread_id=thread.id,
            role="assistant",
            content=canned_reply(input_decision.action, "admin"),
            grounded_on=[],
        )
        await center_chat_messages_repository.add(session, assistant, flush=True)
        thread.updated_at = utcnow()
        await session.flush()
        return _message_out(assistant)

    history = await center_chat_messages_repository.for_thread(session, thread.id)
    graph = get_center_astra_graph(checkpointer=get_checkpointer())
    config = _graph_config(thread)
    tools_for = await tool_context(
        load_center_astra_context, thread.center_id, thread.tutor_id
    )
    token = set_center_astra_context(tools_for)
    pending: dict | None = None
    proposal: dict | None = None
    try:
        values = await _assert_no_pending(graph, config)
        page = await center_page(tools_for, context)
        try:
            async with asyncio.timeout(settings.astra_run_timeout_seconds):
                result = await graph.ainvoke(
                    _graph_input(
                        turn_messages(values, history, question.id, page), user_text
                    ),
                    config=config,
                )
        except TimeoutError as exc:
            current_record().fail(exc)
            raise ApiError(
                504, "That took too long, so Astra stopped.", code="TIMEOUT"
            ) from exc
        snapshot = await graph.aget_state(config)
        pending = _interrupt_value(snapshot)
        if pending:
            current_record().finish("paused")
            proposal = _proposal_payload(pending, _checkpoint_id(snapshot))
            content = str(proposal["summary"])
            grounded: list | None = [proposal]
        else:
            reply = result["messages"][-1]
            content = visible_assistant_text(getattr(reply, "content", ""))
            out_decision = await guard_output(content, audience="admin")
            content = apply_output_guard(content, out_decision, audience="admin")
            if out_decision.action != "pass":
                await replace_last_answer(graph, config, content)
            grounded = figure_notice(result) if out_decision.action == "pass" else []
        assistant = CenterChatMessage(
            id=cuid(),
            thread_id=thread.id,
            role="assistant",
            content=content,
            grounded_on=grounded,
        )
    finally:
        reset_center_astra_context(token)
        await tools_for.session.close()
    await center_chat_messages_repository.add(session, assistant, flush=True)
    thread.updated_at = utcnow()
    await session.flush()
    payload = _message_out(assistant)
    if pending and proposal:
        payload["paused"] = True
        payload["pendingAction"] = proposal
    return payload


class CreateCenterAstraThreadService:
    def __init__(
        self,
        session: AsyncSession,
        tutor_id: str,
        center_id: str,
        body: CenterAstraThreadCreateIn,
    ) -> None:
        self.session = session
        self.tutor_id = tutor_id
        self.center_id = center_id
        self.body = body

    async def process(self) -> dict:
        await load_staff_center(self.session, self.center_id, self.tutor_id)
        first = (self.body.firstMessage or "").strip()
        title = self.body.title
        if not title and first:
            title = await _auto_title(first)
        if first:
            await deduct_turn_tokens(
                self.session,
                self.center_id,
                actor_id=self.tutor_id,
            )
        thread = CenterChatThread(
            id=cuid(),
            center_id=self.center_id,
            tutor_id=self.tutor_id,
            title=title or "New chat",
        )
        await center_chat_threads_repository.add(self.session, thread, flush=True)
        assistant_payload = None
        if first:
            question = CenterChatMessage(
                id=cuid(), thread_id=thread.id, role="user", content=first
            )
            await center_chat_messages_repository.add(
                self.session, question, flush=True
            )
            assistant_payload = await _run_graph_and_persist(
                self.session, thread, question, self.body.context
            )
        messages = await center_chat_messages_repository.for_thread(
            self.session, thread.id
        )
        out = _thread_out(thread, messages)
        if assistant_payload:
            out["assistantMessage"] = assistant_payload
        return out


class ListCenterAstraThreadsService:
    def __init__(self, session: AsyncSession, tutor_id: str, center_id: str) -> None:
        self.session = session
        self.tutor_id = tutor_id
        self.center_id = center_id

    async def process(self) -> dict:
        await load_staff_center(self.session, self.center_id, self.tutor_id)
        rows = await center_chat_threads_repository.for_tutor_center(
            self.session, self.center_id, self.tutor_id
        )
        return {"threads": [_thread_out(row) for row in rows]}


class GetCenterAstraThreadService:
    def __init__(
        self,
        session: AsyncSession,
        tutor_id: str,
        center_id: str,
        thread_id: str,
    ) -> None:
        self.session = session
        self.tutor_id = tutor_id
        self.center_id = center_id
        self.thread_id = thread_id

    async def process(self) -> dict:
        thread = await _owned_thread(
            self.session, self.center_id, self.tutor_id, self.thread_id
        )
        if await _materialise_stale_run(self.session, thread):
            await self.session.flush()
        messages = await center_chat_messages_repository.for_thread(
            self.session, thread.id
        )
        return _thread_out(thread, messages)


class ListCenterAstraMessagesService:
    def __init__(
        self,
        session: AsyncSession,
        tutor_id: str,
        center_id: str,
        thread_id: str,
        *,
        order_by: str = "asc",
    ) -> None:
        self.session = session
        self.tutor_id = tutor_id
        self.center_id = center_id
        self.thread_id = thread_id
        self.order_by = order_by if order_by in {"asc", "desc"} else "asc"

    async def process(self):
        thread = await _owned_thread(
            self.session, self.center_id, self.tutor_id, self.thread_id
        )
        if self.order_by == "desc":
            ordering = (
                CenterChatMessage.created_at.desc(),
                CenterChatMessage.id.desc(),
            )
        else:
            ordering = (CenterChatMessage.created_at.asc(), CenterChatMessage.id.asc())
        query = (
            select(CenterChatMessage)
            .where(CenterChatMessage.thread_id == thread.id)
            .order_by(*ordering)
        )
        return await apaginate(
            self.session,
            query,
            transformer=lambda rows: [_message_out(message) for message in rows],
        )


class DeleteCenterAstraThreadService:
    def __init__(
        self,
        session: AsyncSession,
        tutor_id: str,
        center_id: str,
        thread_id: str,
    ) -> None:
        self.session = session
        self.tutor_id = tutor_id
        self.center_id = center_id
        self.thread_id = thread_id

    async def process(self) -> dict:
        thread = await _owned_thread(
            self.session, self.center_id, self.tutor_id, self.thread_id
        )
        thread.archived = True
        thread.updated_at = utcnow()
        await self.session.flush()
        return {"ok": True}


class PostCenterAstraMessageService:
    def __init__(
        self,
        session: AsyncSession,
        tutor_id: str,
        center_id: str,
        thread_id: str,
        body: CenterAstraMessageIn,
    ) -> None:
        self.session = session
        self.tutor_id = tutor_id
        self.center_id = center_id
        self.thread_id = thread_id
        self.body = body

    async def process(self) -> dict:
        thread = await _owned_thread(
            self.session, self.center_id, self.tutor_id, self.thread_id
        )
        content = self.body.content.strip()
        if not content:
            raise ApiError(400, "content is required")
        user_msg = CenterChatMessage(
            id=cuid(), thread_id=thread.id, role="user", content=content
        )
        async with held_thread(self.session, hub, CenterChatThread, thread.id):
            await deduct_turn_tokens(
                self.session,
                self.center_id,
                actor_id=self.tutor_id,
                thread_id=thread.id,
            )
            await center_chat_messages_repository.add(
                self.session, user_msg, flush=True
            )
            assistant = await _run_graph_and_persist(
                self.session, thread, user_msg, self.body.context
            )
            await _ensure_thread_title(self.session, thread, content)
        return {"userMessage": _message_out(user_msg), "assistantMessage": assistant}


async def _commit_assistant(
    session: AsyncSession,
    thread: CenterChatThread,
    *,
    content: str,
    grounded_on: list | None,
    tools: list | None = None,
    a2ui: list | None = None,
    on_block: Callable[[str], Awaitable[None]] | None = None,
) -> dict:
    """Screen and save a reply. ``on_block`` gets the safe text that replaced it."""
    out_decision = await guard_output(content, audience="admin")
    if out_decision.action != "pass":
        content = apply_output_guard(content, out_decision, audience="admin")
        grounded_on = []
        a2ui = None
        if on_block is not None:
            await on_block(content)
    assistant = CenterChatMessage(
        id=cuid(),
        thread_id=thread.id,
        role="assistant",
        content=content,
        grounded_on=grounded_on or [],
        tools=list(tools) if tools else None,
        a2ui=list(a2ui) if a2ui else None,
    )
    await center_chat_messages_repository.add(session, assistant, flush=True)
    thread.updated_at = utcnow()
    await session.commit()
    return _message_out(assistant)


async def _materialise_stale_run(
    session: AsyncSession, thread: CenterChatThread
) -> bool:
    if not should_clear_stored_run(thread):
        return False
    frames = thread.run_events if isinstance(thread.run_events, list) else []
    content, tools = partial_from_events(frames)
    surface = a2ui_from_events(frames)
    messages = await center_chat_messages_repository.for_thread(session, thread.id)
    last_user = -1
    for index, message in enumerate(messages):
        if message.role == "user":
            last_user = index
    already = any(message.role == "assistant" for message in messages[last_user + 1 :])
    if not already and (content or surface):
        await center_chat_messages_repository.add(
            session,
            CenterChatMessage(
                id=cuid(),
                thread_id=thread.id,
                role="assistant",
                content=content,
                grounded_on=[],
                tools=tools or None,
                a2ui=surface or None,
            ),
            flush=True,
        )
    thread.active_run = None
    thread.run_events = None
    thread.updated_at = utcnow()
    return True


async def _finish_paused_run(thread: CenterChatThread) -> None:
    live = hub.for_thread(thread.id)
    if live is not None and live.status == "paused":
        live.status = "finished"
        await live.seal()
        hub.drop(live)
    thread.active_run = None
    thread.run_events = None


async def _beat_loop(thread_id: str, run: TutorRun) -> None:
    await beat_loop(thread_id, run, table="CenterChatThread", label="center astra")


def _spawn(run: TutorRun, coro: Any) -> TutorRun:
    return spawn_run(run, coro, label="center astra")


async def stop_center_astra_stream(
    session: AsyncSession,
    tutor_id: str,
    center_id: str,
    thread_id: str,
    *,
    stream_id: str | None = None,
) -> dict:
    thread = await _owned_thread(session, center_id, tutor_id, thread_id)
    result = await asyncio.to_thread(request_stop, thread.id, stream_id)
    stored = thread.active_run if isinstance(thread.active_run, dict) else None
    live = hub.for_thread(thread.id)
    matches = stream_id is None or (stored or {}).get("runId") == stream_id
    if live is None and matches and should_clear_stored_run(thread):
        await _materialise_stale_run(session, thread)
    return result


async def start_message_run(
    session: AsyncSession,
    tutor_id: str,
    center_id: str,
    thread_id: str,
    content: str,
    context: AstraPageIn | None = None,
) -> TutorRun:
    text_value = content.strip()
    if not text_value:
        raise ApiError(400, "content is required")
    thread = await _owned_thread(session, center_id, tutor_id, thread_id)
    _reject_if_running(thread)
    existing = get_center_astra_graph(checkpointer=get_checkpointer())
    await _assert_no_pending(existing, _graph_config(thread))
    run_id = cuid()
    # Claimed before the charge, so a double click is charged once.
    claim = await claim_thread(hub, CenterChatThread, thread.id, run_id)
    try:
        await deduct_turn_tokens(
            session, center_id, actor_id=tutor_id, thread_id=thread.id
        )
    except BaseException:
        await claim.release()
        raise
    run = hub.create(tutor_id, thread.id, run_id)
    return _spawn(
        run, _produce_run(run, tutor_id, center_id, thread.id, text_value, context)
    )


@record_stream("center")
async def _produce_run(
    run: TutorRun,
    tutor_id: str,
    center_id: str,
    thread_id: str,
    content: str,
    context: AstraPageIn | None = None,
) -> None:
    tools = ToolTracker()
    surfaces = ToolSurfaces(
        settings.ai_center_astra_a2ui_enabled, center_surface_for_tool
    )
    heartbeat: asyncio.Task | None = None
    watcher: asyncio.Task | None = None
    titles: TitleWriter | None = None
    log: CenterAstraRunLog | None = None
    thread: CenterChatThread | None = None
    begun = False
    final_text_parts: list[str] = []
    async with async_session() as session:

        async def emit(event: str, data: dict, *, force: bool = False) -> None:
            if event == "done" and titles is not None:
                title = await titles.finish()
                if title:
                    data = {**data, "threadTitle": title}
            await run.publish(event, data)
            if log is not None:
                await log.note(force=event in KEY_EVENTS)

        async def emit_closes(phase: str) -> None:
            for payload in tools.close_remaining(phase):
                await emit("tool", payload, force=True)

        try:
            text_value = content.strip()
            thread = await _owned_thread(session, center_id, tutor_id, thread_id)
            if not text_value:
                raise ApiError(400, "content is required")
            user_msg = CenterChatMessage(
                id=cuid(), thread_id=thread.id, role="user", content=text_value
            )
            await center_chat_messages_repository.add(session, user_msg, flush=True)
            await session.commit()
            titles = TitleWriter(CenterChatThread, thread, text_value, _auto_title)
            log = CenterAstraRunLog(thread.id, run)
            begin_stream(thread.id, run.run_id)
            begun = True
            watcher = asyncio.create_task(watch_for_stop(thread.id, run.run_id))
            heartbeat = asyncio.create_task(_beat_loop(thread.id, run))
            await emit(
                "streamStarted",
                {
                    "streamId": run.run_id,
                    "runId": run.run_id,
                    "threadId": thread.id,
                    "userMessageId": user_msg.id,
                    # Written beside the answer and sent on ``done``.
                    "threadTitle": (
                        None if needs_title(thread.title) else thread.title
                    ),
                },
                force=True,
            )
            user_payload = _message_out(user_msg)
            user_payload["streamId"] = run.run_id
            user_payload["runId"] = run.run_id
            await emit("userMessage", user_payload, force=True)

            input_decision = await guard_input(text_value, audience="admin")
            if input_decision.action != "pass":
                current_record().finish("blocked")
                message = await _commit_assistant(
                    session,
                    thread,
                    content=canned_reply(input_decision.action, "admin"),
                    grounded_on=[],
                )
                await emit("assistantMessage", message, force=True)
                await emit(
                    "done",
                    {
                        "ok": True,
                        "cancelled": False,
                        "streamId": run.run_id,
                        "runId": run.run_id,
                    },
                    force=True,
                )
                return

            history = await center_chat_messages_repository.for_thread(
                session, thread.id
            )
            graph = get_center_astra_graph(checkpointer=get_checkpointer())
            config = _graph_config(thread)
            tools_for = await tool_context(
                load_center_astra_context, thread.center_id, thread.tutor_id
            )
            events: AsyncGenerator[Any] | None = None
            token = set_center_astra_context(tools_for)
            cancelled = False
            snapshot = None
            try:
                values = (await graph.aget_state(config)).values
                page = await center_page(tools_for, context)
                events = within(
                    graph.astream_events(
                        _graph_input(
                            turn_messages(values, history, user_msg.id, page),
                            text_value,
                        ),
                        config=config,
                        version="v2",
                    ),
                    settings.astra_run_timeout_seconds,
                )
                async for event in events:
                    if should_stop(thread.id, run.run_id):
                        cancelled = True
                        break
                    for kind, data in interpret_graph_event(event, tools):
                        await emit(kind, data, force=True)
                    await surfaces.observe(event, emit)
                    graph_kind = event.get("event")
                    name = event.get("name")
                    node = (event.get("metadata") or {}).get("langgraph_node")
                    if graph_kind == "on_chat_model_stream" and node in _ANSWER_NODES:
                        chunk = event.get("data", {}).get("chunk")
                        piece = None
                        if chunk is not None:
                            piece = getattr(chunk, "content", None)
                        piece_text = visible_assistant_text(piece, strip=False)
                        if piece_text:
                            current_record().first_token()
                            final_text_parts.append(piece_text)
                            await emit("token", {"text": piece_text})
                    elif graph_kind == "on_chain_end" and name in _FINAL_NODES:
                        output = event.get("data", {}).get("output") or {}
                        messages = output.get("messages") or []
                        if messages:
                            final = visible_assistant_text(
                                getattr(messages[-1], "content", "")
                            )
                            if final:
                                final_text_parts = [final]
                snapshot = await graph.aget_state(config)
            finally:
                reset_center_astra_context(token)
                if events is not None:
                    await events.aclose()
                await tools_for.session.close()

            if cancelled or should_stop(thread.id, run.run_id):
                current_record().finish("stopped")
                await emit_closes("failed")
                full = "".join(final_text_parts).strip()
                if full:
                    message = await _commit_assistant(
                        session,
                        thread,
                        content=full,
                        grounded_on=[],
                        tools=tools.snapshot(),
                        a2ui=surfaces.saved(),
                    )
                    await emit("assistantMessage", message, force=True)
                await emit(
                    "done",
                    {
                        "ok": False,
                        "cancelled": True,
                        "streamId": run.run_id,
                        "runId": run.run_id,
                        "userMessageId": user_msg.id,
                    },
                    force=True,
                )
                return

            pending = _interrupt_value(snapshot)
            if pending:
                await emit_closes("done")
                proposal = _proposal_payload(pending, _checkpoint_id(snapshot))
                run.status = "paused"
                current_record().finish("paused")
                # The approval card is a surface while cards are on for this Astra.
                card = proposal_surface(proposal) if surfaces.enabled else []
                assistant = CenterChatMessage(
                    id=cuid(),
                    thread_id=thread.id,
                    role="assistant",
                    content=str(proposal["summary"]),
                    grounded_on=[proposal],
                    tools=tools.snapshot() or None,
                    a2ui=[*surfaces.messages, *card] or None,
                )
                await center_chat_messages_repository.add(
                    session, assistant, flush=True
                )
                thread.updated_at = utcnow()
                await session.commit()
                await emit("actionProposal", proposal, force=True)
                if card:
                    await emit("a2ui", {"messages": card}, force=True)
                message = _message_out(assistant)
                message["paused"] = True
                message["pendingAction"] = proposal
                await emit("assistantMessage", message, force=True)
                await emit(
                    "done",
                    {
                        "ok": True,
                        "cancelled": False,
                        "paused": True,
                        "streamId": run.run_id,
                        "runId": run.run_id,
                        "pendingAction": proposal,
                    },
                    force=True,
                )
                return

            await emit_closes("done")
            full = "".join(final_text_parts).strip() or last_answer(
                snapshot.values.get("messages") or []
            )
            message = await _commit_assistant(
                session,
                thread,
                content=full or "I couldn't put that into a reply.",
                grounded_on=figure_notice(snapshot.values),
                tools=tools.snapshot(),
                a2ui=surfaces.saved(),
                on_block=partial(replace_last_answer, graph, config),
            )
            await emit("assistantMessage", message, force=True)
            await emit(
                "done",
                {
                    "ok": True,
                    "cancelled": False,
                    "streamId": run.run_id,
                    "runId": run.run_id,
                },
                force=True,
            )
            current_record().finish("completed")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            current_record().fail(exc)
            logger.exception("center astra run failed")
            if thread is not None and final_text_parts:
                with contextlib.suppress(Exception):
                    await _commit_assistant(
                        session,
                        thread,
                        content="".join(final_text_parts).strip(),
                        grounded_on=[],
                        tools=tools.snapshot(),
                        a2ui=surfaces.saved(),
                    )
            with contextlib.suppress(Exception):
                await emit_closes("failed")
                await emit(
                    "done",
                    {
                        "ok": False,
                        "cancelled": False,
                        "code": failure_code(exc),
                        "streamId": run.run_id,
                        "runId": run.run_id,
                    },
                    force=True,
                )
        finally:
            if titles is not None:
                titles.cancel()
            for helper in (heartbeat, watcher):
                if helper is not None:
                    helper.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await helper
            if run.status != "paused":
                await run.seal()
                run.status = "finished"
                if log is not None:
                    await grace_before_clear()
                    await log.clear()
                elif run.thread_id:
                    await Claim(CenterChatThread, run.thread_id, run.run_id).release()
                hub.drop(run)
            else:
                await run.seal()
            if begun and thread is not None:
                end_stream(thread.id, run.run_id)


def _synthetic_paused_frames(
    thread: CenterChatThread, messages: list[CenterChatMessage]
) -> list[dict]:
    run_id = ""
    stored = thread.active_run if isinstance(thread.active_run, dict) else None
    if stored:
        run_id = str(stored.get("runId") or "")
    for message in reversed(messages):
        for item in message.grounded_on or []:
            if not isinstance(item, dict) or item.get("kind") != "actionProposal":
                continue
            if item.get("status") not in (None, "pending"):
                continue
            proposal = dict(item)
            body = _message_out(message)
            body["paused"] = True
            body["pendingAction"] = proposal
            return [
                {"id": "1", "event": "actionProposal", "data": proposal},
                {"id": "2", "event": "assistantMessage", "data": body},
                {
                    "id": "3",
                    "event": "done",
                    "data": {
                        "ok": True,
                        "cancelled": False,
                        "paused": True,
                        "streamId": run_id,
                        "runId": run_id,
                        "pendingAction": proposal,
                    },
                },
            ]
    return []


async def _iter_frames(frames: list[dict], after: int) -> AsyncIterator[dict]:
    for frame in frames:
        raw = frame.get("id")
        if isinstance(raw, str) and raw.isdigit() and int(raw) > after:
            yield frame


async def _iter_persisted_run(
    thread_id: str, run_id: str, after: int
) -> AsyncIterator[dict]:
    cursor = after
    saw_done = False
    while True:
        async with async_session() as session:
            thread = await center_chat_threads_repository.by_id(session, thread_id)
            if thread is None:
                return
            frames = thread.run_events if isinstance(thread.run_events, list) else []
            stored = thread.active_run if isinstance(thread.active_run, dict) else None
        fresh: list[dict] = []
        for frame in frames:
            if not isinstance(frame, dict):
                continue
            raw = frame.get("id")
            if not isinstance(raw, str) or not raw.isdigit():
                continue
            frame_id = int(raw)
            if frame_id > cursor:
                fresh.append(frame)
                cursor = frame_id
                if frame.get("event") == "done":
                    saw_done = True
        for frame in fresh:
            yield frame
        if saw_done:
            return
        if not stored or stored.get("runId") != run_id:
            return
        if stored.get("status") == "paused":
            return
        if is_stale_run(stored):
            return
        await asyncio.sleep(0.3)


async def open_run_replay(
    session: AsyncSession,
    tutor_id: str,
    center_id: str,
    thread_id: str,
    run_id: str,
    last_event_id: str | None,
) -> AsyncIterator[dict]:
    thread = await _owned_thread(session, center_id, tutor_id, thread_id)
    run = hub.get(run_id)
    stored = thread.active_run if isinstance(thread.active_run, dict) else None
    if (
        run is not None
        and run.status == "paused"
        and (stored is None or stored.get("runId") != run.run_id)
    ):
        hub.drop(run)
        run = None
    if (
        run is not None
        and run.user_id == tutor_id
        and run.thread_id == thread.id
        and run.status in {"running", "paused"}
    ):
        return run.iter_after(replay_cursor(last_event_id, run.events))
    if not stored or stored.get("runId") != run_id:
        raise ApiError(404, "Run not found")
    if stored.get("status") not in {"running", "paused", "finished"}:
        raise ApiError(404, "Run not found")
    if stored.get("status") == "running" and is_stale_run(stored):
        raise ApiError(404, "Run not found")
    frames = thread.run_events if isinstance(thread.run_events, list) else []
    if stored.get("status") == "paused" and not frames:
        messages = await center_chat_messages_repository.for_thread(session, thread.id)
        frames = _synthetic_paused_frames(thread, messages)
        if not frames:
            raise ApiError(404, "Run not found")
        return _iter_frames(frames, replay_cursor(last_event_id, frames))
    return _iter_persisted_run(thread.id, run_id, replay_cursor(last_event_id, frames))


def _outcome_text(result: dict) -> str:
    messages = result.get("messages") or []
    for message in reversed(messages):
        if isinstance(message, AIMessage):
            return visible_assistant_text(getattr(message, "content", ""))
    return ""


async def validate_resume(
    session: AsyncSession,
    tutor_id: str,
    center_id: str,
    thread_id: str,
    body: CenterAstraResumeIn,
) -> None:
    """Reject a bad resume with a normal HTTP error, before any SSE bytes go out.

    Once a streaming response has started, an error cannot change its status; it
    would only cut the stream. These are the checks ``_resume_graph`` makes
    first, so a request that passes here fails there only for a real graph error.
    """
    thread = await _owned_thread(session, center_id, tutor_id, thread_id)
    _reject_if_running(thread)
    graph = get_center_astra_graph(checkpointer=get_checkpointer())
    pending = _interrupt_value(await graph.aget_state(_graph_config(thread)))
    if pending is None:
        raise ApiError(409, "No action waiting for approval")
    if body.actionId and pending.get("actionId") != body.actionId:
        raise ApiError(409, "That action is no longer pending")
    resume_command(pending, body.approved, body.args)


@record_call("center", "resume")
async def _resume_graph(
    session: AsyncSession, thread: CenterChatThread, body: CenterAstraResumeIn
) -> tuple[dict | None, dict | None, dict | None]:
    graph = get_center_astra_graph(checkpointer=get_checkpointer())
    config = _graph_config(thread)
    snapshot = await graph.aget_state(config)
    pending = _interrupt_value(snapshot)
    if pending is None:
        raise ApiError(409, "No action waiting for approval")
    if body.actionId and pending.get("actionId") != body.actionId:
        raise ApiError(409, "That action is no longer pending")
    payload = resume_command(pending, body.approved, body.args)
    token = set_center_astra_context(
        await load_center_astra_context(session, thread.center_id, thread.tutor_id)
    )
    try:
        result = await graph.ainvoke(Command(resume=payload), config=config)
    finally:
        reset_center_astra_context(token)
    text_value = _outcome_text(result) or (
        "Done." if body.approved else "Okay — I won't make that change."
    )
    status = "executed" if body.approved else "rejected"
    action_id = str(pending.get("actionId") or body.actionId or "")
    settled = await _settle_proposal_message(session, thread.id, action_id, status)
    await _finish_paused_run(thread)
    action_result = result.get("action_result")
    if not isinstance(action_result, dict):
        action_result = None
    # When the approval card is a surface, update it in place with the outcome
    # (done, dismissed or failed) instead of adding a message below it.
    update = (
        proposal_outcome(
            list(settled.a2ui or []),
            approved=body.approved,
            result=action_result,
            tool=str(pending.get("tool") or ""),
        )
        if settled is not None
        else []
    )
    assistant_out: dict | None = None
    if settled is not None and update:
        settled.a2ui = [*(settled.a2ui or []), *update]
        # Keep the outcome in the history the model sees on the next turn.
        settled.content = f"{settled.content}\n\n{text_value}".strip()
    else:
        assistant = CenterChatMessage(
            id=cuid(),
            thread_id=thread.id,
            role="assistant",
            content=text_value,
            grounded_on=[],
        )
        await center_chat_messages_repository.add(session, assistant, flush=True)
        assistant_out = _message_out(assistant)
    thread.updated_at = utcnow()
    await session.flush()
    return (
        assistant_out,
        action_result,
        _message_out(settled) if settled is not None else None,
    )


async def resume_center_astra_action(
    session: AsyncSession,
    tutor_id: str,
    center_id: str,
    thread_id: str,
    body: CenterAstraResumeIn,
) -> dict:
    thread = await _owned_thread(session, center_id, tutor_id, thread_id)
    async with held_thread(session, hub, CenterChatThread, thread.id):
        message, action_result, proposal_message = await _resume_graph(
            session, thread, body
        )
    return {
        "ok": True,
        "approved": body.approved,
        "assistantMessage": message,
        "proposalMessage": proposal_message,
        "actionResult": action_result,
    }


async def stream_resume_center_astra_action(
    tutor_id: str,
    center_id: str,
    thread_id: str,
    body: CenterAstraResumeIn,
) -> AsyncIterator[dict]:
    async def decide() -> tuple[dict | None, dict | None, dict | None]:
        async with async_session() as session:
            thread = await _owned_thread(session, center_id, tutor_id, thread_id)
            async with held_thread(session, hub, CenterChatThread, thread.id):
                return await _resume_graph(session, thread, body)

    try:
        message, action_result, proposal_message = await finish_regardless(decide())
    except Exception as exc:
        # The response has started, so a refusal has to be an event.
        if not isinstance(exc, ApiError):
            logger.exception("astra approval failed")
        yield {
            "event": "done",
            "data": {"ok": False, "cancelled": False, "code": failure_code(exc)},
        }
        return
    event = "actionExecuted" if body.approved else "actionRejected"
    yield {
        "event": event,
        "data": {
            **(action_result or {"approved": body.approved}),
            "proposalMessage": proposal_message,
        },
    }
    if proposal_message is not None:
        yield {"event": "proposalSettled", "data": proposal_message}
    if message is not None:
        yield {"event": "assistantMessage", "data": message}
    yield {
        "event": "done",
        "data": {
            "ok": True,
            "cancelled": False,
            "paused": False,
            "approved": body.approved,
        },
    }
