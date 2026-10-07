"""End to end on the SimBody: the full upper stack with a scripted / policy Commander (docs/COMMANDER.md 14 item 4).

program -> directive -> gated option -> SkillCall with guards -> outcome -> verification -> replan,
plus guard trips, the critic, provider failures, the repair round, usage limits and budgets. No
model is ever called. Each run is bounded (max_steps, wall timeout).
"""

import json

import pytest

from rsg.commander.caller import CommanderLine
from rsg.commander.config import CommanderConfig
from rsg.commander.simrun import run_sim_commander
from rsg.commander.testing import FixedCritic, FixedGlance, PolicyCommander, ScriptedCommander, program
from rsg.core.events import DirectiveReceived
from rsg.llm.base import LlmError


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


def cfg(**kw):
    base = dict(provider="scripted", escalation=None)
    base.update(kw)
    return CommanderConfig(**base)


def clients(commander, critic=None, glance=None):
    return {"commander": commander, "critic": critic or FixedCritic(), "critic_opus": critic or FixedCritic(), "glance": glance or FixedGlance()}


async def run(kb, c, cl, steps, **kw):
    s, k = kb
    return await run_sim_commander(1, c, cl, settings=s, knowledge=k, max_steps=steps, wall_timeout_s=90, **kw)


def lines(r, tag=None):
    return [e.text for e in r.events if isinstance(e, CommanderLine) and (tag is None or e.tag == tag)]


async def test_policy_commander_carries_the_drivers_through_the_overworld(kb, tmp_path):
    pc = PolicyCommander()
    r = await run(kb, cfg(), clients(pc), 45, out_dir=tmp_path)
    s = r.summary
    assert "portal" in r.phases, (r.phases, lines(r)[-10:])
    assert "ow.kit_complete" in r.milestones
    assert s["programs"] >= 5 and s["verified"] >= 3
    assert s["arbiter_tiers"].get("commander", 0) > s["arbiter_tiers"].get("coded:coded_takeover", 0)
    accepted = [e for e in r.events if isinstance(e, DirectiveReceived) and e.accepted and (e.model_id or "").startswith("commander:")]
    assert accepted, "step directives reach the supervisor's DirectiveGate"
    # the cached prefix is byte-identical across calls; the phase card closes the stable prefix
    systems = {req.system for req in pc.requests}
    assert len(systems) == 1
    assert pc.requests[0].blocks[0].name == "PHASE_CARD" and pc.requests[0].blocks[0].cache_breakpoint
    assert pc.requests[0].output_schema_name == "commander_program"
    # the decision log and the replay set are written
    rows = [json.loads(x) for x in (tmp_path / "commander.jsonl").read_text().splitlines()]
    assert any(x["kind"] == "program" for x in rows) and any(x["kind"] == "step" for x in rows)
    assert (tmp_path / "commander" / "calls" / "001" / "request.json").exists()


async def test_guard_trip_fails_the_step_and_replans(kb):
    first = program({"op": "wait", "args": "seconds=20", "budget_s": 25, "guards": ["y_below(320)"]}, intent="wait with a guard that holds at once")
    rest = program({"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"}, intent="idle")
    sc = ScriptedCommander([first, rest])
    r = await run(kb, cfg(), clients(sc), 10)
    s = r.summary
    assert s["replans_by_trigger"].get("step_failed", 0) >= 1, lines(r)
    trip = next(t for t in s["guard_trips"] if t["guard"] == "y_below(320)")
    assert trip["reading"]["y"] < 320 and trip["suspect"] is False  # logged with its reading and trust ([R8])
    assert any("guard:y_below" in a for a in s["avoid"])
    trig = [b.text for b in sc.requests[1].blocks if b.name == "TRIGGER"][0]
    assert trig.startswith("step_failed{op wait, reason guard:y_below")


async def test_done_guard_ends_the_step_as_a_success(kb):
    first = program({"op": "wait", "args": "seconds=25", "budget_s": 30, "guards": ["item_at_least(dirt,0):done"]}, intent="done guard")
    rest = program({"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"}, intent="idle")
    r = await run(kb, cfg(), clients(ScriptedCommander([first, rest])), 8)
    s = r.summary
    assert s["verified"] >= 1 and "step_failed" not in s["replans_by_trigger"], lines(r)


