"""Advisory control (``commander.control: advisory``; docs/ADVISORY_CONTROL.md). No model, no CLI, no game.

* the advisory bus: dedupe / refresh / escalation / expiry, ranking and the ~200-token block, the yield signal;
* supervisor reasons -> advisories; the class C interlock table and its flags;
* CommanderArbiter: the coded screen's forced picks are reported, not run; an enabled interlock whose condition holds runs;
* the Executive: forced actions are offered, never run over the policy's choice; no top-up swap, no exclusive narrowing;
* the sentinel: the keys are released and the world frozen, the first aid runs only through an interlock;
* end to end on the SimBody (Direct v1, Direct v2): the ADVISORIES block and prompt section, no coded takeover, the
  CHECK turn (a repeated action runs), time slices that YIELD with their progress;
* guarded (the default) is unchanged: no ADVISORIES block, no prompt section, forced actions still override.
"""

from types import SimpleNamespace
from typing import Any

import pytest

from rsg.arbiter.base import CallBuilder
from rsg.arbiter.coded import CodedScheduler
from rsg.commander.advisory import ADVISORY_RULES, Advisory, AdvisoryBus, classify_reason, interlock_for_skill, interlock_for_threat
from rsg.commander.arbiter import CommanderArbiter
from rsg.commander.caller import CommanderLine
from rsg.commander.config import AdvisoryConfig, CommanderConfig, load_config
from rsg.commander.testing import FakeSessionScript, FixedCritic, FixedGlance, ScriptedCommander, content_text, fake_session_provider
from rsg.core.arbiter import ArbiterStatus
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.observation import HudState
from rsg.core.units import Dimension, Vec3
from rsg.supervisor.testing import sup_view

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


# --- the bus ----------------------------------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def test_bus_dedupes_refreshes_escalates_and_expires() -> None:
    clk = Clock()
    urgent: list[Advisory] = []
    rows: list[dict[str, Any]] = []
    bus = AdvisoryBus(AdvisoryConfig(expiry_s=30.0, yield_severity="warn"), now=clk, on_urgent=urgent.append, record=rows.append)
    assert bus.post(Advisory("supervisor.stall", "stall", "info", "level 1"))
    assert urgent == []  # info never yields
    assert bus.post(Advisory("alarm", "alarm:alarm.low_air", "high", "air 3"))
    assert [a.key for a in urgent] == ["alarm:alarm.low_air"]
    clk.t += 5
    assert not bus.post(Advisory("alarm", "alarm:alarm.low_air", "high", "air 2"))  # still live: refreshed, not re-announced
    a = bus.items["alarm:alarm.low_air"]
    assert a.count == 2 and a.what == "air 2" and len(urgent) == 1
    assert bus.post(Advisory("supervisor.stall", "stall", "warn", "level 2"))  # escalated: announced again, yields
    assert [x.key for x in urgent] == ["alarm:alarm.low_air", "stall"]
    clk.t += 31
    assert bus.active() == []  # expired
    assert bus.post(Advisory("alarm", "alarm:alarm.low_air", "high", "air 1"))  # new again after expiry
    assert len(rows) == 4 and rows[0]["kind"] == "advisory"
    assert bus.stats["posted"] == 3 and bus.stats["yields"] == 3


def test_block_is_ranked_and_bounded() -> None:
    clk = Clock()
    bus = AdvisoryBus(AdvisoryConfig(max_chars=400, max_lines=3), now=clk)
    bus.post(Advisory("supervisor.stall", "stall", "info", "level 1 " + "x" * 50))
    bus.post(Advisory("alarm", "a1", "high", "lava in view 0.6 b", options=("look_at the spot", "move away"), evidence="pixel only"))
    bus.post(Advisory("watchdog", "w", "warn", "no progress for 120s"))
    for i in range(5):
        bus.post(Advisory("x", f"k{i}", "info", "filler " + "y" * 80))
    text = bus.block_text("hazards: none seen | sentinel: quiet")
    lines = text.splitlines()
    assert lines[0].startswith("SUBSYSTEMS: hazards")
    assert lines[1].startswith("[HIGH] alarm") and "options: look_at the spot | move away" in lines[1] and "evidence: pixel only" in lines[1]
    assert lines[2].startswith("[WARN] watchdog")
    assert len(text) <= 400 + 60 and "lower-ranked advisories not shown" in lines[-1]
    assert AdvisoryBus(AdvisoryConfig(), now=clk).block_text("s").endswith("none live (no subsystem has anything to report)")


