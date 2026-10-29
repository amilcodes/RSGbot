"""Direct v2 (``granularity: direct2`` / ``--arbiter direct2``, docs/DIRECT_V2.md). No model, no CLI.

* the persistent session (:class:`rsg.llm.claude_session.SessionActor`) over a scripted SDK client: turns
  accumulate in one conversation with their images, context grows, each failure kind is reported;
* the SOUND ring (dedupe, age, bearing, hostile marks, expiry), the clean INVENTORY;
* the v2 parser / schema / prompt;
* ``mine_at`` / ``clear_path_to`` / ``scan`` on the SimBody (leaves in front of a trunk get broken; a pixel of the
  frame resolves to the block it shows);
* the planner end to end on the SimBody: delta packets, EFFECTS, a SUMMARY request and the chapter rotation with a
  SEED turn, recovery from a crash / a hang / an API error, v1 fallback after too many restarts;
* flags off: the Commander and v1 Direct are unchanged (no SOUND block, no v2 skills, v1 inventory text).
"""

import asyncio
import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from rsg.commander.caller import CommanderLine
from rsg.commander.config import CommanderConfig
from rsg.commander.direct2 import direct2_config, resolve_target
from rsg.commander.direct2_actions import ACTION_NAMES_V2, DIRECT2_SYSTEM, V2_NAMES, direct2_wire_schema, lint_direct2_prefix, parse_direct2
from rsg.commander.direct2_skill import best_tool, install_direct2_skills, is_soft, tool_kind
from rsg.commander.sound import SoundRing
from rsg.commander.testing import FakeSessionScript, FakeTurn, FixedCritic, FixedGlance, ScriptedCommander, content_images, content_text, fake_session_provider

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def ans2(*acts: tuple[str, str], notes: str | None = None, summary: str | None = None, obs: str = "sim", reasoning: str = "r") -> dict[str, Any]:
    return {"observation": obs, "reasoning": reasoning, "plan": "p", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": notes, "summary": summary}


# --- the session actor ---------------------------------------------------------------------------------------------


def _img_block() -> dict[str, Any]:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "AAAA"}}


async def test_session_turns_accumulate_in_one_conversation_with_images() -> None:
    script = FakeSessionScript([ans2(("look", "dyaw=5"), obs=f"turn {i}") for i in range(3)])
    prov = fake_session_provider(script)
    s = await prov.open("SYSTEM", direct2_wire_schema())
    try:
        results = []
        for i in range(3):
            results.append(await s.turn([{"type": "text", "text": f"STEP {i + 1}"}, _img_block()], timeout_s=5))
    finally:
        await s.close()
    assert len(script.sessions) == 1  # one conversation, not a process per call
    sess = script.sessions[0]
    assert [content_text(t) for t in sess.turns] == ["STEP 1", "STEP 2", "STEP 3"]
    assert all(content_images(t) == 1 for t in sess.turns)
    assert all(r.ok and r.structured is not None for r in results)
    ctx = [r.context_tokens for r in results]
    assert ctx[0] < ctx[1] < ctx[2]  # the context grows: earlier turns are still in it
    assert results[2].usage.cache_read_tokens > results[0].usage.cache_read_tokens
    assert sess.disconnected and not s.alive
    # the options are the isolated ones (no tools, no settings, structured output, the model and effort)
    o = sess.options
    assert o.tools == [] and o.setting_sources == [] and o.permission_mode == "dontAsk" and o.model == "claude-fable-5-1"
    assert o.output_format["schema"]["required"][:2] == ["observation", "reasoning"]
    assert o.extra_args.get("no-session-persistence", "x") is None


@pytest.mark.parametrize(
    "turn,error,dead",
    [
        (FakeTurn("crash"), "crash", True),
        (FakeTurn("hang"), "timeout", True),
        (FakeTurn("api", status=529), "api", False),
        (FakeTurn("invalid"), "invalid", False),
        (FakeTurn("usage_limit"), "usage_limit", False),
    ],
)
async def test_session_failure_kinds(turn: Any, error: str, dead: bool) -> None:
    script = FakeSessionScript([turn, ans2(("look", ""))])
    s = await fake_session_provider(script).open("S", direct2_wire_schema())
    s.interrupt_grace_s = 0.2
    try:
        r = await s.turn([{"type": "text", "text": "x"}], timeout_s=0.3)
        assert not r.ok and r.error == error and r.dead is dead, r
        if error == "api":
            assert r.api_status == 529
        if error == "timeout":
            assert script.sessions[0].interrupted == 1
        r2 = await s.turn([{"type": "text", "text": "y"}], timeout_s=1)
        assert r2.ok is (not dead) and (r2.error == "closed") is dead
    finally:
        await s.close()


async def test_session_open_failure_is_raised() -> None:
    script = FakeSessionScript([ans2(("look", ""))], fail_connect=1)
    with pytest.raises(ConnectionError):
        await fake_session_provider(script).open("S", direct2_wire_schema())


# --- the SOUND ring --------------------------------------------------------------------------------------------------


def _view(igt_s: float, subs: Any, yaw: float = 0.0, status: str = "ok") -> Any:
    from rsg.core.observation import Subtitle, SubtitleDirection

    lines = tuple(Subtitle(text=t, key=k, direction=SubtitleDirection(d), age_s=a) for t, k, d, a in subs)
    sub = SimpleNamespace(status=SimpleNamespace(value=status), known=status == "ok", value=lines if status == "ok" else None)
    fac = SimpleNamespace(known=True, value_or_none=lambda: SimpleNamespace(yaw=yaw, pitch=0.0))
    return SimpleNamespace(subtitles=sub, clock=SimpleNamespace(igt_ticks=int(igt_s * 20)), facing=fac)


