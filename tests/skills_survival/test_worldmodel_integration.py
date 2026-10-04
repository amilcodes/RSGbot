"""End to end with the real WorldModel (M06) on SimBody (M09) and the motor (M10).

Every body capture also goes through ``WorldModel.update`` (as the runner's perception tick
does), and the skills run with the WorldModel as their view provider and ledger owner. So
the respawn point is confirmed from the chat message by the WorldModel, the bank chest
proposal is accepted (F3-anchored) by it, and the death point and its despawn clock are the
WorldModel's own records, not test stand-ins.
"""

from typing import Any

import pytest

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim import testkit as tk
from rsg.bodies.sim.damage import DamageKind
from rsg.core.bodylock import Priority
from rsg.core.ledger import CoordKind, EntryStatus
from rsg.core.outcome import Issuer, Outcome, OutcomeStatus, SkillCall
from rsg.core.skill import CancellationToken, SkillContext, run_skill_call
from rsg.core.units import Dimension
from rsg.gates.predicates import container_not_sealed_near_respawn
from rsg.skills.survival import BANK_OR_RETRIEVE, DEATH_RECOVERY, SET_RESPAWN, SurvivalSkill
from rsg.skills.survival.signals import active_respawn
from rsg.worldmodel import WorldModel


async def wm_stack(world, facts) -> tuple[SimHarness, WorldModel]:
    h = await SimHarness.create(world, inventory_mode="observed")
    h.facts = facts
    wm = WorldModel(h.ruleset, h.clock, h.bus, facts, milestones=h.milestones, supervisor_key=h.supervisor_key)
    capture = h.body.capture

    async def captured():
        obs = await capture()
        wm.update(obs)
        return obs

    h.body.capture = captured  # type: ignore[method-assign]
    await h.body.capture()
    return h, wm


async def run(h: SimHarness, wm: WorldModel, skill: SurvivalSkill, params: dict[str, Any] | None = None) -> Outcome:
    call = SkillCall(skill=skill.spec.name, params=skill.spec.validate_params(params or {}), tick_budget=skill.spec.max_tick_budget, issued_by=Issuer.TEST, stage_epoch=0)
    lease = await h.lock.acquire(f"skill:{call.skill}", Priority.SKILL)
    ctx = SkillContext(call=call, body=lease.body, clock=h.clock, pause=h.pause, views=wm, inventory=wm.inventory, coords=wm.coords, bus=h.bus, facts=h.facts, predicates=h.predicates, ruleset=h.ruleset, cancel=CancellationToken())
    try:
        return await run_skill_call(skill, ctx)
    finally:
        lease.release()
        await h.body.capture()


def base_world():
    w = tk.flat_world(seed=11, day_time=2000, half=32)
    tk.give(w, ("minecraft:white_bed", 1), ("minecraft:chest", 1), ("minecraft:cobblestone", 64), ("minecraft:ender_pearl", 6), ("minecraft:blaze_rod", 2), ("minecraft:bread", 6))
    return w


async def test_respawn_confirmed_by_the_world_model_then_banked(full_facts):
    h, wm = await wm_stack(base_world(), full_facts)
    out = await run(h, wm, SET_RESPAWN)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    bed = active_respawn(wm.latest())
    assert bed is not None and bed.attrs["confirmed_by_message"] is True and bed.dimension is Dimension.OVERWORLD
    sp = h.truth.respawn_point
    assert bed.pos.horizontal_distance(type(bed.pos)(sp.bed[0] + 0.5, sp.bed[1], sp.bed[2] + 0.5)) < 1.0
    # INV-A bank beside it; the WorldModel accepts the F3-anchored BANK_CHEST proposal
    out = await run(h, wm, BANK_OR_RETRIEVE, {"mode": "bank"})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    banks = [e for e in wm.latest().coords.entries if e.kind is CoordKind.BANK_CHEST]
    assert banks and banks[0].status is EntryStatus.ACCEPTED and banks[0].attrs["respawn_entry_id"] == bed.entry_id
    assert container_not_sealed_near_respawn(wm.latest(), {}) is False  # the bank gate opens for this chest
    assert h.truth.count("minecraft:ender_pearl") == 0 and h.truth.sealed_chest_near(Dimension.OVERWORLD, (bed.pos.x, bed.pos.y, bed.pos.z), 8.0)


@pytest.mark.parametrize("read_first", [True, False])
async def test_corpse_run_on_the_world_models_death_point(full_facts, read_first):
    """With an inventory read before the death the WorldModel records the dropped items and the
    corpse run is verified against them; without one it cannot be: UNVERIFIED, gains listed."""
    h, wm = await wm_stack(base_world(), full_facts)
    assert (await run(h, wm, SET_RESPAWN)).status is OutcomeStatus.SUCCEEDED
    if read_first:  # carry mode: reads the inventory screen, nothing to bank or retrieve
        assert (await run(h, wm, BANK_OR_RETRIEVE, {"mode": "carry"})).status is OutcomeStatus.SUCCEEDED
    w = h.world
    tk.place_player(w, 20.5, 70, 6.5)
    await h.body.capture()
    await h.body.capture()
    w.kill_player(DamageKind.MELEE, source="zombie")
    for _ in range(3):  # the WorldModel debounces the death edge over a few frames
        await h.body.capture()
    dp = [e for e in wm.latest().coords.entries if e.kind is CoordKind.DEATH_POINT]
    assert dp and dp[0].attrs["items_lost"] is False and dp[0].attrs["despawn_ticks_remaining"] > 5000
    assert dp[0].attrs["items_dropped_known"] is read_first
    out = await run(h, wm, DEATH_RECOVERY)
    if read_first:
        assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    else:
        assert out.status is OutcomeStatus.UNVERIFIED and "unrecorded" in out.detail, out.detail
    assert h.truth.alive and h.truth.count("minecraft:ender_pearl") == 6 and h.truth.count("minecraft:blaze_rod") == 2
