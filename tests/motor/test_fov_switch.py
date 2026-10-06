"""FOV switching through the options menu (rsg.motor.fov, set_fov verified by the slider label)
and the FOV every pixel -> angle conversion uses (the run's client profile, not a 70 default)."""

from __future__ import annotations

from rsg.bodies.sim.testkit import flat_world
from rsg.core.config import ClientSettingsProfile
from rsg.core.observation import ObsChannel, Observation, Reading, ScreenState, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.ruleset import TimingTier
from rsg.motor import FOV_EXTRA_KEY, MotorConfig
from rsg.motor import fov as F
from rsg.motor.primitives import aim
from rsg.motor.result import MotorResult
from rsg.motor.sense import Snapshot

LANG = {"options.fov.min": "Normal", "options.fov.max": "Quake Pro"}


def _label(v: float) -> str:
    return LANG["options.fov.max"] if v == 110 else LANG["options.fov.min"] if v == 70 else str(int(v))


def _with_options_screen(r, *, stuck_at: float | None = None) -> None:
    """While the world is paused, the capture shows the Options screen with the FOV slider label
    (the pixel body's ScreenState.values); ``stuck_at`` makes the label show that value instead."""
    w = r.world
    body = r.ctx.body
    orig = body.capture

    async def capture() -> Observation:
        obs = await orig()
        if not r.h.clock.paused:
            return obs
        shown = w.client.fov if stuck_at is None else stuck_at
        st = ScreenState(screen=ScreenType.OPTIONS, values={"options.fov": _label(shown)})
        readings = dict(obs.readings)
        readings[ObsChannel.SCREEN] = Reading.ok(st, provenance=Provenance.PIXEL_GUI, stamp=obs.stamp, source="perception.gui.screen")
        return Observation(frame_id=obs.frame_id, stamp=obs.stamp, body_kind=obs.body_kind, readings=readings, extras=obs.extras)

    body.capture = capture


def test_fov_from_label() -> None:
    assert F.fov_from_label("85") == 85
    assert F.fov_from_label("Quake Pro", LANG) == 110 and F.fov_from_label("Normal", LANG) == 70
    assert F.fov_from_label("Quake Pro") is None  # words need the language table
    assert F.fov_from_label(None, LANG) is None and F.fov_from_label("Wide", LANG) is None


async def test_fov_in_force_order(rig) -> None:
    r = await rig(flat_world(seed=1))
    mc = r.mc
    assert F.fov_in_force(mc) == 70.0  # the simulator's client (SimHarness profile_extras)
    assert F.client_profile(None).fov_normal == 110  # outside a run: the class default, Quake Pro
    r2 = await rig(flat_world(seed=1), client_profile=ClientSettingsProfile(fov_normal=90, window_width=2880, window_height=1744))
    assert F.fov_in_force(r2.mc) == 90.0 and aim.screen_size(r2.mc) == (2880, 1744)
    assert aim.vertical_fov(r2.mc) == 90.0
    r3 = await rig(flat_world(seed=1), config=MotorConfig(fov_deg=75.0))
    assert F.fov_in_force(r3.mc) == 75.0
    F.declare(r3.mc, 30.0, verified=True)  # what the run's set_fov left in force beats the config
    assert F.fov_in_force(r3.mc) == 30.0
    obs = await r3.ctx.body.capture()
    reading = Reading.ok(40.0, provenance=Provenance.SIM, stamp=obs.stamp, source="perception.settings")
    snap = Snapshot(Observation(frame_id=obs.frame_id, stamp=obs.stamp, body_kind=obs.body_kind, readings=obs.readings, extras={FOV_EXTRA_KEY: reading}))
    assert F.fov_in_force(r3.mc, snap) == 40.0  # perception's reading first


