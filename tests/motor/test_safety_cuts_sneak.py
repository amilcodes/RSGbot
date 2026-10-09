"""Safety cuts 2026-10-09, item 6 (gate.edge.sneak_near_edge): the walk sneaks only within the margin of real lava
or of a real drop deeper than the voluntary-drop limit (or over a floor the F3 probe has not confirmed: the pixel
body cannot see drops). Lava nobody saw no longer forces a crouch: live S1 had 1954 walk cycles of
"sneak:lava_unverified" against 4691 walking, with the live coverage verifying 2-5 % of the frame (the F3 masks).
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_hazard_coverage import CAM, CLASSICAL, H, W, _bbox, record_sneak  # noqa: E402

from rsg.bodies.sim.testkit import fill, flat_world, place_player, set_block  # noqa: E402
from rsg.core.observation import HazardObservation, ObsChannel, Reading, ReadingStatus  # noqa: E402
from rsg.core.units import Facing, Vec3  # noqa: E402
from rsg.motor import MotorConfig  # noqa: E402
from rsg.perception.vision.coverage import HazardCoverage, HazardScan  # noqa: E402

# the LIVE overlay masks with F3 up (rsg.bodies.pixel.view.overlay_exclusion_rects at this frame size): the left half
# down to 88 % of the height, the right half down to 66 %, the hotbar; then the detector's hand rects
LIVE_KEEP = np.full((H, W), 255, np.uint8)
LIVE_KEEP[: int(0.88 * H), : W // 2] = 0
LIVE_KEEP[: int(0.66 * H), W // 2 :] = 0
LIVE_KEEP[int(0.82 * H) :, int(0.21 * W) : int(0.79 * W)] = 0
LIVE_KEEP[int(0.58 * H) :, int(0.62 * W) :] = 0
LIVE_KEEP[int(0.58 * H) :, : int(0.38 * W)] = 0


def live_view_limited(rig):
    """Every capture's HAZARDS as the live classical reading: lava only where the live mask lets it be seen."""
    body = rig.mc.body
    original = body.capture

    async def capture():
        obs = await original()
        r = obs.get(ObsChannel.HAZARDS)
        f3 = obs.f3.value_or_none()
        if not r.known or f3 is None or f3.facing is None or f3.xyz is None:
            return obs
        cov = HazardCoverage.from_keep(CAM, LIVE_KEEP, kinds=CLASSICAL, confidence=0.85)
        eye = Vec3(f3.xyz.x, f3.xyz.y + rig.mc.facts.eye_height_for(rig.mc.sneak_held), f3.xyz.z)
        seen: list[HazardObservation] = [h for h in r.value if h.kind in CLASSICAL and h.position is not None and cov.sees(eye, f3.facing, h.position)]
        cov = HazardCoverage.from_keep(CAM, LIVE_KEEP, kinds=CLASSICAL, confidence=0.85, holes=[_bbox(eye, f3.facing, h.position) for h in seen])
        new = Reading(value=HazardScan(seen, cov), status=ReadingStatus.OK, confidence=0.5, provenance=r.provenance, stamp=r.stamp, source="test.classical.live")
        return obs.model_copy(update={"readings": {**obs.readings, ObsChannel.HAZARDS: new}})

    body.capture = capture


def test_the_live_mask_verifies_almost_nothing():
    cov = HazardCoverage.from_keep(CAM, LIVE_KEEP, kinds=CLASSICAL, confidence=0.85)
    assert cov.fraction_verified() < 0.15


async def test_open_ground_with_unseen_columns_is_walked_upright(rig):
    w = flat_world(seed=31, half=30)
    r = await rig(w, config=MotorConfig(hazard_survey=False))
    live_view_limited(r)
    await r.m.aim.look_to(Facing(0.0, 30.0), tol_deg=2.0)
    seen = record_sneak(r)
    res = await r.m.move.walk_to((0.5, 12.5))
    assert res.ok, res
    gait = res.data["gait"]
    assert gait.get("sneak:lava_unverified", 0) == 0, gait
    assert gait.get("walk", 0) > sum(v for k, v in gait.items() if k.startswith("sneak")), gait
    assert seen and sum(seen) <= len(seen) // 3, seen


async def test_lava_ahead_still_stops_the_walk(rig):
    # (sneaking beside SEEN lava: tests/motor/test_hazard_coverage.py::test_walk_sneaks_beside_seen_lava_and_stops_before_lava_ahead)
    w2 = flat_world(seed=14)
    set_block(w2, 0, 69, 3, "minecraft:lava")  # on the path
    r2 = await rig(w2)
    res = await r2.m.move.walk_to((0.5, 6.5))
    assert not res.ok and res.reason == "motor.lava_ahead", res
    assert w2.player.fire_ticks == 0


async def test_a_two_block_step_down_is_walked_without_an_edge_sneak(rig):
    w = flat_world(seed=21, half=30, walk_inertia=True)
    fill(w, -3, 70, -3, 3, 71, 3, "minecraft:stone")  # a 2-high plateau
    place_player(w, 0.5, 72.0, 0.5, yaw=0.0, pitch=30.0)
    r = await rig(w)
    res = await r.m.move.walk_to((0.5, 7.5), 0.6)
    assert res.ok, res
    assert res.data["gait"].get("sneak:edge_seen", 0) == 0, res.data["gait"]
    assert math.isclose(w.player.y, 70.0) and w.player.health == 20


async def test_the_nether_keeps_its_unverified_lava_sneak(rig):
    from rsg.core.units import Dimension

    w = flat_world(seed=31, half=30, dim=Dimension.NETHER, floor="minecraft:netherrack")
    r = await rig(w, config=MotorConfig(hazard_survey=False))
    live_view_limited(r)
    await r.m.aim.look_to(Facing(0.0, 30.0), tol_deg=2.0)
    res = await r.m.move.walk_to((0.5, 12.5))
    assert res.data["gait"].get("sneak:lava_unverified", 0) >= 1, res.data["gait"]  # Nether / End gates untouched
