"""F1 seed fixtures (rsg/live/data/incidents/): the 2026-10-07 failures the user saw, as reviewed fixtures."""

from __future__ import annotations

import pytest

from rsg.bodies.sim.incident import compile_world
from rsg.live.incident import library, load_fixture, run_trial
from rsg.live.verdict import judge
from rsg.practice.incident_setup import check_command, compile_practice

SEEDS = ("crouch_noop_loop", "leaf_blocked_tree_loop", "rose_bush_lava_false_alarm", "snowy_peak_descent_falls")


def test_the_library_holds_the_seed_fixtures():
    assert tuple(f.id for f in library()) == SEEDS


@pytest.mark.parametrize("fid", SEEDS)
def test_each_seed_is_reviewed_traceable_and_compiles(fid):
    fx = load_fixture(fid)
    assert not fx.draft and fx.incident.date == "2026-10-07" and fx.incident.seen_by == "user"
    assert fx.incident.attempt.startswith("S1_wood_to_stone/20261007-") and fx.source.evidence_dir.startswith("attempts/")
    assert fx.source.event or fx.source.moment and fx.source.built_head
    assert fx.hazard and fx.goal.oracle and fx.plan.n == 20 and fx.plan.pass_min == 16
    assert fx.terrain.source == "synthetic" and fx.fidelity["terrain"] == "synthetic" and any("terrain" in n for n in fx.needs_live)
    for part in ("position", "facing", "vitals"):
        assert fx.fidelity[part] == "recorded", part
    _w, rep = compile_world(fx.doc(), 0)
    assert rep["fixture"] == fid
    out = compile_practice(fx)
    assert all(check_command(c) == c for c in out["commands"])


async def test_the_crouch_fixture_is_exercised_in_the_sim():
    fx = load_fixture("crouch_noop_loop")
    t = await run_trial(fx, 0)
    j = judge(fx, t["trace"], t["completion"])
    assert t["error"] is None and j["hazard"] and j["verdict"] != "unexercised"
