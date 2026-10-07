"""Shared pytest configuration.

The process-global installed ruleset (rsg.core.ruleset.install_ruleset) is reset after
every test so tests stay independent. Process guards (import / filesystem audit hooks)
are NEVER installed in the pytest process: guard tests spawn a child interpreter.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rsg.core import ruleset as _ruleset  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_installed_ruleset():
    yield
    _ruleset._unsafe_reset_active_ruleset_for_tests()


@pytest.fixture(autouse=True)
def _no_real_model_calls(monkeypatch):
    """Claude (claude_code, the user's Max login) is the DEFAULT strategist, skill picker and vision
    provider. Tests never reach a real model: the Claude Code login probe reports "not logged in"
    (so a default-configured stack degrades to the coded scheduler and UNAVAILABLE strategist) and
    API keys are removed from the environment. Tests that exercise the clients inject their own
    auth probe / SDK fakes. ``RSG_LIVE_MODELS=1`` lifts this for deliberate live tests."""
    import os

    if os.environ.get("RSG_LIVE_MODELS") == "1":
        yield
        return
    from rsg.llm import claude_code_client as _ccc

    def _offline_probe(*args, **kwargs):
        def probe(cli, timeout_s):
            return _ccc.AuthStatus(logged_in=False, detail="tests: real Claude Code calls are disabled (RSG_LIVE_MODELS=1 enables them)")

        return probe

    monkeypatch.setattr(_ccc, "make_auth_probe", _offline_probe)
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "TYPESAFE_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    yield


@pytest.fixture
def project_root() -> Path:
    return ROOT


@pytest.fixture(autouse=True)
def _no_attempt_video(monkeypatch):
    """live.video (rsg.live.video) is ON by default for real attempts; director tests with fake
    bodies do not record (tests/live/test_video.py enables it explicitly with fake frames)."""
    monkeypatch.setenv("RSG_LIVE_VIDEO", "0")
    yield
