"""The portal cast's failure, recast and resume paths on SimBody (``lava_pool_portal_site``).

* a lava pour whose reservoir does not fill the bucket ends with ``portal.scoop_failed`` (never
  ``core.exception``) and leaves no water of the cast in the world; the water check is withdrawn
  so ``gate.portal.water_before_lava`` closes, and ``portal.prepare_pool`` on the recorded frame
  re-opens it for the retry, which finishes the frame;
* a cell that comes out cobblestone (lava that met flowing water) is mined and recast to
  obsidian;
* agent latency between the water pour and its scoop (world ticks running while the agent
  decides, as without pause-stepping) does not let the contact water leave the frame plane.
"""

from __future__ import annotations

import pytest

from rsg.bodies.sim.testkit import give
from rsg.core.ledger import CoordKind
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import BlockPos, Dimension
from rsg.gates import GateRegistry
from rsg.gates.signals import EXTRA_FRAME_CELL
from rsg.skills.portal import CAST, FIND_LAVA, LIGHT, PREPARE_POOL, FrameCellTracker, FramePlan, ops
from rsg.skills.portal.events import CellCast, FrameCellChecked
from rsg.skills.portal.signals import FRAME_WAYPOINT_PURPOSE

pytestmark = pytest.mark.slow
OW = Dimension.OVERWORLD
GATE = "gate.portal.water_before_lava"


def watch(h) -> list:
    seen: list = []
    h.bus.subscribe(lambda e: seen.append(e) if isinstance(e, (FrameCellChecked, CellCast)) else None)
    return seen


def recorded_plan(h) -> FramePlan:
    recs = [e for e in h.coords.snapshot().query(CoordKind.WAYPOINT, OW, include_proposed=True) if e.attrs.get("purpose") == FRAME_WAYPOINT_PURPOSE]
    assert recs, "no frame recorded"
    return FramePlan.from_attrs(dict(recs[-1].attrs))


def water_cells_near(h, plan: FramePlan, radius: int = 7, *, sources_only: bool = False) -> set[tuple[int, int, int]]:
    """Water cells (sources only, or also flowing) within ``radius`` of the frame origin (ground truth)."""
    o = plan.site.origin
    store = h.world.store(OW)
    out = set()
    for x in range(o.x - radius, o.x + radius + 1):
        for y in range(o.y - 2, o.y + 6):
            for z in range(o.z - radius, o.z + radius + 1):
                if "water" in h.world.block_name(OW, x, y, z) and (not sources_only or store.get_full(x, y, z)[1] == 0):
                    out.add((x, y, z))
    return out


def run_world(h, ticks: int) -> None:
    """Let the world run (flowing remnants of a scooped source dry up)."""
    w = h.world
    paused = w.paused
    w.paused = False
    try:
        w.run(ticks)
    finally:
        w.paused = paused


def gate_blocks_cast(h, tracker: FrameCellTracker, gates: GateRegistry) -> bool:
    v = h.views.latest()
    r = tracker.reading_for(v)
    view = v.evolve(extras={EXTRA_FRAME_CELL: r} if r is not None else {})
    return GATE in gates.allows(view, CAST.spec)[1]


async def ready_to_cast(h, run_skill) -> None:
    for sk in (FIND_LAVA, PREPARE_POOL):
        out = await run_skill(h, sk)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)


def check_order(events: list) -> None:
    """Each CellCast directly follows a check of its own target that read water in or beside it."""
    for i, e in enumerate(events):
        if not isinstance(e, CellCast):
            continue
        prev = events[i - 1] if i > 0 else None
        assert isinstance(prev, FrameCellChecked), f"{e.label}: lava with no water check right before it"
        assert tuple(prev.target) == tuple(e.target), f"{e.label}: the last check was for {prev.target}"
        assert prev.water_in_or_beside and not prev.water_only_below, f"{e.label}: lava without water beside"


async def test_reservoir_scoop_failure_cleans_up_closes_the_gate_and_resumes(make_harness, run_skill, full_facts, monkeypatch):
    h = await make_harness("lava_pool_portal_site", 3)
    tracker = FrameCellTracker()
    tracker.attach(h.bus)
    gates = GateRegistry(full_facts)
    events = watch(h)
    await ready_to_cast(h, run_skill)
    await h.views.refresh()
    assert not gate_blocks_cast(h, tracker, gates)
    plan = recorded_plan(h)
    assert plan.reservoir, "the one-bucket scenario casts from a reservoir"
    reservoir = plan.reservoir_cell()
    real_scoop = ops.scoop

    async def dry_reservoir(run, cell, fluid, solid=None, **kw):
        if fluid == "lava" and cell == reservoir:
            return False  # the reservoir does not fill the bucket
        return await real_scoop(run, cell, fluid, solid, **kw)

    natural = water_cells_near(h, plan, sources_only=True) - {(c.x, c.y, c.z) for c in [plan.at(*s.contact) for s in plan.cast_steps()]}
    monkeypatch.setattr(ops, "scoop", dry_reservoir)
    out = await run_skill(h, CAST)
    assert out.reason == "portal.scoop_failed", (out.reason, out.detail)
    assert out.status in (OutcomeStatus.FAILED, OutcomeStatus.PARTIAL)
    assert water_cells_near(h, plan, sources_only=True) <= natural, "a water source of the cast was left in the world"
    run_world(h, 40)
    assert water_cells_near(h, plan) <= natural, "the cast's water is still spreading"
    assert h.world.player.inventory.count("minecraft:water_bucket") == 1
    assert not any(isinstance(e, CellCast) for e in events)  # no lava went into the frame
    # the failed cast withdrew its water check: the gate closes
    await h.views.refresh()
    assert gate_blocks_cast(h, tracker, gates)
    # portal.prepare_pool on the recorded frame resumes it (no new site) and re-opens the gate
    monkeypatch.setattr(ops, "scoop", real_scoop)
    out = await run_skill(h, PREPARE_POOL)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert "resumed" in out.detail
    assert recorded_plan(h).site.origin == plan.site.origin
    await h.views.refresh()
    assert not gate_blocks_cast(h, tracker, gates)
    out = await run_skill(h, CAST)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    assert (await run_skill(h, LIGHT)).status is OutcomeStatus.SUCCEEDED
    assert h.success()
    check_order(events)
    p = h.world.player
    assert p.alive and p.health == 20.0


