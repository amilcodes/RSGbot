"""Beds on SimBody: survival.set_respawn (INV-D) and survival.sleep_or_seal_in (the dusk fallback)."""

from rsg.bodies.sim import testkit as tk
from rsg.core.ledger import CoordKind
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Dimension
from rsg.skills.survival import SET_RESPAWN, SLEEP_OR_SEAL_IN
from rsg.skills.survival.events import BedClicked, BedPickedUp, ShelterBuilt
from rsg.skills.survival.messages import RESPAWN_SET
from rsg.skills.survival.testing import record_bed_spawn, record_portal_pair


def events(h, cls):
    return [e for e in h.sink.events if isinstance(e, cls)]


async def test_set_respawn_by_day_reads_the_message(make_harness, run_skill):
    w = tk.flat_world(seed=1, day_time=6000)
    tk.give(w, ("minecraft:white_bed", 1), ("minecraft:cobblestone", 8))
    h = await make_harness(w)
    out = await run_skill(h, SET_RESPAWN)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert any(e.kind.value == "chat_message" for e in out.evidence)
    sp = h.truth.respawn_point
    assert sp is not None and sp.dim is Dimension.OVERWORLD
    clicked = events(h, BedClicked)
    assert clicked and clicked[-1].respawn_confirmed and RESPAWN_SET in clicked[-1].message_keys
    # the BED_SPAWN proposal precedes the click (the world model confirms it from the message)
    beds = [e for e in h.coords.snapshot().entries if e.kind is CoordKind.BED_SPAWN]
    assert beds and beds[-1].attrs["proposed_by"] == "survival.set_respawn"
    assert tuple(sp.bed) == out_bed(out)


def out_bed(out):
    import re

    m = re.search(r"\((-?\d+), (-?\d+), (-?\d+)\)", out.detail)
    return tuple(int(v) for v in m.groups())


async def test_set_respawn_goes_to_the_portal_base(make_harness, run_skill):
    w = tk.flat_world(seed=2, day_time=1000, half=30)
    tk.give(w, ("minecraft:white_bed", 1))
    h = await make_harness(w)
    record_portal_pair(h.coords, h.writer, (14.5, 70, 0.5), (1.5, 70, 0.5), now_tick=h.clock.igt_ticks())
    out = await run_skill(h, SET_RESPAWN)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    bed = h.truth.respawn_point.bed
    assert abs(bed[0] + 0.5 - 14.5) + abs(bed[2] + 0.5 - 0.5) <= 10.0  # beside the portal (phases.yaml: 8 blocks)


async def test_set_respawn_refuses_outside_the_overworld(make_harness, run_skill):
    w = tk.flat_world(seed=1, dim=Dimension.NETHER, floor="minecraft:netherrack")
    tk.give(w, ("minecraft:white_bed", 1))
    h = await make_harness(w)
    out = await run_skill(h, SET_RESPAWN)
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.wrong_dimension"
    assert w.player.inventory.count("minecraft:white_bed") == 1 and not h.world.events("bed_exploded")


async def test_set_respawn_without_a_bed(make_harness, run_skill):
    w = tk.flat_world(seed=1)
    h = await make_harness(w)
    out = await run_skill(h, SET_RESPAWN)
    assert out.status is OutcomeStatus.FAILED and out.reason == "survival.no_bed"


async def test_set_respawn_when_the_bed_is_already_the_spawn_is_unconfirmed(make_harness, run_skill):
    """No new message, no confirmation: a stale 'Respawn point set' never counts."""
    w = tk.flat_world(seed=1, day_time=6000)
    tk.give(w, ("minecraft:white_bed", 2))
    h = await make_harness(w)
    first = await run_skill(h, SET_RESPAWN)
    assert first.status is OutcomeStatus.SUCCEEDED
    # stand still and click the same bed again: 1.16.1 prints the message only when the spawn changes
    from rsg.core.bodylock import Priority
    from rsg.core.outcome import Issuer, SkillCall
    from rsg.core.units import BlockPos
    from rsg.skills.survival.base import SurvivalRun
    from rsg.skills.survival.beds import click_bed
    from rsg.skills.survival.geometry import BedSite
    from rsg.motor.geometry import Heading

    bed = BlockPos(*out_bed(first))
    call = SkillCall(skill="survival.set_respawn", tick_budget=1000, issued_by=Issuer.TEST, stage_epoch=0)
    ctx, lease = await h.context(call, Priority.SKILL)
    run = SurvivalRun(ctx)
    head = w.bed_parts(Dimension.OVERWORLD, bed.x, bed.y, bed.z)[1]
    site = BedSite(bed, Heading.of_delta(head[0] - bed.x, head[2] - bed.z))
    msgs, _ = await click_bed(run, site)
    assert RESPAWN_SET not in [m.key for m in msgs]
    lease.release()


