"""The hybrid per-step policy (``granularity: step`` / ``--arbiter direct``, docs/DIRECT.md).

Unit: the action vocabulary and parser, the wire schema and prompt, the hard gates' geometry.
End to end on the SimBody: scripted per-step answers drive the full upper stack through the
Commander's packet / caller / arbiter (primitives, skill actions, Opus triggers, the risky sign-off,
repair, provider errors). Offline director: ``--arbiter direct`` records its attempt. No model.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from rsg.commander.caller import CommanderLine
from rsg.commander.config import CommanderConfig
from rsg.commander.direct import step_config
from rsg.commander.direct_actions import ACTION_NAMES, DIRECT_SYSTEM, PRIMS, direct_wire_schema, lint_direct_prefix, parse_direct
from rsg.commander.direct_skill import corridor_hit, hazard_block, heading_of
from rsg.commander.dsl import OPS
from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander
from rsg.core.observation import HazardKind, HazardObservation
from rsg.core.units import Facing, Vec3
from rsg.llm.base import LlmError

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def ans(*acts: tuple[str, str], notes: str | None = None, esc: bool = False, plan: str = "test") -> dict[str, Any]:
    return {"observation": "sim", "plan": plan, "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": notes, "escalate": esc}


# --- parser, schema, prompt --------------------------------------------------------------------------------------


def test_parse_primitives_and_skill_actions() -> None:
    a = parse_direct(ans(("look", "dyaw=30 dpitch=-10"), ("move", "keys=forward,sprint ticks=20"), ("gather", "item=#logs count=4 budget_s=90"), notes="n"))
    assert a.ok, a.errors
    assert [x.kind for x in a.actions] == ["prim", "prim", "skill"]
    assert a.actions[1].args["keys"] == ("forward", "sprint")
    st = a.actions[2].step
    assert st is not None and st.op == "gather" and st.budget_s == 90 and st.args["count"] == 4
    assert parse_direct(ans(("look_at", "target=cell:e2"))).ok
    assert parse_direct(ans(("look_at", "target=px:640/300"))).ok
    assert parse_direct(ans(("use_skill", "skill=survival.seal_in budget_s=30"))).ok
    assert parse_direct(ans(("craft", "items=wooden_pickaxe:1"))).ok


def test_single_required_argument_may_be_given_bare() -> None:
    # live D1 2026-10-07: "look_at bearing:114" fell back to the coded scheduler twice ("is not key=value")
    a = parse_direct(ans(("look_at", "bearing:114"), ("look_at", "cell:d2"), ("mine_target", "")))
    assert a.ok, a.errors
    t = a.actions[0].args["target"]
    assert t.kind == "bearing"
    assert a.actions[1].args["target"].kind == "cell"
    # still strict elsewhere: a second bare token, or a bare token next to the named argument
    assert not parse_direct(ans(("look_at", "bearing:114 cell:d2"))).ok
    assert not parse_direct(ans(("look_at", "target=cell:d2 bearing:114"))).ok
    assert not parse_direct(ans(("move", "forward ticks=5"))).ok  # move has two required arguments


@pytest.mark.parametrize(
    "acts,needle",
    [
        ((("fly", ""),), "unknown action"),
        ((("move", "keys=forward,back ticks=5"),), "opposite"),
        ((("move", "keys=attack ticks=5"),), "move.keys"),
        ((("move", "keys=forward"),), "missing argument ticks"),
        ((("move", "keys=forward ticks=500"),), "out of range"),
        ((("look_at", "target=L1"),), "look_at: target"),
        ((("gather", "item=#logs count=4 budget_s=9999"),), "budget_s"),
        ((("look", ""), ("look", ""), ("look", ""), ("look", "")), "at most 3"),
    ],
)
def test_parse_rejects(acts: tuple[tuple[str, str], ...], needle: str) -> None:
    a = parse_direct(ans(*acts))
    assert not a.ok and any(needle in e for e in a.errors), a.errors


def test_notes_are_kept_bounded_and_null_keeps_them() -> None:
    assert parse_direct(ans(("look", ""))).notes is None
    a = parse_direct(ans(("look", ""), notes="x" * 5000), notes_chars=100)
    assert a.ok and len(a.notes or "") == 100 and a.warnings


def test_schema_and_prompt_cover_every_action_and_are_lint_clean() -> None:
    sch = direct_wire_schema()
    assert sch["properties"]["actions"]["items"]["properties"]["do"]["enum"] == list(ACTION_NAMES)
    for name in PRIMS:
        assert f"- {name}(" in DIRECT_SYSTEM
    for name in OPS:
        assert f"- {name}(" in DIRECT_SYSTEM
    assert lint_direct_prefix() == []
    from rsg.commander.direct_actions import DIRECT_SYSTEM as again

    assert again == DIRECT_SYSTEM  # byte-stable prefix (prompt caching)


def test_step_config_caps_per_attempt_and_turns_glances_off() -> None:
    c = step_config(CommanderConfig(granularity="step", igt_budget_s=600.0))
    assert c.glance is None and c.budget.scale_by_igt is False
    assert c.max_calls("commander") == c.direct.calls_per_attempt["commander"]
    assert c.budget_usd() == c.direct.usd_per_attempt
    from rsg.commander.config import load_config

    assert load_config(path=Path("/nonexistent"), env={"RSG__COMMANDER__GRANULARITY": "step"}).granularity == "step"


# --- hard gates' geometry ---------------------------------------------------------------------------------------


def test_heading_of_keys() -> None:
    assert heading_of(0.0, ("forward",)) == pytest.approx(0.0)
    assert heading_of(0.0, ("left",)) == pytest.approx(-90.0)  # facing south, the left hand points east
    assert heading_of(0.0, ("right",)) == pytest.approx(90.0)
    assert heading_of(90.0, ("back",)) == pytest.approx(-90.0)
    assert heading_of(0.0, ("forward", "left")) == pytest.approx(-45.0)
    assert heading_of(0.0, ("jump", "sneak")) is None


def test_corridor_hit() -> None:
    assert corridor_hit(0, 0, 0.0, 5.0, 0.3, 3.0)  # south, ahead
    assert not corridor_hit(0, 0, 0.0, 5.0, 0.0, -3.0)  # behind
    assert not corridor_hit(0, 0, 0.0, 5.0, 3.0, 3.0)  # beside
    assert corridor_hit(0, 0, 90.0, 5.0, -4.0, 0.0)  # west


def _snap(hazards: list[HazardObservation] | None = None) -> Any:
    hz = hazards or []
    return SimpleNamespace(position=Vec3(0.5, 64.0, 0.5), facing=Facing(yaw=0.0, pitch=10.0), hazards_of=lambda *k: [h for h in hz if h.kind in k])


def test_hazard_gate_blocks_fire_on_the_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live 2026-10-24 i1: the fight's gate saw only lava and drops; a piglin fight walked into a netherrack fire, 19 -> 7,
    and the burning killed the player. Moves and fights share this gate."""
    import rsg.motor.hazards as hz

    monkeypatch.setattr(hz, "lava_evidence", lambda mc, snap: ([], False))
    fires: list[HazardObservation] = []
    snap = SimpleNamespace(position=Vec3(0.5, 64.0, 0.5), facing=Facing(yaw=0.0, pitch=10.0), hazards_of=lambda *k: [],
                           hazard_items=lambda *k: [f for f in fires if f.kind in k], targeted_block=None, targeted_block_id=None)
    assert hazard_block(snap, None, ("forward",), 20, 3) is None
    fires.append(HazardObservation(kind=HazardKind.FIRE, position=Vec3(0.5, 64.5, 2.5), confidence=0.8))
    blk = hazard_block(snap, None, ("forward",), 20, 3)
    assert blk is not None and blk[0] == "direct.fire_ahead", blk
    assert hazard_block(snap, None, ("back",), 20, 3) is None  # walking away from it
    fires[0] = HazardObservation(kind=HazardKind.FIRE, position=Vec3(3.5, 64.5, 2.5), confidence=0.8)
    assert hazard_block(snap, None, ("forward",), 20, 3) is None  # beside the path


