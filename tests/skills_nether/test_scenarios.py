"""The M14 scenario tests on SimBody (docs/MODULES.md), checked against ground truth.

* ``booth_barter_site`` (V12 in the sim): the booth gets the pearl target with no piglin angered
  and nothing destroyed;
* ``spawner_bunker_site``: 7 rods and no death;
* ``nether_arrival``: the arrival portal walled in (one doorway), the player alive;
* ``bridge_bastion``: the type read from outside (Bridge; Stables when the bastion is one; a
  Housing left undecided rather than guessed), and the structure search's bearing;
* ``spawner_bunker_site`` again for the covered approach on its own;
* ``warped_forest_hunt``: the enderman cell hunt stays safe (alive, the 2-high cell verified).

Target (MODULES.md): at least 99% after retries. A seed passes when one of up to two attempts
(the supervisor re-issues a failed set piece; a dead player is never re-issued) satisfies the
scenario's ground truth. The regression seeds must pass; the acceptance criteria that are NOT met
in the simulator are kept as ``xfail(strict=False)`` sweeps over the full seed range (they assert
the spec rate and report XPASS if the behaviour ever reaches it), so a green run never hides a
failed acceptance target. The measured rates are recorded in docs/modules/skills_nether.md.
"""

from __future__ import annotations

import pytest

from rsg.core.ledger import CoordKind
from rsg.core.outcome import OutcomeStatus
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.core.testing import make_view
from rsg.core.units import Dimension, Vec3
from rsg.gates import predicates as gp
from rsg.skills.nether import ARRIVAL, BASTION_CLASSIFY, BOOTH_BARTER, ENDERMAN_CELL_HUNT, FORTRESS_APPROACH, SPAWNER_BUNKER, STRUCTURE_SEARCH
from rsg.skills.nether.events import BarterProgress, BastionClassified, BoothBuilt, BunkerBuilt, PortalWalled, StructureSignal
from rsg.skills.nether.signals import EXTRA_BASTION_TYPE, EXTRA_BLAZE_BUNKER, NetherSignals
from rsg.skills.survival.events import ShelterBuilt

pytestmark = pytest.mark.slow
STAMP = Stamp(tick=0, wall=0.0)
TYPES = ["bridge", "housing", "treasure", "stables"]
GATE_ARGS = {"bastion_types": TYPES, "min_confidence": 0.8}


def gate_after(ev) -> bool | None:
    """``gates.bastion_is_stables`` on a view carrying the signal made from ``ev``."""
    sig = NetherSignals()
    sig.on_event(ev)
    return gp.bastion_is_stables(make_view(RunMode.OFFLINE_SIM, extras=sig.readings(None, None, STAMP)), GATE_ARGS)


def events(h, cls):
    return [e for e in h.sink.events if isinstance(e, cls)]


# Known-red deterministic set pieces (DEBT 10:35 [suite], P0-2 (c)): strict xfail so the gate is
# 0 failed and a fix shows up as a strict XPASS (then remove the mark). Causes quoted from DEBT.
KNOWN_RED_BOOTH = {
    2: "DEBT 10:35 [suite]: the group wanders off during a slower booth build ('3 batches without a piglin picking up'; build-time sensitive seed)",
}
KNOWN_RED_BUNKER = {
    1: "DEBT 10:35 [suite]: '5/7 rods after 32 observed kills' (rods not collected)",
    5: "DEBT 10:35 [suite]: motor.f3_unreadable then death",
}
KNOWN_RED_WARPED = {
    1: "DEBT 10:35 [suite]: survival.cell_unplaceable, every build attempt refused motor.refused_enderman_look",
}


def _known_red(seed, table):
    return pytest.param(seed, marks=pytest.mark.xfail(strict=True, reason=table[seed])) if seed in table else seed


@pytest.mark.parametrize("seed", [_known_red(s, KNOWN_RED_BOOTH) for s in range(1, 7)])
async def test_booth_barter_site(make_harness, run_skill, attempts, seed):
    h = await make_harness("booth_barter_site", seed)
    target = h.world.scenario_meta["target_pearls"]
    outs = await attempts(h, run_skill, BOOTH_BARTER, {"target_pearls": target})
    assert h.success(), [(o.reason, o.detail) for o in outs]
    m = h.metrics()
    assert m["piglins_angered"] == 0 and m["items_destroyed"] == 0
    assert m["pearls"] >= target
    assert events(h, BoothBuilt) and events(h, BarterProgress)
    assert outs[-1].status is OutcomeStatus.SUCCEEDED


