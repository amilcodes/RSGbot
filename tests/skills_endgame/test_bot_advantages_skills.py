"""Skill-side pieces of the bot advantages (flags OFF by default): the F3+C reader's safety,
the precise-eye ledger anchoring against a simulated client, the pie-ray threshold."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import numpy as np

from rsg.calculators.yaw_ledger import LATTICE_SENSITIVITY, AxisLedger, java_fixed, mc_wrap_degrees_f32, turn_step_deg
from rsg.core.body import LookMode, PrimitiveResult
from rsg.core.errors import InputDenied
from rsg.core.input_policy import Chord
from rsg.core.units import Facing
from rsg.skills.endgame.config import EndgameConfig
from rsg.skills.endgame.f3c_reader import F3CReader, MemoryClipboard
from rsg.skills.endgame.pie_ray import otsu_threshold
from rsg.skills.endgame.precise_eye import PreciseEye, PreciseSession

F3C_TEXT = "/execute in minecraft:overworld run tp @s 1.30 64.00 2.70 -1929.02 0.00"


def test_flags_default_off() -> None:
    c = EndgameConfig()
    assert c.precise_eye is False and c.precise_f3c is False and c.ballistics_v2 is False


class ChordBody:
    def __init__(self, clip: MemoryClipboard, *, deny: bool = False, slow: float = 0.0, tap: float = 0.05) -> None:
        self.clip = clip
        self.deny = deny
        self.slow = slow
        self.tuning = SimpleNamespace(key_tap_s=tap)
        self.released = 0
        self.t = 0.0

    async def press_chord(self, chord: Chord) -> PrimitiveResult:
        assert chord is Chord.F3_C
        if self.deny:
            raise InputDenied("f3+c is denied by the ruleset input policy")
        self.t += self.slow
        self.clip.set_text(F3C_TEXT)
        return PrimitiveResult.success()

    async def release_all(self) -> PrimitiveResult:
        self.released += 1
        return PrimitiveResult.success()


async def _nosleep(_s: float) -> None:
    return None


def test_f3c_reader_off_by_default_and_restores_the_clipboard() -> None:
    clip = MemoryClipboard({"public.utf8-plain-text": b"user text", "public.png": b"\x89PNG"})
    body = ChordBody(clip)
    assert asyncio.run(F3CReader(body, clip).read()) is None  # flag off
    r = F3CReader(body, clip, enabled=True, clock=lambda: body.t, sleep=_nosleep)
    reading = asyncio.run(r.read())
    assert reading is not None and reading.yaw_text == "-1929.02"
    assert clip.items == [{"public.utf8-plain-text": b"user text", "public.png": b"\x89PNG"}]  # put back, every type


def test_f3c_reader_disables_itself_on_denial_long_chord_or_slow_tap() -> None:
    clip = MemoryClipboard({"public.utf8-plain-text": b"keep"})
    r = F3CReader(ChordBody(clip, deny=True), clip, enabled=True, sleep=_nosleep)
    assert asyncio.run(r.read()) is None and not r.available and "input policy" in (r.disabled_reason or "")
    body = ChordBody(clip, slow=0.5)
    r = F3CReader(body, clip, enabled=True, clock=lambda: body.t, sleep=_nosleep)
    asyncio.run(r.read())
    assert not r.available and body.released == 1
    assert clip.text() == "keep"
    r = F3CReader(ChordBody(clip, tap=0.4), clip, enabled=True)
    assert not r.available and "tap" in (r.disabled_reason or "")
    r = F3CReader(ChordBody(clip), clip, enabled=True, user_active=lambda: True, sleep=_nosleep)
    assert asyncio.run(r.read()) is None and r.available


# --- precise eye: ledger anchoring against a simulated client ----------------------------------------------


class SimClient:
    """Float32 yaw, counts in, F3 text out (as perception parses it into a Facing)."""

    def __init__(self, start_index: int) -> None:
        self.step = turn_step_deg(LATTICE_SENSITIVITY)
        self.yaw = np.float32(start_index / 64.0)
        self.misread_next = False

    def facing(self) -> Facing:
        txt = java_fixed(mc_wrap_degrees_f32(float(self.yaw)), 1)
        return Facing(float(txt), 0.0)


class SimBody:
    def __init__(self, client: SimClient) -> None:
        self.c = client

    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode) -> PrimitiveResult:
        assert mode is LookMode.REL
        counts = int(round(yaw_deg * 64.0))
        self.c.yaw = np.float32(float(self.c.yaw) + counts * self.c.step)
        return PrimitiveResult.success(detail={"counts": [counts, 0]})


def _fake_run(client: SimClient) -> SimpleNamespace:
    notes: list[str] = []

    async def snap(*_need: object) -> SimpleNamespace:
        return SimpleNamespace(facing=client.facing(), eye=None)

    async def noop(*_a: object) -> None:
        return None

    mc = SimpleNamespace(ensure_running=noop, wait=noop)
    return SimpleNamespace(ctx=SimpleNamespace(body=SimBody(client)), mc=mc, snap=snap, note=notes.append, notes=notes)


def test_precise_eye_anchor_makes_the_yaw_exact() -> None:
    rng = np.random.default_rng(2)
    for _ in range(25):
        client = SimClient(int(rng.integers(-30000, 30000)))
        run = _fake_run(client)
        pe = PreciseEye(run, PreciseSession(AxisLedger(1.0 / 64.0)))
        asyncio.run(pe._anchor(max_reads=8))
        assert pe.s.ledger.exact
        assert pe.s.ledger.value_deg() == mc_wrap_degrees_f32(float(client.yaw))
        assert pe.s.reads <= 6


def test_otsu_threshold_needs_two_separated_levels() -> None:
    assert otsu_threshold([0.1, 0.12, 0.09, 0.11, 2.4, 2.6, 2.5]) is not None
    assert otsu_threshold([0.1, 0.12, 0.09, 0.11, 0.1]) is None


# --- precise eye end to end on a synthetic frame (anchor, centre, grab, register, bearing) -------------------


def test_precise_eye_measures_the_true_bearing_on_a_synthetic_frame() -> None:
    import math

    from rsg.calculators.eye_subpixel import disc_template, render_sprite_mask
    from rsg.core.units import Vec3
    from rsg.perception.detector.camera import CameraModel

    W, H = 1440, 872
    cam = CameraModel(W, H, 30.0)
    client = SimClient(int(np.random.default_rng(4).integers(-20000, 20000)))
    cam_pos = Vec3(100.3, 71.62, -50.7)
    true_bearing = mc_wrap_degrees_f32(float(client.yaw)) + 2.3  # the eye is 2.3 degrees off the start facing
    h = 9.0
    eye = Vec3(cam_pos.x - h * math.sin(math.radians(true_bearing)), cam_pos.y + 2.0, cam_pos.z + h * math.cos(math.radians(true_bearing)))
    pitch = -12.5

    def frame_now() -> np.ndarray:
        img = np.zeros((H, W, 3), dtype=np.uint8)
        out = render_sprite_mask(cam, cam_pos, Facing(float(client.yaw), pitch), eye, disc_template(), supersample=1)
        assert out is not None
        m, (x0, y0) = out
        ys, xs = np.nonzero(m >= 0.5)
        ok = (ys + y0 >= 0) & (ys + y0 < H) & (xs + x0 >= 0) & (xs + x0 < W)
        img[ys[ok] + y0, xs[ok] + x0] = (40, 200, 60)
        return img

    class Model:
        def mask(self, bgr: np.ndarray) -> np.ndarray:
            return ((bgr[..., 1] > 150) & (bgr[..., 0] < 100)).astype(np.uint8) * 255

    class Src:
        async def grab(self) -> SimpleNamespace:
            return SimpleNamespace(pixels=frame_now())

    def eye_reading() -> SimpleNamespace:
        p = cam.project_point(cam_pos, Facing(float(client.yaw), pitch), eye)
        off = cam.pixel_to_offsets(p[0], p[1], pitch=pitch)
        smp = SimpleNamespace(center_px=(p[0], p[1]), yaw_offset_deg=off.yaw_offset_deg, pitch_offset_deg=off.pitch_offset_deg)
        return SimpleNamespace(throw_id=7, samples=[smp])

    body = SimBody(client)
    body.capture_source = Src()  # type: ignore[attr-defined]
    body.sources = [SimpleNamespace(sprites=SimpleNamespace(book=SimpleNamespace(get=lambda name: Model() if name == "eye_sprite" else None)))]  # type: ignore[attr-defined]
    notes: list[str] = []

    async def snap(*_need: object) -> SimpleNamespace:
        f = client.facing()
        return SimpleNamespace(facing=Facing(f.yaw, round(pitch, 1)), eye=eye_reading(), fov=lambda: 30.0)

    async def noop(*_a: object) -> None:
        return None

    from rsg.calculators.yaw_ledger import AxisLedger as _L

    run = SimpleNamespace(ctx=SimpleNamespace(body=body, extras={}), mc=SimpleNamespace(ensure_running=noop, wait=noop, config=SimpleNamespace(screen_px=(W, H)), ctx=SimpleNamespace(extras={})), snap=snap, note=notes.append)
    import rsg.skills.endgame.precise_eye as pe_mod

    orig = pe_mod.fov_in_force
    pe_mod.fov_in_force = lambda mc, s=None: 30.0  # type: ignore[assignment]
    try:
        pe = PreciseEye(run, PreciseSession(_L(1.0 / 64.0)))
        asyncio.run(pe._anchor(8))
        pb = asyncio.run(pe.measure(7, frames=2, centre_tol_deg=1.0))
    finally:
        pe_mod.fov_in_force = orig  # type: ignore[assignment]
    assert pb is not None, notes
    err = (pb.bearing_deg - true_bearing + 180.0) % 360.0 - 180.0
    assert abs(err) < max(0.01, 4 * pb.sigma_deg), (err, pb.sigma_deg, pb.components)
    assert abs(pb.offset_deg) < 1.0  # centred by exact counts before measuring
