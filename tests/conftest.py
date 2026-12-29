"""Keep the suite off shared Upstash counters and the live PostHog project."""

from __future__ import annotations

import os

# Before any test imports ``main``: local Logfire credentials must not receive
# spans from the suite.
os.environ.setdefault("LOGFIRE_ENABLED", "false")

import pytest  # noqa: E402

from app.ai.core import run_record  # noqa: E402
from app.core import rate_limit
from app.services import product_events


@pytest.fixture(autouse=True)
def _disable_product_events():
    """A developer's PostHog token must not receive events from the suite."""
    product_events.disable()
    yield
    product_events.disable()


@pytest.fixture(autouse=True)
def _memory_rate_limit(monkeypatch):
    monkeypatch.setattr(rate_limit, "_redis_hit", lambda *_args, **_kwargs: None)
    rate_limit.reset_memory()
    yield
    rate_limit.reset_memory()


@pytest.fixture(autouse=True)
def _no_run_records(monkeypatch):
    """Run records must not reach a developer's database from the suite."""

    async def skip(_row):
        return None

    monkeypatch.setattr(run_record, "_save", skip)
