"""A2UI engine: Express in, text and protocol messages out, unsafe UI dropped."""

from __future__ import annotations

import pytest

from app.ai.core.genui import A2uiTurn, a2ui_prompt, strip_a2ui
from app.ai.core.genui.engine import _TagHider
from app.ai.core.genui.sanitize import UnsafeUi, sanitize_message

GOOD = (
    "You are strong on algebra.\n"
    "<a2ui>\n"
    'surface("ui")\n'
    "root = Column([\n"
    '  MasteryBars("Maths", [{label: "Algebra", percent: 82}]),\n'
    '  StatCard("Streak", "5 days")\n'
    "])\n"
    "</a2ui>\n"
    "Keep going!"
)


def _run(text: str, size: int = 7):
    turn = A2uiTurn()
    visible: list[str] = []
    messages: list[dict] = []
    for i in range(0, len(text), size):
        shown, ui = turn.feed(text[i : i + size])
        visible.append(shown)
        messages += ui
    shown, ui = turn.close()
    visible.append(shown)
    messages += ui
    return turn, "".join(visible), messages


def test_prompt_teaches_the_astra_components():
    prompt = a2ui_prompt()
    for name in ("MasteryBars", "StatCard", "WorkedExample", "PracticeQuestion"):
        assert name in prompt
    assert "Never put an answer" in prompt


@pytest.mark.parametrize("size", [1, 5, 7, 64])
def test_ui_is_hidden_from_text_and_compiled_to_messages(size):
    turn, visible, messages = _run(GOOD, size)
    assert "a2ui" not in visible and "surface(" not in visible
    assert "strong on algebra." in visible and "Keep going!" in visible
    assert visible.index("algebra.") < visible.index("Keep going!")
    assert "algebra.\n\nKeep" in visible
    assert messages and messages[0]["version"] == "1.0"
    assert "createSurface" in messages[0]
    assert turn.messages == messages
    assert not turn.rejected
    components = messages[0]["createSurface"]["components"]
    assert {c["component"] for c in components} >= {"Column", "MasteryBars", "StatCard"}


def test_unknown_component_is_dropped_but_the_reply_survives():
    bad = 'Hi.\n<a2ui>\nsurface("ui")\nroot = Column([Gauge(1)])\n</a2ui>\nBye.'
    turn, visible, messages = _run(bad)
    assert "Hi." in visible and "Bye." in visible
    assert "Gauge" not in visible
    assert turn.rejected
    assert turn.messages == []


def test_reply_without_ui_passes_through_untouched():
    turn, visible, messages = _run("Just words, a < b and c > d.")
    assert visible == "Just words, a < b and c > d."
    assert messages == [] and not turn.rejected


def test_sanitize_strips_html_and_blocks_answer_keys():
    cleaned = sanitize_message(
        {"version": "1.0", "updateComponents": {"components": [{"text": "a<b>b</b>"}]}}
    )
    assert cleaned["updateComponents"]["components"][0]["text"] == "ab"
    with pytest.raises(UnsafeUi):
        sanitize_message({"updateDataModel": {"value": {"nested": {"Answer": "4"}}}})
    with pytest.raises(UnsafeUi):
        sanitize_message(
            {"createSurface": {"components": [{"id": str(i)} for i in range(81)]}}
        )


def test_strip_a2ui_handles_finished_and_cut_off_blocks():
    assert strip_a2ui(GOOD) == "You are strong on algebra.\n\nKeep going!"
    assert strip_a2ui("Hi.\n<a2ui>\nsurface(") == "Hi."
    assert strip_a2ui("plain") == "plain"


def test_fallback_hider_survives_split_tags():
    hider = _TagHider()
    out = "".join(
        hider.push(piece) for piece in ["Hi <a2", "ui>secret</a2", "ui> there"]
    )
    assert out == "Hi  there"


def test_a_rejected_block_is_logged_with_its_text(caplog):
    """When a model writes bad UI, the log must show what it wrote."""
    import logging

    with caplog.at_level(logging.WARNING):
        _run('Hi.\n<a2ui>\nsurface("ui")\nroot = Column([Gauge(1)])\n</a2ui>\nBye.')
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "a2ui block rejected" in logged
    assert "Gauge(1)" in logged


BARE_GOOD = (
    "Here is how to balance it.\n\n"
    'surface("ui")\n'
    'root = Column([Markdown("Balance **H2 + O2**"), '
    'WorkedExample("Balance it", ["Count atoms", "Add coefficients"])])\n'
)


@pytest.mark.parametrize("size", [1, 4, 9, 200])
def test_untagged_express_is_hidden_and_still_becomes_a_card(size):
    """Models sometimes drop the <a2ui> tags. Never show the code; use the card."""
    turn, visible, messages = _run(BARE_GOOD, size)
    assert visible.strip() == "Here is how to balance it."
    assert "surface(" not in visible and "root =" not in visible
    assert messages and "createSurface" in messages[0]
    assert not turn.rejected


def test_untagged_express_that_does_not_compile_is_hidden_not_shown():
    bad = 'Look.\n\nsurface("ui")\nroot = Column([Gauge(1)])\n'
    turn, visible, messages = _run(bad, 5)
    assert visible.strip() == "Look."
    assert messages == [] and turn.rejected


@pytest.mark.parametrize(
    "text",
    [
        "The surface of water has tension.",
        "Surface area is 4 pi r squared.",
        "surface tension is why insects float.",
        "Use a surface (like a table) to work on.\nsurf is not the key.",
        "surf",
    ],
)
def test_ordinary_prose_that_mentions_surface_is_untouched(text):
    turn, visible, messages = _run(text, 3)
    assert visible == text
    assert messages == [] and not turn.rejected


def test_strip_and_detect_handle_untagged_blocks():
    from app.ai.core.genui import has_a2ui_markup

    assert strip_a2ui(BARE_GOOD) == "Here is how to balance it."
    assert has_a2ui_markup(BARE_GOOD) and has_a2ui_markup(GOOD)
    assert not has_a2ui_markup("The surface of water has tension.")


def test_a_reply_is_never_blank():
    from app.ai.core.genui import reply_or_apology
    from app.ai.core.genui.engine import EMPTY_REPLY

    assert reply_or_apology("", has_ui=False) == EMPTY_REPLY
    assert reply_or_apology("   \n", has_ui=False) == EMPTY_REPLY
    assert reply_or_apology("", has_ui=True) == ""  # a card stands in for the text
    assert reply_or_apology("Hello", has_ui=False) == "Hello"