async def test_set_fov_is_verified_by_the_slider_label(rig) -> None:
    r = await rig(flat_world(seed=2), lang=LANG)
    _with_options_screen(r)
    res = await r.m.settings.set_fov(30)
    assert res.ok and res.verified and res.data["verified_by"] == "slider_label" and res.data["fov_label"] == 30
    assert r.world.client.fov == 30.0 and not r.h.clock.paused
    st = r.ctx.extras[F.FOV_STATE_EXTRA]
    assert st.in_force == 30.0 and st.verified
    r110 = await rig(flat_world(seed=2), lang=LANG, client_profile=ClientSettingsProfile(fov_normal=110))
    _with_options_screen(r110)
    assert (await r110.m.settings.set_fov(30)).ok
    res = await r110.m.settings.restore_fov()  # back to the profile's 110 ("Quake Pro" label)
    assert res.ok and res.verified and res.data["fov_label"] == 110 and r110.world.client.fov == 110.0 and F.fov_in_force(r110.mc) == 110.0


async def test_set_fov_fails_when_the_label_shows_another_value(rig) -> None:
    r = await rig(flat_world(seed=3), lang=LANG)
    _with_options_screen(r, stuck_at=70.0)
    res = await r.m.settings.set_fov(30)
    assert not res.ok and res.reason == "motor.fov_unverified" and res.data["slider_clicks"] == 2
    assert not r.h.clock.paused  # its own pause was resumed
    assert F.fov_in_force(r.mc) == 70.0  # what the client really shows


async def test_at_fov_switches_and_restores(rig) -> None:
    r = await rig(flat_world(seed=4))
    seen: list[float] = []

    async def body() -> MotorResult:
        seen.append(r.world.client.fov)
        assert F.fov_in_force(r.mc) == 30.0
        return MotorResult.success([], data={"x": 1})

    res = await aim.at_fov(r.mc, 30.0, body)
    assert seen == [30.0] and res.ok and res.data["x"] == 1
    sw = res.data["fov_switch"]
    assert sw["requested"] == 30 and sw["restore_to"] == 70 and sw["restored"] is True  # back to what was in force
    assert r.world.client.fov == 70.0 and F.fov_in_force(r.mc) == 70.0
    pauses = r.h.clock.pause_count
    res = await aim.at_fov(r.mc, 70.0, _ok)  # already in force: no menu trip
    assert r.h.clock.pause_count == pauses and "fov_switch" not in res.data
    rt = await rig(flat_world(seed=4), tier=TimingTier.REALTIME)
    before = rt.world.client.fov
    res = await aim.at_fov(rt.mc, 30.0, lambda: _ok())
    assert "fov_switch" not in res.data and rt.world.client.fov == before  # no menus in the realtime tier


async def _ok() -> MotorResult:
    return MotorResult.success([])


def test_declare_reaches_the_raw_body_behind_a_lease() -> None:
    class Raw:
        fov = None

        def declare_fov(self, v: float) -> None:
            self.fov = v

    class Lock:
        raw_body = Raw()

    class Lease:
        _lock = Lock()

    class Leased:
        _lease = Lease()

    class Ctx:
        extras: dict = {}
        body = Leased()

    class MC:
        ctx = Ctx()
        config = MotorConfig()

        @property
        def body(self):  # noqa: ANN202
            return self.ctx.body

    mc = MC()
    F.declare(mc, 30.0, verified=False)  # type: ignore[arg-type]
    assert Lock.raw_body.fov == 30.0 and mc.ctx.extras[F.FOV_STATE_EXTRA].in_force == 30.0


async def test_align_on_eye_uses_the_fov_actually_in_force(rig, monkeypatch) -> None:
    """After a switch the alignment runs at 30; in the realtime tier (no options menu) it runs at the
    FOV still rendered, not at the profile's alignment FOV."""
    seen: list[float | None] = []

    async def fake_align(mc, *, tol_deg=None, alignment_fov=None, **kw) -> MotorResult:
        seen.append(alignment_fov)
        return MotorResult.success([])

    monkeypatch.setattr(aim, "align_on_eye", fake_align)
    r = await rig(flat_world(seed=5))
    assert (await aim.align_on_eye_at_fov(r.mc)).ok
    assert seen[-1] == 30.0 and r.world.client.fov == 70.0  # switched for the block, restored after
    rt = await rig(flat_world(seed=5), tier=TimingTier.REALTIME)
    assert (await aim.align_on_eye_at_fov(rt.mc)).ok
    assert seen[-1] == F.fov_in_force(rt.mc) == 70.0 and rt.world.client.fov == 70.0