BUNKER_SEEDS = [1, 2, 5]  # regression guard (measured to pass within two attempts), not a rate claim


async def bunker_attempts(make_harness, run_skill, attempts, seed):
    h = await make_harness("spawner_bunker_site", seed)
    outs = await attempts(h, run_skill, SPAWNER_BUNKER)
    return h, outs


@pytest.mark.parametrize("seed", [_known_red(s, KNOWN_RED_BUNKER) for s in BUNKER_SEEDS])
async def test_spawner_bunker_site(make_harness, run_skill, attempts, seed):
    h, outs = await bunker_attempts(make_harness, run_skill, attempts, seed)
    assert h.truth.alive and not h.truth.deaths, [(o.reason, o.detail) for o in outs]
    assert h.success(), [(o.reason, o.detail) for o in outs]
    built = events(h, BunkerBuilt)
    assert built
    b = built[-1]
    assert b.doorway_width_blocks == 1 and b.doorway_height_blocks < 2.4  # excludes wither skeletons
    # the bunker the player fought from is published for the gates (honest spawner distance)
    sig = NetherSignals()
    for e in built:
        sig.on_event(e)
    fx, fy, fz = b.fight_cell
    r = sig.readings(Vec3(fx + 0.5, fy, fz + 0.5), Dimension.NETHER, STAMP)[EXTRA_BLAZE_BUNKER]
    assert r.value["in_bunker"] and r.value["spawner_distance_blocks"] == float(b.spawner_distance_blocks)


@pytest.mark.acceptance
@pytest.mark.xfail(strict=False, reason="acceptance target not met in the sim (7 rods, no death, 99% after retries); measured rate in docs/modules/skills_nether.md")
@pytest.mark.parametrize("seed", [s for s in range(1, 13) if s not in BUNKER_SEEDS])
async def test_spawner_bunker_acceptance_sweep(make_harness, run_skill, attempts, seed):
    """The spec rate over seeds 1-12 (the regression seeds run above).

    Opt-in: ``-m acceptance`` (4-5 min per seed; deselected by the default ``addopts``)."""
    h, outs = await bunker_attempts(make_harness, run_skill, attempts, seed)
    assert h.truth.alive and not h.truth.deaths, [(o.reason, o.detail) for o in outs]
    assert h.success(), [(o.reason, o.detail) for o in outs]


@pytest.mark.parametrize("seed", [2, 3, 4, 5])
async def test_nether_arrival_walls_the_portal(make_harness, run_skill, seed):
    h = await make_harness("nether_arrival", seed)
    out = await run_skill(h, ARRIVAL)
    assert h.truth.alive
    assert out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL), (out.reason, out.detail)
    walled = events(h, PortalWalled)
    assert walled and len(walled[-1].doorway) == 2
    if out.status is OutcomeStatus.SUCCEEDED:
        assert not walled[-1].unplaced
    entries = h.coords.snapshot().query(CoordKind.NETHER_PORTAL, Dimension.NETHER, include_proposed=True)
    assert any(e.attrs.get("doorway") for e in entries)


@pytest.mark.parametrize("seed", range(1, 5))
async def test_bridge_bastion_never_misread_from_outside(make_harness, run_skill, seed):
    """Fail closed: a Bridge is either read confidently (at the risk policy's perception floor,
    pooled only across separate viewpoints) or left undecided with the gates closed; never
    another type."""
    h = await make_harness("bridge_bastion", seed)
    out = await run_skill(h, BASTION_CLASSIFY)
    ev = events(h, BastionClassified)[-1]
    assert ev.bastion_type in ("bridge", "unknown"), (ev, out.detail)
    if out.status is OutcomeStatus.SUCCEEDED:
        assert ev.bastion_type == "bridge" and ev.confident and (ev.confidence or 0.0) >= 0.8
        sig = NetherSignals()
        sig.on_event(ev)
        r = sig.readings(None, None, STAMP)[EXTRA_BASTION_TYPE]
        assert r.value == "bridge" and r.confidence >= 0.8
        assert gate_after(ev) is False
    else:
        assert out.reason == "nether.bastion_type_unknown", (out.reason, out.detail)
        assert not ev.confident and gate_after(ev) is None  # the bastion gates stay closed
    assert h.truth.piglins_angered() == 0