def test_sound_ring_keeps_every_line_since_the_last_step() -> None:
    ring = SoundRing()
    ring.observe(_view(10.0, [("Splashing", None, "left", 0.5)], yaw=90.0))
    ring.observe(_view(11.0, [("Zombie groans", "entity.zombie.ambient", "right", 0.0)], yaw=0.0))
    ring.observe(_view(12.0, [("Splashing", None, "left", 2.0), ("Zombie groans", "entity.zombie.ambient", "right", 1.0)], yaw=0.0))  # the same lines, fading
    t = ring.text(_view(14.0, [], yaw=0.0))
    assert t.startswith('"Zombie groans" (hostile; right or behind-right: bearing 60..180; 3 s ago)'), t  # hostile first, bearing from the facing at capture
    # one line per text; the latest frame's arrow and facing win (the game redraws the arrow for the current facing)
    assert '"Splashing" (left or behind-left: bearing -180..-60; 4 s ago)' in t and t.count("Splashing") == 1
    ring.mark()
    # a line still on screen after it was sent is not sent again; a new hearing is
    ring.observe(_view(14.5, [("Splashing", None, "left", 4.4)], yaw=0.0))
    assert ring.text(_view(15.0, [])) == "nothing heard since the last step"
    ring.mark()
    ring.observe(_view(20.0, [("Splashing", None, "none", 0.0)], yaw=180.0))
    assert "ahead: bearing 120..-120" in ring.text(_view(20.0, [], yaw=180.0))


def test_sound_ring_marks_hostiles_by_text_and_reports_unavailable() -> None:
    ring = SoundRing(hostile_keys=())
    ring.observe(_view(1.0, [("Skeleton rattles", None, "both", 0.0)]))
    assert "hostile" in ring.text(_view(1.0, []))
    off = SoundRing()
    off.observe(_view(1.0, [], status="unavailable"))
    assert off.text(_view(1.0, [], status="unavailable")).startswith("unavailable")
    assert "entity.creeper.primed" in SoundRing().hostile_keys  # from rsg/core/data/alarms.yaml


# --- the clean inventory ------------------------------------------------------------------------------------------------


def test_clean_inventory_has_counts_hotbar_and_held_slot() -> None:
    from rsg.commander.packet import PacketBuilder, PacketContext
    from rsg.core.items import ItemStack, SlotReading, SlotState

    def slot(item: str | None, n: int = 1) -> Any:
        return SlotReading(state=SlotState.EMPTY) if item is None else SlotReading(state=SlotState.STACK, stack=ItemStack(item=item, count=n))

    bar = (slot("minecraft:oak_log", 3), slot("minecraft:dirt", 2)) + tuple(slot(None) for _ in range(7))
    hud = SimpleNamespace(hotbar=bar, selected_slot=2)
    counts = {("minecraft:oak_log", None): 3, ("minecraft:dirt", None): 2}
    inv = SimpleNamespace(known=True, counts=lambda: counts, pending=())
    view = SimpleNamespace(inventory=inv, hud=SimpleNamespace(known=True, value_or_none=lambda: hud), phase="overworld_kit", count=lambda item, variant=None: counts.get((item, None), 0))
    b = PacketBuilder(PacketContext(clean_inventory=True, segment_items=(("minecraft:stone_pickaxe", 1),)))
    t = b._inventory_clean(view)
    assert t.startswith("oak_log 3, dirt 2 | hotbar 1 oak_log x3, 2 dirt x2, 3-9 empty; held 3 (empty)"), t
    assert "gate stone_pickaxe" in t


# --- parser, schema, prompt ------------------------------------------------------------------------------------------


def test_v2_parser_schema_and_prompt() -> None:
    a = parse_direct2(ans2(("clear_path_to", "target=cell:e1 expect=#logs"), ("mine_at", "px:640/385"), ("scan", "views=8"), ("gather", "item=#logs count=4"), summary="s" * 3000))
    assert a.ok, a.errors
    assert [x.kind for x in a.actions] == ["v2", "v2", "v2", "skill"]
    assert a.actions[3].step is not None and a.actions[3].step.budget_s == 20.0  # gather defaults to 20 s in v2
    assert a.actions[2].args["views"] == 8 and len(a.summary or "") == 1500 and a.warnings
    assert parse_direct2(ans2(("gather", "item=#logs count=4 budget_s=90"))).actions[0].step.budget_s == 90
    bad = parse_direct2(ans2(("mine_at", "target=bearing:30")))
    assert not bad.ok and "mine_at: target=" in bad.errors[0]
    assert not parse_direct2(ans2(("clear_path_to", "target=cell:e1"))).ok  # expect is required
    assert not parse_direct2({**ans2(("look", "")), "escalate": True}).ok  # v1's escalate is gone
    sch = direct2_wire_schema()
    assert sch["properties"]["actions"]["items"]["properties"]["do"]["enum"] == list(ACTION_NAMES_V2)
    assert "tree" in direct2_wire_schema(tree=True)["required"]
    for n in V2_NAMES:
        assert f"- {n}(" in DIRECT2_SYSTEM
    assert "ONE conversation" in DIRECT2_SYSTEM and lint_direct2_prefix() == []


def test_targets_resolve_through_the_frame_geometry() -> None:
    from rsg.commander.compile import FrameGeometry
    from rsg.commander.dsl import TargetRef

    g = FrameGeometry(1280, 720, yaw=10.0, pitch=0.0, hfov_deg=90.0)
    assert resolve_target(TargetRef(kind="pixel", pixel=(640.0, 360.0)), g) == (10.0, 0.0)
    y, p = resolve_target(TargetRef(kind="cell", cell="h1"), g)
    assert y > 10.0 and p < 0.0  # right and up
    assert resolve_target(TargetRef(kind="bearing", bearing_deg=190.0), None) == (-170.0, 0.0)
    with pytest.raises(ValueError):
        resolve_target(TargetRef(kind="cell", cell="e2"), None)


def test_tool_choice_and_soft_blocks() -> None:
    from rsg.core.items import ItemStack, SlotReading, SlotState

    bar = [SlotReading(state=SlotState.STACK, stack=ItemStack(item=i, count=1)) for i in ("minecraft:wooden_pickaxe", "minecraft:stone_pickaxe", "minecraft:stone_axe")]
    assert tool_kind("minecraft:oak_log") == "axe" and tool_kind("minecraft:stone") == "pickaxe" and tool_kind("minecraft:sand") == "shovel" and tool_kind("minecraft:oak_leaves") is None
    # a nether-brick fence is a pickaxe block, a wooden fence an axe one (live 2026-10-26 i2 held an axe on a fortress fence)
    assert tool_kind("minecraft:nether_brick_fence") == "pickaxe" and tool_kind("minecraft:oak_fence") == "axe" and tool_kind("minecraft:crimson_fence") == "axe"
    assert best_tool(bar, "minecraft:cobblestone") == "minecraft:stone_pickaxe" and best_tool(bar, "minecraft:birch_log") == "minecraft:stone_axe"
    assert best_tool(bar, "minecraft:dirt") is None
    assert is_soft("minecraft:spruce_leaves") and is_soft("minecraft:grass_block") and not is_soft("minecraft:oak_log") and not is_soft("minecraft:stone")


