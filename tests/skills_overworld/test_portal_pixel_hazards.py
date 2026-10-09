"""2026-10-09 [portal-pure] (DEBT P1-7, "find_lava cell count"): the portal set piece with the live hazard reading.

Live, the hazard channel is a pixel reading: confidence 0.5 (below every perception floor) with a coverage of about a
third of the frame (DECISIONS 02:33 [f3-mask]), and lava positions measured to a raised plane. The skills took pool
cells only from a reading above the floor, so on main find_lava ended ``portal.perception_unknown`` ("the hazard
channel stayed unreadable") with the pool three blocks ahead. Now: pixel lava is a seed, the F3 targeted-fluid line
verifies it and grows the pool cell by cell; prepare_pool reads the pool's visible surface and records it for the cast;
stands that a walk refused for unread lava learn it. Both motor safety levels.
"""

from __future__ import annotations

import math
from collections import deque
from typing import Any

import numpy as np
import pytest

from rsg.core.outcome import OutcomeStatus
from rsg.motor.context import MotorConfig
from rsg.skills.portal import CAST, FIND_LAVA, LIGHT, PREPARE_POOL

pytestmark = pytest.mark.slow


def on_raised_plane(eye: Any, feet_y: float, p: Any) -> Any:
    """Where the live detector puts lava: the pixel ray through the real surface met at a plane 1 block above the feet
    (rsg.perception.vision.hazards.plane_above_feet_for): nearer and higher than the lava (DECISIONS 05:18 [live])."""
    from rsg.core.units import Vec3

    plane = feet_y + 1.0
    if p.y >= plane or eye.y <= plane:
        return p
    t = (eye.y - plane) / (eye.y - p.y)
    return Vec3(eye.x + (p.x - eye.x) * t, plane, eye.z + (p.z - eye.z) * t)


