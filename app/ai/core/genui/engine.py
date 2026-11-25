"""Compile model output written in A2UI Express into protocol messages."""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path

from a2ui.catalog_transformers.pruning import (
    ComponentPruningTransformer,
    FunctionPruningTransformer,
)
from a2ui.core import Catalog
from a2ui.core.basic_catalog import BasicCatalog
from a2ui.core.schema import AgentToRendererMessage, ProtocolVersion
from a2ui.inference_formats import ExpressFormatFactory
from a2ui.parser import A2uiPart, ErrorPart, TextPart
from a2ui.processor import A2uiGenerator, CatalogConfig
from a2ui.utils import RendererState
from pydantic import TypeAdapter

from app.ai.core.genui.sanitize import UnsafeUi, sanitize_message

logger = logging.getLogger(__name__)

ASTRA_CATALOG_ID = "https://scholarscrib.com/a2ui/astra/v1/catalog.json"
_CATALOG_PATH = Path(__file__).with_name("astra_catalog.json")
_OPEN, _CLOSE = "<a2ui>", "</a2ui>"
_BLOCK_RE = re.compile(r"<a2ui>.*?(?:</a2ui>|$)", re.DOTALL)
# Models sometimes drop the tags and write bare Express. It starts with a
# ``surface(`` line, which ordinary prose never does.
_BARE_START = re.compile(r"(?m)^[ \t]*surface\(")
_BARE_RE = re.compile(r"(?m)^[ \t]*surface\(.*\Z", re.DOTALL)

_USAGE = (
    "You can show the student interface elements instead of plain text. Use "
    "this only when it clearly helps (a progress summary, a worked example, "
    "one practice question). Most replies stay plain text.\n"
    "- Write the prose reply first. Put the interface after it, once, between "
    "<a2ui> and </a2ui>.\n"
    "- Write the block in exactly the form of the examples below: tags, then "
    'surface("ui"), then root = ... Never write JSON, XML or HTML tags, and '
    "never leave out root =.\n"
    "- The card shows the steps or the question. Introduce it in one or two "
    "sentences and never copy its steps, question or choices into the prose.\n"
    '- Always start the block with surface("ui").\n'
    "- Use only the Astra components (Markdown, StatCard, MasteryBars, "
    "WorkedExample, PracticeQuestion) inside a Column or Row. Do not invent "
    "components.\n"
    "- Never put an answer, the correct choice, a mark scheme or HTML in the "
    "interface. A practice question is asked, not answered.\n"
    "- Use real numbers from tool results or context only; never invent "
    "scores.\n"
)


# Components only the server may build (they carry data or actions the model
# must not invent). The model's catalog leaves them out, so the SDK rejects any
# attempt to write one; the full catalog validates what the server builds.
SERVER_ONLY = frozenset(
    {"SessionList", "Quiz", "ActionProposal", "DataTable", "BarChart"}
)


def _astra_definition(*, server: bool) -> dict:
    doc = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
    if server:
        return doc
    for name in SERVER_ONLY:
        doc["components"].pop(name, None)
    union = doc["$defs"]["anyComponent"]
    union["oneOf"] = [
        ref
        for ref in union["oneOf"]
        if ref["$ref"].rsplit("/", 1)[-1] not in SERVER_ONLY
    ]
    return doc


@lru_cache(maxsize=1)
def _catalogs() -> tuple:
    """The catalogs the model writes against."""
    astra = Catalog.from_json(_astra_definition(server=False))
    return (BasicCatalog(ProtocolVersion.V1_0), astra)


@lru_cache(maxsize=1)
def server_catalogs() -> tuple:
    """Everything the client can render, for validating server-built surfaces."""
    astra = Catalog.from_json(_astra_definition(server=True))
    return (BasicCatalog(ProtocolVersion.V1_0), astra)


# The model needs layout and our own components, not the whole basic catalog
# (media, inputs, tabs, modals, formatting functions). Leaving them out cuts
# the prompt by almost half and means it cannot reach for one.
BASIC_LAYOUT = ("Column", "Row", "Card")


