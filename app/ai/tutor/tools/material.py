"""``search_study_material``: lets quiz questions rest on the student's own
lessons and past questions instead of only the model's memory.

Read-only. Its output goes to the model, never to the client, and a failure
(for example the vector store being paused) degrades to "use your own
knowledge" so a quiz is still possible.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from app.ai.rag.vectorstore import similarity_search_with_score
from app.ai.tutor.tools.registry import ToolSpec, register_tool

logger = logging.getLogger(__name__)

MAX_RESULTS = 4
EXCERPT = 700
_SOURCES = {
    "question": "past question",
    "lesson": "lesson",
    "material": "study material",
}


class SearchArgs(BaseModel):
    topic: str = Field(
        min_length=2,
        max_length=200,
        description="The topic or skill to find material for, in plain words.",
    )


def _search(topic: str) -> list[tuple[Any, float]]:
    return similarity_search_with_score(topic, k=MAX_RESULTS)


async def _search_study_material(topic: str) -> str:
    try:
        # The embedding call and the search are blocking.
        scored = await asyncio.to_thread(_search, topic)
    except Exception:  # noqa: BLE001 - never block a quiz on a search outage
        logger.warning("study material search failed", exc_info=True)
        return json.dumps(
            {
                "results": [],
                "note": "Lesson search is unavailable. Use your own knowledge.",
            }
        )
    scored.sort(key=lambda item: item[1])
    results = []
    for doc, _score in scored[:MAX_RESULTS]:
        meta = getattr(doc, "metadata", None) or {}
        results.append(
            {
                "source": _SOURCES.get(str(meta.get("source_type")), "notes"),
                "title": str(meta.get("title") or "")[:120],
                "text": str(getattr(doc, "page_content", ""))[:EXCERPT],
            }
        )
    note = (
        "Base the questions on this material, in the same style and level."
        if results
        else "Nothing found. Use your own knowledge."
    )
    return json.dumps({"results": results, "note": note})


def register_material_tools() -> None:
    tool = StructuredTool.from_function(
        coroutine=_search_study_material,
        name="search_study_material",
        description=(
            "Look up the platform's lessons, past questions and study material "
            "on a topic. Call it before create_quiz so the questions are based "
            "on real material."
        ),
        args_schema=SearchArgs,
    )
    register_tool(
        ToolSpec(
            name="search_study_material",
            mutating=False,
            feature=None,
            tool=tool,
            summary_fn=lambda _: "",
        )
    )