async def test_sleep_through_the_night_keeps_the_bed_as_the_respawn_point(make_harness, run_skill):
    """No respawn point yet: the placed bed is slept in, the message makes it the respawn point,
    so it stays (taking it back would send the next respawn to world spawn). The skill does
    not write the GameClock: the skip is published as BedClicked(slept, day counters)."""
    w = tk.flat_world(seed=3, day_time=12_530)
    tk.give(w, ("minecraft:white_bed", 1), ("minecraft:cobblestone", 48))
    h = await make_harness(w)
    out = await run_skill(h, SLEEP_OR_SEAL_IN)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.slept and "slept" in out.detail and "respawn point set" in out.detail
    assert any(e.kind.value == "chat_message" for e in out.evidence)
    assert any("F3 day" in e.summary for e in out.evidence)
    assert not events(h, BedPickedUp) and w.player.inventory.count("minecraft:white_bed") == 0
    sp = h.truth.respawn_point
    assert sp is not None and w.bed_parts(Dimension.OVERWORLD, *sp.bed) is not None  # the spawn bed exists
    clicked = events(h, BedClicked)[-1]
    assert clicked.slept and clicked.day_before is not None and clicked.day_after > clicked.day_before


async def test_opt_in_pick_up_reports_the_respawn_point_gone(make_harness, run_skill):
    w = tk.flat_world(seed=3, day_time=12_530)
    tk.give(w, ("minecraft:white_bed", 1), ("minecraft:cobblestone", 48))
    h = await make_harness(w)
    out = await run_skill(h, SLEEP_OR_SEAL_IN, survival_config={"pick_up_bed_after_sleep": True})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.slept and events(h, BedPickedUp) and w.player.inventory.count("minecraft:white_bed") == 1
    assert "respawn point set" not in out.detail and "INV-D not met" in out.detail


async def test_away_from_the_base_no_bed_is_placed(make_harness, run_skill):
    """A confirmed respawn bed 20 blocks away: a click here (even refused) would move the spawn
    off the base, so the skill seals in and the base bed stays the respawn point."""
    from rsg.bodies.sim.player import SpawnPoint

    w = tk.flat_world(seed=7, day_time=12_530, half=32)
    tk.give(w, ("minecraft:white_bed", 1), ("minecraft:cobblestone", 48))
    base = tk.bed(w, 20, 70, 0)
    w.player.spawn = SpawnPoint(Dimension.OVERWORLD, base, 0, True)
    h = await make_harness(w)
    record_bed_spawn(h.coords, h.writer, (20.5, 70, 0.5), now_tick=h.clock.igt_ticks())
    out = await run_skill(h, SLEEP_OR_SEAL_IN)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert "off the base" in out.detail and h.truth.enclosed() and not h.truth.slept
    assert w.player.inventory.count("minecraft:white_bed") == 1 and not events(h, BedClicked)
    assert tuple(h.truth.respawn_point.bed) == tuple(base)
    assert w.bed_parts(Dimension.OVERWORLD, *base) is not None


async def test_near_the_base_it_sleeps_in_the_respawn_bed(make_harness, run_skill):
    from rsg.bodies.sim.player import SpawnPoint

    w = tk.flat_world(seed=8, day_time=12_530)
    tk.give(w, ("minecraft:white_bed", 1), ("minecraft:cobblestone", 48))
    base = tk.bed(w, 4, 70, 0)
    w.player.spawn = SpawnPoint(Dimension.OVERWORLD, base, 0, True)
    h = await make_harness(w)
    record_bed_spawn(h.coords, h.writer, (4.5, 70, 0.5), now_tick=h.clock.igt_ticks())
    out = await run_skill(h, SLEEP_OR_SEAL_IN)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.slept and "respawn bed" in out.detail
    clicked = events(h, BedClicked)[-1]
    assert clicked.slept and RESPAWN_SET not in clicked.message_keys and tuple(clicked.bed) == tuple(base)
    assert w.player.inventory.count("minecraft:white_bed") == 1  # no new bed placed
    assert tuple(h.truth.respawn_point.bed) == tuple(base)