def test_hazard_gate_blocks_visible_lava_and_known_deep_drops_only(monkeypatch: pytest.MonkeyPatch) -> None:
    import rsg.motor.hazards as hz

    lava: list[Vec3] = []
    monkeypatch.setattr(hz, "lava_evidence", lambda mc, snap: (list(lava), False))
    assert hazard_block(_snap(), None, ("forward",), 20, 3) is None
    lava.append(Vec3(0.5, 63.0, 3.0))
    blk = hazard_block(_snap(), None, ("forward",), 20, 3)
    assert blk is not None and blk[0] == "direct.lava_ahead"
    assert hazard_block(_snap(), None, ("back",), 20, 3) is None  # lava behind does not block walking away
    lava.clear()
    shallow = HazardObservation(kind=HazardKind.DROP, position=Vec3(0.5, 62.0, 2.5), depth_blocks=2.0, confidence=0.9)
    deep = HazardObservation(kind=HazardKind.DROP, position=Vec3(0.5, 50.0, 2.5), depth_blocks=12.0, confidence=0.9)
    unknown_depth = HazardObservation(kind=HazardKind.DROP, yaw_offset_deg=0.0, distance_est=2.0, confidence=0.5)
    assert hazard_block(_snap([shallow, unknown_depth]), None, ("forward",), 20, 3) is None  # unknowns never block
    blk = hazard_block(_snap([deep]), None, ("forward",), 20, 3)
    assert blk is not None and blk[0] == "direct.drop_ahead"
    by_bearing = HazardObservation(kind=HazardKind.DROP, yaw_offset_deg=5.0, distance_est=2.0, depth_blocks=8.0, confidence=0.9)
    assert hazard_block(_snap([by_bearing]), None, ("forward",), 20, 3) is not None
    assert hazard_block(_snap([by_bearing]), None, ("left",), 20, 3) is None