def test_block_ranks_news_first() -> None:
    """An old HIGH already shown must not push the advisory that just arrived out of the block (offline replay finding,
    DECISIONS 2026-10-07 [advisory-replay])."""
    clk = Clock()
    bus = AdvisoryBus(AdvisoryConfig(max_chars=600, max_lines=2), now=clk)
    bus.post(Advisory("alarm", "alarm:alarm.falling", "high", "falling 4.0 blocks " + "x" * 120))
    bus.post(Advisory("sentinel", "sentinel:fall", "high", "DANGER fall " + "y" * 120))
    first = bus.block_text("s").splitlines()
    assert first[1].startswith("[HIGH]") and first[2].startswith("[HIGH]")
    clk.t += 40
    bus.post(Advisory("alarm", "alarm:alarm.lava_in_view", "warn", "lava at 0.6 blocks"))
    lines = bus.block_text("s").splitlines()
    assert lines[1].startswith("[WARN] alarm") and "lava at 0.6" in lines[1]
    clk.t += 5
    bus.post(Advisory("alarm", "alarm:alarm.falling", "high", "falling 5.0 blocks"))  # a refresh is news again
    assert bus.block_text("s").splitlines()[1].startswith("[HIGH] alarm x2")


def test_supervisor_reasons_become_advisories() -> None:
    a = classify_reason("alarm alarm.low_air: air 3 bubbles")
    assert (a.source, a.key, a.severity) == ("alarm", "alarm:alarm.low_air", "high") and any("swim up" in o for o in a.options)
    s = classify_reason("stall level 1: no ledger progress for 120 s in overworld_kit")
    assert (s.source, s.severity) == ("supervisor.stall", "info")
    assert classify_reason("stall level 2: x").severity == "warn"
    lo = classify_reason("loop: survival.staircase_down failed 3x (no_tool)")
    assert lo.source == "supervisor.loop" and lo.severity == "warn"
    d = classify_reason("DANGER fall: fell 7.7 b; keys released, no aid (first aid left to the policy); frozen")
    assert (d.source, d.key, d.severity) == ("sentinel", "sentinel:fall", "high")
    f = classify_reason("ow.no_iron_by_8: no iron by minute 8")
    assert (f.source, f.key) == ("supervisor.clock", "fallback:ow.no_iron_by_8")
    assert classify_reason("INV-E: hunger 5 < 6").key == "invariant:INV-E"


def test_interlocks_have_flags_and_conditions() -> None:
    cfg = AdvisoryConfig()
    v0 = sup_view(10, hud=HudState(health=20, hunger=20, air=0))
    v3 = sup_view(10, hud=HudState(health=20, hunger=20, air=3))
    assert interlock_for_skill(cfg, "reflex.breath_avoidance", v0).name == "drowning"
    assert interlock_for_skill(cfg, "reflex.breath_avoidance", v3) is None  # air 3: the model decides
    assert interlock_for_skill(cfg, "reflex.retreat_and_eat", v0) is None  # never an interlock
    assert interlock_for_threat(cfg, "fall").name == "fall" and interlock_for_threat(cfg, "lava_ahead") is None
    pure = AdvisoryConfig(interlocks=False)
    assert interlock_for_skill(pure, "reflex.breath_avoidance", v0) is None and interlock_for_threat(pure, "fall") is None
    only = AdvisoryConfig(interlock_set=("lava",))
    assert interlock_for_threat(only, "fall") is None and interlock_for_threat(only, "lava_in").name == "lava"