def _examples() -> list[list]:
    """Two worked turns, shown to the model in the exact Express form."""
    basic = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"

    def turn(component: dict) -> list[dict]:
        component = {**component, "@catalogId": ASTRA_CATALOG_ID}
        root = {
            "id": "root",
            "component": "Column",
            "@catalogId": basic,
            "children": [component["id"]],
        }
        return [
            {
                "version": "1.0",
                "createSurface": {"surfaceId": "ui", "components": [root, component]},
            }
        ]

    adapter = TypeAdapter(list[AgentToRendererMessage])
    return [
        adapter.validate_python(
            turn(
                {
                    "id": "example",
                    "component": "WorkedExample",
                    "problem": "Solve $x + 4 = 9$",
                    "steps": [
                        "Subtract 4 from both sides: $x + 4 - 4 = 9 - 4$",
                        "So $x = 5$",
                    ],
                }
            )
        ),
        adapter.validate_python(
            turn(
                {
                    "id": "question",
                    "component": "PracticeQuestion",
                    "prompt": "Which is a prime number?",
                    "choices": ["9", "11", "15"],
                }
            )
        ),
    ]


@lru_cache(maxsize=1)
def _generator() -> A2uiGenerator:
    basic, astra = _catalogs()
    return A2uiGenerator(
        catalogs=[
            CatalogConfig(
                catalog=basic,
                transformers=[
                    ComponentPruningTransformer(list(BASIC_LAYOUT)),
                    FunctionPruningTransformer([]),
                ],
            ),
            CatalogConfig(catalog=astra),
        ],
        examples=_examples(),
        inference_format_factory=ExpressFormatFactory(),
    )


def _processor():
    catalogs = list(_catalogs())
    return _generator().create_processor(
        {"1.0": {"supportedCatalogIds": [c.catalog_id for c in catalogs]}},
        state=RendererState(catalogs),
    )


@lru_cache(maxsize=1)
def a2ui_prompt() -> str:
    """System-prompt text that teaches the model the Astra catalog."""
    return f"{_USAGE}\n{_processor().prompt_snippet}"


EMPTY_REPLY = "Sorry, I couldn't show that properly. Please ask me again."


def reply_or_apology(visible: str, has_ui: bool) -> str:
    """Never send an empty reply.

    If the model put everything inside a UI block and that block was dropped,
    the visible text is empty and the student would see nothing at all.
    """
    return visible if visible.strip() or has_ui else EMPTY_REPLY


def has_a2ui_markup(text: str) -> bool:
    """True when the text holds a UI block, tagged or written bare."""
    return _OPEN in (text or "") or bool(_BARE_START.search(text or ""))


def strip_a2ui(text: str) -> str:
    """Remove UI blocks (tagged or bare, finished or cut off) from finished text."""
    return _BARE_RE.sub("", _BLOCK_RE.sub("", text or "")).strip()


class _BareFilter:
    """Catches Express the model wrote without its ``<a2ui>`` tags.

    Text streams through untouched, except a line that could be the start of
    ``surface(`` is held back until it is clear. From a ``surface(`` line on,
    everything is kept aside as a block instead of being shown.
    """

    _KEY = "surface("

    def __init__(self) -> None:
        self._line = ""
        self._release = False  # rest of this line is ordinary text
        self.inside = False
        self.block = ""

    def push(self, text: str) -> str:
        out: list[str] = []
        for ch in text:
            if self.inside:
                self.block += ch
            elif self._release:
                out.append(ch)
                self._release = ch != "\n"
            else:
                self._line += ch
                if ch == "\n":
                    out.append(self._line)
                    self._line = ""
                    continue
                head = self._line.lstrip(" \t")
                if head and head.startswith(self._KEY):
                    self.inside, self.block, self._line = True, self._line, ""
                elif head and not self._KEY.startswith(head):
                    out.append(self._line)
                    self._line, self._release = "", True
        return "".join(out)

    def flush(self) -> str:
        """Text still held at the end: it never became a block."""
        held, self._line = self._line, ""
        return held


