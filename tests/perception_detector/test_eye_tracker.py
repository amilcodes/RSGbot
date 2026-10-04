"""Thrown-eye tracking on synthetic frame sequences (sprite + purple particles)."""

import math

import cv2
import numpy as np
import pytest

from rsg.core.observation import EyeBehaviour, EyeOutcome, EyeThrow
from rsg.core.stamp import Stamp
from rsg.core.units import Facing, Vec3
from rsg.perception.detector.camera import CameraModel
from rsg.perception.vision import synthetic as syn
from rsg.perception.vision.colour import ColourBook
from rsg.perception.vision.eye import EyeSpriteDetector, EyeThrowTracker


def _frame(pos, palettes, *, particles: bool = True, seed: int = 0, size: float = 16.0) -> np.ndarray:
    img = syn.noise_background(720, 1280, seed=1)
    if pos is not None:
        if particles:
            syn.draw_particles(img, pos, 40, 40.0, palettes["particles"], seed=seed)
        syn.draw_sprite(img, pos, size, palettes["eye"], seed=seed)
    return img


def _run(track, det, cam, positions, palettes, *, facing=None, start_tick=0, position=None):
    out = []
    for i, (pos, parts) in enumerate(positions):
        img = _frame(pos, palettes, particles=parts, seed=i)
        cand = det.detect(img)
        tick = start_tick + i
        out.append(track.update(cand, Stamp(tick=tick, wall=tick / 20.0), camera=cam, facing=facing, position=position, frame_height=720))
    return out


def rising_path():
    flight = [((640.0, 420.0 - 12.0 * t), True) for t in range(20)]
    hover = [((640.0, 420.0 - 12.0 * 19), True)] * 6
    gone = [(None, False)] * 4
    return flight + hover + gone


def sinking_path():
    launch = [((640.0, 420.0 - 8.0 * t), True) for t in range(5)]
    down = [((640.0, 388.0 + 6.0 * t), True) for t in range(1, 16)]
    hover = [((640.0, 478.0), True)] * 6
    fall = [((640.0, 478.0 + 3.0 * t), False) for t in range(1, 5)]
    return launch + down + hover + fall


def test_detector_finds_the_sprite_with_particle_support(book: ColourBook, palettes) -> None:
    det = EyeSpriteDetector(book)
    c = det.detect(_frame((700.0, 300.0), palettes))
    assert c is not None and c.has_particles
    assert abs(c.center_px[0] - 700) <= 3 and abs(c.center_px[1] - 300) <= 3
    lone = det.detect(_frame((700.0, 300.0), palettes, particles=False))
    assert lone is not None and not lone.has_particles and lone.confidence < c.confidence
    assert det.detect(_frame(None, palettes)) is None
    assert det.detect(syn.uniform(720, 1280)) is None


def test_thin_overlay_lines_are_not_an_eye(book: ColourBook, palettes) -> None:
    img = syn.noise_background(720, 1280, seed=1)
    # F3 axis-gizmo-like thin lines in the sprite colour at the crosshair, with particles nearby
    eye_bgr = tuple(reversed(palettes["eye"][1]))
    cv2.line(img, (640, 330), (640, 390), eye_bgr, 2)
    cv2.line(img, (610, 360), (670, 360), eye_bgr, 2)
    syn.draw_particles(img, (640.0, 360.0), 40, 40.0, palettes["particles"])
    assert EyeSpriteDetector(book).detect(img) is None


def test_rising_eye_that_shatters(book: ColourBook, palettes, cam70: CameraModel) -> None:
    track = EyeThrowTracker()
    outs = _run(track, EyeSpriteDetector(book), cam70, rising_path(), palettes, facing=Facing(0.0, 0.0), position=Vec3(100.5, 70.0, -40.5))
    first = outs[0]
    assert isinstance(first, EyeThrow) and first.outcome is EyeOutcome.IN_FLIGHT and first.throw_id == 1
    assert first.thrown_from == Vec3(100.5, 70.0, -40.5)
    final = outs[-1]
    assert final is not None and final.outcome is EyeOutcome.SHATTERED
    assert final.behaviour is EyeBehaviour.RISING
    assert len(final.samples) >= 20
    assert final.aligned_facing is not None and final.alignment_error_deg is not None
    # hovering at (640, 192): straight ahead, above the crosshair
    assert abs(final.aligned_facing.yaw) < 0.3 and final.aligned_facing.pitch < -15.0


def test_sinking_eye_that_drops(book: ColourBook, palettes, cam70: CameraModel) -> None:
    track = EyeThrowTracker()
    outs = _run(track, EyeSpriteDetector(book), cam70, sinking_path(), palettes, facing=Facing(45.0, 0.0))
    final = outs[-1]
    assert final is not None and final.outcome is EyeOutcome.DROPPED
    assert final.behaviour is EyeBehaviour.SINKING


def test_behaviour_without_facing_uses_relative_elevation(book: ColourBook, palettes, cam70: CameraModel) -> None:
    outs = _run(EyeThrowTracker(), EyeSpriteDetector(book), cam70, rising_path(), palettes, facing=None)
    final = outs[-1]
    assert final is not None and final.behaviour is EyeBehaviour.RISING
    assert final.aligned_facing is None  # no absolute bearing without the facing