def test_config_default_is_guarded_and_the_env_switch() -> None:
    assert CommanderConfig().control == "guarded"
    from pathlib import Path

    c = load_config(path=Path("/nonexistent"), env={"RSG__COMMANDER__CONTROL": "advisory"})
    assert c.control == "advisory" and c.advisory.interlocks
    c2 = load_config(path=Path("/nonexistent"), env={}, overrides={"control": "advisory", "advisory": {"interlocks": False, "slice_s": 10}})
    assert not c2.advisory.interlocks and c2.advisory.slice_s == 10
    from rsg.core.knowledge import lint_text_against_rejected_claims

    assert lint_text_against_rejected_claims(ADVISORY_RULES) == []


# --- CommanderArbiter -------------------------------------------------------------------------------------------------


class AdvPlanner:
    """A planner stand-in with the advisory hooks the arbiter calls."""

    def __init__(self, want: Any, cfg: AdvisoryConfig) -> None:
        self._want = want
        self.mode = "commander"
        self.replan = None
        self.coded_once = False
        self.issued: list[str] = []
        self.suspended = 0
        self.stats = {"coded_decisions": 0}
        self.cfg = SimpleNamespace(advisory=cfg)
        self.advisor = AdvisoryBus(cfg, now=lambda: 0.0)
        self.reported: list[Any] = []
        self.posted: list[Advisory] = []

    def want(self) -> Any:
        return self._want

    def on_issued(self, cid: str) -> None:
        self.issued.append(cid)

    def note_suspended(self, view: Any) -> None:
        self.suspended += 1

    def advise_options(self, view: Any, options: Any, sc: Any) -> None:
        self.reported.append(sc.draft.call.skill if sc.draft is not None and sc.draft.call is not None else None)

    def advise(self, adv: Advisory) -> bool:
        self.posted.append(adv)
        return True


def _ticket() -> Any:
    from tests.commander.test_arbiter import ticket

    return ticket()


def _opts() -> OptionSet:
    return OptionSet(view_seq=1, stage_epoch=0, phase="overworld_kit", offered=(OfferedOption(skill="reflex.breath_avoidance", summary="s", score=90.0), OfferedOption(skill="overworld.gather", summary="g", score=1.0)))


def _view(air: int) -> Any:
    return sup_view(100, phase="overworld_kit", position=Vec3(0, 64, 0), dimension=Dimension.OVERWORLD, hud=HudState(health=20, hunger=20, air=air))


async def test_arbiter_reports_the_screen_and_runs_only_an_interlock() -> None:
    p = AdvPlanner(_ticket(), AdvisoryConfig())
    arb = CommanderArbiter(p, coded=CodedScheduler(calls=CallBuilder()))
    d = await arb.choose(_view(3), None, _opts())
    assert d.status is ArbiterStatus.OK and d.call.skill == "overworld.gather"  # the model's step, not the screen's reflex
    assert p.reported == ["reflex.breath_avoidance"] and arb.tiers == {"commander": 1}
    d2 = await arb.choose(_view(0), None, _opts())  # air 0: the drowning interlock
    assert d2.call.skill == "reflex.breath_avoidance" and arb.tiers.get("interlock") == 1
    assert p.posted[-1].source == "interlock" and "ran reflex.breath_avoidance" in p.posted[-1].acted
    pure = AdvPlanner(_ticket(), AdvisoryConfig(interlocks=False))
    arb2 = CommanderArbiter(pure, coded=CodedScheduler(calls=CallBuilder()))
    d3 = await arb2.choose(_view(0), None, _opts())
    assert d3.call.skill == "overworld.gather" and "interlock" not in arb2.tiers
    # nothing to issue (the model is deciding): wait, never a coded pick
    waiting = AdvPlanner("no_program", AdvisoryConfig())
    d4 = await CommanderArbiter(waiting, coded=CodedScheduler(calls=CallBuilder())).choose(_view(10), None, _opts())
    assert d4.status is ArbiterStatus.NO_OPTION and waiting.stats["coded_decisions"] == 0


