"""Never fabricate: unknown perception, missing items, the wrong dimension or a missing fact
stop a skill with its reason and nothing claimed; SIM evidence is never credited in a ruleset
run; the realtime tier works without pauses (and widens the throw's error honestly)."""

import pytest

from rsg.bodies.sim import build_scenario
from rsg.bodies.sim import testkit as tk
from rsg.core.knowledge import FactBase
from rsg.core.ledger import CoordKind
from rsg.core.outcome import OutcomeStatus
from rsg.core.ruleset import RunMode, TimingTier
from rsg.core.units import Dimension
from rsg.skills.endgame import (
    CRAFT_EYES,
    DIG_TO_STRONGHOLD,
    END_ARRIVAL,
    EXIT_PORTAL,
    PERCH_BED,
    PORTAL_ROOM,
    RESPAWN_AND_REENTER,
    SHOOT_CRYSTALS,
    THROW_AND_ALIGN,
    TRIANGULATE,
    EndgameConfig,
)

FAILS = (OutcomeStatus.FAILED, OutcomeStatus.PARTIAL, OutcomeStatus.UNAVAILABLE)


def proposals(h, kind):
    return [e for e in h.coords.snapshot().query(kind, include_proposed=True)]


async def test_f3_hidden_means_no_throw_and_no_estimate(make_harness, run_skill):
    w = build_scenario("stronghold_dig_site", 1)
    w.client.f3 = False
    h = await make_harness(w)
    eyes = w.player.inventory.count("minecraft:ender_eye")
    out = await run_skill(h, TRIANGULATE, budget=4000)
    assert out.status in FAILS and out.status is not OutcomeStatus.SUCCEEDED
    assert out.reason in ("motor.f3_unreadable", "endgame.perception_unknown"), out.reason
    assert w.player.inventory.count("minecraft:ender_eye") == eyes  # nothing thrown blind
    assert not proposals(h, CoordKind.STRONGHOLD_ESTIMATE) and not proposals(h, CoordKind.EYE_THROW)


async def test_no_digging_without_a_sinking_eye(make_harness, run_skill):
    h = await make_harness("stronghold_dig_site", 2)
    out = await run_skill(h, DIG_TO_STRONGHOLD, budget=2000)
    assert out.status is OutcomeStatus.FAILED and out.reason == "endgame.no_estimate"
    target = h.world.scenario_meta["target"]
    out2 = await run_skill(h, DIG_TO_STRONGHOLD, {"x": float(target[0]), "z": float(target[1])}, budget=2000)
    assert out2.status is OutcomeStatus.FAILED and out2.reason == "endgame.no_sinking_eye"
    assert not h.world.events("block_removed")


async def test_craft_eyes_short_of_materials_claims_only_what_was_made(make_harness, run_skill):
    w = tk.flat_world(seed=3)
    tk.give(w, ("minecraft:blaze_rod", 2), ("minecraft:ender_pearl", 9))
    h = await make_harness(w)
    out = await run_skill(h, CRAFT_EYES)
    assert out.status is OutcomeStatus.PARTIAL and out.reason == "endgame.craft_short"
    assert w.player.inventory.count("minecraft:ender_eye") == 4  # 2 rods -> 4 powder -> 4 eyes
    w2 = tk.flat_world(seed=3)
    h2 = await make_harness(w2)
    out2 = await run_skill(h2, CRAFT_EYES)
    assert out2.status is OutcomeStatus.PARTIAL or out2.status is OutcomeStatus.FAILED
    assert w2.player.inventory.count("minecraft:ender_eye") == 0


async def test_crystals_need_ammunition_and_a_bow(make_harness, run_skill):
    w = build_scenario("end_crystals", 1)
    w.player.inventory.remove("minecraft:arrow", 64)
    h = await make_harness(w)
    out = await run_skill(h, SHOOT_CRYSTALS)
    assert out.status is OutcomeStatus.FAILED and out.reason == "endgame.no_projectiles"
    w2 = build_scenario("end_crystals", 1)
    w2.player.inventory.remove("minecraft:bow", 1)
    h2 = await make_harness(w2)
    out2 = await run_skill(h2, SHOOT_CRYSTALS)
    assert out2.status is OutcomeStatus.FAILED and out2.reason == "endgame.no_bow"
    assert not w.events("arrow_shot") and not w2.events("arrow_shot")


