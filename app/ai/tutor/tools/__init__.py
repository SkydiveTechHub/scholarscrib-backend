"""Tutor tools: reads run immediately; writes wait for approval."""

from app.ai.tutor.tools.material import register_material_tools
from app.ai.tutor.tools.memory import register_memory_tools
from app.ai.tutor.tools.quiz import register_quiz_tools
from app.ai.tutor.tools.reads import register_read_tools
from app.ai.tutor.tools.registry import action_tools
from app.ai.tutor.tools.study_plan import register_study_plan_tools
from app.core.config import settings

_ready = False


def ensure_tools() -> None:
    global _ready
    if _ready:
        return
    register_read_tools()
    if settings.ai_tutor_a2ui_enabled:
        # A quiz needs its card, so the tool exists only while A2UI is on.
        register_material_tools()
        register_quiz_tools()
    register_study_plan_tools()
    register_memory_tools()
    _ready = True


def tutor_action_tools():
    ensure_tools()
    return action_tools()