async def test_arbiter_reports_a_class_d_coded_pick() -> None:
    """A provider error's one-off coded pick / the backoff (class D) may still pick for the model, but never silently
    (adversarial review 2026-10-07 22:35)."""
    p = AdvPlanner("coded_once", AdvisoryConfig())
    arb = CommanderArbiter(p, coded=CodedScheduler(calls=CallBuilder()))
    d = await arb.choose(_view(10), None, _opts())
    assert d.status is ArbiterStatus.OK and p.stats["coded_decisions"] == 1
    infra = [a for a in p.posted if a.source == "infra"]
    assert len(infra) == 1 and infra[0].severity == "info" and d.call.skill in infra[0].acted and "coded_once" in infra[0].what


def test_subsystems_line_ages_the_sentinel_note_and_lets_it_expire() -> None:
    """The SUBSYSTEMS line quoted the sentinel's last note forever (DEBT 22:30 [advisory-replay-opus])."""
    from collections import deque

    from rsg.commander.planner import CommanderPlanner

    sen = SimpleNamespace(notes=deque(["DANGER lava_ahead: lava 0.6 b; keys released; frozen"]))
    fake = SimpleNamespace(
        d=SimpleNamespace(executive=SimpleNamespace(sentinel=sen)),
        cfg=SimpleNamespace(advisory=AdvisoryConfig(expiry_s=90.0), no_progress_igt_s=120.0),
        progress_igt=0.0,
        spatial=None,
        memory=SimpleNamespace(skills={}),
        stats={},
        _sentinel_seen=None,
    )
    line = lambda ticks: CommanderPlanner._subsystems(fake, sup_view(ticks))  # noqa: E731
    assert "sentinel (0s ago): \"DANGER lava_ahead" in line(2000)
    assert "sentinel (30s ago): \"DANGER lava_ahead" in line(2000 + 30 * 20)
    later = line(2000 + 100 * 20)
    assert "sentinel: quiet for 100s" in later and "lava_ahead" not in later
    sen.notes.append("DANGER fall: fell 7 b; frozen")  # a new note: fresh again
    assert "sentinel (0s ago): \"DANGER fall" in line(2000 + 101 * 20)


# --- the Executive and the sentinel -----------------------------------------------------------------------------------


async def test_executive_offers_forced_actions_without_overriding_the_policy() -> None:
    from rsg.supervisor import ActionSource, ForcedAction
    from rsg.supervisor.events import ForcedActionDropped, ForcedOverride, OptionsRestricted
    from rsg.supervisor.testing import build_executive
    from tests.supervisor.test_executive import StubArbiter, skill

    a, eat = skill("overworld.craft_kit"), skill("survival.eat")
    rig = build_executive(a, eat, arbiter=StubArbiter("overworld.craft_kit"))
    rig.executive.advisory_control = True
    rig.supervisor.actions.push(ForcedAction(source=ActionSource.FALLBACK, source_id="ow.dusk", skill="survival.eat"))
    rig.supervisor.actions.push(ForcedAction(source=ActionSource.OPERATOR, source_id="test", skill="survival.eat", exclusive=True))
    rep = await rig.executive.step()
    assert not rep.overridden and rep.call.skill == "overworld.craft_kit" and not rig.events(ForcedOverride)
    assert "survival.eat" in rep.option_set.offered_names() and "overworld.craft_kit" in rep.option_set.offered_names()  # not narrowed
    assert not rig.events(OptionsRestricted)
    assert {e.reason for e in rig.events(ForcedActionDropped)} == {"advisory_declined"} and rig.supervisor.actions.pending() == []
    # guarded (the default): the same fallback overrides
    rig2 = build_executive(skill("overworld.craft_kit"), skill("survival.eat"), arbiter=StubArbiter("overworld.craft_kit"))
    rig2.supervisor.actions.push(ForcedAction(source=ActionSource.FALLBACK, source_id="ow.dusk", skill="survival.eat"))
    assert (await rig2.executive.step()).call.skill == "survival.eat"