# --- SimBody end to end --------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


def cfg(**kw: Any) -> CommanderConfig:
    base: dict[str, Any] = dict(provider="scripted", granularity="step")
    base.update(kw)
    return CommanderConfig(**base)


def clients(step: Any, opus: Any) -> dict[str, Any]:
    return {"commander": step, "escalation": opus, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}


async def run(kb: Any, c: CommanderConfig, cl: dict[str, Any], steps: int, **kw: Any) -> Any:
    from rsg.commander.simrun import run_sim_commander

    s, k = kb
    return await run_sim_commander(1, c, cl, settings=s, knowledge=k, max_steps=steps, wall_timeout_s=90, **kw)


def lines(r: Any, tag: str | None = None) -> list[str]:
    return [e.text for e in r.events if isinstance(e, CommanderLine) and (tag is None or e.tag == tag)]


async def test_per_step_policy_runs_primitives_and_skills_on_the_sim(kb: Any, tmp_path: Path) -> None:
    step = ScriptedCommander([
        ans(("look", "dyaw=30 dpitch=10"), ("move", "keys=forward ticks=10"), ("hotbar", "slot=2")),
        ans(("gather", "item=#logs count=2")),
        ans(("wait_ticks", "ticks=5")),
    ])
    opus = ScriptedCommander([ans(("look", "dyaw=-10"), notes="S1: logs first")], model="scripted-opus")
    r = await run(kb, cfg(), clients(step, opus), 12, out_dir=tmp_path)
    s = r.summary
    assert s["granularity"] == "step"
    d = s["direct"]
    assert d["opus_reasons"].get("start") == 1  # the opening decision is an Opus call
    assert d["actions"].get("move") == 1 and d["actions"].get("gather") == 1
    assert d["results"].get("OK", 0) >= 3
    assert s["arbiter_tiers"].get("commander", 0) >= 4  # every action went through CommanderArbiter
    acts = lines(r, "ACT")
    mv = next(x for x in acts if "move keys=forward" in x)
    assert "moved" in mv and "facing" in mv  # observed effects recorded
    # the per-step request: the Commander's packet + DIRECT (notes, last actions), one cached prefix
    req = step.requests[0]
    names = [b.name for b in req.blocks]
    assert names[0] == "PHASE_CARD" and "DIRECT" in names and names.index("DIRECT") < names.index("TRIGGER")
    direct = [b.text for b in req.blocks if b.name == "DIRECT"][0]
    assert '"S1: logs first"' in direct and "#1 look" in direct
    assert req.output_schema_name == "direct_actions" and req.system == DIRECT_SYSTEM
    assert len({q.system for q in step.requests + opus.requests}) == 1
    rows = [json.loads(x) for x in (tmp_path / "commander.jsonl").read_text().splitlines()]
    assert any(x["kind"] == "direct_decision" for x in rows) and any(x["kind"] == "direct_action" for x in rows)