# --- the block actions on the SimBody ---------------------------------------------------------------------------------


async def _harness(world: Any) -> tuple[Any, Any]:
    from rsg.bodies.sim import SimHarness
    from rsg.core.ruleset import TimingTier
    from rsg.core.skill import SkillRegistry
    from rsg.knowledge.facts import load_fact_base
    from rsg.motor import register_motor_skills

    h = await SimHarness.create(world, tier=TimingTier.PAUSE)
    h.facts = load_fact_base()
    reg = SkillRegistry()
    register_motor_skills(reg)
    assert install_direct2_skills(reg) == ["direct.block", "direct.scan", "direct.pie_scan"] and install_direct2_skills(reg) == []
    return h, reg


def _name(w: Any, x: int, y: int, z: int) -> str:
    return w.block_name(w.player.dim, x, y, z)


async def test_mine_at_breaks_the_leaves_in_front_of_the_trunk_then_the_log() -> None:
    from rsg.bodies.sim.testkit import flat_world, give, set_block
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=1)
    give(w, ("minecraft:stone_axe", 1))
    for y in range(70, 75):
        set_block(w, 0, y, 3, "minecraft:oak_log")
    set_block(w, 0, 71, 2, "minecraft:oak_leaves")  # leaves at eye height between the player and the trunk
    h, reg = await _harness(w)
    out = await h.run_skill(reg.get("direct.block"), {"mode": "mine", "yaw": 0.0, "pitch": 0.0, "expect": "#logs"})
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert _name(w, 0, 71, 2) == "minecraft:air" and _name(w, 0, 71, 3) == "minecraft:air" and _name(w, 0, 70, 3) == "minecraft:oak_log"
    assert "broke oak_leaves at 0 71 2, oak_log at 0 71 3 (stone_axe)" in out.detail
    # a hard block that is not the expected one is refused, not broken
    set_block(w, 0, 71, 2, "minecraft:stone")
    out = await h.run_skill(reg.get("direct.block"), {"mode": "mine", "yaw": 0.0, "pitch": 0.0, "expect": "#logs"})
    assert out.status is OutcomeStatus.FAILED and out.reason == "direct.target_mismatch" and _name(w, 0, 71, 2) == "minecraft:stone"


async def test_mine_at_a_pixel_of_the_frame_hits_the_block_it_shows() -> None:
    """The model names a pixel; the planner turns it into a facing with the frame geometry; the skill mines the
    block under that ray (here the log one block up and to the right, not the one straight ahead)."""
    from rsg.bodies.sim.testkit import flat_world, set_block
    from rsg.commander.compile import FrameGeometry
    from rsg.commander.dsl import TargetRef
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=3)
    set_block(w, 0, 71, 3, "minecraft:stone")
    set_block(w, -1, 72, 3, "minecraft:birch_log")  # up-left on screen? yaw 0 = south (+Z); +X is to the player's left
    g = FrameGeometry(1280, 720, yaw=0.0, pitch=0.0, hfov_deg=100.0)
    eye = (0.5, 70.0 + 1.62, 0.5)
    tx, ty, tz = -0.5, 72.5, 3.0  # the log's near face centre
    yaw_t = math.degrees(math.atan2(-(tx - eye[0]), tz - eye[2]))
    pitch_t = -math.degrees(math.atan2(ty - eye[1], math.hypot(tx - eye[0], tz - eye[2])))
    fx = (g.width / 2) / math.tan(math.radians(g.hfov_deg) / 2)
    u = g.width / 2 + fx * math.tan(math.radians(yaw_t - g.yaw))
    v = g.height / 2 + fx * math.tan(math.radians(pitch_t)) / math.cos(math.radians(yaw_t - g.yaw))
    yaw, pitch = resolve_target(TargetRef(kind="pixel", pixel=(u, v)), g)
    assert yaw == pytest.approx(yaw_t, abs=0.05) and pitch == pytest.approx(pitch_t, abs=0.05)
    h, reg = await _harness(w)
    out = await h.run_skill(reg.get("direct.block"), {"mode": "mine", "yaw": yaw, "pitch": pitch, "expect": "minecraft:birch_log"})
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert _name(w, -1, 72, 3) == "minecraft:air" and _name(w, 0, 71, 3) == "minecraft:stone"


async def test_mine_at_out_of_reach_says_clear_path_to() -> None:
    from rsg.bodies.sim.testkit import flat_world, set_block
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=1)
    set_block(w, 0, 71, 9, "minecraft:oak_log")
    h, reg = await _harness(w)
    out = await h.run_skill(reg.get("direct.block"), {"mode": "mine", "yaw": 0.0, "pitch": 0.0, "expect": "#logs"})
    assert out.status is OutcomeStatus.FAILED and out.reason == "direct.out_of_reach" and "clear_path_to" in out.detail


async def test_clear_path_to_walks_and_breaks_leaves_until_the_trunk_is_in_reach() -> None:
    from rsg.bodies.sim.testkit import flat_world, set_block
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=2)
    for y in range(70, 75):
        set_block(w, 0, y, 9, "minecraft:birch_log")
    set_block(w, 0, 71, 5, "minecraft:birch_leaves")
    h, reg = await _harness(w)
    out = await h.run_skill(reg.get("direct.block"), {"mode": "clear", "yaw": 0.0, "pitch": 0.0, "expect": "#logs"})
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert _name(w, 0, 71, 5) == "minecraft:air" and "in reach" in out.detail and "step(s) walked" in out.detail
    assert 3.0 < w.player.z < 9.0
    # then mine_at straight ahead gets the log
    out = await h.run_skill(reg.get("direct.block"), {"mode": "mine", "yaw": 0.0, "pitch": 0.0, "expect": "#logs"})
    assert out.status is OutcomeStatus.SUCCEEDED and _name(w, 0, 71, 9) == "minecraft:air"