async def test_executive_advisory_control_skips_the_pre_fight_top_up() -> None:
    from rsg.core.arbiter import ArbiterKind
    from rsg.supervisor.testing import build_executive
    from tests.supervisor.test_executive import StubArbiter, skill

    fight = skill("nether.fortress_fight", tags=["combat"])
    eat = skill("survival.eat")
    clear = dict(dimension=Dimension.OVERWORLD, position=Vec3(0, 64, 0), hazards=[], detections=[])
    rig = build_executive(fight, eat, arbiter=StubArbiter("nether.fortress_fight", kind=ArbiterKind.CODED), view=sup_view(0, hud=HudState(health=20, hunger=16), **clear))
    rig.executive.advisory_control = True
    rep = await rig.executive.step()
    assert rep.call.skill == "nether.fortress_fight"


async def test_sentinel_first_aid_runs_only_through_an_interlock() -> None:
    from rsg.core.events import PauseStarted
    from rsg.supervisor.sentinel.events import SentinelResponded
    from rsg.supervisor.sentinel.testing import lava_hz, under_feet_fluid, view
    from tests.supervisor.test_sentinel_executive import of, ran, rig

    async def scenario(allows: Any) -> Any:
        r = rig()
        ex = r.executive
        ex.advisory_control = True
        ex.interlock_allows = allows
        for t in (10, 11):
            r.set_view(view(t, f3=under_feet_fluid(), hazards=[lava_hz(0.4, Vec3(10, 63, -4))]))
            await ex.step()
        return r

    r = await scenario(lambda threat, v: False)
    assert "reflex.lava_ledge_guard" not in ran(r)
    resp = of(r, SentinelResponded)[-1]
    assert resp.froze and "first aid left to the policy" in resp.note  # stop and think: frozen, nothing substituted
    assert any(p.reason == "alarm" for p in of(r, PauseStarted))
    asked: list[str] = []
    r2 = await scenario(lambda threat, v: asked.append(threat) or threat == "lava_below")
    assert asked == ["lava_below"] and "reflex.lava_ledge_guard" in ran(r2)


# --- end to end on the SimBody ------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