def test_finished_throw_is_held_then_cleared(book: ColourBook, palettes, cam70: CameraModel) -> None:
    track = EyeThrowTracker()
    det = EyeSpriteDetector(book)
    outs = _run(track, det, cam70, rising_path(), palettes, facing=Facing(0.0, 0.0))
    final = outs[-1]
    assert final is not None
    held = _run(track, det, cam70, [(None, False)] * (track.cfg.hold_frames + 2), palettes, start_tick=100)
    assert held[0] is final and held[track.cfg.hold_frames - 3] is final
    assert held[-1] is None


def test_second_throw_gets_a_new_id(book: ColourBook, palettes, cam70: CameraModel) -> None:
    track = EyeThrowTracker()
    det = EyeSpriteDetector(book)
    _run(track, det, cam70, rising_path(), palettes)
    outs = _run(track, det, cam70, sinking_path(), palettes, start_tick=200)
    assert outs[-1] is not None and outs[-1].throw_id == 2


def test_lost_track_in_flight_is_unknown(book: ColourBook, palettes, cam70: CameraModel) -> None:
    path = [((640.0, 420.0 - 12.0 * t), True) for t in range(8)] + [(None, False)] * 7
    outs = _run(EyeThrowTracker(), EyeSpriteDetector(book), cam70, path, palettes)
    assert outs[-1] is not None and outs[-1].outcome is EyeOutcome.UNKNOWN


def test_an_item_without_particles_does_not_start_a_throw(book: ColourBook, palettes, cam70: CameraModel) -> None:
    outs = _run(EyeThrowTracker(), EyeSpriteDetector(book), cam70, [((640.0, 500.0), False)] * 5, palettes)
    assert outs == [None] * 5


def test_paused_frames_do_not_fake_a_hover(book: ColourBook, palettes, cam70: CameraModel) -> None:
    track = EyeThrowTracker()
    det = EyeSpriteDetector(book)
    flight = [((640.0, 420.0 - 12.0 * t), True) for t in range(6)]
    _run(track, det, cam70, flight, palettes)
    # the world is paused: the same frame repeats with the same tick
    img = _frame((640.0, 420.0 - 12.0 * 5), palettes, seed=5)
    for _ in range(10):
        out = track.update(det.detect(img), Stamp(tick=5, wall=99.0), camera=cam70, facing=None, position=None, frame_height=720)
        assert out is not None and out.outcome is EyeOutcome.IN_FLIGHT
    assert track.active and track._state is not None and track._state.phase == "flight"


@pytest.mark.parametrize("fov", [70.0, 30.0])
def test_alignment_bearing_matches_the_sprite_ray(fov: float, book: ColourBook, palettes) -> None:
    cam = CameraModel(1280, 720, fov)
    facing = Facing(-60.0, -5.0)
    hover = (700.0, 330.0)
    path = [((640.0, 420.0 - 9.0 * t), True) for t in range(10)] + [(hover, True)] * 6 + [(None, False)] * 4
    final = _run(EyeThrowTracker(), EyeSpriteDetector(book), cam, path, palettes, facing=facing)[-1]
    assert final is not None and final.aligned_facing is not None
    truth = cam.pixel_to_offsets(*hover, facing)
    assert truth.world_yaw is not None
    tol = 3 * cam.pixel_angle_deg()
    assert abs(final.aligned_facing.yaw - truth.world_yaw) < tol
    assert final.alignment_error_deg is not None and final.alignment_error_deg < 1.0


def test_fov30_alignment_error_is_smaller(book: ColourBook, palettes) -> None:
    errs = {}
    for fov in (70.0, 30.0):
        cam = CameraModel(1280, 720, fov)
        path = [((640.0, 420.0 - 9.0 * t), True) for t in range(10)] + [((641.0, 340.0), True)] * 6 + [(None, False)] * 4
        final = _run(EyeThrowTracker(), EyeSpriteDetector(book), cam, path, palettes, facing=Facing(0.0, 0.0))[-1]
        assert final is not None and final.alignment_error_deg is not None
        errs[fov] = final.alignment_error_deg
    assert errs[30.0] < errs[70.0]
    assert math.isfinite(errs[30.0])


# --- ego-motion: the camera turns while the eye flies / hovers ---------------------------------------------


def _px(cam: CameraModel, facing: Facing, ang: tuple[float, float]) -> tuple[float, float] | None:
    d = Facing(*ang).direction()
    p = cam.project_point(Vec3(0.0, 0.0, 0.0), facing, Vec3(50 * d.x, 50 * d.y, 50 * d.z))
    if p is None or not (0 <= p[0] < cam.width and 0 <= p[1] < cam.height):
        return None
    return p[0], p[1]


def _run_world(book, palettes, cam, steps):
    """steps: (eye world (yaw, pitch) or None, particles, camera facing) per frame."""
    track, det = EyeThrowTracker(), EyeSpriteDetector(book)
    outs = []
    for i, (ang, parts, facing) in enumerate(steps):
        pos = _px(cam, facing, ang) if ang is not None else None
        img = _frame(pos, palettes, particles=parts, seed=i)
        outs.append(track.update(det.detect(img), Stamp(tick=i, wall=i / 20.0), camera=cam, facing=facing, position=None, frame_height=720))
    return outs


