"""2026-10-09 [portal-pure] live: how Direct v2 presents the portal skills and their outcomes at a found lava pool.

Live S2_portal attempts (pure arm) left a pool they had found, or died at one, after text that said so:

* 105710 (Opus): after ONE build_portal ``portal.no_site`` the MEMORY block read ``AVOID portal.prepare_pool at -:
  no_site x1``; the skill's advice ("goto flat ground 8-12 b from the pool on another side, then build_portal") was cut
  off the EFFECTS line at 200 characters; the spatial loop advisory (build_portal's own site search had walked 57 blocks
  round the pool) said "options: go somewhere new (MAP frontier) | change the target"; the TREE node went STUCK after
  "4 tries" (a goto, the build_portal, a scan, a find_lava). The model: "Both build_portal and prepare_pool are on the
  AVOID list here ... I'll take the stuck advisory's suggestion and look for a cleaner lava pool elsewhere".
* 111915 (Fable): build_portal from the pool's other side, 11 b away, got the CHECK "failed 2x ... and nothing relevant
  changed; choose a different step or target"; the TREE's how-line had no step for no_site / timeout.
* 114939 (Opus, died): lava pops heard, F3 block light 10, no lava in view (a raised pool behind a 2-high rim); no
  how-line said how to look at hidden lava, the model broke the rim at eye level and the lava poured onto it.
"""

from __future__ import annotations

from typing import Any

import pytest

from rsg.commander.advisory import Advisory
from rsg.commander.compile import StepCompiler
from rsg.commander.config import CommanderConfig
from rsg.commander.dsl import Step, parse_args
from rsg.commander.macros import install_commander_skills
from rsg.commander.memory import CommanderMemory, fingerprint
from rsg.commander.packet import PacketBuilder, PacketContext
from rsg.commander.progression import ProgressionHook
from rsg.commander.testing import FakeSessionScript, FixedCritic, FixedGlance, ScriptedCommander, fake_session_provider
from rsg.commander.tree_hook import TreeHook
from rsg.core.predicates import default_registry
from rsg.core.units import Dimension, Facing, Vec3
from rsg.gates.testing import inventory
from rsg.knowledge.progression import Ladder, LandmarkRef, Reliability, Situation, default_progression
from rsg.supervisor.testing import evidence, sup_view

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

# the live outcome detail of 105710 decision #2 (prepare_pool's full text; the model saw it cut at 200 characters)
NO_SITE = (
    "19 frame sites tried, none usable ((718, 62, 46) (repair): motor.lava_exposed breaking BlockPos(x=715, y=65, z=46) "
    "exposed lava; (716, 62, 61) (repair): water at (715, 62, 60); (717, 62, 46): motor.blocked walking to (719.5, 63, "
    "44.5) from (721.7, 64, 58.7)): goto flat ground 8-12 b from the pool on another side, then build_portal"
)
ADVICE = "goto flat ground 8-12 b from the pool on another side, then build_portal"
KIT = {"minecraft:water_bucket": 1, "minecraft:bucket": 1, "minecraft:flint_and_steel": 1, "minecraft:iron_pickaxe": 1, "minecraft:cobblestone": 64}


def portal_view(x: float = 721.7, z: float = 58.7, **kw: Any) -> Any:
    base = dict(phase="portal", position=Vec3(x, 64.0, z), dimension=Dimension.OVERWORLD, facing=Facing(90.0, 20.0), inventory_snapshot=inventory(KIT))
    base.update(kw)
    return sup_view(400, **base)


# --- the failure index: RETRY, not AVOID, for skills that plan again from where they start ---------------------------


def test_one_build_portal_failure_is_a_retry_line_with_its_advice_not_an_avoid() -> None:
    mem = CommanderMemory(goal="cast the portal")
    v = portal_view()
    mem.note_failure(("overworld.walk_to", "lava_ahead", "L1"), "motor.lava_ahead lava at 722,65,54 within 2.0 blocks ahead", fingerprint(v), 15.0)
    mem.note_failure(("portal.prepare_pool", "no_site", "-"), f"portal.no_site {NO_SITE}", fingerprint(v), 126.0)
    lines = mem.avoid_lines()
    assert not any(l.startswith("AVOID portal.prepare_pool") for l in lines), lines
    retry = next(l for l in lines if l.startswith("RETRY build_portal after no_site x1"))
    assert "plans again from where you stand" in retry and "at the same pool" in retry and "never leave a known 10+ source pool" in retry
    assert ADVICE in retry  # the skill's own next step survives the cut
    assert any(l.startswith("AVOID overworld.walk_to at L1: lava_ahead x1") for l in lines)  # other skills unchanged
    # what the model reads: the MEMORY block
    pk = PacketBuilder(PacketContext(segment="S2")).build(v, mem, "action_failed", include_image=False)
    memory = next(b.text for b in pk.blocks if b.name == "MEMORY")
    assert "RETRY build_portal after no_site x1" in memory and "AVOID portal.prepare_pool" not in memory