async def test_a_cobblestone_result_is_mined_and_recast(make_harness, run_skill, monkeypatch):
    h = await make_harness("lava_pool_portal_site", 2)
    give(h.world, ("minecraft:stone_pickaxe", 1))
    events = watch(h)
    await ready_to_cast(h, run_skill)
    plan = recorded_plan(h)
    first = plan.cast_steps()[0]
    target = plan.at(*first.target)
    fl = h.world.fluids
    real_mix = fl.mix
    spoiled: list[tuple[int, int, int]] = []

    def mix_once_to_cobble(dim, x, y, z):
        done = real_mix(dim, x, y, z)
        if done and (x, y, z) == (target.x, target.y, target.z) and not spoiled:
            # as if the lava had met flowing water: cobblestone instead of obsidian
            h.world.store(dim).set(x, y, z, fl.COBBLE)
            spoiled.append((x, y, z))
        return done

    monkeypatch.setattr(fl, "mix", mix_once_to_cobble)
    out = await run_skill(h, CAST)
    assert spoiled, "the patched mixing never fired on the first cell"
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    casts = [e for e in events if isinstance(e, CellCast) and e.label == first.label]
    assert [c.result for c in casts] == ["minecraft:cobblestone", "minecraft:obsidian"], casts
    assert casts[-1].attempt == 2
    assert "recast" in out.detail
    assert h.world.block_name(OW, target.x, target.y, target.z) == "minecraft:obsidian"
    check_order(events)


@pytest.mark.parametrize("where,lag", [("before_lava", 40), ("before_scoop", 100)])
async def test_agent_latency_in_the_water_window_stops_the_cast_safely(make_harness, run_skill, monkeypatch, where, lag):
    """World ticks passing while the agent decides (as without pause-stepping) put the contact
    water past its window: the cast scoops it back and stops with ``portal.water_window`` after
    that one cell, instead of casting on while the water floods the site. Contained (trench)
    contacts are not affected; the player is never hurt and no water source of the cast stays."""
    h = await make_harness("lava_pool_portal_site", 1)
    events = watch(h)
    await ready_to_cast(h, run_skill)
    plan = recorded_plan(h)
    contacts = {(c.x, c.y, c.z) for c in [plan.at(*s.contact) for s in plan.cast_steps()]}
    natural = water_cells_near(h, plan, sources_only=True) - contacts
    if where == "before_lava":
        # the lag falls between the water pour and the lava pour (the reservoir scoop runs there)
        reservoir = plan.reservoir_cell()
        real_scoop = ops.scoop

        async def late_reservoir(run, cell, fluid, solid=None, **kw):
            got = await real_scoop(run, cell, fluid, solid, **kw)
            if fluid == "lava" and cell == reservoir:
                await run.mc.wait(lag)  # world ticks pass while the agent "decides"
            return got

        monkeypatch.setattr(ops, "scoop", late_reservoir)
    else:
        real_back = ops._scoop_back

        async def late_scoop(run, st, contact):
            await run.mc.wait(lag)
            return await real_back(run, st, contact)

        monkeypatch.setattr(ops, "_scoop_back", late_scoop)
    out = await run_skill(h, CAST)
    assert out.reason == "portal.water_window", (out.reason, out.detail)
    assert out.status in (OutcomeStatus.PARTIAL, OutcomeStatus.FAILED)
    casts = [e for e in events if isinstance(e, CellCast)]
    guarded = [st for st in plan.cast_steps() if plan.site.local(plan.at(*st.contact))[1] > 0]
    first_guarded = guarded[0].label
    # every cell before the first open-plane contact was cast; nothing after it
    assert all(c.label != g.label for c in casts for g in guarded[1:]), [c.label for c in casts]
    if where == "before_lava":
        assert first_guarded not in {c.label for c in casts}  # no lava onto the standing water
    else:
        assert casts[-1].label == first_guarded and (casts[-1].ticks_water_alive or 0) >= lag
    assert water_cells_near(h, plan, sources_only=True) <= natural, ("a water source of the cast was left", out.detail)
    p = h.world.player
    assert p.alive and p.health == 20.0
    assert p.inventory.count("minecraft:water_bucket") == 1
