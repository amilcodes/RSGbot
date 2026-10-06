"""The threat response end to end on SimBody, the slow extensions of ``test_threat_sweep.py``.

Same harness (``threat_sweep.run_threat``: alarm -> pause -> check six -> table -> act, the whole stack
as the runner wires it); see that module for what runs and what is stood in. Bars
(docs/modules/skills_survival.md "Threat scenarios"):

* more seeds, pause tier, frame monitor: seeds 21..60, at least 39 of 40 per scenario;
* a degraded monitor (``monitor="step"``: alarms checked only between calls, so up to 20 ticks
  late while the player works): seeds 1..20, at least 19 of 20 per scenario. The misses are a hissing
  creeper whose fall-shortened fuse has run out before the late alarm, and a spider's extra hits;
* realtime tier: seeds 1..10, all pass.
"""

from __future__ import annotations

import pytest

from tests.skills_survival.threat_sweep import SCENARIO_IDS, Job, describe, rates, sweep

pytestmark = pytest.mark.slow


def _check(jobs: list[Job], allowed_misses: int) -> None:
    res = sweep(jobs)
    errors = [describe(r) for r in res if r.error]
    assert not errors, "\n".join(errors)
    for r in res:
        m = r.metrics
        assert m["piglin_hits"] == 0 and m["swings_near_lava"] == 0 and m["lava_contact_ticks"] == 0, describe(r)
    rt = rates(res)
    short = {n for n, (p, k, _f) in rt.items() if p < k - allowed_misses}
    table = "\n".join(f"{n:28s} {p}/{k} failed {f}" for n, (p, k, f) in rt.items())
    print("\n" + table)
    assert not short, table + "\n" + "\n".join(describe(r) for r in res if not r.ok and r.name in short)


def test_pause_tier_more_seeds():
    _check([Job(n, s) for n in SCENARIO_IDS for s in range(21, 61)], allowed_misses=1)


def test_pause_tier_step_monitor():
    _check([Job(n, s, monitor="step") for n in SCENARIO_IDS for s in range(1, 21)], allowed_misses=1)


def test_realtime_tier_ten_seeds():
    _check([Job(n, s, tier="realtime") for n in SCENARIO_IDS for s in range(1, 11)], allowed_misses=0)