class _TagHider:
    """Fallback that hides ``<a2ui>`` blocks if the SDK stream breaks."""

    def __init__(self) -> None:
        self._inside = False
        self._hold = ""

    def push(self, text: str) -> str:
        buf, out = self._hold + text, []
        self._hold = ""
        while buf:
            marker = _CLOSE if self._inside else _OPEN
            at = buf.find(marker)
            if at >= 0:
                if not self._inside:
                    out.append(buf[:at])
                buf, self._inside = buf[at + len(marker) :], not self._inside
                continue
            keep = next(
                (
                    n
                    for n in range(len(marker) - 1, 0, -1)
                    if marker.startswith(buf[-n:])
                ),
                0,
            )
            if not self._inside:
                out.append(buf[: len(buf) - keep])
            self._hold = buf[len(buf) - keep :] if keep else ""
            break
        return "".join(out)


class A2uiTurn:
    """One assistant reply. Feed raw model chunks; get text and UI messages."""

    def __init__(self) -> None:
        self._processor = _processor()
        self._stream = self._processor.open_stream(after_rejected_block="continue")
        self._bare = _BareFilter()
        self._fallback: _TagHider | None = None
        self._surfaces: list[str] = []
        self.messages: list[dict] = []
        self.rejected = False
        self._gap = False
        self._raw = ""

    def _note(self, chunk: str) -> None:
        # Kept only so a rejected block can be logged; capped so it stays small.
        self._raw = (self._raw + chunk)[-20_000:]

    def _log_block(self, reason: object) -> None:
        block = self._raw[self._raw.rfind(_OPEN) :] if _OPEN in self._raw else self._raw
        logger.warning("a2ui block rejected: %s | block: %r", reason, block[:600])

    def feed(self, chunk: str) -> tuple[str, list[dict]]:
        self._note(chunk)
        if self._fallback is not None:
            return self._fallback.push(chunk), []
        try:
            return self._collect(self._stream.feed(chunk))
        except Exception:
            logger.exception("a2ui stream failed; falling back to text only")
            return self._break(chunk)

    def close(self) -> tuple[str, list[dict]]:
        if self._fallback is not None:
            return "", []
        try:
            text, out = self._collect(self._stream.close())
            text += self._bare.flush()
            if self._bare.inside:
                more, extra = self._compile_bare()
                text, out = text + more, out + extra
            return text, out
        except Exception:
            logger.exception("a2ui close failed; dropping UI")
            return "", self._drop()

    def _compile_bare(self) -> tuple[str, list[dict]]:
        """Compile Express the model wrote without tags, if it is valid."""
        block = self._bare.block.strip()
        self._raw = block
        try:
            parts = self._processor.parse_response(f"{_OPEN}\n{block}\n{_CLOSE}")
        except Exception as exc:  # noqa: BLE001 - bad UI must never break the reply
            self._log_block(exc)
            return "", self._drop()
        return self._collect(parts)

    def _break(self, chunk: str) -> tuple[str, list[dict]]:
        self._fallback = _TagHider()
        return self._fallback.push(chunk), self._drop()

    def _drop(self) -> list[dict]:
        """Remove any surface already sent so no half-built UI stays on screen."""
        self.rejected = True
        gone = [
            {"version": "1.0", "deleteSurface": {"surfaceId": sid}}
            for sid in self._surfaces
        ]
        self._surfaces = []
        self.messages = []
        return gone

    def _collect(self, parts) -> tuple[str, list[dict]]:
        text: list[str] = []
        out: list[dict] = []
        for part in parts:
            if isinstance(part, TextPart):
                shown = self._bare.push(part.text)
                if self._gap and shown.strip():
                    text.append("\n\n")
                    self._gap = False
                text.append(shown)
            elif isinstance(part, ErrorPart):
                self._gap = True
                self._log_block(part.error)
                out.extend(self._drop())
            elif isinstance(part, A2uiPart) and not self.rejected:
                self._gap = True
                try:
                    for message in part.a2ui:
                        wire = sanitize_message(
                            message.model_dump(by_alias=True, exclude_unset=True)
                        )
                        create = wire.get("createSurface")
                        if isinstance(create, dict):
                            self._surfaces.append(str(create.get("surfaceId")))
                        out.append(wire)
                        self.messages.append(wire)
                except UnsafeUi as exc:
                    logger.warning("a2ui block unsafe: %s", exc)
                    out.extend(self._drop())
        return "".join(text), out