def ans(*acts: tuple[str, str], plan: str = "test") -> dict[str, Any]:
    return {"observation": "sim", "plan": plan, "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "escalate": False}


def cfg(**kw: Any) -> CommanderConfig:
    base: dict[str, Any] = dict(provider="scripted", granularity="step")
    base.update(kw)
    return CommanderConfig(**base)


def clients(step: Any, opus: Any) -> dict[str, Any]:
    return {"commander": step, "escalation": opus, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}


async def run(kb: Any, c: CommanderConfig, cl: dict[str, Any], steps: int, **kw: Any) -> Any:
    from rsg.commander.simrun import run_sim_commander

    s, k = kb
    return await run_sim_commander(1, c, cl, settings=s, knowledge=k, max_steps=steps, wall_timeout_s=120, **kw)


def lines(r: Any, tag: str | None = None) -> list[str]:
    return [e.text for e in r.events if isinstance(e, CommanderLine) and (tag is None or e.tag == tag)]


def block(req: Any, name: str) -> str | None:
    return next((b.text for b in req.blocks if b.name == name), None)


async def test_direct_advisory_reports_loops_instead_of_a_coded_takeover(kb: Any) -> None:
    step = ScriptedCommander([ans(("wait_ticks", "ticks=2"))])
    opus = ScriptedCommander([ans(("wait_ticks", "ticks=2"))], model="scripted-opus")
    c = cfg(control="advisory", direct={"loop_decisions": 2, "stuck_steps": 50, "opus_every_steps": 50})
    r = await run(kb, c, clients(step, opus), 16)
    s = r.summary
    assert not any(k.startswith("coded") for k in s["arbiter_tiers"]), s["arbiter_tiers"]
    assert s["direct"]["loop_takeovers"] == 0 and s["control"] == "advisory"
    assert s["advisory"]["by_source"].get("loop_breaker", 0) >= 1, s["advisory"]
    reqs = step.requests + opus.requests
    assert all("ADVISORY CONTROL" in q.system for q in reqs)
    names = [b.name for b in reqs[-1].blocks]
    assert "ADVISORIES" in names and names.index("ADVISORIES") < names.index("TRIGGER")
    adv = block(reqs[-1], "ADVISORIES") or ""
    assert adv.startswith("SUBSYSTEMS: hazards") and "progress watchdog" in adv
    assert any("loop_breaker" in (block(q, "ADVISORIES") or "") for q in reqs)


async def test_guarded_default_has_no_advisories(kb: Any) -> None:
    step = ScriptedCommander([ans(("wait_ticks", "ticks=2"))])
    r = await run(kb, cfg(), clients(step, step), 5)
    assert all("ADVISORIES" not in [b.name for b in q.blocks] and "ADVISORY CONTROL" not in q.system for q in step.requests)
    assert "advisory" not in r.summary and "control" not in r.summary


@pytest.fixture
def no_pickaxe(monkeypatch: pytest.MonkeyPatch) -> None:
    """The SimBody's inventory is unread at the start (no verified count): make the tool check report a missing pickaxe."""
    from rsg.commander.compile import StepCompiler

    orig = StepCompiler.feasibility

    def feas(self: Any, plan: Any, view: Any, **kw: Any) -> list[str]:
        out = orig(self, plan, view, **kw)
        if plan.step.op == "tunnel":
            out = ["precondition: overworld.tunnel needs a pickaxe; the verified ledger has none", *out]
        return out

    monkeypatch.setattr(StepCompiler, "feasibility", feas)


async def test_check_turn_then_the_repeated_action_runs(kb: Any, no_pickaxe: None) -> None:
    step = ScriptedCommander([ans(("tunnel", "heading=0 n=2")), ans(("tunnel", "heading=0 n=2")), ans(("wait_ticks", "ticks=2"))])
    opus = ScriptedCommander([ans(("look", "dyaw=5"))], model="scripted-opus")
    r = await run(kb, cfg(control="advisory"), clients(step, opus), 8)
    rep = lines(r, "REPAIR")
    assert rep and rep[0].startswith("CHECK ") and "needs a pickaxe" in rep[0]
    trig = block(step.requests[1], "TRIGGER") or ""
    assert "information, not a refusal" in trig and "repeat the same actions" in trig
    assert any("tunnel" in x for x in lines(r, "STEP") + lines(r, "ACT")), lines(r)  # the model insisted: it was accepted (ran, or already held)
    adv = r.summary["advisory"]
    assert adv["checks"] == 1 and adv["insisted"] == 1
    assert not any(k.startswith("coded") for k in r.summary["arbiter_tiers"])


async def test_a_long_walk_yields_at_its_time_slice_with_progress(kb: Any) -> None:
    step = ScriptedCommander([ans(("walk_bearing", "yaw_deg=0 blocks=40")), ans(("wait_ticks", "ticks=2"))])
    opus = ScriptedCommander([ans(("look", "dyaw=5"))], model="scripted-opus")
    r = await run(kb, cfg(control="advisory", advisory={"slice_s": 3.0}), clients(step, opus), 10)
    acts = lines(r, "ACT")
    y = [x for x in acts if "walk_bearing" in x and "YIELDED" in x]
    assert y and "time slice of 3s" in y[0] and "moved" in y[0], acts
    trig = " ".join(block(q, "TRIGGER") or "" for q in step.requests)
    assert "yielded" in trig and "re-issue it to continue" in trig
    assert r.summary["direct"]["yields"].get("time", 0) >= 1, r.summary["direct"]
    assert r.summary["direct"]["results"].get("YIELDED", 0) >= 1 and r.summary["failed"] == 0


# --- Direct v2 --------------------------------------------------------------------------------------------------------


def ans2(*acts: tuple[str, str]) -> dict[str, Any]:
    return {"observation": "sim", "reasoning": "r", "plan": "p", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "summary": None}


async def test_direct2_turns_carry_advisories_and_the_check_wording(kb: Any, no_pickaxe: None) -> None:
    script = FakeSessionScript([ans2(("tunnel", "heading=0 n=2")), ans2(("tunnel", "heading=0 n=2")), ans2(("wait_ticks", "ticks=2"))])
    v1 = ScriptedCommander([ans(("wait_ticks", "ticks=2"))])
    cl = {"direct2": fake_session_provider(script), "commander": v1, "escalation": v1, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    c = CommanderConfig(provider="scripted", granularity="direct2", control="advisory", direct2={"api_retry_delay_s": 0.0})
    r = await run(kb, c, cl, 10)
    assert len(script.sessions) == 1
    sess = script.sessions[0]
    sysp = str(getattr(sess.options, "system_prompt", "") or "")
    assert "ADVISORY CONTROL" in sysp
    t1, t2 = content_text(sess.turns[0]), content_text(sess.turns[1])
    assert "## ADVISORIES" in t1 and "SUBSYSTEMS:" in t1
    assert t2.startswith("CHECK:") and "needs a pickaxe" in t2 and "repeat the same actions" in t2
    assert any("tunnel" in x for x in lines(r, "STEP") + lines(r, "ACT"))
    assert r.summary["advisory"]["insisted"] == 1 and r.summary["direct2"]["repair_turns"] == 1


async def test_supervisor_replans_become_advisories_not_interrupts(kb: Any) -> None:
    from rsg.core.events import ReplanForced

    step = ScriptedCommander([ans(("wait_ticks", "ticks=2"))])
    r = await run(kb, cfg(control="advisory"), clients(step, step), 4)
    p = r.handle.planner
    p.replan = None
    p._on_event(ReplanForced(reason="stall level 1: no ledger progress for 120 s in overworld_kit", count=1))
    assert p.replan is None  # info: reported, nothing interrupted
    assert any(a.source == "supervisor.stall" for a in p.advisor.active())
    p._on_event(ReplanForced(reason="alarm alarm.low_air: air 3", count=2))
    assert any(a.key == "alarm:alarm.low_air" and a.severity == "high" for a in p.advisor.active())
    assert "[HIGH] alarm" in p.advisor.block_text("")


def test_ab_arms_carry_the_control_variant() -> None:
    from rsg.live.parallel import Slot, slot_argv, split_arm

    assert split_arm("direct2") == ("direct2", {})
    assert split_arm("direct2@advisory") == ("direct2", {"control": "advisory"})
    with pytest.raises(ValueError):
        split_arm("coded@advisory")
    argv = slot_argv(Slot(0, "direct2@advisory-pure", 1, 0), "S1_wood_to_stone", commander_config={"escalation": {"model": "m"}})
    assert argv[argv.index("--arbiter") + 1] == "direct2"
    import json

    assert json.loads(argv[argv.index("--commander-config") + 1]) == {"escalation": {"model": "m"}, "control": "advisory", "advisory": {"interlocks": False}}
    plain = slot_argv(Slot(0, "direct2", 2, 0), "S1_wood_to_stone")
    assert "--commander-config" not in plain  # a plain arm is unchanged


# --- Direct v2 time slices and guarded byte identity ------------------------------------------------------------------


def _d2(kb: Any, script: Any, steps: int, **kw: Any) -> Any:
    v1 = ScriptedCommander([ans(("wait_ticks", "ticks=2"))])
    cl = {"direct2": fake_session_provider(script), "commander": v1, "escalation": v1, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    base: dict[str, Any] = dict(provider="scripted", granularity="direct2", direct2={"api_retry_delay_s": 0.0})
    base.update(kw)
    return run(kb, CommanderConfig(**base), cl, steps)


async def test_direct2_long_walk_yields_at_its_slice_and_the_session_hears_it(kb: Any) -> None:
    script = FakeSessionScript([ans2(("walk_bearing", "yaw_deg=0 blocks=40")), ans2(("wait_ticks", "ticks=2"))])
    r = await _d2(kb, script, 10, control="advisory", advisory={"slice_s": 3.0})
    y = [x for x in lines(r, "ACT") if "walk_bearing" in x and "YIELDED" in x]
    assert y and "time slice of 3s" in y[0] and "moved" in y[0], lines(r, "ACT")
    later = " ".join(content_text(t) for t in script.all_turns[1:])
    assert "yielded" in later and "re-issue it to continue" in later  # the status return reaches the one session
    assert r.summary["direct"]["yields"].get("time", 0) >= 1 and r.summary["failed"] == 0
    assert not any(k.startswith("coded") for k in r.summary["arbiter_tiers"])


def _neutralise_advisory(mp: pytest.MonkeyPatch) -> None:
    """Every advisory hook as a pure pass-through: what the planner would do if advisory control did not exist."""
    from rsg.commander.planner import CommanderPlanner

    mp.setattr(CommanderPlanner, "_advisory_prompt", lambda self: None)
    mp.setattr(CommanderPlanner, "_with_advisories", lambda self, packet, view: packet)
    mp.setattr(CommanderPlanner, "_soft_errors", lambda self, errs: list(errs))
    mp.setattr(CommanderPlanner, "_check_errors", lambda self: [])


async def test_guarded_direct2_prompt_and_turns_are_byte_identical(kb: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from rsg.commander.direct2_actions import DIRECT2_SYSTEM

    acts = [ans2(("walk_bearing", "yaw_deg=0 blocks=6")), ans2(("look", "dyaw=5")), ans2(("wait_ticks", "ticks=2"))]

    async def once() -> tuple[str, list[str]]:
        script = FakeSessionScript(list(acts))
        await _d2(kb, script, 6)
        s = script.sessions[0]
        return str(getattr(s.options, "system_prompt", "") or ""), [content_text(t) for t in script.all_turns]

    sys_a, turns_a = await once()
    with monkeypatch.context() as mp:
        _neutralise_advisory(mp)
        sys_b, turns_b = await once()
    assert sys_a == sys_b and DIRECT2_SYSTEM in sys_a and "ADVISORY CONTROL" not in sys_a
    assert len(turns_a) == len(turns_b) >= 2
    assert turns_a == turns_b  # byte for byte: guarded control never reaches the advisory paths
    assert not any("ADVISORIES" in t or "SUBSYSTEMS:" in t for t in turns_a)


async def test_guarded_direct_v1_and_commander_prompts_are_byte_identical(kb: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def once(gran: str) -> list[tuple[str, list[tuple[str, str]]]]:
        step = ScriptedCommander([ans(("look", "dyaw=5")), ans(("wait_ticks", "ticks=2"))])
        await run(kb, cfg(granularity=gran), clients(step, step), 5)
        return [(q.system, [(b.name, b.text) for b in q.blocks if b.name not in ("FRAME",)]) for q in step.requests]

    for gran in ("step", "program"):  # Direct v1, the Commander
        a = await once(gran)
        with monkeypatch.context() as mp:
            _neutralise_advisory(mp)
            b = await once(gran)
        assert a and len(a) == len(b), gran
        assert [x[0] for x in a] == [x[0] for x in b], gran  # the system prompt
        assert [x[1] for x in a] == [x[1] for x in b], gran  # every packet block, in order
        assert all("ADVISORY CONTROL" not in s and all(n != "ADVISORIES" for n, _ in blk) for s, blk in a), gran