async def test_risky_skill_action_is_signed_off_by_opus(kb: Any) -> None:
    step = ScriptedCommander([ans(("look", "dyaw=5"))] + [ans(("mine_down", "target_y_min=50 target_y_max=60"))] + [ans(("wait_ticks", "ticks=5"))])
    opus = ScriptedCommander([ans(("look", "dyaw=-5")), ans(("wait_ticks", "ticks=3"), plan="opus declined the staircase")], model="scripted-opus")
    r = await run(kb, cfg(), clients(step, opus), 6)
    assert r.summary["direct"]["risky_signoffs"] >= 1, lines(r)
    assert any("risky_signoff" in "".join(b.text for b in q.blocks if b.name == "TRIGGER") for q in opus.requests)
    assert not any("mine_down" in x for x in lines(r, "STEP"))  # Opus's answer replaced Sonnet's


async def test_stuck_and_reflection_go_to_opus(kb: Any) -> None:
    step = ScriptedCommander([ans(("wait_ticks", "ticks=2"))])
    opus = ScriptedCommander([ans(("wait_ticks", "ticks=2"), notes="reflected")], model="scripted-opus")
    c = cfg(direct={"stuck_steps": 4, "opus_every_steps": 6})
    r = await run(kb, c, clients(step, opus), 14)
    reasons = r.summary["direct"]["opus_reasons"]
    assert reasons.get("start") == 1 and reasons.get("stuck", 0) >= 1, reasons
    reflect = [b.text for q in opus.requests for b in q.blocks if b.name == "DIRECT" and "REFLECT" in b.text]
    assert reflect


async def test_invalid_answer_gets_one_repair_then_provider_errors_fall_back(kb: Any) -> None:
    bad = ans(("move", "keys=forward,back ticks=5"))
    step = ScriptedCommander([bad, ans(("wait_ticks", "ticks=2")), LlmError("server error 500", provider="scripted"), LlmError("server error 500", provider="scripted"), LlmError("server error 500", provider="scripted"), ans(("wait_ticks", "ticks=2"))])
    opus = ScriptedCommander([bad, ans(("wait_ticks", "ticks=2"))], model="scripted-opus")
    r = await run(kb, cfg(), clients(step, opus), 14)
    s = r.summary
    assert s["repairs"] >= 1
    assert any("opposite" in x for x in lines(r, "REPAIR"))
    assert any(k.startswith("coded") for k in s["arbiter_tiers"]), s["arbiter_tiers"]


# --- the live director offline ---------------------------------------------------------------------------------------


async def test_director_runs_a_direct_attempt_and_records_it(tmp_path: Path) -> None:
    from tests.live.test_segment_harness import _igt_runs, _run_director, _spec

    async def script(world: Any, server: Any) -> None:
        igt = asyncio.create_task(_igt_runs(world, server))
        try:
            await asyncio.sleep(30)
        finally:
            igt.cancel()

    sc = ScriptedCommander([ans(("look", "dyaw=10"), ("wait_ticks", "ticks=4"))])
    cl = clients(sc, sc)
    attempt, _director, holder = await _run_director(tmp_path, _spec(wall_budget_s=12.0), script=script, arbiter="direct", commander={"provider": "scripted"}, commander_clients=cl)
    assert attempt["arbiter"] == "direct"
    assert attempt["directives"]["submitted"] == 0
    cmd = attempt["commander"]
    assert cmd["granularity"] == "step" and cmd["direct"]["decisions"] >= 1 and cmd["infra"] is None
    d = Path(attempt["evidence_dir"])
    md = (d / "decisions.md").read_text()
    assert "DECIDE #1" in md
    imgs = [i for q in sc.requests for i in q.images]
    assert imgs and all(i.width <= 1280 for i in imgs)  # the frame goes with every step
    assert not holder["client"].keys_down