async def test_clear_path_to_stops_at_a_hard_block() -> None:
    from rsg.bodies.sim.testkit import fill, flat_world, set_block
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=2)
    fill(w, -2, 70, 3, 2, 72, 3, "minecraft:stone")
    set_block(w, 0, 71, 8, "minecraft:oak_log")
    h, reg = await _harness(w)
    out = await h.run_skill(reg.get("direct.block"), {"mode": "clear", "yaw": 0.0, "pitch": 0.0, "expect": "#logs"})
    assert out.status is OutcomeStatus.FAILED and out.reason == "direct.hard_block" and _name(w, 0, 71, 3) == "minecraft:stone"


async def test_scan_turns_round_and_restores_the_facing() -> None:
    from rsg.bodies.sim.testkit import flat_world
    from rsg.commander.direct2_skill import SCAN_EXTRAS_KEY, ScanBuffer
    from rsg.core.outcome import OutcomeStatus

    w = flat_world(seed=1)
    h, reg = await _harness(w)
    buf = ScanBuffer()
    h.extras[SCAN_EXTRAS_KEY] = buf
    out = await h.run_skill(reg.get("direct.scan"), {"views": 4})
    assert out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.UNVERIFIED), out
    assert "4/4 views" in out.detail and "by instant_sweep" in out.detail  # rsg.motor.sweep.instant_sweep (motor-fixes 2026-10-07); closed-loop looks on the SimBody (no quick-view port)
    assert [round(v.yaw) % 360 for v in buf.views] == [0, 90, 180, 270]
    assert w.player.yaw == pytest.approx(0.0, abs=1.0)


# --- the planner end to end on the SimBody ---------------------------------------------------------------------------


@pytest.fixture
def frames(monkeypatch: pytest.MonkeyPatch) -> None:
    """The SimBody renders no pixels: give the v2 planner a synthetic 1280x720 frame (image 0, thumbnails)."""
    import numpy as np

    from rsg.commander import direct2 as mod

    rng = np.random.default_rng(0)
    px = rng.integers(0, 255, size=(720, 1280, 3), dtype=np.uint8)
    orig = mod.Direct2Planner.__init__

    def init(self: Any, *a: Any, **k: Any) -> None:
        orig(self, *a, **k)
        self.builder.ctx.frame = lambda: (px, 0.0)

    monkeypatch.setattr(mod.Direct2Planner, "__init__", init)


@pytest.fixture(scope="module")
def kb():
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


def cfg2(**d2: Any) -> CommanderConfig:
    return CommanderConfig(provider="scripted", granularity="direct2", direct2={"api_retry_delay_s": 0.0, **d2})


def v1_answer() -> dict[str, Any]:
    return {"observation": "v1", "plan": "v1", "actions": [{"do": "wait_ticks", "args": "ticks=2", "why": "t"}], "notes": None, "escalate": False}


def clients2(script: FakeSessionScript, v1: Any = None) -> dict[str, Any]:
    v1 = v1 or ScriptedCommander([v1_answer()])
    return {"direct2": fake_session_provider(script), "commander": v1, "escalation": v1, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}


async def run2(kb: Any, c: CommanderConfig, cl: dict[str, Any], steps: int, **kw: Any) -> Any:
    from rsg.commander.simrun import run_sim_commander

    s, k = kb
    return await run_sim_commander(1, c, cl, settings=s, knowledge=k, max_steps=steps, wall_timeout_s=120, **kw)


def lines(r: Any, tag: str | None = None) -> list[str]:
    return [e.text for e in r.events if isinstance(e, CommanderLine) and (tag is None or e.tag == tag)]


def test_direct2_config_turns_on_the_inputs() -> None:
    c = direct2_config(CommanderConfig(granularity="direct2"))
    assert c.granularity == "direct2" and c.progression_context and not c.objective_tree and c.sound_block and c.clean_inventory
    assert c.glance is None and c.max_calls("direct2") == c.direct2.calls_per_attempt
    t = direct2_config(CommanderConfig(granularity="direct2", direct2={"context": "tree"}))
    assert t.objective_tree
    from rsg.commander.config import load_config

    assert load_config(path=Path("/nonexistent"), env={"RSG__COMMANDER__GRANULARITY": "direct2"}).granularity == "direct2"


async def test_one_conversation_runs_steps_with_deltas_effects_and_frames(kb: Any, tmp_path: Path, frames: None) -> None:
    script = FakeSessionScript([
        ans2(("look", "dyaw=40"), ("move", "keys=forward ticks=20")),
        ans2(("scan", "views=4")),
        ans2(("wait_ticks", "ticks=3"), notes="pinned: spawn 0 70 0"),
        ans2(("wait_ticks", "ticks=3")),
    ])
    r = await run2(kb, cfg2(), clients2(script), 14, out_dir=tmp_path)
    s = r.summary
    assert s["granularity"] == "direct2"
    d2 = s["direct2"]
    assert d2["chapters"] == 1 and d2["restarts"] == 0 and d2["infra"] is None and d2["step_turns"] >= 4
    assert len(script.sessions) == 1  # every step went to the same conversation
    turns = script.sessions[0].turns
    t1, t2, t3 = (content_text(t) for t in turns[:3])
    assert "CURRENT PACKET (full)" in t1 and "## PHASE_CARD" in t1 and "## NEXT" in t1 and "SOUND:" in t1  # progression context and sound on
    assert "EFFECTS: (first step)" in t1
    assert "PACKET (changed blocks)" in t2 and "unchanged since your last step:" in t2 and "## PHASE_CARD" not in t2
    assert "look dyaw=40" in t2 and "moved" in t2  # EFFECTS: what the last actions changed, measured by code
    assert "previous frame" in t2  # the batch moved: the earlier frame goes as a thumbnail
    assert "scan" in t3 and "4/4 views" in t3
    assert all(content_images(t) >= 1 for t in turns)  # image 0 every step
    assert "## INVENTORY" in t1 and "hotbar" in t1.split("## INVENTORY", 1)[1].split("##", 1)[0]  # the clean inventory
    assert s["arbiter_tiers"].get("commander", 0) >= 4
    acts = s["direct"]["actions"]
    assert acts.get("scan") == 1 and acts.get("move") == 1
    # the call log: one folder per turn with the frame, and the session fields in commander.jsonl
    rows = [json.loads(x) for x in (tmp_path / "commander.jsonl").read_text().splitlines()]
    calls = [x for x in rows if x["kind"] == "call" and x["role"] == "direct2"]
    assert calls and calls[0]["chapter"] == 1 and calls[1]["session_turn"] == 2 and calls[1]["cache_read"] > 0
    assert (tmp_path / "commander" / "calls" / "001" / "image_0.jpg").exists()
    req = json.loads((tmp_path / "commander" / "calls" / "002" / "request.json").read_text())
    assert req["chapter"] == 1 and req["session_turn"] == 2 and not req["seed"]
    assert any(x["kind"] == "direct2_decision" and x["reasoning"] == "r" for x in rows)


