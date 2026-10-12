"""The user 2026-10-11: decide Direct v2 with OpenAI's GPT Sol through the Codex CLI on the ChatGPT login. The session
turns content into one prompt plus image files and reads the JSONL events back into a TurnResult."""

from __future__ import annotations

import base64
import json

from rsg.llm.codex_session import CodexSessionProvider
from rsg.live.parallel import ARM_VARIANTS


def _events(*rows: dict) -> str:
    return "\n".join(json.dumps(r) for r in rows)


async def test_turn_content_and_events(tmp_path):
    p = CodexSessionProvider(model="gpt-6-sol", effort="high", cli="codex", workdir=tmp_path)
    s = await p.open("SYSTEM", {"type": "object"}, name="t")
    img = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(b"\xff\xd8x").decode()}}
    prompt, images = s._prompt([{"type": "text", "text": "STEP 1"}, img])
    assert prompt.startswith("SYSTEM") and "never run commands" in prompt and prompt.endswith("STEP 1\n\n[image 1]") and len(images) == 1
    args = s._args(images)
    assert args[:2] == ["codex", "exec"] and "read-only" in args and "--image" in args and "browser_use" in args
    r = s._parse(_events({"type": "thread.started", "thread_id": "th1"}, {"type": "item.completed", "item": {"type": "agent_message", "text": '{"actions": []}'}},
                         {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 7}}), 0, 1.0)
    assert r.ok and r.structured == {"actions": []} and r.usage.input_tokens == 40 and r.usage.cache_read_tokens == 60 and s.thread_id == "th1"
    assert s._args([])[2:4] == ["resume", "th1"]  # later turns resume the same thread
    assert s.alive  # Direct v2 keeps an alive session for the next step
    bad = s._parse(_events({"type": "turn.failed", "error": {"message": "The 'x' model is not supported"}}), 1, 1.0)
    assert not bad.ok and bad.error == "api" and "not supported" in bad.detail


def test_the_sol_arm_is_lean_on_codex():
    d2 = ARM_VARIANTS["pure-sol"]["direct2"]
    assert d2["session_provider"] == "codex" and d2["lean"] and d2["effort"] == "high"


async def test_codex_usage_running_totals_become_per_turn(tmp_path):
    """Live 2026-10-11: Codex reports the thread's running totals (31k, 65k, 102k ...); read as per-turn sizes they ended
    each conversation after about 4 steps."""
    p = CodexSessionProvider(model="gpt-6-sol", effort="high", cli="codex", workdir=tmp_path)
    s = await p.open("SYSTEM", {"type": "object"}, name="t")
    ok = {"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}}
    r1 = s._parse(_events({"type": "thread.started", "thread_id": "a"}, ok, {"type": "turn.completed", "usage": {"input_tokens": 31000, "cached_input_tokens": 13000, "output_tokens": 300}}), 0, 1.0)
    r2 = s._parse(_events(ok, {"type": "turn.completed", "usage": {"input_tokens": 65000, "cached_input_tokens": 44000, "output_tokens": 800}}), 0, 1.0)
    assert r1.usage.total_input == 31000 and r2.usage.total_input == 34000 and r2.usage.cache_read_tokens == 31000 and r2.usage.output_tokens == 500
