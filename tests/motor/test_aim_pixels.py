"""aim_at_detection on a body with ``aim_at_screen`` (the PixelBody path), with core doubles."""

from dataclasses import dataclass

from rsg.core.body import BodyCapabilities, BodyKind, ComposedBody, PrimitiveResult
from rsg.core.bodylock import BodyLock, Priority
from rsg.core.clock import GameClock, PauseController, PauseVariant
from rsg.core.events import EventBus
from rsg.core.ledger import CoordinateBook, InventoryLedger, WriterKey
from rsg.core.observation import Detection, F3Readout, ObsChannel, Reading
from rsg.core.predicates import default_registry
from rsg.core.provenance import Provenance
from rsg.core.knowledge import FactBase
from rsg.core.skill import CancellationToken, SkillContext
from rsg.core.testing import ManualTickSource, RecordingActuator, ScriptedSource, StaticViews, make_view, sim_ruleset, test_call
from rsg.core.units import Facing, Vec3
from rsg.motor import Motor, MotorConfig

W, H = 1280, 720


@dataclass
class ScreenAimActuator(RecordingActuator):
    """aim_at_screen moves the view so the clicked pixel drifts toward the centre (gain < 1)."""

    gain: float = 0.8
    dx: float = 180.0
    dy: float = -90.0

    async def aim_at_screen(self, px: float, py: float) -> PrimitiveResult:
        self.dx -= (px - W / 2) * self.gain
        self.dy -= (py - H / 2) * self.gain
        return self._rec("aim_at_screen", px, py, ticks=1)


async def _rig():
    ticks = ManualTickSource()
    clock = GameClock(tick_source=ticks)
    clock.start()
    act = ScreenAimActuator(ticks=ticks)

    def det(frame, stamp):
        d = Detection(cls="entity.minecraft.blaze", center_px=(W / 2 + act.dx, H / 2 + act.dy), yaw_offset_deg=act.dx / 20, pitch_offset_deg=act.dy / 20, confidence=0.95, track_id=4)
        return Reading.ok((d,), provenance=Provenance.PIXEL_DETECTOR, stamp=stamp, source="detector")

    def f3(frame, stamp):
        return Reading.ok(F3Readout(xyz=Vec3(0.5, 64, 0.5), facing=Facing(0, 0)), provenance=Provenance.PIXEL_OVERLAY, stamp=stamp, source="f3")

    sources = [ScriptedSource(ObsChannel.DETECTIONS, Provenance.PIXEL_DETECTOR, fn=det), ScriptedSource(ObsChannel.F3, Provenance.PIXEL_OVERLAY, fn=f3)]
    caps = BodyCapabilities(kind=BodyKind.PIXEL, channels=frozenset(s.channel for s in sources), has_frames=False, aim_at_screen=True, can_pause=True, pause_variants=frozenset({PauseVariant.ESC_MENU}))
    body = ComposedBody(kind=BodyKind.PIXEL, capabilities=caps, actuator=act, sources=sources, clock=clock)
    ruleset = sim_ruleset()
    bus = EventBus()
    lock = BodyLock(body)
    lease = await lock.acquire("skill:test", Priority.SKILL)
    writer = WriterKey("worldmodel")
    ctx = SkillContext(
        call=test_call("motor.aim_at_detection"),
        body=lease.body,
        clock=clock,
        pause=PauseController(ruleset, clock, body, publish=bus.publish),
        views=StaticViews(make_view()),
        inventory=InventoryLedger(writer, ruleset.mode),
        coords=CoordinateBook(writer, ruleset.mode),
        bus=bus,
        facts=FactBase.load_core(),
        predicates=default_registry(),
        ruleset=ruleset,
        cancel=CancellationToken(),
    )
    return ctx, act


async def test_aim_at_detection_by_screen_pixels():
    ctx, act = await _rig()
    m = Motor(ctx, config=MotorConfig(screen_px=(W, H)))
    s = await m.mc.snap()
    target = s.detections[0]
    res = await m.aim.aim_at_detection(target, tol_px=2.0)
    assert res.ok, res
    assert res.data["mode"] == "pixels"
    assert abs(act.dx) <= 2.0 and abs(act.dy) <= 2.0
    assert "aim_at_screen" in act.names() and "look" not in act.names()
    assert res.evidence[0].provenance is Provenance.PIXEL_DETECTOR
    assert not ctx.clock.paused and ctx.clock.pause_count == res.data["steps"]
