"""Offline wiring checks for the route-tour segments (rsg.live.spec, 2026-10-06).

For every tour segment: the agent stack builds on a toy PixelBody (coded arbiter, no strategist),
the supervisor starts in the segment's phase, the phase's card skills are registered, the
declared kit loads and the segment goal is ACCEPTED by the supervisor's DirectiveGate (a dropped
goal would leave the coded scheduler without a plan). Plus the two oracle predicates the tour
added (near_anchor, dragon_dead).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from rsg.core.clock import GameClock
from rsg.core.config import PathsConfig, Settings
from rsg.core.events import EventBus
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
from rsg.live.arena import OracleSample, score_gate
from rsg.live.spec import ExitGate, GatePredicate, declared_inventory, get_segment

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

TOUR = (
    "S2_portal",
    "S3_nether_find",
    "S4a_bastion_gold_barter",
    "S4a0_bastion_loot",
    "S4b_fortress_blaze",
    "S5a_eyes",
    "S5b_stronghold_entry",
    "S5c_portal_room",
    "S6_end_dragon",
    "S6p_dragon_perch",
    "S6c_dragon_crystals",
    "FULL_from_spawn",
)


@pytest.mark.parametrize("segment", TOUR)
def test_tour_segment_builds_in_its_phase_and_the_goal_is_accepted(segment: str, tmp_path: Path) -> None:
    from rsg.live.agent import build_live_agent
    from rsg.live.director import DirectorOptions, SegmentDirector

    from .test_segment_harness import _fake_body_factory

    spec = get_segment(segment)
    rs = install_ruleset(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR, tier=TimingTier.PAUSE, run_id=f"test-{segment}"))
    settings = Settings(paths=PathsConfig(calibration_dir=tmp_path / "calibration", runs_dir=tmp_path / "runs"))
    holder: dict[str, Any] = {}
    agent = build_live_agent(settings, rs, GameClock(), EventBus(run_id="t"), spec, arbiter="coded", knowledge_mode="none", body_factory=_fake_body_factory(holder))
    assert agent.supervisor.phase is spec.start_phase
    card_skills = set(agent.knowledge.cards.allowed_skills(spec.start_phase))
    assert card_skills <= set(agent.stack.registry.names())
    assert not spec.goal.preferred_skills, "preferred skills are dropped at submit time (nothing offered yet): use skill objectives"
    assert {o["target"] for o in spec.goal.objectives if o["kind"] == "skill"} <= card_skills, "skill objectives must be on the phase card"
    assert declared_inventory(spec) is not None
    d = SegmentDirector(spec, settings, rs, arena=object(), options=DirectorOptions(out_root=tmp_path / "out"), body_factory=_fake_body_factory(holder), activate=lambda: {"ok": True})
    d.agent = agent
    verdict = d.submit_goal()
    assert verdict is not None and verdict.startswith("accepted"), verdict
    assert "partial" not in verdict and "unknown_skill" not in verdict, verdict


def test_a_segment_ends_on_its_own_budget_not_the_run_cap(tmp_path: Path) -> None:
    """Live 2026-10-21 RSG-9: FULL_rsg_nether_gold (4 h IGT budget) ended "IGT cap of 90 minutes reached", alive."""
    from rsg.live.agent import build_live_agent

    from .test_segment_harness import _fake_body_factory

    spec = get_segment("FULL_rsg_nether_gold")
    rs = install_ruleset(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR, tier=TimingTier.PAUSE, run_id="test-cap"))
    settings = Settings(paths=PathsConfig(calibration_dir=tmp_path / "calibration", runs_dir=tmp_path / "runs"))
    agent = build_live_agent(settings, rs, GameClock(), EventBus(run_id="t"), spec, arbiter="coded", knowledge_mode="none", body_factory=_fake_body_factory({}))
    assert spec.igt_budget_s > rs.igt_cap_minutes * 60
    assert agent.supervisor.config.executive.respect_cap is False


def _sample(player: dict[str, Any] | None = None, scenario: dict[str, Any] | None = None, dragon: dict[str, Any] | None = None, seen: bool = False) -> OracleSample:
    p = {"health": 20.0, "dimension": "minecraft:the_nether", "pos": [0.0, 64.0, 0.0], "inventory": []}
    p.update(player or {})
    return OracleSample(0.0, 0, False, p, scenario, dragon=dragon, dragon_seen_alive=seen)


def test_near_anchor_reads_the_scenario_record() -> None:
    gate = ExitGate(all_of=(GatePredicate(kind="near_anchor", anchor="structure", radius=48.0),))
    rec = {"anchors": {"structure": {"pos": [30.0, 70.0, 30.0], "dimension": "minecraft:the_nether"}}}
    assert score_gate(gate, _sample(scenario=rec)).passed  # 42.4 horizontal
    assert not score_gate(gate, _sample({"pos": [100.0, 64.0, 0.0]}, scenario=rec)).passed
    assert not score_gate(gate, _sample({"dimension": "minecraft:overworld"}, scenario=rec)).passed
    assert not score_gate(gate, _sample(scenario={"anchors": {}})).passed
    with pytest.raises(ValueError):
        GatePredicate(kind="near_anchor")


def test_dragon_dead_needs_the_dragon_seen_alive_first() -> None:
    gate = ExitGate(all_of=(GatePredicate(kind="dragon_dead"),))
    dead = {"end_loaded": True, "dragon_alive": False, "fight": {"dragon_killed": True}}
    assert not score_gate(gate, _sample(dragon=dead, seen=False)).passed  # no dragon ever seen: never a trivial pass
    assert score_gate(gate, _sample(dragon=dead, seen=True)).passed
    assert not score_gate(gate, _sample(dragon={"end_loaded": True, "dragon_alive": True, "fight": {"dragon_killed": False}}, seen=True)).passed
    assert not score_gate(gate, _sample(dragon={"end_loaded": None, "dragon_alive": None}, seen=True)).passed


def test_the_pure_arms_let_a_full_inventory_read_leave_two_slots_unread(tmp_path: Path) -> None:
    """Live 2026-10-24: carry-restarted FULL_rsg_village attempts never had a known inventory (an offhand shield the icon
    library could not name). The pure arms pass full_read_max_unread to the world model; other arbiters stay strict."""
    from rsg.live.agent import build_live_agent
    from rsg.live.parallel import ARM_VARIANTS

    from .test_segment_harness import _fake_body_factory

    spec = get_segment("FULL_rsg_village")
    rs = install_ruleset(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR, tier=TimingTier.PAUSE, run_id="test-unread"))
    settings = Settings(paths=PathsConfig(calibration_dir=tmp_path / "calibration", runs_dir=tmp_path / "runs"))
    pure = build_live_agent(settings, rs, GameClock(), EventBus(run_id="t"), spec, arbiter="direct2", knowledge_mode="none",
                            body_factory=_fake_body_factory({}), commander=ARM_VARIANTS["pure-sol61-high-lockstep"])
    assert pure.stack.world_model.config.full_read_max_unread == 2
    coded = build_live_agent(settings, rs, GameClock(), EventBus(run_id="t"), spec, arbiter="coded", knowledge_mode="none", body_factory=_fake_body_factory({}))
    assert coded.stack.world_model.config.full_read_max_unread == 0