def _flight(n: int = 12) -> list[tuple[float, float]]:
    return [(2.0, 3.0 - 0.8 * t) for t in range(n)]  # rising: pitch decreasing (looking up is negative)


def test_camera_turn_during_hover_keeps_the_throw(book: ColourBook, palettes, cam30: CameraModel) -> None:
    hover = (2.0, 3.0 - 0.8 * 11)
    steps = [(a, True, Facing(0.0, 0.0)) for a in _flight()]
    steps += [(hover, True, Facing(0.0, 0.0))] * 5
    # the alignment skill turns 8 degrees onto the eye while it hovers (sprite stays visible with particles)
    steps += [(hover, True, Facing(2.0 * k, -1.5 * k)) for k in range(1, 5)]
    steps += [(hover, True, Facing(8.0, -6.0))] * 3
    steps += [(None, False, Facing(8.0, -6.0))] * 4
    outs = _run_world(book, palettes, cam30, steps)
    ids = {o.throw_id for o in outs if o is not None}
    assert ids == {1}
    assert all(o is not None and o.outcome is EyeOutcome.IN_FLIGHT for o in outs[: len(steps) - 4])
    final = outs[-1]
    assert final is not None and final.outcome is EyeOutcome.SHATTERED and final.behaviour is EyeBehaviour.RISING
    assert final.aligned_facing is not None
    assert abs(final.aligned_facing.yaw - hover[0]) < 0.2 and abs(final.aligned_facing.pitch - hover[1]) < 0.2


def test_camera_turn_during_flight_keeps_the_behaviour(book: ColourBook, palettes, cam30: CameraModel) -> None:
    fl = _flight()
    steps = [(a, True, Facing(0.6 * i, 0.0)) for i, a in enumerate(fl)]  # the camera pans while the eye climbs
    steps += [(fl[-1], True, Facing(6.6, 0.0))] * 5 + [(None, False, Facing(6.6, 0.0))] * 4
    outs = _run_world(book, palettes, cam30, steps)
    assert {o.throw_id for o in outs if o is not None} == {1}
    final = outs[-1]
    assert final is not None and final.behaviour is EyeBehaviour.RISING and final.outcome is EyeOutcome.SHATTERED


def test_eye_out_of_view_while_turning_is_not_a_shatter(book: ColourBook, palettes, cam30: CameraModel) -> None:
    hover = (2.0, -5.8)
    steps = [(a, True, Facing(0.0, 0.0)) for a in _flight()]
    steps += [(hover, True, Facing(0.0, 0.0))] * 5
    steps += [(hover, True, Facing(40.0, 0.0))] * 6  # looked away: the eye is outside the 30-degree view
    steps += [(hover, True, Facing(1.0, -4.0))] * 3  # back on it
    outs = _run_world(book, palettes, cam30, steps)
    assert {o.throw_id for o in outs if o is not None} == {1}
    assert all(o is not None and o.outcome is EyeOutcome.IN_FLIGHT for o in outs)


def test_pitch_change_before_vanishing_is_still_a_shatter(book: ColourBook, palettes, cam30: CameraModel) -> None:
    hover = (2.0, -5.8)
    steps = [(a, True, Facing(0.0, 0.0)) for a in _flight()]
    steps += [(hover, True, Facing(0.0, 0.0))] * 5
    # particles stop for two frames while the camera pitches up (the sprite moves DOWN on screen), then it vanishes
    steps += [(hover, False, Facing(0.0, -2.0)), (hover, False, Facing(0.0, -4.0))]
    steps += [(None, False, Facing(0.0, -4.0))] * 4
    final = _run_world(book, palettes, cam30, steps)[-1]
    assert final is not None and final.outcome is EyeOutcome.SHATTERED


def test_alignment_error_includes_facing_quantisation_and_lag(book: ColourBook, palettes, cam30: CameraModel) -> None:
    from rsg.perception.vision.eye import EyeConfig

    path = [((640.0, 420.0 - 9.0 * t), True) for t in range(10)] + [((641.0, 340.0), True)] * 6 + [(None, False)] * 4
    base = _run(EyeThrowTracker(EyeConfig(facing_quantum_deg=0.0)), EyeSpriteDetector(book), cam30, path, palettes, facing=Facing(0.0, 0.0))[-1]
    quant = _run(EyeThrowTracker(EyeConfig(facing_quantum_deg=0.1)), EyeSpriteDetector(book), cam30, path, palettes, facing=Facing(0.0, 0.0))[-1]
    assert base is not None and quant is not None and base.alignment_error_deg is not None and quant.alignment_error_deg is not None
    assert quant.alignment_error_deg > base.alignment_error_deg
    assert quant.alignment_error_deg ** 2 == pytest.approx(base.alignment_error_deg ** 2 + 2 * (0.1 / math.sqrt(12)) ** 2, rel=1e-6)