def pixel_hazards(body: Any, *, raised: bool = False, measured_layers: int = 1) -> None:
    """Every capture's HAZARDS as the live pixel reading after the F3-line mask: lava only where ~30 % of the frame is
    verified, at confidence 0.5, with its coverage (tests/motor/test_safety_cuts_sneak.py does the same with the
    pre-fix mask); raised: positions on the detector's raised plane, not the lava's surface, except in a region holding
    an F3-verified cell up to ``measured_layers`` levels from it (1: the pool's two layers, since 70ab826; 0: that
    level only, the emulation tests/motor/test_walk_toward_pool_below.py was written with)."""
    from rsg.calculators.camera import CameraModel
    from rsg.core.observation import HazardKind, ObsChannel, Reading, ReadingStatus
    from rsg.core.units import Vec3
    from rsg.perception.vision.coverage import HazardCoverage, HazardScan

    W, H = 1280, 720
    cam = CameraModel(W, H, 70.0)
    kinds = (HazardKind.LAVA, HazardKind.FIRE, HazardKind.MAGMA)
    keep = np.full((H, W), 255, np.uint8)
    keep[: int(0.60 * H), : int(0.36 * W)] = 0
    keep[: int(0.35 * H), int(0.70 * W) :] = 0
    keep[int(0.82 * H) :, int(0.21 * W) : int(0.79 * W)] = 0
    keep[int(0.58 * H) :, int(0.62 * W) :] = 0
    keep[int(0.58 * H) :, : int(0.38 * W)] = 0
    original = body.capture
    verified: deque = deque(maxlen=32)  # PixelView.lava_cells: the newest lava cells read on the F3 fluid line

    def box(eye: Any, facing: Any, p: Any) -> tuple[float, float, float, float]:
        x, z, y = math.floor(p.x), math.floor(p.z), math.floor(p.y) + 0.9
        pts = [q for q in (cam.project_point(eye, facing, Vec3(x + dx, y, z + dz)) for dx in (0, 1) for dz in (0, 1)) if q is not None]
        return (min(q[0] for q in pts), min(q[1] for q in pts), max(q[0] for q in pts), max(q[1] for q in pts)) if pts else (0.0, 0.0, 0.0, 0.0)

    async def capture(*a: Any, **k: Any) -> Any:
        obs = await original(*a, **k)
        r = obs.get(ObsChannel.HAZARDS)
        f3 = obs.f3.value_or_none()
        if not r.known or f3 is None or f3.facing is None or f3.xyz is None:
            return obs
        eye = Vec3(f3.xyz.x, f3.xyz.y + 1.62, f3.xyz.z)
        cov = HazardCoverage.from_keep(cam, keep, kinds=kinds, confidence=0.85)
        in_frame = HazardCoverage.from_keep(cam, keep, kinds=kinds, confidence=0.85, max_distance=64.0)  # lava is reported at any range
        seen = [h for h in r.value if h.kind in kinds and h.position is not None and in_frame.sees(eye, f3.facing, h.position)]
        cov = HazardCoverage.from_keep(cam, keep, kinds=kinds, confidence=0.85, holes=[box(eye, f3.facing, h.position) for h in seen])
        tf = f3.targeted_fluid
        if tf is not None and f3.targeted_fluid_id and "lava" in f3.targeted_fluid_id:
            verified.append((tf.x, tf.y, tf.z))
        if raised:
            # DECISIONS 05:18 / 05:43 [live]: a lava region holding an F3-verified cell is measured to that surface;
            # the rest lands on the raised plane. The region is the pool's, both layers (2026-10-09 [portal-pure]: a
            # lower-layer cell seen beside the verified surface was put on the plane, a phantom 1 b ahead of the pillar)
            def measured(q: Any) -> bool:
                c = (math.floor(q.x), math.floor(q.y), math.floor(q.z))
                return any(abs(v[1] - c[1]) <= measured_layers and abs(v[0] - c[0]) <= 6 and abs(v[2] - c[2]) <= 6 for v in verified)

            seen = [h if measured(h.position) else h.model_copy(update={"position": on_raised_plane(eye, f3.xyz.y, h.position)}) for h in seen]
        new = Reading(value=HazardScan(seen, cov), status=ReadingStatus.OK, confidence=0.5, provenance=r.provenance, stamp=r.stamp, source="test.pixel_like")
        return obs.model_copy(update={"readings": {**obs.readings, ObsChannel.HAZARDS: new}})

    body.capture = capture


@pytest.mark.parametrize("seed,safety", [(1, "minimal"), (2, "minimal"), (3, "minimal"), (1, "standard"), (4, "standard")])
async def test_the_portal_is_cast_and_lit_with_the_live_hazard_reading(make_harness, run_skill, seed, safety):
    h = await make_harness("lava_pool_portal_site", seed)
    pixel_hazards(h.body, raised=True)
    mc = MotorConfig(safety=safety)
    for sk in (FIND_LAVA, PREPARE_POOL, CAST, LIGHT):
        out = await run_skill(h, sk, motor_config=mc)
        assert out.status is OutcomeStatus.SUCCEEDED, (sk.spec.name, out.reason, out.detail)
    assert h.success(), h.metrics()
    p = h.world.player
    assert p.alive and not any(d[1] in ("lava", "fire", "burning") for d in p.damage_log)


async def test_find_lava_verifies_pixel_lava_on_the_f3_line(make_harness, run_skill):
    h = await make_harness("lava_pool_portal_site", 1)
    pixel_hazards(h.body, raised=True)
    out = await run_skill(h, FIND_LAVA, motor_config=MotorConfig(safety="minimal"))
    assert out.status is OutcomeStatus.SUCCEEDED, (out.reason, out.detail)
    pool = {tuple(c) for c in h.world.scenario_meta["pool"]}
    from rsg.core.ledger import CoordKind
    from rsg.core.units import Dimension

    rec = [e for e in h.coords.snapshot().query(CoordKind.LAVA_POOL, Dimension.OVERWORLD, include_proposed=True)][-1]
    cells = {tuple(c) for c in rec.attrs["cells"]}
    assert len(cells) >= 10 and cells <= pool  # every recorded cell is real lava (read on F3, never a pixel estimate)