async def test_chapter_rotation_asks_for_a_summary_and_seeds_the_next_session(kb: Any, frames: None) -> None:
    def answer(script: Any, sess: Any, content: list[dict[str, Any]]) -> dict[str, Any]:
        t = content_text(content)
        if "SUMMARY REQUEST" in t:
            return ans2(("wait_ticks", "ticks=2"), summary=f"CHAPTER-SUMMARY-{len(script.sessions)}: logs at 3 70 4")
        return ans2(("look", "dyaw=35"))

    script = FakeSessionScript([answer])
    r = await run2(kb, cfg2(chapter_steps=3, keep_steps=2), clients2(script), 22)
    d2 = r.summary["direct2"]
    assert d2["chapters"] >= 2 and d2["summary_turns"] >= 1 and d2["seed_turns"] >= 1, d2
    first, second = script.sessions[0], script.sessions[1]
    assert len(first.turns) == 3 and "SUMMARY REQUEST" in content_text(first.turns[2])
    seed = content_text(second.turns[0])
    assert seed.startswith("SEED") and "CHAPTER-SUMMARY-1: logs at 3 70 4" in seed and "THE LAST 2 STEPS" in seed
    assert "CURRENT PACKET (full)" in seed and "## PHASE_CARD" in seed
    assert content_images(second.turns[0]) == 3  # 2 step thumbnails + image 0
    assert first.disconnected
    assert any("chapter 1 closed" in x for x in lines(r, "SESSION"))


async def test_compaction_forces_a_rotation(kb: Any) -> None:
    script = FakeSessionScript([FakeTurn("compact", answer=ans2(("look", "dyaw=5"))), ans2(("look", "dyaw=5"))])
    r = await run2(kb, cfg2(), clients2(script), 8)
    assert r.summary["direct2"]["compactions"] == 1 and len(script.sessions) >= 2
    assert content_text(script.sessions[1].turns[0]).startswith("SEED")


async def test_a_crashed_session_is_reseeded_and_the_step_reasked(kb: Any) -> None:
    script = FakeSessionScript([ans2(("look", "dyaw=5")), FakeTurn("crash"), ans2(("look", "dyaw=-5")), ans2(("wait_ticks", "ticks=2"))])
    r = await run2(kb, cfg2(), clients2(script), 10)
    d2 = r.summary["direct2"]
    assert d2["restarts"] == 1 and d2["restart_reasons"] == {"crash": 1} and d2["infra"] is None
    assert len(script.sessions) == 2
    reseed = content_text(script.sessions[1].turns[0])
    assert reseed.startswith("SEED") and "no summary yet" in reseed and "THE LAST 1 STEPS" in reseed
    assert "STEP 2 " in reseed  # the same step, asked again
    assert not any("coded_once" in k for k in r.summary["arbiter_tiers"]), r.summary["arbiter_tiers"]  # no coded pick for the crash


async def test_api_errors_retry_once_then_reseed_and_hangs_time_out(kb: Any) -> None:
    script = FakeSessionScript([ans2(("look", "dyaw=5")), FakeTurn("api", status=529), FakeTurn("api", status=529), FakeTurn("hang"), ans2(("look", "dyaw=5"))])
    r = await run2(kb, cfg2(step_timeout_s=6.0), clients2(script), 10)
    d2 = r.summary["direct2"]
    assert d2["api_retries"] >= 1 and d2["restart_reasons"].get("api") == 1 and d2["restart_reasons"].get("timeout") == 1, d2
    assert len(script.sessions) == 3


async def test_too_many_restarts_fall_back_to_v1_direct(kb: Any) -> None:
    v1 = ScriptedCommander([v1_answer()])
    script = FakeSessionScript([ans2(("look", "dyaw=5")), FakeTurn("crash")])
    r = await run2(kb, cfg2(max_restarts=2), clients2(script, v1), 12)
    d2 = r.summary["direct2"]
    assert d2["infra"] == "session" and d2["restarts"] == 3 and d2["v1_fallback_at"] == 2, d2
    assert v1.calls >= 1 and "escalate" in v1.requests[0].output_schema["properties"]  # the v1 stateless call, v1 schema
    assert any("infra:session" in x for x in lines(r, "FALLBACK"))


async def test_invalid_answer_gets_one_repair_turn_in_the_same_session(kb: Any) -> None:
    script = FakeSessionScript([ans2(("move", "keys=forward,back ticks=5")), ans2(("look", "dyaw=5")), ans2(("wait_ticks", "ticks=2"))])
    r = await run2(kb, cfg2(), clients2(script), 8)
    assert r.summary["direct2"]["repair_turns"] == 1 and len(script.sessions) == 1
    rep = content_text(script.sessions[0].turns[1])
    assert rep.startswith("REPAIR") and "opposite" in rep