async def test_perch_bed_refuses_without_the_shield_and_on_a_flying_dragon(make_harness, run_skill):
    w = build_scenario("perched_dragon", 1)
    tk.give(w, ("minecraft:white_bed", 1))
    h = await make_harness(w)
    out = await run_skill(h, PERCH_BED)
    # landing, not yet perched: refused before anything is placed; then without obsidian
    assert out.status is OutcomeStatus.FAILED and out.reason in ("endgame.not_perched", "endgame.missing_items")
    assert not w.events("bed_exploded") and not w.events("block_placed")
    w.player.health = 6.0
    out2 = await run_skill(h, PERCH_BED)
    assert out2.status is OutcomeStatus.FAILED and out2.reason == "endgame.low_health"


async def test_exit_portal_refuses_while_the_dragon_lives(make_harness, run_skill):
    h = await make_harness("perched_dragon", 2)
    out = await run_skill(h, EXIT_PORTAL, budget=400)
    assert out.status is OutcomeStatus.FAILED and out.reason == "endgame.dragon_alive"


async def test_respawn_skill_refuses_when_alive_in_the_end(make_harness, run_skill):
    h = await make_harness("perched_dragon", 3)
    out = await run_skill(h, RESPAWN_AND_REENTER)
    assert out.status is OutcomeStatus.FAILED and out.reason == "endgame.not_dead"


async def test_wrong_dimension(make_harness, run_skill):
    h = await make_harness("stronghold_dig_site", 1)
    out = await run_skill(h, END_ARRIVAL)
    assert out.status is OutcomeStatus.FAILED and out.reason == "endgame.wrong_dimension"
    h2 = await make_harness("end_arrival_gap", 1)
    out2 = await run_skill(h2, TRIANGULATE)
    assert out2.status is OutcomeStatus.FAILED and out2.reason == "endgame.wrong_dimension"


async def test_a_missing_fact_is_unavailable_not_guessed(make_harness, run_skill, full_facts):
    facts = FactBase([full_facts.get(i) for i in full_facts.ids() if i != "end.platform"])
    h = await make_harness("end_arrival_gap", 2, facts=facts)
    out = await run_skill(h, END_ARRIVAL)
    assert out.status is OutcomeStatus.UNAVAILABLE and out.reason == "core.not_configured"
    assert not h.world.events("block_placed")


async def test_sim_evidence_is_never_credited_in_a_ruleset_run(make_harness, run_skill):
    w = tk.flat_world(seed=1)
    tk.give(w, ("minecraft:blaze_rod", 7), ("minecraft:ender_pearl", 14))
    h = await make_harness(w)
    out = await run_skill(h, CRAFT_EYES)
    assert out.status is OutcomeStatus.SUCCEEDED and w.player.inventory.count("minecraft:ender_eye") == 14
    assert out.credited_in(RunMode.OFFLINE_SIM)
    assert not out.credited_in(RunMode.RULESET_PAUSE) and not out.credited_in(RunMode.RULESET_REALTIME)


async def test_realtime_tier_throw_widens_the_error_honestly(make_harness, run_skill):
    """Without the pause tier the FOV cannot be set for the alignment: the throw is still
    measured, with its sigma widened by the FOV ratio and ``fov_verified`` false."""
    h = await make_harness("stronghold_dig_site", 1, tier=TimingTier.REALTIME)
    out = await run_skill(h, THROW_AND_ALIGN, budget=1500)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    cfg = EndgameConfig()
    entries = proposals(h, CoordKind.EYE_THROW)
    assert entries and entries[-1].attrs["fov_verified"] is False
    normal = h.world.config.fov  # normal_fov None: the run's client profile (here the simulator's)
    assert entries[-1].attrs["sigma_deg"] >= cfg.solver_sigma_deg * normal / cfg.alignment_fov - 1e-6
    assert h.clock.pause_count == 0
    assert h.world.player.dim is Dimension.OVERWORLD


