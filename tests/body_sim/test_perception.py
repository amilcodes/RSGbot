"""Perception parity: what the SimBody reports is what a pixel body could perceive.

No made-up values (unknown F3/HUD fields are None), block light read as block light, the
"pixel" detection profile (noisy quantised distances, size/occlusion confidence, no world
coordinates, line of sight for breath clouds) and an eye track that only knows what the
player saw or heard.
"""

import math

import pytest

from rsg.bodies.sim import perception as P
from rsg.bodies.sim.entities import AreaCloud
from rsg.bodies.sim.testkit import chest, fill, flat_world, give, place_player, set_block
from rsg.core.observation import EyeBehaviour, EyeOutcome
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3, facing_to

OW = Dimension.OVERWORLD


def _look_at(w, x, y, z):
    p = w.player
    f = facing_to(Vec3(*p.eye()), Vec3(x, y, z))
    p.yaw, p.pitch = f.yaw, f.pitch


def test_f3_reports_block_light_separately_from_daylight():
    w = flat_world(1, day_time=6000)
    place_player(w, 0.5, 70, 0.5)
    f3 = P.f3_readout(w)
    assert f3.light_sky == 15 and f3.light_block == 0 and f3.light_client == 15
    set_block(w, 1, 70, 0, "minecraft:torch")
    f3 = P.f3_readout(w)
    # eye cell (0, 71, 0) is 2 taxicab steps from the torch: 14 - 2
    assert f3.light_block == int(w.rules.daycycle["torch_light"]) - 2
    assert f3.light_sky == 15 and f3.light_client == 15
    assert f3.local_difficulty is None and f3.fps is None


def _chest_in_view(profile):
    w = flat_world(2, perception_profile=profile)
    place_player(w, 0.5, 70, 0.5)
    chest(w, 0, 70, 6, [])
    _look_at(w, 0.5, 70.5, 6.5)
    dets = [d for d in P.detections(w) if d.cls == "block.minecraft.chest"]
    assert len(dets) == 1
    return w, dets[0]


def test_pixel_profile_detections_carry_no_world_coordinates_and_noisy_quantised_distance():
    w, d = _chest_in_view("pixel")
    assert w.config.perception_profile == "pixel"  # the default
    assert not [t for t in d.tags if t.startswith("pos:")]
    q = float(w.rules.perception["distance_quantum_blocks"])
    assert d.distance_est is not None and abs(d.distance_est / q - round(d.distance_est / q)) < 1e-9
    true = math.dist(w.player.eye(), (0.5, 70.5, 6.5))
    assert abs(d.distance_est - true) <= true * float(w.rules.perception["distance_rel_sigma_max"]) * 4 + q
    assert float(w.rules.perception["min_confidence"]) <= d.confidence <= 1.0
    # deterministic: the same tick and object give the same estimate
    again = [x for x in P.detections(w) if x.cls == "block.minecraft.chest"][0]
    assert again.distance_est == d.distance_est and again.confidence == d.confidence


def test_oracle_profile_keeps_exact_distance_and_block_coordinates():
    w, d = _chest_in_view("oracle")
    assert "pos:0,70,6" in d.tags and d.confidence == 1.0
    assert d.distance_est == pytest.approx(math.dist(w.player.eye(), (0.5, 70.5, 6.5)), abs=1e-3)


def test_pixel_distance_error_grows_as_the_object_shrinks():
    near, far = [], []
    for seed in range(30):
        w = flat_world(100 + seed, half=40, clear=20)
        place_player(w, 0.5, 70, 0.5)
        chest(w, 0, 70, 4, [])
        chest(w, 1, 70, 28, [])
        _look_at(w, 1.0, 70.5, 16.0)
        eye = w.player.eye()
        truths = {4: math.dist(eye, (0.5, 70.5, 4.5)), 28: math.dist(eye, (1.5, 70.5, 28.5))}
        for d in P.detections(w):
            if d.cls != "block.minecraft.chest":
                continue
            which = 4 if (d.center_px is not None and d.center_px[1] > w.config.window[1] / 2) else 28
            (near if which == 4 else far).append(abs(d.distance_est - truths[which]) / truths[which])
    assert len(near) == 30 and len(far) >= 20  # a few far chests sit behind terrain
    assert sum(far) / len(far) > sum(near) / len(near)


def test_breath_clouds_need_line_of_sight():
    w = flat_world(3)
    place_player(w, 0.5, 70, 0.5)
    cloud = w.spawn(AreaCloud(OW, 0.5, 70.0, 8.5, 3.0, 200, 3.0))
    _look_at(w, 0.5, 70.3, 8.5)
    assert any(d.cls == cloud.detection_cls() for d in P.detections(w))
    fill(w, -6, 70, 3, 6, 75, 3, "minecraft:stone")  # an opaque wall between
    assert not any(d.cls == cloud.detection_cls() for d in P.detections(w))


def _throw_eye(seed, *, watch, shatter_chance=0.0):
    w = flat_world(seed, half=30, clear=20, fact_overrides={"eye.shatter_chance": shatter_chance})
    place_player(w, 0.5, 70, 0.5)
    give(w, ("minecraft:ender_eye", 1))
    w.player.pitch = -10.0
    w.press_use()
    w.release_use()
    state = P.EyeTrackState()
    rec = w.eye_throws[-1]
    eye = w.entities[rec["entity"]]
    out = None
    for _ in range(int(w.rules.eye["flight_ticks"]) + 20):
        w.step()
        if watch and not eye.removed:
            _look_at(w, *eye.center())
        elif not watch:
            w.player.pitch = 90.0  # staring at the floor: never sees the eye
        out = P.eye_track(w, state, Stamp(tick=w.tick, wall=0.0))
    return w, rec, out


def test_an_unseen_eye_reports_unknown_behaviour_and_outcome():
    w, rec, out = _throw_eye(4, watch=False)
    assert rec["outcome"] == "dropped"
    assert out.samples == () and out.behaviour is EyeBehaviour.UNKNOWN and out.outcome is EyeOutcome.UNKNOWN


def test_a_watched_eye_reports_the_behaviour_derived_from_its_sightings():
    w, rec, out = _throw_eye(5, watch=True)
    assert len(out.samples) >= 3
    assert out.behaviour is (EyeBehaviour.RISING if rec["rising"] else EyeBehaviour.SINKING)
    assert out.outcome is EyeOutcome.DROPPED


def test_eye_detections_carry_no_rising_or_sinking_label():
    w = flat_world(6, half=30, clear=20)
    place_player(w, 0.5, 70, 0.5)
    give(w, ("minecraft:ender_eye", 1))
    w.player.pitch = -10.0
    w.press_use()
    w.release_use()
    eye = w.entities[w.eye_throws[-1]["entity"]]
    w.run(15)
    _look_at(w, *eye.center())
    dets = [d for d in P.detections(w) if d.cls == "eye_of_ender"]
    assert dets and not {"rising", "sinking"} & set(dets[0].tags)


def test_a_heard_shatter_is_reported_even_unseen():
    w, rec, out = _throw_eye(7, watch=False, shatter_chance=1.0)
    assert rec["outcome"] == "shattered"
    assert out.outcome is EyeOutcome.SHATTERED and out.behaviour is EyeBehaviour.UNKNOWN
