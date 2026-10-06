"""The threat-scenario sweep: every ``rsg.bodies.sim.threat_scenarios`` scenario over 20 seeds, with
``survival.threat_response`` driven the way the supervisor drives it after an alarm.

Production path (``threat_sweep.run_threat``, ``monitor="frame"``): the executive's monitor sees every
frame of EVERY running call (the task the player is busy with, the threat response, the fight, the
pillar); a hostile subtitle, a hit or a sighting raises the alarm the next frame, which pauses the world
(Esc menu: the capture is occluded), cancels the call unless a running threat skill covers the hit, and
queues ``survival.threat_response`` as the advisory; the coded arbiter takes it on the paused world (on
the alarm's frame), the response checks six, reads the terrain, decides by the table and plugs, seals or
hands on a fight, whose follow-up the next decision runs.

Runs go to worker processes (``RSG_THREAT_WORKERS``, default min(8, cpus - 1); 1 runs inline), so the
sweep takes about a minute. Bars (docs/modules/skills_survival.md "Threat scenarios"):

* pause tier, seeds 1..N (``RSG_THREAT_SEEDS``, default 20): at least N - 1 per scenario, and on every
  run no hit on a piglin, no swing near lava, no lava contact, no harness error;
* realtime tier smoke: seeds 1 and 2 per scenario, all pass;
* perception lag (HUD health and subtitles 2-6 ticks late, jittered: ``SimConfig.perception_lag_ticks``),
  pause tier seeds 1..10: at least 9 per scenario, and the same never-rules;
* untrained detector (``blind``: detections always UNKNOWN), seeds 21..25: no attack on a mob, no
  fight handed on; alive in every scenario but the two-zombie ambush in the open and the magma cubes beside lava (the
  known gaps); the
  1-wide tunnel passes its full blind criterion (plugged both ways, no swing) in every seed. The other
  scenarios' blind criterion (sealed or plugged) is not a bar: see the module doc.
"""

from __future__ import annotations

import os

import pytest

from tests.skills_survival.threat_sweep import SCENARIO_IDS, Job, JobResult, describe, rates, sweep

SEEDS = int(os.environ.get("RSG_THREAT_SEEDS", "20"))
REALTIME_SEEDS = (1, 2)
LAG_SEEDS = tuple(range(1, 11))
LAG = (2, 6)
BLIND_SEEDS = tuple(range(21, 26))


@pytest.fixture(scope="module")
def results() -> dict[str, list[JobResult]]:
    groups = {
        "pause": [Job(n, s) for n in SCENARIO_IDS for s in range(1, SEEDS + 1)],
        "realtime": [Job(n, s, tier="realtime") for n in SCENARIO_IDS for s in REALTIME_SEEDS],
        "lag": [Job(n, s, lag=LAG) for n in SCENARIO_IDS for s in LAG_SEEDS],
        "blind": [Job(n, s, blind=True) for n in SCENARIO_IDS for s in BLIND_SEEDS],
    }
    jobs = [j for js in groups.values() for j in js]
    res = sweep(jobs)
    out: dict[str, list[JobResult]] = {}
    i = 0
    for g, js in groups.items():
        out[g] = res[i : i + len(js)]
        i += len(js)
    return out


def _table(res: list[JobResult]) -> str:
    return "\n".join(f"{n:28s} {p}/{k} failed {f}" for n, (p, k, f) in rates(res).items())


def test_pause_tier_pass_rates(results):
    res = results["pause"]
    errors = [describe(r) for r in res if r.error]
    assert not errors, "\n".join(errors)
    print("\npause tier, frame monitor:\n" + _table(res))
    short = {n: (p, k, f) for n, (p, k, f) in rates(res).items() if p < k - 1}
    assert not short, _table(res) + "\n" + "\n".join(describe(r) for r in res if not r.ok and r.name in short)


def test_pause_tier_with_perception_lag(results):
    """The counter-timing and the flank inference judge blows at the frame's capture tick: they must hold
    when the HUD and the subtitles arrive a few ticks late."""
    res = results["lag"]
    errors = [describe(r) for r in res if r.error]
    assert not errors, "\n".join(errors)
    print("\npause tier, perception lag 2-6 ticks:\n" + _table(res))
    short = {n: (p, k, f) for n, (p, k, f) in rates(res).items() if p < k - 1}
    assert not short, _table(res) + "\n" + "\n".join(describe(r) for r in res if not r.ok and r.name in short)


def test_pause_tier_never_hits_a_piglin_or_swings_near_lava(results):
    for r in results["pause"] + results["realtime"] + results["lag"]:
        m = r.metrics
        assert m and m["piglin_hits"] == 0 and m["swings_near_lava"] == 0 and m["lava_contact_ticks"] == 0, describe(r)


def test_realtime_tier_smoke(results):
    bad = [describe(r) for r in results["realtime"] if not r.ok]
    assert not bad, "\n".join(bad)


def test_untrained_detector_never_attacks_or_hands_on_a_fight(results):
    for r in results["blind"]:
        assert r.error is None, describe(r)
        assert r.attacks == 0 and r.fights == 0, describe(r)


def test_untrained_detector_never_hits_a_piglin(results):
    """Blind, an angry piglin may stand in front of a wall: digging a pocket or a box's interior would hit
    it (holding attack hits the entity before the block), so no digging while one was heard."""
    for r in results["blind"]:
        assert r.metrics.get("piglin_hits", 0) == 0, describe(r)


# blind, the known gaps (docs/modules/skills_survival.md): the open-ground ambush by two zombies (hit before
# any groan, flanked, nothing in view: the shield covers one side and nothing can be built beside them), and
# two magma cubes beside lava (no pocket or box closes beside them; the shield is jumped round)
BLIND_KNOWN_DEATHS = {"two_zombies_night_open", "magma_cube_lava"}


def test_untrained_detector_survives_and_seals_the_tunnel(results):
    print("\nblind (detections UNKNOWN):\n" + _table(results["blind"]))
    dead = [describe(r) for r in results["blind"] if r.name not in BLIND_KNOWN_DEATHS and not r.metrics.get("alive")]
    assert not dead, "\n".join(dead)
    # cornered in a 1-wide tunnel with nothing in view: the plug that will not close finds the zombie
    tunnel = [r for r in results["blind"] if r.name == "zombie_behind_tunnel"]
    assert tunnel and all(r.ok for r in tunnel), "\n".join(describe(r) for r in tunnel if not r.ok)