def test_clip_cuts_the_middle_and_keeps_the_next_step() -> None:
    from rsg.commander.memory import clip

    assert clip("short text", 200) == "short text"
    c = clip(NO_SITE, 200)
    assert len(c) <= 200 and c.startswith("19 frame sites tried, none usable (") and c.endswith(ADVICE)
    with_warn = NO_SITE + " | safety warnings (1): gate.edge.sneak_near_edge: sneak:lava_seen not forced"
    c2 = clip(with_warn, 220)
    assert len(c2) <= 220 and ADVICE in c2 and "safety warnings (1)" in c2
    stuck = "portal.no_site stuck at -1037.8,63.0,724.7: the walk to 3 sites in a row did not move (motor.blocked); get out (move keys=forward,jump toward open floor) and build_portal again"
    assert clip(stuck, 160).endswith("and build_portal again")


@pytest.fixture(scope="module")
def registry() -> Any:
    from rsg.runner.registry import build_skill_registry

    reg = build_skill_registry()
    install_commander_skills(reg)
    return reg


def _avoid(c: StepCompiler, v: Any, op: str = "build_portal", args: str = "") -> list[str]:
    plan, errs = c.compile_step(Step(op=op, args=parse_args(op, args), budget_s=300 if op == "build_portal" else 60), v)
    assert plan is not None, errs
    return [e for e in c.feasibility(plan, v) if e.startswith("avoid:")]


def test_check_counts_a_start_from_another_side_as_a_change_for_build_portal(registry: Any) -> None:
    """111915: build_portal from the pool's west rim, 11 b from where the failed ones started, read 'nothing relevant
    changed; choose a different step or target'. It plans from where it starts: another side is a different attempt."""
    mem = CommanderMemory()
    c = StepCompiler(registry, mem, predicates=default_registry())
    here = portal_view(-1037.8, 724.7)
    plan, _ = c.compile_step(Step(op="build_portal", args={}, budget_s=300), here)
    key = plan.failure_key("no_site")
    for _ in range(2):
        mem.note_failure(key, f"portal.no_site {NO_SITE}", fingerprint(here), 300.0, pos=(-1037.8, 724.7))
    same = _avoid(c, here)
    assert same and "nothing relevant changed" not in same[0] and "choose a different step or target" not in same[0]
    assert same[0].startswith("avoid: build_portal (portal.prepare_pool) failed 2x") and "another side of the pool" in same[0]
    assert not _avoid(c, portal_view(-1041.3, 719.3 - 5.0))  # the west rim, 11 b away: runs without a CHECK
    # two more failures from other sides: then the key is flagged again wherever it starts (bounded, like budget retries)
    for x, z in ((-1041.3, 714.3), (-1030.0, 730.0)):
        mem.note_failure(key, f"portal.no_site {NO_SITE}", fingerprint(here), 400.0, pos=(x, z))
    far = _avoid(c, portal_view(-1020.0, 740.0))
    assert far and "failed from other places too" in far[0]
    # a skill that does not plan from where it stands keeps the old rule: a move is no change
    g = plan_g = c.compile_step(Step(op="gather", args=parse_args("gather", "item=#logs count=5"), budget_s=20), here)[0]
    for _ in range(2):
        mem.note_failure(g.failure_key("no_target"), "overworld.no_target none", fingerprint(here), 10.0, pos=(-1037.8, 724.7))
    assert plan_g is not None and _avoid(c, portal_view(-1000.0, 700.0), "gather", "item=#logs count=5")


# --- what the Direct v2 planner shows after a live-shaped build_portal failure -----------------------------------------


@pytest.fixture(scope="module")
def kb() -> Any:
    from rsg.core.config import Settings
    from rsg.knowledge import KnowledgeBase

    s = Settings.load(env={"RSG__MODELS__STRATEGIST_PROVIDER": "none", "RSG__VISION__ENABLED": "false"})
    return s, KnowledgeBase.load(s)