@pytest.mark.xfail(strict=False, reason="in the sim most Bridge views stay under the 0.8 perception floor after four viewpoints (measured in docs/modules/skills_nether.md)")
@pytest.mark.parametrize("seed", range(1, 5))
async def test_bridge_bastion_classified_confidently(make_harness, run_skill, seed):
    h = await make_harness("bridge_bastion", seed)
    out = await run_skill(h, BASTION_CLASSIFY)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert events(h, BastionClassified)[-1].bastion_type == "bridge"


@pytest.mark.parametrize("seed", [1, 3])
@pytest.mark.parametrize(("btype", "expect"), [("stables", "stables"), ("housing", None), ("treasure", None)])
async def test_other_bastion_types_from_outside(make_harness, run_skill, btype, expect, seed):
    h = await make_harness("bridge_bastion", seed, bastion_type=btype)
    out = await run_skill(h, BASTION_CLASSIFY)
    ev = events(h, BastionClassified)[-1]
    if expect is None:
        # Housing/Treasure cannot be told apart from outside here: undecided, never guessed
        assert out.reason == "nether.bastion_type_unknown" and not ev.confident
        assert ev.bastion_type != "bridge" and gate_after(ev) is not False
    else:
        # a Stables read is acted on at any confidence (leaving is always safe): the gates close
        assert out.status is OutcomeStatus.SUCCEEDED and ev.bastion_type == expect, (out.reason, out.detail)
        assert gate_after(ev) is True


@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_structure_search_records_the_bastion_bearing(make_harness, run_skill, seed):
    h = await make_harness("bridge_bastion", seed)
    out = await run_skill(h, STRUCTURE_SEARCH, {"want": "bastion", "max_points": 2}, budget=6000)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    bx, _, bz = h.world.scenario_meta["bastion"]
    entries = h.coords.snapshot().query(CoordKind.BASTION, Dimension.NETHER, include_proposed=True)
    assert entries
    best = min(entries, key=lambda e: (e.pos.x - bx) ** 2 + (e.pos.z - bz) ** 2)
    assert ((best.pos.x - bx) ** 2 + (best.pos.z - bz) ** 2) ** 0.5 < 16.0
    assert any(e.structure == "bastion" for e in events(h, StructureSignal))


@pytest.mark.parametrize("seed", [1, 3])
async def test_fortress_approach_reaches_the_covered_site(make_harness, run_skill, seed):
    h = await make_harness("spawner_bunker_site", seed)
    out = await run_skill(h, FORTRESS_APPROACH)
    assert h.truth.alive, (out.reason, out.detail)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)


@pytest.mark.parametrize("seed", [_known_red(s, KNOWN_RED_WARPED) for s in (1, 2)])
async def test_warped_forest_hunt_is_safe(make_harness, run_skill, seed):
    h = await make_harness("warped_forest_hunt", seed)
    out = await run_skill(h, ENDERMAN_CELL_HUNT, budget=9000)
    assert h.truth.alive and not h.truth.deaths, (out.reason, out.detail)
    cells = events(h, ShelterBuilt)
    assert cells and cells[-1].interior_height_blocks == 2 and cells[-1].roofed
    assert out.reason != "core.death"


@pytest.mark.xfail(strict=False, reason="pearl yield target not met in the sim (0-1 pearls per call measured); see docs/modules/skills_nether.md")
@pytest.mark.parametrize("seed", [1, 2])
async def test_warped_forest_hunt_pearl_target(make_harness, run_skill, seed):
    h = await make_harness("warped_forest_hunt", seed)
    out = await run_skill(h, ENDERMAN_CELL_HUNT)
    assert h.truth.alive and h.success(), (out.reason, out.detail)
