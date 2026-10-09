"""R1 coded receipts (``commander.coded_results``; docs/STUDY_EARLY_GAME.md sections 3 and 10.1).

Unit: the receipt shape, its one text rendering (width limit), the JSON row round trip, the builder, codes, the status
table and the reconciliation with the authoritative ``Outcome``. End to end on the SimBody: with the flag the Direct v2
EFFECTS lines, the Direct v1 history and the Commander StepRecords carry the receipt, commander.jsonl gets receipt
rows, and the system prompt gets the RECEIPTS lines; the flags-off goldens are in test_study_flags_off.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from rsg.commander.config import CommanderConfig
from rsg.core.outcome import Issuer, Outcome, OutcomeStatus, SkillCall
from rsg.skills.receipt import Measure, Receipt, ReceiptBuilder, ReceiptSink, Route, code_for, register_receipt_codes, status_of

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


async def _run(kb: Any, c: CommanderConfig, cl: dict[str, Any], steps: int) -> Any:
    from rsg.commander.simrun import run_sim_commander

    s, k = kb
    return await run_sim_commander(1, c, cl, settings=s, knowledge=k, max_steps=steps, wall_timeout_s=120)


def _dans(*acts: tuple[str, str]) -> dict[str, Any]:
    return {"observation": "sim", "plan": "p", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "escalate": False}


def _d2ans(*acts: tuple[str, str]) -> dict[str, Any]:
    return {"observation": "sim", "reasoning": "r", "plan": "p", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "summary": None}


def _clients(main: Any, **extra: Any) -> dict[str, Any]:
    from rsg.commander.testing import FixedCritic, FixedGlance

    return {"commander": main, "escalation": main, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance(), **extra}


def _call() -> SkillCall:
    return SkillCall(skill="overworld.gather", params={"item": "minecraft:oak_log", "count": 4}, tick_budget=1200, issued_by=Issuer.TEST, stage_epoch=0)


def full() -> Receipt:
    return Receipt(
        call_id="c1", skill="overworld.gather", status="partial", code="FRUITLESS_ROUTES", reason="core.partial_progress",
        measures=(Measure("gained.cobblestone", 1, "items"), Measure("broken.target", 1, "blocks"), Measure("broken.soft", 2, "blocks"), Measure("routes", 5), Measure("routes.fruitless", 5), Measure("blacklisted", 2)),
        fix="mine_down or walk to the hillside west", evidence=("F3 targets stone at 1,60,2",), unconfirmed=("gained.cobblestone",), owes="2 cobblestone",
        routes=(Route((1.5, 60.5, 2.5), 4.0, 4.2, False, "motor.blocked"),), request_id="r3", attempt=2, interruptions=("time slice",), stuck=("NO_NEARER",), igt_s=31.0, resume="3 known targets, 1 blacklisted",
    )


def test_text_row_round_trip_and_width() -> None:
    r = full()
    assert Receipt.from_row(json.loads(json.dumps(r.row()))) == r
    row = r.row()
    assert row["kind"] == "receipt" and row["v"] == 1 and row["measures"][0] == {"name": "gained.cobblestone", "value": 1, "unit": "items", "confirmed": True}
    t = r.text()
    assert t.startswith("[FRUITLESS_ROUTES] partial: gained cobblestone 1; broke 1 target + 2 soft; routes 5 (5 fruitless); blacklisted 2;")
    assert "attempt 2 of request r3 (resumes: 3 known targets, 1 blacklisted)" in t and "stuck NO_NEARER" in t
    assert t.endswith("fix: mine_down or walk to the hillside west; owes 2 cobblestone")
    short = r.text(60)
    assert len(short) == 60 and short.endswith("...")


def test_builder_counts_sets_and_builds_from_the_outcome() -> None:
    call = _call()
    b = ReceiptBuilder(call.call_id, call.skill)
    b.count("broken.target")
    b.count("broken.target")
    b.count("broken.soft", 3)
    b.gained("minecraft:oak_log", 2, confirmed=False)
    assert "gained.oak_log" in b.unconfirmed_
    b.gained("minecraft:oak_log", 2, confirmed=True)
    assert "gained.oak_log" not in b.unconfirmed_
    for i in range(9):
        b.evidence(f"e{i} " + "x" * 200)
    b.route((1, 2, 3), 5.0, 1.0, True)
    b.exit("PARTIAL_PROGRESS", fix="re-issue for the rest", owes="2 more oak_log")
    b.absorb({"item": "minecraft:birch_log", "gained": 1, "legs": 2, "flag": True, "name": "x"})
    out = Outcome.cancelled(call, "core.preempted")
    r = b.build(out)
    assert r.status == "cancelled" and r.code == "PARTIAL_PROGRESS" and r.owes == "2 more oak_log"  # the skill's exit code wins on its own outcome
    assert r.value("broken.target") == 2 and r.value("broken.soft") == 3 and r.value("gained.birch_log") == 1 and r.value("legs") == 2
    assert r.measure("flag") is None and r.measure("name") is None
    assert len(r.evidence) == 6 and all(len(e) <= 120 for e in r.evidence) and r.evidence[0].startswith("e3")
    assert r.routes == (Route((1.0, 2.0, 3.0), 5.0, 1.0, True, ""),)
    c = b.build(None, reason="core.timeout")  # the cancellation path: the call is ended from outside
    assert c.status == "failed" and c.code == "TIMEOUT" and c.owes == "" and c.fix.startswith("re-issue with a larger budget_s")
    with pytest.raises(ValueError):
        b.exit("NOT_A_CODE_ANYONE_REGISTERED")


def test_codes_are_upper_snake_unique_and_defaulted() -> None:
    register_receipt_codes("test_ns", {"STUDY_TEST_CODE": ("d", "f")})
    register_receipt_codes("test_ns", {"STUDY_TEST_CODE": ("d", "f")})  # idempotent
    with pytest.raises(ValueError):
        register_receipt_codes("other_ns", {"STUDY_TEST_CODE": ("d", "f")})
    with pytest.raises(ValueError):
        register_receipt_codes("test_ns", {"lower_case": ("d", "f")})
    assert code_for("overworld.no_source") == "NO_SOURCE" and code_for("core.timeout") == "TIMEOUT" and code_for("core.aborted") == "GUARD_TRIPPED"
    assert code_for("core.evidence_missing") == "UNCONFIRMED" and code_for("motor.f3_unreadable") == "F3_UNREADABLE"


def test_status_table_and_from_outcome() -> None:
    call = _call()
    assert status_of(Outcome.failed(call, "core.timeout"), gained=True) == "failed"
    assert status_of(Outcome.unverified(call, "x"), gained=True) == "partial"
    assert status_of(Outcome.unverified(call, "x"), gained=False) == "failed"
    assert status_of(Outcome.unavailable(call), gained=False) == "failed"
    assert status_of(Outcome.cancelled(call), gained=False) == "cancelled"
    r = Receipt.from_outcome(Outcome.unverified(call, "x").model_copy(update={"ticks_used": 40}))
    assert (r.status, r.code, r.unconfirmed, r.igt_s) == ("failed", "UNCONFIRMED", ("result",), 2.0)


def test_reconcile_takes_status_and_reason_from_the_outcome() -> None:
    call = _call()
    b = ReceiptBuilder(call.call_id, call.skill)
    b.gained("minecraft:oak_log", 1, confirmed=True)
    inner = b.build(None, reason="core.aborted")  # what the skill could tell from inside
    out = Outcome.failed(call, "core.timeout").model_copy(update={"ticks_used": 400})  # what run_skill_call decided
    r = inner.reconcile(out)
    assert (r.status, r.code, r.reason, r.igt_s) == ("failed", "TIMEOUT", "core.timeout", 20.0) and r.value("gained.oak_log") == 1
    y = r.with_status("yielded", code="TIME_SLICE")
    assert y.status == "yielded" and y.fix == "re-issue the same action to continue"


def test_crafted_and_staircase_render_and_idle_loop_counters_are_dropped_beside_them() -> None:
    """early-fixes FIX-1: craft_kit / a stone staircase read "broke 0 target; routes 0" after gaining 6-8 items."""
    m = (Measure("crafted.stone_pickaxe", 1, "items"), Measure("crafted.stick", 4, "items"), Measure("gained.cobblestone", 7, "items"))
    stair = (Measure("staircase.steps", 6), Measure("staircase.depth", 6, "b"), Measure("staircase.feet_y", 59), Measure("broken.staircase", 16, "blocks"))
    idle = (Measure("broken.target", 0, "blocks"), Measure("routes", 0, "routes"))
    kit = Receipt(call_id="c", skill="overworld.craft_kit", status="succeeded", code="OK", reason="core.ok", measures=m)
    assert kit.text() == "[OK] succeeded: crafted stone_pickaxe 1, stick 4; gained cobblestone 7"
    gather = Receipt(call_id="c", skill="overworld.gather", status="succeeded", code="COUNT_MET", reason="core.ok", measures=(m[2], *idle, *stair))
    assert gather.text() == "[COUNT_MET] succeeded: gained cobblestone 7; staircase 6 steps, 6b down to y 59, broke 16"
    # without other work the zero counters stay: they say nothing was broken
    nothing = Receipt(call_id="c", skill="overworld.gather", status="partial", code="NO_TARGET_IN_VIEW", reason="core.partial_progress", measures=(Measure("gained.oak_log", 0, "items"), *idle))
    assert nothing.text() == "[NO_TARGET_IN_VIEW] partial: gained oak_log 0; broke 0 target; routes 0"
    # a loop that did break beside a staircase keeps its counters
    both = Receipt(call_id="c", skill="overworld.gather", status="succeeded", code="COUNT_MET", reason="core.ok", measures=(Measure("broken.target", 2, "blocks"), Measure("routes", 2), *stair))
    assert "broke 2 target; routes 2" in both.text() and "staircase 6 steps" in both.text()
    assert Receipt.from_row(json.loads(json.dumps(gather.row()))) == gather


def test_builder_scope_keeps_the_skills_own_measures() -> None:
    call = _call()
    b = ReceiptBuilder(call.call_id, "overworld.craft_kit")
    b.scope("crafted.", "gained.", "staircase.", "broken.staircase")
    b.count("crafted.stick", 4, "items")
    b.gained("minecraft:oak_log", 3, confirmed=True)
    b.set("routes", 3)
    b.set("broken.target", 3)
    b.set("drops.unconfirmed", 1, confirmed=False)
    b.count("broken.staircase", 9)
    b.unconfirmed("result of the table pick-up")
    r = b.build(Outcome.failed(call, "core.timeout"))
    assert {x.name for x in r.measures} == {"crafted.stick", "gained.oak_log", "broken.staircase"}
    assert r.unconfirmed == ("result of the table pick-up",)  # a free claim stays; an out-of-scope measure's mark goes


def test_builder_carried_gains_add_up_over_loops() -> None:
    call = _call()
    b = ReceiptBuilder(call.call_id, "overworld.craft_kit")
    b.gained("minecraft:oak_log", 1, confirmed=True)
    b.gained("minecraft:oak_log", 2, confirmed=True)  # the same loop: its gain so far
    b.carry_gains()
    b.gained("minecraft:oak_log", 1, confirmed=True)  # the next loop: its own gain since its start
    b.gained("minecraft:cobblestone", 3, confirmed=False)
    r = b.build(None, reason="core.timeout")
    assert r.value("gained.oak_log") == 3 and r.value("gained.cobblestone") == 3 and not r.measure("gained.cobblestone").confirmed


def test_sink_is_keyed_by_call_and_bounded() -> None:
    s = ReceiptSink(keep=3)
    for i in range(5):
        s.put(Receipt(call_id=f"c{i}", skill="s", status="failed", code="X", reason="r"))
    assert len(s) == 3 and s.take("c0") is None and s.take("c4") is not None and s.take("c4") is None


# --- with the flag on, through the planners on the SimBody --------------------------------------------------------


def _rows(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in (p / "commander.jsonl").read_text().splitlines()]


async def test_direct2_effects_show_receipts_with_the_flag(kb: Any, tmp_path: Path) -> None:
    import numpy as np

    from rsg.commander import direct2 as mod
    from rsg.commander.testing import FakeSessionScript, ScriptedCommander, content_text, fake_session_provider

    script = FakeSessionScript([_d2ans(("gather", "item=oak_log count=1")), _d2ans(("wait_ticks", "ticks=3"))])
    px = np.random.default_rng(0).integers(0, 255, size=(720, 1280, 3), dtype=np.uint8)
    orig = mod.Direct2Planner.__init__

    def init(self: Any, *a: Any, **k: Any) -> None:
        orig(self, *a, **k)
        self.builder.ctx.frame = lambda: (px, 0.0)

    mod.Direct2Planner.__init__ = init  # type: ignore[method-assign]
    try:
        c = CommanderConfig(provider="scripted", granularity="direct2", direct2={"api_retry_delay_s": 0.0}, coded_results=True)
        r = await _run(kb, c, _clients(ScriptedCommander([_dans(("wait_ticks", "ticks=2"))]), direct2=fake_session_provider(script)), 4)
    finally:
        mod.Direct2Planner.__init__ = orig  # type: ignore[method-assign]
    planner = r.handle.planner
    assert "RECEIPTS (coded results)" in planner.system
    turns = [content_text(t) for t in script.sessions[0].turns]
    eff = turns[1].split("EFFECTS of your last actions", 1)[1]
    line = next(x for x in eff.splitlines() if "gather item=oak_log" in x)
    assert "-> [OK] succeeded: gained oak_log 1" in line or "-> [OK] partial" in line, line
    assert "| " in line and "IGT" in line  # the code-measured effects diff stays at the end


async def test_direct_v1_history_and_jsonl_receipts(kb: Any, tmp_path: Path) -> None:
    from rsg.commander.testing import ScriptedCommander

    sc = ScriptedCommander([_dans(("gather", "item=#logs count=1 budget_s=40")), _dans(("wait_ticks", "ticks=5"))])
    r = await _run_out(kb, CommanderConfig(provider="scripted", granularity="step", coded_results=True), _clients(sc), 4, tmp_path)
    hist = list(r.handle.planner.history)
    g = next(x for x in hist if "gather" in x)
    assert "-> [OK] succeeded: gained oak_log 1; planner UNVERIFIED verify: has_item(#logs,1): UNKNOWN" in g, g
    assert next(x for x in hist if "wait_ticks" in x).split(" -> ", 1)[1].startswith("OK | ")  # primitives are not receipts
    rows = _rows(tmp_path)
    rec = [x for x in rows if x["kind"] == "receipt"]
    assert rec and rec[0]["skill"] == "overworld.gather" and rec[0]["v"] == 1
    assert Receipt.from_row(rec[0]).value("gained.oak_log") == 1
    assert any(x["kind"] == "direct_action" and x.get("receipt", "").startswith("[OK]") for x in rows)


async def test_commander_step_records_carry_the_receipt(kb: Any) -> None:
    from rsg.commander.testing import ScriptedCommander, program

    p1 = program({"op": "gather", "args": "item=oak_log count=1", "budget_s": 40, "on_fail": "skip"})
    p2 = program({"op": "wait", "args": "seconds=1", "budget_s": 3, "on_fail": "skip"})
    r = await _run(kb, CommanderConfig(provider="scripted", escalation=None, coded_results=True), _clients(ScriptedCommander([p1, p2])), 5)
    steps = [s.line() for s in r.handle.planner.memory.steps]
    assert any(x.endswith("receipt: [OK] succeeded: gained oak_log 1") for x in steps), steps  # carried over the verify re-read
    assert all("receipt:" not in x for x in steps if " wait " in x)  # an OK without numbers adds nothing


async def _run_out(kb: Any, c: CommanderConfig, cl: dict[str, Any], steps: int, out_dir: Path) -> Any:
    from rsg.commander.simrun import run_sim_commander

    s, k = kb
    return await run_sim_commander(1, c, cl, settings=s, knowledge=k, max_steps=steps, wall_timeout_s=120, out_dir=out_dir)
