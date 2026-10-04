"""SimHarness.run_skill end to end and the SimViews contract (observed vs truth inventory)."""

import math

from rsg.bodies.sim import SimHarness
from rsg.core.body import KeyState
from rsg.core.events import SkillFinished, SkillStarted
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.outcome import Outcome, OutcomeStatus
from rsg.core.provenance import Provenance
from rsg.core.skill import SkillSpec


class WalkNorth:
    """Toy skill: walk forward, then report success with the F3 position as evidence."""

    spec = SkillSpec(name="test.walk_forward", summary="walk forward", default_tick_budget=200, max_tick_budget=400)

    async def run(self, ctx):
        start = ctx.view.position.value_or_none()
        await ctx.body.move(KeyState(forward=True), 40)
        view = await ctx.views.next_view(ctx.view.seq)
        end = view.position.value_or_none()
        if start is None or end is None:
            return Outcome.failed(ctx.call, "core.no_progress")
        moved = math.dist((start.x, start.z), (end.x, end.z))
        ev = Evidence(kind=EvidenceKind.STATE, provenance=Provenance.SIM, stamp=view.stamp, source="f3", summary=f"moved {moved:.1f} blocks")
        return Outcome.succeeded(ctx.call, [ev]) if moved > 3 else Outcome.failed(ctx.call, "core.no_progress")

    async def safe_idle(self, ctx):
        return None


class ClaimsSuccess:
    spec = SkillSpec(name="test.claims_success", summary="no evidence", default_tick_budget=50, max_tick_budget=50)

    async def run(self, ctx):
        return Outcome(call_id=ctx.call.call_id, skill=ctx.call.skill, status=OutcomeStatus.SUCCEEDED, reason="core.ok")

    async def safe_idle(self, ctx):
        return None


async def test_run_skill_moves_the_player_and_publishes_events():
    h = await SimHarness.create("fresh_spawn", seed=2)
    x0, z0 = h.world.player.x, h.world.player.z
    out = await h.run_skill(WalkNorth())
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert out.ticks_used >= 40
    assert math.dist((x0, z0), (h.world.player.x, h.world.player.z)) > 3
    assert h.sink.of(SkillStarted) and h.sink.of(SkillFinished)
    assert all(e.provenance is Provenance.SIM for e in out.evidence)


async def test_success_without_evidence_is_refused():
    h = await SimHarness.create("fresh_spawn", seed=2)
    out = await h.run_skill(ClaimsSuccess())
    assert out.status is OutcomeStatus.FAILED


async def test_observed_inventory_is_unknown_until_the_screen_is_read():
    h = await SimHarness.create("booth_barter_site", seed=1, inventory_mode="observed")
    view = h.views.latest()
    assert not view.inventory.known
    assert view.inventory.count("minecraft:gold_ingot") is None
    await h.body.open_inventory()
    view = await h.views.refresh()
    assert view.inventory.known
    assert view.inventory.count("minecraft:gold_ingot") == h.world.player.inventory.count("minecraft:gold_ingot")
    await h.body.close_screen()


async def test_truth_inventory_and_f3_position():
    h = await SimHarness.create("booth_barter_site", seed=1)
    view = await h.views.refresh()
    assert not view.inventory.known  # default "observed": unknown until the inventory is read
    h = await SimHarness.create("booth_barter_site", seed=1, inventory_mode="truth")
    view = await h.views.refresh()
    assert view.inventory.known
    assert view.inventory.count("minecraft:cobblestone") == 64
    pos = view.position.value_or_none()
    if pos is not None:  # F3 is a channel; when readable the derived position matches the player
        p = h.world.player
        assert abs(pos.x - p.x) < 0.01 and abs(pos.z - p.z) < 0.01
    assert view.position.provenance is Provenance.SIM