async def test_provider_errors_fall_back_to_coded_and_back_off(kb):
    sc = ScriptedCommander([LlmError("server error 500", provider="scripted")])
    r = await run(kb, cfg(backoff_after_failures=3, backoff_cycles=5), clients(sc), 14)
    s = r.summary
    assert s["coded_decisions"] >= 5
    assert any("coded for 5 cycles" in x for x in lines(r, "FALLBACK"))
    assert sc.calls <= 7 < r.steps  # 3 failures, 5 coded cycles, then 3 more: the backoff spaces retries out


async def test_invalid_program_gets_one_repair_round_then_coded(kb):
    bad = program({"op": "gather", "args": "item=oak_log count=500", "budget_s": 60})
    good = program({"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"})
    sc = ScriptedCommander(["{not json", bad, good])
    r = await run(kb, cfg(), clients(sc), 8)
    s = r.summary
    assert s["repairs"] >= 1 and s["invalid_programs"] >= 1
    assert any(x.startswith("coded pick this cycle: invalid program") for x in lines(r, "FALLBACK"))
    repair_trigger = [b.text for b in sc.requests[1].blocks if b.name == "TRIGGER"][0]
    assert repair_trigger.startswith("repair{")
    assert s["programs"] >= 1


async def test_usage_limit_ends_a_scored_attempt_as_infra(kb):
    sc = ScriptedCommander([LlmError("Claude usage limit reached", provider="claude_code", status_code=429, retryable=False)])
    r = await run(kb, cfg(), clients(sc), 10)
    assert r.summary["infra"] == "usage_limit"
    assert r.outcome == "not_configured" and "infra:usage_limit" in r.detail
    assert sc.calls == 1  # no retry on the limit


async def test_budget_exhaustion_runs_coded_for_the_rest(kb):
    c = cfg(budget={"usd_per_hour": 0.0001, "scale_by_igt": False})
    r = await run(kb, c, clients(PolicyCommander()), 10)
    s = r.summary
    assert s["fallback"] == "budget_exhausted" and s["mode"] == "coded_rest"
    assert s["coded_decisions"] >= 3


async def test_critic_precondition_is_inserted_and_a_veto_replans(kb):
    risky = program({"op": "use_skill", "args": "skill=survival.set_respawn", "budget_s": 60}, intent="respawn point")
    idle = program({"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"})
    r = await run(kb, cfg(), clients(ScriptedCommander([risky, idle]), critic=FixedCritic("approve_with_precondition", "eat_first")), 8)
    assert any("inserted precondition eat_first" in x for x in lines(r, "CRITIC")), lines(r)
    r2 = await run(kb, cfg(), clients(ScriptedCommander([risky, idle]), critic=FixedCritic("veto", reason="no respawn yet")), 8)
    assert r2.summary["replans_by_trigger"].get("critic_veto", 0) >= 1
    assert r2.summary["critic"]["veto"] >= 1


async def test_unknown_postconditions_get_one_reread_and_held_ones_skip(kb):
    p1 = program({"op": "wait", "args": "seconds=1", "budget_s": 3, "expect": ["has_item(dirt,1)"]}, intent="inventory unknown at the start")
    p2 = program({"op": "use_skill", "args": "skill=overworld.craft_kit", "budget_s": 600}, intent="kit")
    p3 = program({"op": "craft", "args": "items=crafting_table:1", "budget_s": 40}, {"op": "wait", "args": "seconds=1", "budget_s": 3}, intent="idempotent")
    idle = program({"op": "wait", "args": "seconds=1", "budget_s": 3})
    sc = ScriptedCommander([p1, p2, p3, idle])
    r = await run(kb, cfg(), clients(sc), 12)
    inv = [b.text for b in sc.requests[0].blocks if b.name == "INVENTORY"][0]
    assert inv.startswith("unknown")
    verify = lines(r, "VERIFY")
    assert any("-> one re-read" in x for x in verify) and any(x.startswith("after re-read: has_item(minecraft:dirt,1): FAILED") for x in verify)
    assert any("craft: already holds" in x for x in lines(r, "SKIP"))  # a reissued step only does the remaining work
