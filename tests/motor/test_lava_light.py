"""A pixel-only "lava ahead" within the lava margin must agree with the F3 block light.

Live S1 2026-10-07 (attempt 162022, 681.5 s): ``overworld.walk_to failed motor.lava_ahead`` ("lava
within 2 blocks ahead") on a mountain slope, the only way down, with F3 "Client Light: 15 (15 sky,
0 block)": the colour cues had read a rose bush as lava (fixed in the detector). Lava emits light 15,
so a lava surface the camera sees within 2 blocks leaves at least ~6 block light at the player's cell;
block light <= 4 refutes the pixel sighting (``rsg.motor.physics.light_refutes_pixel_lava``). The F3
targeted-fluid line and real lava (its own light) still stop the walk.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_hazard_coverage import view_limited  # noqa: E402

from rsg.bodies.sim.testkit import fill, flat_world  # noqa: E402
from rsg.core.observation import HazardKind, HazardObservation, ObsChannel  # noqa: E402
from rsg.core.provenance import Provenance  # noqa: E402
from rsg.core.units import Vec3  # noqa: E402
from rsg.perception.vision.coverage import HazardScan  # noqa: E402

ROSE = Vec3(0.5, 70.0, 3.5)  # where the colour cues "see" lava: on the path, nothing there


def pixel(r, *, fake: Vec3 | None = None, light: int | None = None) -> None:
    """The view-limited reading as the pixel detector's (provenance), plus a fake lava sighting and a
    forced F3 block light when asked."""
    body = r.mc.body
    inner = body.capture

    async def capture():
        obs = await inner()
        hz = obs.get(ObsChannel.HAZARDS)
        readings = dict(obs.readings)
        if hz.known:
            items = list(hz.value)
            if fake is not None:
                items.append(HazardObservation(kind=HazardKind.LAVA, distance_est=None, position=fake, confidence=0.95))
            readings[ObsChannel.HAZARDS] = hz.model_copy(update={"value": HazardScan(items, getattr(hz.value, "coverage", None)), "provenance": Provenance.PIXEL_DETECTOR})
        f3 = obs.get(ObsChannel.F3)
        if light is not None and f3.known:
            readings[ObsChannel.F3] = f3.model_copy(update={"value": f3.value.model_copy(update={"light_block": light})})
        return obs.model_copy(update={"readings": readings})

    body.capture = capture


async def test_a_pixel_lava_sighting_with_block_light_zero_does_not_stop_the_walk(rig):
    r = await rig(flat_world(seed=41))
    view_limited(r)
    pixel(r, fake=ROSE)  # the simulator's own F3: open sky, block light 0
    res = await r.m.move.walk_to((0.5, 8.5))
    assert res.ok, res


async def test_the_same_sighting_with_lava_light_stops_the_walk(rig):
    r = await rig(flat_world(seed=41))
    view_limited(r)
    pixel(r, fake=ROSE, light=13)
    res = await r.m.move.walk_to((0.5, 8.5))
    assert not res.ok and res.reason == "motor.lava_ahead", res


async def test_real_lava_ahead_still_stops_the_walk(rig):
    w = flat_world(seed=15)
    fill(w, -2, 69, 5, 2, 69, 6, "minecraft:lava")
    r = await rig(w)
    view_limited(r)
    pixel(r)  # the simulator's block light around real lava
    res = await r.m.move.walk_to((0.5, 10.5))
    assert not res.ok and res.reason == "motor.lava_ahead", res
