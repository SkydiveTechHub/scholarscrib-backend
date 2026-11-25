"""The gate that decides when Astra is taught to draw cards."""

from __future__ import annotations

import pytest

from app.ai.core.genui import a2ui_prompt
from app.ai.tutor.ui_gate import wants_ui


@pytest.mark.parametrize(
    "text",
    [
        "Give me a practice question on quadratic equations",
        "Can you show a worked example of factorisation?",
        "Solve 3x + 2 = 11 step by step",
        "walk me through photosynthesis",
        "test me on genetics",
        "Quiz me on Newton's laws",
        "give me one problem on ratios",
        "past question on osmosis please",
    ],
)
def test_requests_for_examples_and_practice_get_the_ui_vocabulary(text):
    assert wants_ui(text)


@pytest.mark.parametrize(
    "text",
    [
        "What is photosynthesis?",
        "Explain why the sky is blue",
        "Who wrote Things Fall Apart?",
        "",
        "thanks!",
    ],
)
def test_plain_questions_stay_plain_text(text):
    assert not wants_ui(text)


def test_the_model_prompt_is_trimmed_to_what_it_may_use():
    prompt = a2ui_prompt()
    assert len(prompt) < 16_000
    for name in ("Column", "Card", "Markdown", "MasteryBars", "WorkedExample"):
        assert name in prompt
    for name in ("AudioPlayer", "VideoPlayer", "Tabs", "Modal", "Slider"):
        assert name not in prompt


def test_the_prompt_says_to_introduce_the_card_not_copy_it():
    prompt = a2ui_prompt()
    assert "never copy its steps" in prompt
    assert "WorkedExample" in prompt and "PracticeQuestion" in prompt
