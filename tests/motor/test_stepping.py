"""Move-pause-check on core test doubles: act running, read before the menu, pause, resume at the end."""

from dataclasses import dataclass, field

from rsg.core.body import LookMode, PrimitiveResult
from rsg.core.clock import PauseVariant
from rsg.core.observation import F3Readout, ObsChannel, Reading
from rsg.core.outcome import OutcomeStatus
from rsg.core.provenance import Provenance
from rsg.core.ruleset import TimingTier
from rsg.core.skill import run_skill_call
from rsg.core.testing import RecordingActuator, ScriptedSource, build_test_harness, test_call
from rsg.core.units import Facing, Vec3, wrap_degrees
from rsg.motor import Motor, MotorContext, Stepper
from rsg.motor.skills import MOTOR_SKILLS


@dataclass
class TurningActuator(RecordingActuator):
    """A mouse with an unknown gain: REL looks turn ``gain`` x the command."""

    gain: float = 1.0
    yaw: float = 0.0
    pitch: float = 0.0
    frozen: bool = False
    log: list[str] = field(default_factory=list)

    async def look(self, yaw_deg: float, pitch_deg: float, mode: LookMode) -> PrimitiveResult:
        self.log.append("look")
        if not self.frozen:
            if mode is LookMode.REL:
                self.yaw = wrap_degrees(self.yaw + yaw_deg * self.gain)
                self.pitch = max(-90.0, min(90.0, self.pitch + pitch_deg * self.gain))
            else:
                self.yaw, self.pitch = yaw_deg, pitch_deg
        return self._rec("look", yaw_deg, pitch_deg, mode, ticks=1)

    async def pause(self, variant: PauseVariant) -> PrimitiveResult:
        self.log.append("pause")
        return await super().pause(variant)

    async def resume(self) -> PrimitiveResult:
        self.log.append("resume")
        return await super().resume()


def make(tier=TimingTier.PAUSE, gain=1.0, frozen=False):
    act = TurningActuator(gain=gain, frozen=frozen)

    def f3(frame, stamp):
        if act.paused:  # the Esc menu covers the overlay
            return Reading.unknown(provenance=Provenance.PIXEL_OVERLAY, stamp=stamp, source="f3", detail="pause menu")
        fac = Facing(round(act.yaw, 1), round(act.pitch, 1))
        return Reading.ok(F3Readout(xyz=Vec3(0.5, 64, 0.5), facing=fac), provenance=Provenance.PIXEL_OVERLAY, stamp=stamp, source="f3")

    h = build_test_harness(tier=tier, sources=[ScriptedSource(ObsChannel.F3, Provenance.PIXEL_OVERLAY, fn=f3)])
    act.ticks = h.ticks
    h.body._actuator = act  # the harness's ComposedBody, driven by our actuator
    h.actuator = act
    return h, act


async def _motor(h):
    ctx, lease = await h.context(test_call("motor.look_to"))
    return Motor(ctx), ctx, lease


async def test_pause_tier_moves_then_reads_then_pauses_and_resumes_at_the_end():
    h, act = make(gain=0.7)
    m, ctx, _ = await _motor(h)
    r = await m.aim.look_to(Facing(40.0, 10.0), tol_deg=0.2)
    assert r.ok, r
    assert not h.clock.paused
    # every look is followed by a pause; the world is resumed before the next look
    assert act.log[0] == "look" and act.log[1] == "pause"
    for a, b in zip(act.log, act.log[1:]):
        assert not (a == "look" and b == "look")
    assert act.log[-1] == "resume"
    assert r.data["pauses"] == act.log.count("pause") >= 2
    assert abs(r.data["gain"][0] - 0.7) < 0.15  # the adaptive gain learned the mouse
    assert h.clock.pause_count == act.log.count("pause")
    assert r.evidence and r.evidence[0].provenance is Provenance.PIXEL_OVERLAY


async def test_realtime_tier_never_pauses():
    h, act = make(tier=TimingTier.REALTIME, gain=1.3)
    m, _, _ = await _motor(h)
    r = await m.aim.look_to(Facing(-120.0, -30.0), tol_deg=0.2)
    assert r.ok
    assert "pause" not in act.log and h.clock.pause_count == 0


async def test_does_not_converge_when_the_view_never_moves():
    h, act = make(frozen=True)
    m, _, _ = await _motor(h)
    r = await m.aim.look_to(Facing(90.0, 0.0), tol_deg=0.5)
    assert not r.ok and r.reason == "motor.aim_not_converged"
    assert not h.clock.paused  # the stepper resumed even on failure


async def test_unreadable_f3_fails_closed():
    h = build_test_harness(sources=[ScriptedSource(ObsChannel.F3, Provenance.PIXEL_OVERLAY)])  # always UNKNOWN
    ctx, _ = await h.context(test_call("motor.look_to"))
    r = await Motor(ctx).aim.look_to(Facing(0.0, 0.0))
    assert not r.ok and r.reason == "motor.f3_unreadable"
    assert h.actuator.names() == []  # nothing was moved blind


async def test_stepper_realtime_and_disabled_paths():
    h, act = make()
    ctx, _ = await h.context(test_call("x.y"))
    mc = MotorContext(ctx)
    st = Stepper(mc, enabled=False)
    s = await st.step(lambda: mc.body.look(5.0, 0.0, LookMode.REL))
    assert s.facing is not None and "pause" not in act.log
    async with Stepper(mc) as st2:
        s = await st2.step(lambda: mc.body.look(5.0, 0.0, LookMode.REL))
        assert h.clock.paused and s.facing is not None  # read before the menu covered F3
    assert not h.clock.paused and st2.pauses == 1


async def test_skill_wrapper_runs_under_the_executor():
    h, act = make(gain=1.1)
    skill = next(s for s in MOTOR_SKILLS if s.spec.name == "motor.look_to")
    call = test_call("motor.look_to", yaw=30.0, pitch=5.0, tol_deg=0.3)
    ctx, lease = await h.context(call)
    out = await run_skill_call(skill, ctx)
    assert out.status is OutcomeStatus.SUCCEEDED, out
    assert not h.clock.paused


async def test_a_hold_across_waits_reasserts_its_keys_with_the_input_watchdog():
    """Live 2026-10-29: under lockstep a held attack outlasted the input watchdog's 10 s of wall time ~140 ticks in, and
    hand breaks of stone or cobblestone never ended. Every wait with keys held re-asserts them (no new input events)."""
    from rsg.core.body import KeyState

    h, act = make()
    ctx, _ = await h.context(test_call("x.y"))
    mc = MotorContext(ctx)
    calls: list[int] = []

    async def refresh() -> None:
        calls.append(1)

    act.refresh_held = refresh  # the actuator under the leased body
    async with mc.holding(KeyState(attack=True)):
        await mc.wait(5)
        await mc.wait(5)
    await mc.wait(5)  # nothing held: no refresh
    assert len(calls) == 2
