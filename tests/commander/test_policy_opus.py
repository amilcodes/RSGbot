"""2026-10-07 model settings: Opus plans after failures and in the Nether / End, Sonnet otherwise."""

from __future__ import annotations

from rsg.commander.cli import build_overrides
from rsg.commander.config import load_config
from rsg.commander.policy import EscalationPolicy


def test_failure_and_dimension_flags_escalate_even_after_an_opus_program_verified() -> None:
    p = EscalationPolicy(opus_verified_in_phase=True)
    assert p.pick("program_done").role == "commander"
    assert p.pick("step_failed", flags=frozenset({"failure"})).role == "escalation"
    assert p.pick("program_done", flags=frozenset({"opus_dimension"})).role == "escalation"
    # budget pressure does not take Opus away in the Nether / End
    assert p.pick("program_done", flags=frozenset({"opus_dimension"}), budget_level=0.9).role == "escalation"


def test_max_budget_profile_and_medium_effort() -> None:
    ov = build_overrides(commander="sonnet", effort="medium", escalation="opus", glance="advisory", checkin_s=None, critic="on", provider="claude_code", budget_usd=None, mode="training", budget_profile="max")
    cfg = load_config(overrides={**ov, "igt_budget_s": 600.0})
    assert cfg.commander.effort == "medium"
    assert cfg.max_calls("escalation") >= 12 and cfg.max_calls("commander") >= 15
    assert cfg.escalate_on_failure and "minecraft:the_end" in cfg.opus_dimensions


def test_bad_replan_if_guards_are_dropped_not_repaired() -> None:
    import json

    from rsg.commander.dsl import parse_program
    from rsg.commander.testing import program

    p = program({"op": "gather", "args": "item=#logs count=5", "budget_s": 60})
    p["replan_if"] = ["landmark_recorded(lava_pool)", "lava alarm trips again after the walk", "health_below(10)"]
    pr = parse_program(json.dumps(p))
    assert pr.ok and len(pr.program.replan_if) == 1
    assert sum("dropped" in w for w in pr.warnings) == 2


def test_spot_bearing_from_the_spotter_label() -> None:
    from types import SimpleNamespace

    from rsg.commander.memory import CommanderMemory
    from rsg.commander.packet import PacketBuilder, PacketContext

    rows = [{"label": "tree_trunk/oak (look yaw 28, pitch 15)", "distance": 5, "confidence": 0.5}, {"label": "tree_trunk/birch", "distance": 9, "confidence": 0.4}]
    b = PacketBuilder(PacketContext(spotter=lambda: SimpleNamespace(latest_targets=lambda: rows)))
    mem = CommanderMemory(goal="g")
    b.update_spots(mem, SimpleNamespace(clock=SimpleNamespace(igt_ticks=200)), None)
    assert mem.spots["t0"].yaw == 28.0 and mem.spots["t0"].pitch == 15.0 and mem.spots["t0"].cls == "tree_trunk/oak"
    assert mem.spots["t1"].yaw is None