# --- adversarial review fixes (2026-10-07) --------------------------------------------------------------------------


def test_pixel_angles_are_exact_when_the_camera_is_pitched() -> None:
    """look_at resolution: project a known direction with the pinhole model, read it back. The old
    independent atan offsets missed by ~9 degrees of yaw a quarter frame out at pitch 45."""
    import math

    from rsg.commander.compile import FrameGeometry

    g = FrameGeometry(1280, 720, yaw=30.0, pitch=45.0, hfov_deg=100.0)
    fx = (g.width / 2) / math.tan(math.radians(g.hfov_deg) / 2)

    def project(yaw: float, pitch: float) -> tuple[float, float]:
        dy, p, th = math.radians(yaw - g.yaw), math.radians(pitch), math.radians(g.pitch)
        r, fwd, down = math.cos(p) * math.sin(dy), math.cos(p) * math.cos(dy), math.sin(p)  # level frame
        cf, cd = fwd * math.cos(th) + down * math.sin(th), -fwd * math.sin(th) + down * math.cos(th)  # camera frame
        return g.width / 2 + fx * r / cf, g.height / 2 + fx * cd / cf

    for yaw, pitch in ((30.0, 45.0), (55.0, 40.0), (10.0, 60.0), (50.0, 20.0), (5.0, 70.0)):
        y2, p2 = g.angles(*project(yaw, pitch))
        assert y2 == pytest.approx(yaw, abs=0.01) and p2 == pytest.approx(pitch, abs=0.01)


def test_corridor_covers_the_next_chunk_at_the_fastest_speed_plus_a_stop() -> None:
    from rsg.commander.direct_skill import STOP_MARGIN_BLOCKS, corridor_length

    assert corridor_length(("forward", "sprint", "jump"), 5) > corridor_length(("forward", "sprint"), 5) > corridor_length(("forward",), 5) > corridor_length(("forward", "sneak"), 5)
    assert corridor_length(("forward", "sprint", "jump"), 5) >= 7.2 * 0.25 + STOP_MARGIN_BLOCKS


class _FakeMc:
    """Just enough MotorContext for direct.prims' timed loop: wait() lets ``lag`` extra game ticks pass
    (the captures between chunks run with the keys held)."""

    def __init__(self, clock: Any, healths: list[float | None], lag: int = 0, held: Any = None) -> None:
        self.clock, self.healths, self.lag, self.held_slot = clock, list(healths), lag, held
        self.waits: list[int] = []
        self.released = 0

    async def snap_motor(self, *need: Any) -> Any:
        h = self.healths.pop(0) if len(self.healths) > 1 else self.healths[0]
        return SimpleNamespace(health=h, position=None, facing=None, held=lambda: self.held_slot, held_item=lambda: None)

    async def wait(self, n: int) -> None:
        self.waits.append(n)
        self.clock.t += n + self.lag

    async def release(self) -> None:
        self.released += 1

    async def set_keys(self, keys: Any) -> None:
        self.keys_set = keys  # the last chunk lets go of the move keys before its read

    async def ensure_running(self) -> None:
        return None

    def holding(self, keys: Any) -> Any:
        import contextlib

        @contextlib.asynccontextmanager
        async def cm() -> Any:
            yield

        return cm()


def _fake_ctx(clock: Any) -> Any:
    async def capture() -> None:
        return None

    return SimpleNamespace(call=SimpleNamespace(call_id="c1", skill="direct.prims", abort_conditions=()), clock=SimpleNamespace(igt_ticks=lambda: clock.t), body=SimpleNamespace(capture=capture), views=SimpleNamespace(latest=lambda: None), predicates=None)