# --- review fixes: unreadable channels, unlit portals, behaviour-only throws, re-measuring -------------------------


def withhold(monkeypatch, *channels):
    """Every SimBody capture from now on has ``channels`` unknown (a detector or overlay down)."""
    from rsg.bodies.sim.body import SimComposedBody

    orig = SimComposedBody.capture

    async def blind(self):
        obs = await orig(self)
        return obs.model_copy(update={"readings": {k: v for k, v in obs.readings.items() if k not in channels}})

    monkeypatch.setattr(SimComposedBody, "capture", blind)


async def test_shoot_crystals_with_unreadable_detections_claims_nothing(make_harness, run_skill, monkeypatch):
    from rsg.core.observation import ObsChannel

    h = await make_harness("end_crystals", 4)
    withhold(monkeypatch, ObsChannel.DETECTIONS)
    out = await run_skill(h, SHOOT_CRYSTALS, {"stations": 1}, budget=6000)
    assert out.status is OutcomeStatus.UNAVAILABLE and out.reason == "core.unavailable", (out.status, out.reason, out.detail)
    assert not h.world.events("arrow_shot")
    assert not [e for e in h.sink.events if e.kind in ("endgame.crystal_destroyed",)]


async def test_exit_portal_with_the_dragon_state_unknown_stays_put(make_harness, run_skill, monkeypatch):
    from rsg.core.observation import ObsChannel

    h = await make_harness("perched_dragon", 4)
    p0 = (h.world.player.x, h.world.player.z)
    withhold(monkeypatch, ObsChannel.DETECTIONS, ObsChannel.BOSSBAR)
    out = await run_skill(h, EXIT_PORTAL, budget=600)
    assert out.status is OutcomeStatus.FAILED and out.reason == "endgame.dragon_state_unknown", (out.reason, out.detail)
    p1 = (h.world.player.x, h.world.player.z)
    assert abs(p1[0] - p0[0]) < 1.0 and abs(p1[1] - p0[1]) < 1.0  # never walked toward the bowl


async def test_unlit_ring_is_not_an_active_portal_and_respawn_never_steps_in(make_harness, run_skill):
    from rsg.core.provenance import Provenance
    from rsg.core.stamp import Stamp
    from rsg.core.units import Vec3

    w = build_scenario("stronghold_portal_room", 1)
    w.player.inventory.remove("minecraft:ender_eye", 64)  # nothing to light it with
    h = await make_harness(w)
    cx, cy, cz = w.scenario_meta["portal_center"]
    h.coords.propose(CoordKind.PORTAL_ROOM, Dimension.OVERWORLD, Vec3(cx + 0.5, float(cy), cz + 0.5), confidence=0.9, provenance=Provenance.SIM, stamp=Stamp(tick=0, wall=0.0), proposer="test", attrs={"center": [cx, cy, cz]})
    inside: list[tuple[float, float, float]] = []
    step = w.step

    def watched(*a, **k):
        r = step(*a, **k)
        p = w.player
        if abs(p.x - (cx + 0.5)) < 1.5 and abs(p.z - (cz + 0.5)) < 1.5:
            inside.append((p.x, p.y, p.z))
        return r

    w.step = watched
    assert not h.truth.end_portal_active((cx, cy, cz))
    out = await run_skill(h, RESPAWN_AND_REENTER, {"restock": False}, budget=6000)
    assert out.status in FAILS and out.reason == "endgame.portal_not_active", (out.reason, out.detail)
    assert not inside, inside[:3]  # never over the (lava) interior of an unlit ring
    assert w.player.alive and w.player.dim is Dimension.OVERWORLD


async def test_portal_room_never_skips_the_spawner(make_harness, run_skill):
    w = build_scenario("stronghold_portal_room", 2)
    sx, sy, sz = w.scenario_meta["spawner"]
    if w.block_name(Dimension.OVERWORLD, sx, sy, sz) == "minecraft:spawner":
        tk.set_block(w, sx, sy, sz, "minecraft:stone_bricks")
    h = await make_harness(w)
    out = await run_skill(h, PORTAL_ROOM, budget=8000)
    assert out.status in FAILS and out.reason == "endgame.spawner_not_broken", (out.reason, out.detail)
    assert not w.events("frame_filled") and not w.events("spawn_set")  # nothing after step 1