async def test_unknown_detections_mean_no_bed_in_the_open(make_harness, run_skill):
    w = tk.flat_world(seed=9, day_time=12_530)
    tk.give(w, ("minecraft:white_bed", 1), ("minecraft:cobblestone", 48))
    w.config = w.config.model_copy(update={"perception_dropout": {"detections": 1.0}})
    h = await make_harness(w)
    out = await run_skill(h, SLEEP_OR_SEAL_IN)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert "detections unknown" in out.detail and h.truth.enclosed() and not events(h, BedClicked)
    assert w.player.inventory.count("minecraft:white_bed") == 1


async def test_late_dusk_seals_first_then_sleeps_inside(make_harness, run_skill):
    """Too close to the first outdoor spawns for a refused bed to leave time to build: the shelter
    goes up first (its centre pillar removed: the 3x3 floor holds the bed) and the bed goes inside."""
    w = tk.flat_world(seed=6, day_time=12_700)
    tk.give(w, ("minecraft:white_bed", 1), ("minecraft:cobblestone", 48))
    h = await make_harness(w)
    out = await run_skill(h, SLEEP_OR_SEAL_IN)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert events(h, ShelterBuilt) and h.truth.slept and "inside" in out.detail
    built = events(h, ShelterBuilt)[0]
    assert built.pillar is None and built.interior_width_blocks == 3
    clicked = events(h, BedClicked)[-1]
    assert clicked.slept and RESPAWN_SET in clicked.message_keys


def _hidden_zombie(w):
    # a zombie walled into a stone box under the floor: invisible, but inside the refusal box
    tk.fill(w, 3, 64, 3, 5, 68, 5, "minecraft:stone")
    tk.fill(w, 4, 66, 4, 4, 67, 4, "minecraft:air")
    w.spawn_mob("zombie", Dimension.OVERWORLD, (4.5, 66.0, 4.5), persistent=True)


async def test_monster_near_the_bed_means_seal_in(make_harness, run_skill):
    """1.16.1 sets the spawn before the monster check: the refused bed is the respawn point now,
    so it stays and the shelter goes up clear of it."""
    w = tk.flat_world(seed=4, day_time=12_530)
    tk.give(w, ("minecraft:white_bed", 1), ("minecraft:cobblestone", 48))
    _hidden_zombie(w)
    h = await make_harness(w)
    out = await run_skill(h, SLEEP_OR_SEAL_IN)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert not h.truth.slept and h.truth.enclosed()
    assert "not_safe" in out.detail and events(h, ShelterBuilt) and "stays as the respawn point" in out.detail
    sp = h.truth.respawn_point
    assert sp is not None and w.bed_parts(Dimension.OVERWORLD, *sp.bed) is not None  # not broken by the shelter
    assert not events(h, BedPickedUp)


async def test_a_failed_bed_pick_up_still_seals_in(make_harness, run_skill, monkeypatch):
    """Tidying the bed is best effort: a pick-up that fails (a mob on it) never leaves the player unsheltered."""
    from rsg.skills.survival import sealing
    from rsg.skills.survival.base import SkillFailure

    async def blocked(*a, **k):
        raise SkillFailure("motor.blocked", "a mob stands on the bed")

    monkeypatch.setattr(sealing, "pick_up_bed", blocked)
    w = tk.flat_world(seed=4, day_time=12_530)
    tk.give(w, ("minecraft:white_bed", 1), ("minecraft:cobblestone", 48))
    _hidden_zombie(w)
    h = await make_harness(w)
    out = await run_skill(h, SLEEP_OR_SEAL_IN, survival_config={"pick_up_bed_after_sleep": True})
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert h.truth.enclosed() and events(h, ShelterBuilt)


async def test_without_a_bed_or_in_the_nether_it_seals_in(make_harness, run_skill):
    w = tk.flat_world(seed=5, dim=Dimension.NETHER, floor="minecraft:netherrack")
    tk.give(w, ("minecraft:white_bed", 1), ("minecraft:cobblestone", 48))
    h = await make_harness(w)
    out = await run_skill(h, SLEEP_OR_SEAL_IN)
    assert out.status is OutcomeStatus.SUCCEEDED and "not in the Overworld" in out.detail
    assert h.truth.enclosed() and not h.world.events("bed_exploded")