async def test_a_move_holds_its_keys_for_exactly_the_ticks_asked() -> None:
    """Live 2026-10-15: keys held through ~0.6 s reads made "ticks=16" run ~50 ticks. Ungated, a move up to 40 ticks is
    one press; gated, it pauses (keys up) for the hazard read every chunk; either way the keys are down exactly ``ticks``."""
    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    clock = SimpleNamespace(t=0)
    mc = _FakeMc(clock, [20.0], lag=3)
    a = PrimAction(do="move", keys=("forward",), ticks=20)
    hp: dict[str, Any] = {"ref": 20.0}
    assert await DirectPrims(None)._one(_fake_ctx(clock), mc, a, PrimsParams(actions=[a], hazard_gate=False, chunk_ticks=5), hp) is None  # type: ignore[arg-type]
    assert mc.waits == [20] and hp["held"] == 20
    mc = _FakeMc(clock, [20.0], lag=3)
    assert await DirectPrims(None)._one(_fake_ctx(clock), mc, a, PrimsParams(actions=[a], hazard_gate=True, chunk_ticks=5), hp) is None  # type: ignore[arg-type]
    assert mc.waits == [5, 5, 5, 5] and hp["held"] == 20 and not mc.keys_set.forward  # let go after every chunk


async def test_damage_is_judged_against_the_previous_reading_not_the_start() -> None:
    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    clock = SimpleNamespace(t=0)
    mc = _FakeMc(clock, [19.0, 19.0, 18.0], lag=0)  # (the attack's opening check reads first) regenerated 18 -> 19, then hit back to 18
    a = PrimAction(do="attack", ticks=20)
    p = PrimsParams(actions=[a], chunk_ticks=5)
    out = await DirectPrims(None)._one(_fake_ctx(clock), mc, a, p, {"ref": 18.0})  # type: ignore[arg-type]
    assert out is not None and out.reason == "direct.damaged" and mc.released == 1 and clock.t == 10


async def test_drop_is_refused_when_the_held_slot_is_unread() -> None:
    from rsg.commander.direct_skill import DirectPrims, PrimAction, PrimsParams

    clock = SimpleNamespace(t=0)
    a = PrimAction(do="drop")
    p = PrimsParams(actions=[a])
    ctx = _fake_ctx(clock)
    ctx.body = SimpleNamespace(drop=None)  # never reached
    out = await DirectPrims(None)._one(ctx, _FakeMc(clock, [20.0], held=None), a, p, {"ref": 20.0})  # type: ignore[arg-type]
    assert out is not None and out.reason == "direct.held_unknown"


async def test_risky_action_without_opus_sign_off_is_cut_not_run(kb: Any) -> None:
    step = ScriptedCommander([ans(("wait_ticks", "ticks=2"), ("mine_down", "target_y_min=50 target_y_max=60")), ans(("wait_ticks", "ticks=3"))])
    opus = ScriptedCommander([ans(("look", "dyaw=-5")), LlmError("server error 500", provider="scripted"), ans(("wait_ticks", "ticks=4"))], model="scripted-opus")
    r = await run(kb, cfg(), clients(step, opus), 8)
    d = r.summary["direct"]
    assert d["risky_cut"] >= 1, lines(r)
    assert not any("mine_down" in x for x in lines(r, "STEP"))
    assert any("wait_ticks ticks=2" in x for x in lines(r, "STEP"))  # the safe prefix still ran
    assert any("risky_unsigned" in "".join(b.text for b in q.blocks if b.name == "TRIGGER") for q in step.requests + opus.requests)


async def test_decisions_that_change_nothing_go_to_opus_then_the_coded_scheduler(kb: Any) -> None:
    step = ScriptedCommander([ans(("wait_ticks", "ticks=2"))])
    opus = ScriptedCommander([ans(("wait_ticks", "ticks=2"))], model="scripted-opus")
    c = cfg(direct={"loop_decisions": 2, "stuck_steps": 50, "opus_every_steps": 50})
    r = await run(kb, c, clients(step, opus), 16)
    d = r.summary["direct"]
    assert d["opus_reasons"].get("loop", 0) >= 1, d["opus_reasons"]
    assert d["loop_takeovers"] >= 1
    assert r.summary["arbiter_tiers"].get("coded_takeover", 0) >= 1 or any(k.startswith("coded") for k in r.summary["arbiter_tiers"]), r.summary["arbiter_tiers"]
    assert "usd_per_igt_min" in d["cost"] or d["cost"]["igt_s"] is not None