async def test_behaviour_only_throw_is_measured(make_harness, run_skill, monkeypatch):
    """Alignment fails (eye not tracked) but the eye track sees it sink: the throw is recorded
    with no yaw and its behaviour (the event takes ``yaw=None``)."""
    from rsg.motor.result import MotorResult
    from rsg.skills.endgame import eyes
    from rsg.skills.endgame.events import EyeMeasured

    async def no_align(mc, **kw):
        return MotorResult.failure("motor.eye_not_tracked", "forced for the test")

    async def no_look_round(run, yaw0):
        return False

    monkeypatch.setattr(eyes._aim, "align_on_eye", no_align)
    monkeypatch.setattr(eyes, "_look_round_for_eye", no_look_round)
    w = build_scenario("stronghold_dig_site", 3, distance=5.0)
    h = await make_harness(w)
    out = await run_skill(h, THROW_AND_ALIGN, budget=1500)
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    ev = [e for e in h.sink.events if isinstance(e, EyeMeasured)]
    assert ev and ev[-1].yaw is None and ev[-1].behaviour == "sinking"


async def test_remeasure_after_a_miss_moves_to_another_chunk(make_harness, run_skill):
    """Bedrock without bricks excludes the dug chunk: the re-measure's estimate is another
    chunk, an earlier sinking eye never confirms it, and the excluded chunk is never dug."""
    from rsg.skills.endgame import REMEASURE
    from rsg.skills.endgame.events import StrongholdEstimated
    from rsg.skills.endgame.eyes import ThrowRecord
    from rsg.skills.endgame.geometry import bearing_to
    from rsg.skills.endgame.memory import EndgameMemory

    w = build_scenario("stronghold_dig_site", 5)
    tx, tz = w.scenario_meta["target"]
    chunk = tuple(w.scenario_meta["stronghold_chunk"])
    mem = EndgameMemory()
    for k, (x, z) in enumerate(((tx - 500.0, tz - 300.0), (tx - 250.0, tz - 520.0))):
        mem.add_throw(ThrowRecord(k + 1, x, 70.0, z, bearing_to(x, z, tx, tz), 0.3, 0.05, "rising", "dropped", True))
    mem.add_throw(ThrowRecord(3, tx + 3.0, 70.0, tz - 2.0, bearing_to(tx + 3.0, tz - 2.0, tx, tz), 0.3, 0.05, "sinking", "dropped", True))
    mem.excluded_chunks.add(chunk)
    h = await make_harness(w)
    out = await run_skill(h, REMEASURE, {"max_throws": 1}, budget=12000, endgame_memory=mem)
    assert out.status in FAILS and out.reason in ("endgame.no_sinking_eye", "endgame.no_estimate"), (out.reason, out.detail)
    ests = [e for e in h.sink.events if isinstance(e, StrongholdEstimated)]
    assert ests and all(tuple(e.chunk) != chunk for e in ests), (out.reason, out.detail, ests)
    dig = await run_skill(h, DIG_TO_STRONGHOLD, {"x": chunk[0] * 16 + 3.5, "z": chunk[1] * 16 + 3.5}, budget=2000, endgame_memory=mem)
    assert dig.status is OutcomeStatus.FAILED and dig.reason == "endgame.dig_excluded"
    assert not w.events("block_removed")


async def test_portal_room_never_skips_the_lava_cover(make_harness, run_skill):
    """Playbook step 2: with nothing to put in the lava under the portal, the room stops after
    the spawner (no frame is filled, no milestone past the spawner is claimed)."""
    w = build_scenario("stronghold_portal_room", 4)
    w.player.inventory.remove("minecraft:cobblestone", 64)
    h = await make_harness(w)
    out = await run_skill(h, PORTAL_ROOM, budget=8000)
    assert out.status in FAILS and out.reason == "endgame.lava_not_covered", (out.reason, out.detail)
    assert [e for e in w.events("block_removed") if e.data["block"] == "minecraft:spawner"]  # step 1 done
    assert not w.events("frame_filled") and not w.events("spawn_set")