async def test_no_session_provider_means_v1_direct(kb: Any) -> None:
    v1 = ScriptedCommander([v1_answer()])
    cl = {"commander": v1, "escalation": v1, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    r = await run2(kb, cfg2(), cl, 6)
    assert r.summary["direct2"]["infra"] == "session" and v1.calls >= 1


# --- flags off: nothing else changes -----------------------------------------------------------------------------------


async def test_flags_off_leave_the_commander_and_v1_direct_unchanged(kb: Any) -> None:
    from rsg.commander.direct_actions import DIRECT_SYSTEM

    step = ScriptedCommander([v1_answer()])
    cl = {"commander": step, "escalation": step, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    r = await run2(kb, CommanderConfig(provider="scripted", granularity="step"), cl, 6)
    req = step.requests[0]
    names = [b.name for b in req.blocks]
    assert "SOUND" not in names and req.system == DIRECT_SYSTEM and "reasoning" not in req.output_schema["properties"]
    inv = next(b.text for b in req.blocks if b.name == "INVENTORY")
    assert "hotbar" not in inv
    offered = next(b.text for b in req.blocks if b.name == "SURROUNDINGS")
    assert "direct.block" not in offered and "direct.scan" not in offered
    assert "direct2" not in r.summary


async def test_scripted_end_to_end_tree_loop_on_the_sim(kb: Any, frames: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The v2 tree loop through the whole stack: clear_path_to a trunk behind leaves, mine_at the log under the
    crosshair; the next turn's EFFECTS reports the blocks broken."""
    import rsg.bodies.sim as sim
    from rsg.bodies.sim.testkit import fill, set_block

    placed: dict[str, Any] = {}
    orig = sim.build_scenario

    def build(name: str, seed: int = 0, **kw: Any) -> Any:
        w = orig(name, seed, **kw)
        p = w.player
        x0, fy, z0 = math.floor(p.x), math.floor(p.y) - 1, math.floor(p.z)
        fill(w, x0 - 2, fy, z0 - 1, x0 + 2, fy, z0 + 8, "minecraft:grass_block")
        fill(w, x0 - 2, fy + 1, z0 - 1, x0 + 2, fy + 6, z0 + 8, "minecraft:air")
        for y in range(fy + 1, fy + 6):
            set_block(w, x0, y, z0 + 6, "minecraft:oak_log")
        set_block(w, x0, fy + 2, z0 + 3, "minecraft:oak_leaves")
        p.x, p.z, p.y, p.yaw, p.pitch = x0 + 0.5, z0 + 0.5, float(fy + 1), 0.0, 0.0
        placed.update(w=w, x=x0, fy=fy, z=z0)
        return w

    monkeypatch.setattr(sim, "build_scenario", build)
    script = FakeSessionScript([
        ans2(("clear_path_to", "target=bearing:0 expect=#logs")),
        ans2(("mine_at", "target=px:640/360 expect=#logs")),
        ans2(("wait_ticks", "ticks=2")),
    ])
    r = await run2(kb, cfg2(), clients2(script), 10)
    w, x0, fy, z0 = placed["w"], placed["x"], placed["fy"], placed["z"]
    assert _name(w, x0, fy + 2, z0 + 3) == "minecraft:air", lines(r, "ACT")  # the leaves in the way
    assert _name(w, x0, fy + 2, z0 + 6) == "minecraft:air", lines(r, "ACT")  # the log at eye height
    turns = [content_text(t) for t in script.sessions[0].turns]
    assert "broke oak_leaves" in turns[1] and "in reach" in turns[1]
    assert "mine_at" in turns[2] and "broke oak_log" in turns[2]
    assert r.summary["direct"]["results_by_kind"]["v2"].get("OK") == 2


async def test_one_answer_clears_then_mines_the_crosshair_then_the_next_log_up(kb: Any, frames: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-10-07 [direct2-replay]: px / cell targets resolve against image 0 when the answer arrives, so the taught
    'clear_path_to X; mine_at px:<centre>' re-aimed at the OLD centre after the walk. target=crosshair keeps the facing
    the earlier actions left: one answer clears the leaves and mines the log, the next looks up and mines again."""
    import rsg.bodies.sim as sim
    from rsg.bodies.sim.testkit import fill, set_block

    placed: dict[str, Any] = {}
    orig = sim.build_scenario

    def build(name: str, seed: int = 0, **kw: Any) -> Any:
        w = orig(name, seed, **kw)
        p = w.player
        x0, fy, z0 = math.floor(p.x), math.floor(p.y) - 1, math.floor(p.z)
        fill(w, x0 - 2, fy, z0 - 1, x0 + 2, fy, z0 + 8, "minecraft:grass_block")
        fill(w, x0 - 2, fy + 1, z0 - 1, x0 + 2, fy + 8, z0 + 8, "minecraft:air")
        for y in range(fy + 1, fy + 8):
            set_block(w, x0, y, z0 + 6, "minecraft:oak_log")
        set_block(w, x0, fy + 2, z0 + 3, "minecraft:oak_leaves")
        p.x, p.z, p.y, p.yaw, p.pitch = x0 + 0.5, z0 + 0.5, float(fy + 1), 0.0, 0.0
        placed.update(w=w, x=x0, fy=fy, z=z0)
        return w

    monkeypatch.setattr(sim, "build_scenario", build)
    script = FakeSessionScript([
        ans2(("clear_path_to", "target=bearing:0 expect=#logs"), ("mine_at", "target=crosshair expect=#logs")),
        ans2(("look", "dpitch=-25"), ("mine_at", "target=crosshair expect=#logs")),
        ans2(("wait_ticks", "ticks=2")),
    ])
    r = await run2(kb, cfg2(), clients2(script), 10)
    w, x0, fy, z0 = placed["w"], placed["x"], placed["fy"], placed["z"]
    assert _name(w, x0, fy + 2, z0 + 3) == "minecraft:air", lines(r, "ACT")  # the leaves in the way
    assert _name(w, x0, fy + 2, z0 + 6) == "minecraft:air", lines(r, "ACT")  # the log, in the same answer
    assert any(_name(w, x0, y, z0 + 6) == "minecraft:air" for y in range(fy + 3, fy + 7)), lines(r, "ACT")  # the next log up
    turns = [content_text(t) for t in script.sessions[0].turns]
    assert "broke oak_leaves" in turns[1] and "mined oak_log" in turns[1]
    assert r.summary["direct"]["results_by_kind"]["v2"].get("OK") == 3


async def test_director_runs_a_direct2_attempt_and_records_it(tmp_path: Path) -> None:
    """``--arbiter direct2`` offline through the live director (PixelBody over a fake client: real frames)."""
    from tests.live.test_segment_harness import _igt_runs, _run_director, _spec

    async def script_fn(world: Any, server: Any) -> None:
        igt = asyncio.create_task(_igt_runs(world, server))
        try:
            await asyncio.sleep(30)
        finally:
            igt.cancel()

    script = FakeSessionScript([ans2(("look", "dyaw=10"), ("wait_ticks", "ticks=4"))])
    cl = clients2(script)
    attempt, _director, holder = await _run_director(tmp_path, _spec(wall_budget_s=12.0), script=script_fn, arbiter="direct2", commander={"provider": "scripted"}, commander_clients=cl)
    assert attempt["arbiter"] == "direct2" and attempt["directives"]["submitted"] == 0
    cmd = attempt["commander"]
    assert cmd["granularity"] == "direct2" and cmd["direct2"]["step_turns"] >= 1 and cmd["infra"] is None, cmd.get("direct2")
    md = (Path(attempt["evidence_dir"]) / "decisions.md").read_text()
    assert "DECIDE #1" in md and "SESSION" in md
    turns = script.all_turns
    assert turns and all(content_images(t) >= 1 for t in turns)  # the frame goes with every step
    assert all(s.disconnected for s in script.sessions)  # the session process ends with the attempt
    assert not holder["client"].keys_down


async def test_four_primitives_split_into_two_prim_calls(kb: Any) -> None:
    script = FakeSessionScript([ans2(("look", "dyaw=5"), ("look", "dyaw=5"), ("look", "dyaw=5"), ("look", "dyaw=5")), ans2(("wait_ticks", "ticks=2"))])
    r = await run2(kb, cfg2(), clients2(script), 8)
    steps = [x for x in lines(r, "STEP") if x.startswith("#1 ")]
    assert len(steps) == 2 and steps[0].count("look") == 3 and steps[1].count("look") == 1, steps
    assert r.summary["direct"]["actions"].get("look") == 4


# --- 2026-10-07 [direct2] adversarial review ----------------------------------------------------------------------------


def test_sound_bearings_follow_the_vanilla_front_cone() -> None:
    # no arrow = inside the front cone (about +-60 degrees), never "behind"; an arrow covers the side AND behind
    assert SoundRing.bearing("none", 0.0) == "ahead: bearing -60..60"
    assert SoundRing.bearing("left", 0.0) == "left or behind-left: bearing -180..-60"
    assert SoundRing.bearing("right", 90.0) == "right or behind-right: bearing 150..-90"
    assert SoundRing.bearing("both", 0.0) == "direction unclear"


@pytest.mark.parametrize(
    "turn,error,status",
    [
        (FakeTurn("api", status=None, assistant_error="authentication_failed", text="Invalid API key"), "api", 401),
        (FakeTurn("api", status=None, text="Claude AI usage limit reached|1760000000"), "usage_limit", 429),
        (FakeTurn("api", status=None, assistant_error="rate_limit", text="5-hour limit reached"), "usage_limit", 429),
        (FakeTurn("api", status=None, assistant_error="invalid_request", text="image too large"), "api", 400),
    ],
)
async def test_session_classifies_errors_the_cli_reports_without_a_status(turn: Any, error: str, status: int) -> None:
    script = FakeSessionScript([turn])
    s = await fake_session_provider(script).open("S", direct2_wire_schema())
    try:
        r = await s.turn([{"type": "text", "text": "x"}], timeout_s=1)
        assert r.error == error and r.api_status == status, r
    finally:
        await s.close()


async def test_auth_error_goes_to_v1_without_spending_restarts(kb: Any) -> None:
    v1 = ScriptedCommander([v1_answer()])
    script = FakeSessionScript([ans2(("look", "dyaw=5")), FakeTurn("api", status=401)])
    r = await run2(kb, cfg2(), clients2(script, v1), 8)
    d2 = r.summary["direct2"]
    assert d2["infra"] == "session" and d2["restarts"] == 0 and len(script.sessions) == 1 and v1.calls >= 1, d2


async def test_rejected_request_reseeds_lean_without_thumbnails(kb: Any, frames: None) -> None:
    script = FakeSessionScript([ans2(("look", "dyaw=40"), ("move", "keys=forward ticks=20")), ans2(("look", "dyaw=40")), FakeTurn("api", status=413), ans2(("look", "dyaw=5"))])
    r = await run2(kb, cfg2(), clients2(script), 10)
    d2 = r.summary["direct2"]
    assert d2["restart_reasons"].get("api") == 1 and d2["lean_seeds"] == 1 and d2["api_retries"] == 0 and d2["infra"] is None, d2
    seed = script.sessions[1].turns[0]
    assert content_text(seed).startswith("SEED") and "thumbnails left out" in content_text(seed)
    assert content_images(seed) == 1  # image 0 only


async def test_a_persistent_429_is_the_usage_limit_not_a_restart_loop(kb: Any) -> None:
    script = FakeSessionScript([ans2(("look", "dyaw=5")), FakeTurn("api", status=429)])
    r = await run2(kb, cfg2(), clients2(script), 8)
    d2 = r.summary["direct2"]
    assert d2["api_retries"] == 1 and d2["restarts"] == 0 and len(script.sessions) == 1, d2
    assert any("infra:usage_limit" in x for x in lines(r, "FALLBACK"))


async def test_cli_invalid_output_gets_a_repair_turn_not_a_coded_pick(kb: Any) -> None:
    script = FakeSessionScript([FakeTurn("invalid"), ans2(("look", "dyaw=5"))])
    r = await run2(kb, cfg2(), clients2(script), 6)
    d2 = r.summary["direct2"]
    assert d2["repair_turns"] == 1 and d2["restarts"] == 0 and len(script.sessions) == 1, d2
    assert content_text(script.sessions[0].turns[1]).startswith("REPAIR")


async def test_restarts_are_counted_in_a_window_not_for_the_whole_attempt(kb: Any) -> None:
    ok = ans2(("look", "dyaw=5"))
    script = FakeSessionScript([ok, FakeTurn("crash"), ok, ok, ok, ok, FakeTurn("crash"), ok])
    r = await run2(kb, cfg2(max_restarts=1, restart_window_steps=2), clients2(script), 24)
    d2 = r.summary["direct2"]
    assert d2["restarts"] == 2 and d2["infra"] is None, d2  # a lifetime count (2 > 1) would have ended v2


async def test_asks_without_an_answer_wait_longer_each_time_until_one_answers(kb: Any) -> None:
    """Live 2026-10-24: the Codex bridge tunnel went down; lean control stays on v2 once its restarts are spent, and
    each re-ask failed at once: 577 asks in a few seconds. Now each miss doubles a wait, capped; an answer resets it."""
    ok = ans2(("look", "dyaw=5"))
    script = FakeSessionScript([ok, FakeTurn("crash"), FakeTurn("crash"), FakeTurn("crash"), ok])
    r = await run2(kb, cfg2(lean=True, max_restarts=0, no_answer_wait_s=0.01, no_answer_wait_max_s=0.03), clients2(script), 24)
    waits = [x for x in lines(r, "SESSION") if "without an answer" in x]
    assert [w.split("waiting ")[1].split("s ")[0] for w in waits] == ["0.01", "0.02", "0.03"], waits
    assert waits[0].startswith("1 asks in a row") and waits[2].startswith("3 asks in a row")  # then an answer: no more waits
    assert r.summary["direct2"]["infra"] is None  # lean: still Direct v2


async def test_a_seed_turn_gets_a_longer_timeout(kb: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Live 2026-10-25 (GPT-6.1-Sol high): seed turns timed out at the step timeout, and each timeout opened the next
    session with another seed turn."""
    from rsg.commander.direct2 import SEED_TIMEOUT_FACTOR
    from rsg.llm.claude_session import SessionActor

    seen: list[float] = []
    real = SessionActor.turn

    async def turn(self: Any, content: Any, timeout_s: float) -> Any:
        seen.append(timeout_s)
        return await real(self, content, timeout_s)

    monkeypatch.setattr(SessionActor, "turn", turn)
    ok = ans2(("look", "dyaw=5"))
    script = FakeSessionScript([ok, FakeTurn("crash"), ok])
    await run2(kb, cfg2(step_timeout_s=50.0), clients2(script), 6)
    assert seen[:3] == [50.0, 50.0, 50.0 * SEED_TIMEOUT_FACTOR], seen  # two ordinary turns (the 2nd crashes), then the seed


async def test_unrequested_summaries_are_ignored_and_images_rotate_the_chapter(kb: Any, frames: None) -> None:
    def answer(script: Any, sess: Any, content: list[dict[str, Any]]) -> dict[str, Any]:
        if "SUMMARY REQUEST" in content_text(content):
            return ans2(("wait_ticks", "ticks=2"), summary="REAL-SUMMARY")
        return ans2(("look", "dyaw=5"), summary="NOT-ASKED")

    script = FakeSessionScript([answer])
    r = await run2(kb, cfg2(chapter_images=22, max_images=9), clients2(script), 20)  # summary once 4 images are in
    d2 = r.summary["direct2"]
    assert d2["chapters"] >= 2 and d2["ignored_summaries"] >= 1, d2
    first = script.sessions[0]
    assert len(first.turns) <= 6 and sum(content_images(t) for t in first.turns) <= 22  # the cap held, well before chapter_steps
    seed = content_text(script.sessions[1].turns[0])
    assert "REAL-SUMMARY" in seed and "NOT-ASKED" not in seed


async def test_a_gather_cut_by_its_budget_can_be_reasked_with_more_budget(kb: Any) -> None:
    """2026-10-08 [early-fixes] (docs/STUDY_EARLY_GAME_EVAL.md 'Why Direct v2 @ guarded fails without R3'): a gather
    cut by its budget twice, re-asked with a larger budget_s, was refused by the failure index ('failed 2x ... and
    nothing relevant changed'). A larger budget after a timeout is a different attempt: the third gather runs."""
    script = FakeSessionScript([
        ans2(("gather", "item=#logs count=64 budget_s=1")),
        ans2(("gather", "item=#logs count=64 budget_s=1")),
        ans2(("gather", "item=#logs count=64 budget_s=2")),
        ans2(("wait_ticks", "ticks=2")),
    ])
    r = await run2(kb, cfg2(), clients2(script), 6)
    turns = [content_text(t) for t in script.sessions[0].turns]
    assert "timeout x2" in turns[2]  # two timeouts at 1 s are on the index when the 2 s re-ask is checked
    assert not any("avoid: overworld.gather" in t for t in turns), [t for t in turns if "avoid:" in t][:1]
    assert r.summary["direct"]["actions"].get("gather") == 3, lines(r, "ACT")


def test_the_arrival_pie_scan_is_held_while_a_ghast_is_heard_and_runs_once_none_is():
    """Live 2026-10-28 EC2 i1: restored beside a lava lake with a ghast shooting, the automatic arrival pie_scan stood the
    player still for 4.5 s of game time and a fireball hit it (20 -> 14)."""
    from types import SimpleNamespace

    from rsg.commander.direct2 import Direct2Planner
    from rsg.core.observation import Subtitle, SubtitleDirection

    ghast = Subtitle(text="Ghast shoots", key="subtitles.entity.ghast.shoot", direction=SubtitleDirection.LEFT)
    heard: list = [ghast]
    nether = SimpleNamespace(value_or_none=lambda: SimpleNamespace(value="minecraft:the_nether"))
    view = SimpleNamespace(dimension=nether, subtitles=SimpleNamespace(known=True, value=heard))
    lines: list[tuple[str, str]] = []
    p = SimpleNamespace(d2=SimpleNamespace(auto_pie_scan=True), decisions=1, replan=None, view=lambda: view, _pie_armed=True,
                        _pie_held=None, queue=[], geom=None, line=lambda tag, text: lines.append((tag, text)), _v2_item=lambda a, g, v: a)
    assert Direct2Planner._auto_pie_scan(p) is False and Direct2Planner._auto_pie_scan(p) is False
    assert p._pie_armed and p.queue == [] and len(lines) == 1 and "held" in lines[0][1] and "Ghast shoots (left)" in lines[0][1]
    heard.clear()
    assert Direct2Planner._auto_pie_scan(p) is True
    assert not p._pie_armed and len(p.queue) == 1 and "pie_scan" in str(p.queue[0])

    enderman = Subtitle(text="Enderman vwoops", key="subtitles.entity.enderman.ambient", direction=SubtitleDirection.RIGHT)
    heard.append(enderman)
    p._pie_armed, p.queue = True, []
    assert Direct2Planner._auto_pie_scan(p) is False and p._pie_armed and "Enderman vwoops (right)" in lines[-1][1]


def test_a_continue_start_does_not_arm_the_arrival_pie_scan():
    """Live 2026-10-28/29 EC2 i1: twice a restart already in the Nether ran the start scan in the open (a ghast hit, then an
    enderman's eyes and a death); a CONTINUE start (direct2.auto_pie_scan_at_start False) scans only on real arrivals."""
    from rsg.commander.config import CommanderConfig

    from tests.commander.test_study_r3_guards import _planner

    on = _planner(CommanderConfig(provider="scripted", granularity="direct2"))
    off = _planner(CommanderConfig.model_validate({"provider": "scripted", "granularity": "direct2", "direct2": {"auto_pie_scan_at_start": False}}))
    assert on._pie_armed is True and off._pie_armed is False