def _ans(*acts: tuple[str, str]) -> dict[str, Any]:
    return {"observation": "sim", "reasoning": "r", "plan": "p", "actions": [{"do": d, "args": a, "why": "t"} for d, a in acts], "notes": None, "summary": None}


async def _planner(kb: Any, **kw: Any) -> Any:
    """A Direct v2 planner of the pure arm (advisory control, TREE context) after a few SimBody steps."""
    from rsg.commander.simrun import run_sim_commander

    script = FakeSessionScript([_ans(("wait_ticks", "ticks=2"))])
    v1 = ScriptedCommander([{"observation": "v1", "plan": "v1", "actions": [{"do": "wait_ticks", "args": "ticks=2", "why": "t"}], "notes": None, "escalate": False}])
    cl = {"direct2": fake_session_provider(script), "commander": v1, "escalation": v1, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    base: dict[str, Any] = dict(provider="scripted", granularity="direct2", control="advisory", advisory={"interlocks": False}, direct2={"api_retry_delay_s": 0.0, "context": "tree"})
    base.update(kw)
    s, k = kb
    r = await run_sim_commander(1, CommanderConfig(**base), cl, settings=s, knowledge=k, max_steps=4, wall_timeout_s=60)
    return r.handle.planner


async def test_build_portal_no_site_reaches_the_model_with_its_advice(kb: Any) -> None:
    """105710 #2: the EFFECTS line ended '(717, 62, 46): motor.bl (portal.cast not run)'; the next step was cut off."""
    from rsg.commander.direct import Item
    from rsg.commander.direct2_actions import parse_v2_action
    from rsg.core.outcome import Outcome, OutcomeStatus

    p = await _planner(kb)
    view = p.view()
    plan, errs = p.compiler.compile_step(Step(op="build_portal", args={}, budget_s=300), view)
    assert plan is not None, errs
    before = p._state(view)
    p.cur = Item("skill", [parse_v2_action("build_portal", "")], plan, p.decisions, before=before)
    p.issued_call_id, p.call_idx, p.effects_buf = "live-105710-2", 0, []
    p.on_outcome(Outcome(call_id="live-105710-2", skill="portal.prepare_pool", status=OutcomeStatus.PARTIAL, reason="portal.no_site", detail=NO_SITE, evidence=(evidence(),)), view)
    eff = p.effects_buf[-1]
    assert "FAILED (portal.no_site)" in eff and ADVICE in eff and "(portal.cast not run)" in eff, eff
    lines = p.memory.avoid_lines()
    assert lines and lines[0].startswith("RETRY build_portal after no_site x1") and ADVICE in lines[0], lines
    e = p.memory.failures[plan.failure_key("no_site")]
    assert e.pos == (before["pos"][0], before["pos"][2])  # where the call started: the CHECK's 'another side' reference


async def test_away_advice_is_worded_for_the_pool_within_reach(kb: Any) -> None:
    """105710 #3-#5: the loop / stall advisories said 'go somewhere new (MAP frontier) | change the target' 6 b from the
    only known pool, the objective's target; with the pool in reach they say to stay and change the approach there."""
    p = await _planner(kb)
    view = p.view()
    pos = view.position.value_or_none()
    hook = ProgressionHook()
    p.progression = hook
    lm = p.memory.add_landmark("lava_pool", "lava_pool", pos.x - 3.0, 62.0, pos.z - 5.0, "minecraft:overworld", verified=True, source="coordinate_book")
    assert lm is not None
    hook.last_sit = Situation(igt_s=130.0, phase="portal", inventory=KIT, pos=(pos.x, pos.y, pos.z), dim="overworld", landmarks=(LandmarkRef("lava_pool", lm.x, lm.y, lm.z, "minecraft:overworld"),), milestones=frozenset({"portal.lava_found"}))
    assert hook.active_milestone().id == "portal_frame"
    loop = Advisory("spatial", "spatial:loop", "warn", "stuck: no progress for 115s; 57 blocks walked within 9 blocks of (720, 55), 14 cells", why="the spatial memory sees the path circling or stuck in one area", options=("go somewhere new (MAP frontier)", "change the target"))
    p.advise(loop)
    a = next(x for x in p.advisor.active() if x.key in ("spatial:loop", "stuck:L2"))
    assert a.options[0].startswith("stay; change the approach at it") and not any("somewhere new" in o or "target" in o for o in a.options), a.options
    assert f"the objective's target {lm.lid} lava_pool is 6 b away" in a.why
    line = a.line(p._igt_now())
    assert "options: stay; change the approach at it" in line and "go somewhere new" not in line
    stall = Advisory("supervisor.stall", "stall", "info", "level 1: no ledger progress for 91 s in portal", why="no ledger progress", options=("change the approach or the place", "check the NEXT / TREE block"))
    p.advise(stall)
    s = next(x for x in p.advisor.active() if x.key in ("stall", "stuck:L4"))
    assert s.options[0].startswith("stay;") and "check the NEXT / TREE block" in s.options and not any("place" in o for o in s.options)
    # the pool 40 b away: the advice to go elsewhere stands
    p.advisor.items.clear()
    p.memory.remove_landmark(lm.lid)
    far = p.memory.add_landmark("lava_pool", "lava_pool", pos.x + 40.0, 62.0, pos.z, "minecraft:overworld", verified=True, source="coordinate_book")
    assert far is not None
    p.advise(Advisory("spatial", "spatial:loop", "warn", "stuck: test", options=("go somewhere new (MAP frontier)", "change the target")))
    a2 = next(x for x in p.advisor.active() if x.key in ("spatial:loop", "stuck:L2"))
    assert a2.options[0] == "go somewhere new (MAP frontier)"


def test_map_loop_line_names_the_objective_in_reach() -> None:
    from rsg.commander.spatial_hook import SpatialHook
    from rsg.worldmodel.spatial import LoopWarning, SpatialConfig

    hook = SpatialHook(SpatialConfig())
    v = portal_view(721.7, 58.7)
    hook.observe(v)
    w = LoopWarning("stuck_area", "stuck: test", (720.0, 55.0), 9.0, 14, 57.0, hook.mem.t, hook.mem.dim or "overworld")
    hook.mem._last_warning = w
    hook.mem.warnings.append(w)
    assert "; change target/area" in hook.map_text(v, "next")
    hook.objective_near = lambda: ("L2", "lava_pool", 6.0)
    t = hook.map_text(v, "next")
    assert "change target/area" not in t and "LOOP stuck_area" in t and "the objective's target L2 lava_pool is 6 b away: change the approach there, not the area" in t


# --- the how-to text (progression.yaml) and the tree's attempt budget ---------------------------------------------------


def test_objective_landmark_is_the_how_lines_target_for_both_hooks() -> None:
    mem = CommanderMemory()
    lm = mem.add_landmark("lava_pool", "lava_pool", 718.0, 62.0, 54.0, "minecraft:overworld", verified=True, source="coordinate_book")
    sit = Situation(igt_s=130.0, phase="portal", inventory=KIT, pos=(721.7, 64.0, 58.7), dim="overworld", landmarks=(LandmarkRef("lava_pool", 718.0, 62.0, 54.0, "minecraft:overworld"),), milestones=frozenset({"portal.lava_found"}))
    ph = ProgressionHook()
    ph.last_sit = sit
    assert ph.objective_landmark(mem, (721.7, 58.7), 16.0) is lm
    assert ph.objective_landmark(mem, (760.0, 58.7), 16.0) is None  # out of reach
    th = TreeHook()
    th.tree.tick(sit)
    th.last_sit = sit
    assert th.active_milestone().id == "portal_frame" and th.objective_landmark(mem, (721.7, 58.7), 16.0) is lm
    # while the pool is still to find, nothing is the target
    ph2 = ProgressionHook()
    ph2.last_sit = Situation(igt_s=30.0, phase="portal", inventory=KIT, pos=(721.7, 64.0, 58.7), dim="overworld")
    assert ph2.active_milestone().id == "lava_found" and ph2.objective_landmark(mem, (721.7, 58.7), 16.0) is None


def _ladder() -> Ladder:
    from rsg.commander.dsl import item_members

    return Ladder(default_progression(), item_members)


def test_hidden_lava_how_line_says_look_from_above_never_dig_toward_it() -> None:
    """114939: lava pops heard, block light 10, none in view; the model broke the rim at eye level and died."""
    L = _ladder()
    base = dict(igt_s=26.0, phase="portal", inventory=KIT, pos=(996.0, 64.0, 1676.3), dim="overworld", day_tick=528)
    heard = L.render_next(Situation(**base, heard=("lava pops subtitles.block.lava.pop",)))
    assert "pillar n=2" in heard and "Never break a block toward hidden lava at or below its level" in heard, heard
    quiet = L.render_next(Situation(**base))
    assert "F3 block light 8+ with no torch in view" in quiet and "never dig toward it at its level" in quiet, quiet
    seen = L.render_next(Situation(**base, seen=("lava",)))
    assert "place cobblestone in the gap" in seen


def test_failing_build_portal_says_how_to_go_on_at_the_same_pool() -> None:
    L = _ladder()
    sit = Situation(igt_s=300.0, phase="portal", inventory=KIT, pos=(-1036.4, 65.0, 729.5), dim="overworld", landmarks=(LandmarkRef("lava_pool", -1038, 62, 722, "minecraft:overworld"),), milestones=frozenset({"portal.lava_found"}))
    first = L.render_next(sit, reliability={"build_portal": Reliability(0, 1, "portal.no_site")})
    assert "it builds its own site" in first and "run it again (it resumes a recorded frame)" in first
    assert "Never go find another pool while this one (10+ sources) is known" in first
    t = L.render_next(sit, reliability={"build_portal": Reliability(0, 3, "core.timeout")})
    assert "at this pool (-1038 62 722" in t and "no_site: stand 5-8 b from it on another side" in t, t
    assert "timeout: run it again (it resumes)" in t
    assert "it plans again from where you stand" in t  # the skill record's hint, not a bare "do not retry it unchanged"


def test_an_ok_scan_spends_no_attempt_and_portal_frame_allows_six() -> None:
    """105710 #5: goto, build_portal, scan, find_lava -> 'portal_frame STUCK (4 tries without new evidence)'."""
    th = TreeHook()
    sit = Situation(igt_s=130.0, phase="portal", inventory=KIT, pos=(721.7, 64.0, 58.7), dim="overworld", landmarks=(LandmarkRef("lava_pool", 718.0, 62.0, 54.0, "minecraft:overworld"),), milestones=frozenset({"portal.lava_found"}))
    th.tree.tick(sit)
    leaf = th.tree.by_id[th.tree.active_leaf]
    assert leaf.milestone == "portal_frame" and leaf.attempts_budget == 6
    th.charge_actions(["goto"], "skill", "FAILED", "motor.lava_ahead")
    th.charge_actions(["build_portal"], "skill", "FAILED", "portal.no_site")
    n0 = leaf.window_attempts
    th.charge_actions(["scan"], "v2", "OK")
    assert leaf.window_attempts == n0  # looking is not a try
    th.charge_actions(["find_lava"], "skill", "OK")
    th.tree.tick(sit)
    assert "STUCK" not in th.tree.render(sit)


async def test_a_body_calls_ok_notes_reach_the_model_whole(kb: Any) -> None:
    """Live 2026-10-17: an OK body call's notes ('IN THE AIR: still falling', '...: stopped after 20 of 80 ticks', the
    step-up note) reached the EFFECTS line only when they said 'lava', and a 200 / 220 middle cut dropped where the lava was."""
    from rsg.commander.direct_actions import parse_action
    from rsg.core.outcome import Outcome, OutcomeStatus

    p = await _planner(kb)
    view = p.view()
    acts = [parse_action("move", "keys=forward ticks=80")]
    p.cur = p._prims_item(acts, [{"do": "move", "keys": ["forward"], "ticks": 80}], view)
    p.cur.before = p._state(view)
    p.issued_call_id, p.call_idx, p.effects_buf = "live-1017-1", 0, []
    fall = "IN THE AIR: still falling (Y 70.0 -> 69.2 in 2 ticks); the fall goes on when the world resumes"
    p.on_outcome(Outcome(call_id="live-1017-1", skill=p.cur.plan.calls[0].skill, status=OutcomeStatus.SUCCEEDED, reason="core.ok", detail=fall, evidence=(evidence(),)), view)
    assert fall in p.effects_buf[-1], p.effects_buf
    lava = ("a one-block step ahead: jumped onto it; FIRE / LAVA AHEAD (seen in the frame): lava at 484,61,-545, 3.1 blocks "
            "ahead (bearing -25): stopped after 56 of 160 ticks; go around it (if it is not fire or lava, a move under 10 ticks is not checked)")
    p.cur = p._prims_item(acts, [{"do": "move", "keys": ["forward"], "ticks": 80}], view)
    p.cur.before = p._state(view)
    p.issued_call_id, p.call_idx = "live-1017-2", 0
    p.on_outcome(Outcome(call_id="live-1017-2", skill=p.cur.plan.calls[0].skill, status=OutcomeStatus.SUCCEEDED, reason="core.ok", detail=lava, evidence=(evidence(),)), view)
    assert "lava at 484,61,-545, 3.1 blocks" in p.effects_buf[-1], p.effects_buf[-1]
