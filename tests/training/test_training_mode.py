"""TrainingMode (TRAINING only, sole SYNC_STEPPING minter), stepping backends and the stepped env."""

import ast
from pathlib import Path

import numpy as np
import pytest

from rsg.core.body import KeyState, LookMode
from rsg.core.errors import CapabilityError, ContractViolation, NotConfigured, PrivilegedChannelForbidden, RulesetViolation, Unavailable
from rsg.core.observation import Frame, ObsChannel
from rsg.core.provenance import Provenance
from rsg.core.ruleset import GRANTS, Channel, ProcessRole, Ruleset, RunMode, install_ruleset
from rsg.core.testing import ScriptedSource, build_test_harness
from rsg.training.actions import ActionChunk, PolicyAction
from rsg.training.relay import OsLevelStepper, Relay116Stepper
from rsg.training.stepping import PracticeTickStepper, SteppingConflict, SyncStepper, SyncStepperAdapter
from rsg.training.testing import (
    CountingFrameSource,
    FakeOracleSession,
    FakeTickBackend,
    ManualSyncStepper,
    OracleError,
    training_ruleset,
)
from rsg.training.practice_labels import draw_frame_tag
from rsg.training.training_mode import ActionApplier, TrainingMode, student_view

PKG = Path(__file__).resolve().parents[2] / "rsg"


# --- TrainingMode -------------------------------------------------------------------------------------------


def test_training_mode_refuses_every_other_mode_and_role():
    accepted = []
    for mode, role in GRANTS:
        rs = Ruleset.for_mode(mode, role)
        try:
            TrainingMode(rs)
            accepted.append((mode, role))
        except RulesetViolation:
            pass
    assert accepted == [(RunMode.TRAINING, ProcessRole.TRAINER)]
    for tier_rs in (Ruleset.ruleset_run(), Ruleset.ruleset_run(role=ProcessRole.EVALUATOR)):
        with pytest.raises(RulesetViolation):
            TrainingMode(tier_rs)


def test_training_mode_uses_the_installed_ruleset():
    with pytest.raises(RulesetViolation):
        TrainingMode()  # nothing given, nothing installed
    rs = install_ruleset(training_ruleset("installed"))
    assert TrainingMode().ruleset == rs
    with pytest.raises(RulesetViolation):
        TrainingMode(training_ruleset("another-run"))


def test_sync_stepping_token_only_through_sync_stepper():
    mode = TrainingMode(training_ruleset())
    with pytest.raises(ContractViolation):
        mode.token(Channel.SYNC_STEPPING)
    st = mode.sync_stepper(lambda tok: PracticeTickStepper(FakeOracleSession(), tok))
    assert isinstance(st, SyncStepper) and isinstance(st, SyncStepperAdapter)
    with pytest.raises(ContractViolation):
        mode.sync_stepper(lambda tok: object())  # type: ignore[arg-type, return-value]
    assert mode.with_token(Channel.COMMANDS, lambda tok: tok.channel) is Channel.COMMANDS


def test_stepping_backends_need_a_sync_stepping_token():
    with pytest.raises(CapabilityError):
        PracticeTickStepper(FakeOracleSession())
    with pytest.raises(CapabilityError):
        ManualSyncStepper(TrainingMode(training_ruleset()).token(Channel.TEACHER_LABELS))
    for mode, role in GRANTS:
        if (mode, role) != (RunMode.TRAINING, ProcessRole.TRAINER):
            with pytest.raises(PrivilegedChannelForbidden):
                Ruleset.for_mode(mode, role).require(Channel.SYNC_STEPPING)
    # a token minted under another ruleset is rejected once a ruleset is installed
    foreign = training_ruleset("foreign").require(Channel.SYNC_STEPPING)
    install_ruleset(training_ruleset("local"))
    with pytest.raises(CapabilityError):
        ManualSyncStepper(foreign)


def test_sync_stepping_is_minted_only_in_training_mode():
    """Static check: the only `.require(Channel.SYNC_STEPPING)` in the package is in TrainingMode."""
    sites = []
    for path in PKG.rglob("*.py"):
        if "core" in path.relative_to(PKG).parts[:1]:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "require":
                for arg in node.args:
                    if isinstance(arg, ast.Attribute) and arg.attr == "SYNC_STEPPING":
                        sites.append(path.relative_to(PKG).as_posix())
    assert sites == ["training/training_mode.py"]


def test_relay_backends_are_placeholders_that_fail_closed():
    mode = TrainingMode(training_ruleset())
    with pytest.raises(NotConfigured):
        mode.sync_stepper(lambda tok: Relay116Stepper(tok))
    with pytest.raises(NotConfigured):
        mode.sync_stepper(lambda tok: OsLevelStepper(tok))
    with pytest.raises(CapabilityError):
        Relay116Stepper()


# --- PracticeTickStepper ----------------------------------------------------------------------------------------


def _practice_stepper(backend: FakeTickBackend, **kw) -> tuple[PracticeTickStepper, FakeOracleSession]:
    sess = backend.install(FakeOracleSession())
    return TrainingMode(training_ruleset()).sync_stepper(lambda tok: PracticeTickStepper(sess, tok, **kw)), sess


async def test_practice_stepper_freeze_step_observe():
    backend = FakeTickBackend(snapshot=lambda t: {"server_tick": t, "player": {"pos": [0, 64, 0], "yaw": 0.0, "pitch": 0.0}})
    st, sess = _practice_stepper(backend)
    assert (await st.status()).frozen is False
    with pytest.raises(SteppingConflict):
        await st.step(1)
    assert (await st.freeze()).frozen
    r = await st.step(3)
    assert r.stepped == 3 and r.server_tick == 1003 and r.frame == backend.frame and r.degraded_ticks == 0 and r.requested == 3
    assert sess.calls[-1] == ("tick.step", {"n": 3, "wait": True, "timeout_ms": 60_000, "lockstep": True, "await_frame": True})
    so = await st.step_observe(1, {"include": ["player"]})
    assert so.step.server_tick == 1004 and so.snapshot["server_tick"] == 1004 and so.snapshot_error is None
    assert sess.calls[-1] == ("tick.step_observe", {"n": 1, "timeout_ms": 60_000, "lockstep": True, "await_frame": True, "observe": {"include": ["player"]}})
    snap = await st.observe({"include": ["player"]})
    assert snap["server_tick"] == 1004 and sess.calls[-1] == ("state.snapshot", {"include": ["player"]})
    assert not (await st.unfreeze()).frozen
    with pytest.raises(ValueError):
        await st.step(0)
    with pytest.raises(ValueError):
        await st.step(65)
    with pytest.raises(ValueError):
        await st.step(True)  # type: ignore[arg-type]


async def test_practice_stepper_refuses_degraded_and_unpresented_steps():
    st, _ = _practice_stepper(FakeTickBackend(degraded_ticks=1))
    await st.freeze()
    with pytest.raises(Unavailable, match="server-only"):
        await st.step(1)
    with pytest.raises(Unavailable, match="server-only"):
        await st.step_observe(1)
    headless, _ = _practice_stepper(FakeTickBackend(client_frames=False))
    await headless.freeze()
    with pytest.raises(Unavailable, match="presented frame"):
        await headless.step(1)
    no_wait, sess = _practice_stepper(FakeTickBackend(client_frames=False), await_frame=False)
    await no_wait.freeze()
    assert (await no_wait.step(1)).frame is None and sess.calls[-1][1]["await_frame"] is False


async def test_practice_stepper_reports_snapshot_failures():
    st, _ = _practice_stepper(FakeTickBackend(snapshot_error="world unloading"))
    await st.freeze()
    so = await st.step_observe(1, {"include": ["player"]})
    assert so.snapshot is None and so.snapshot_error == "world unloading"
    with pytest.raises(Unavailable):
        await st.observe({})


@pytest.mark.parametrize("gate", ["tick_disabled", "not_integrated", "dev_mode_off", "cheats_disabled", "ruleset_run"])
async def test_practice_stepper_gate_refusals_are_not_configured(gate):
    st, _ = _practice_stepper(FakeTickBackend(gate=gate))
    with pytest.raises(NotConfigured):
        await st.freeze()


async def test_practice_stepper_detects_short_steps_and_bad_replies():
    sess = FakeOracleSession({
        "tick.freeze": {"frozen": True},
        "tick.step": {"stepped": 1},
        "tick.step_observe": {"nothing": True},
        "tick.unfreeze": {"frozen": True},
    })
    st = TrainingMode(training_ruleset()).sync_stepper(lambda tok: PracticeTickStepper(sess, tok))
    await st.freeze()
    with pytest.raises(Unavailable):
        await st.step(2)
    with pytest.raises(Unavailable):
        await st.step_observe(1)
    not_frozen = FakeOracleSession({"tick.freeze": {"frozen": False}})
    st2 = TrainingMode(training_ruleset()).sync_stepper(lambda tok: PracticeTickStepper(not_frozen, tok))
    with pytest.raises(Unavailable):
        await st2.freeze()
    boom = FakeOracleSession({"tick.status": OracleError("internal")})
    st3 = TrainingMode(training_ruleset()).sync_stepper(lambda tok: PracticeTickStepper(boom, tok))
    with pytest.raises(Unavailable):
        await st3.status()


# --- SteppedEnv -----------------------------------------------------------------------------------------------


def _snapshot(tick: int) -> dict:
    return {"server_tick": tick, "player": {"pos": [0.5, 64.0, 0.5], "eye_pos": [0.5, 65.62, 0.5], "yaw": 0.0, "pitch": 0.0, "dimension": "minecraft:overworld"}, "entities": []}


async def test_stepped_env_applies_each_tick_then_steps_one():
    h = build_test_harness()
    backend = FakeTickBackend(snapshot=_snapshot)
    stepper, sess = _practice_stepper(backend)
    mode = TrainingMode(training_ruleset())
    frames = CountingFrameSource()
    async with mode.env(h.body, stepper, frames=frames) as env:
        assert env.frozen and backend.frozen
        t0 = await env.reset()
        assert t0.ticks == 0 and t0.step is None and t0.frame is not None and t0.frame.frame_id == 0
        a1 = PolicyAction(keys=KeyState(forward=True), camera=(2.0, -1.0))
        a2 = PolicyAction(keys=KeyState(forward=True), hotbar=2, drop=True)
        t1 = await env.step(ActionChunk.of(a1, a2))
        assert t1.ticks == 2 and t1.step.server_tick == 1002 and env.total_ticks == 2
        assert t1.teacher is not None and t1.teacher.provenance is Provenance.PRIVILEGED and t1.teacher.tick == 1002
        assert t1.frame.frame_id == 1
        tick_ops = [op for op in sess.ops() if op.startswith("tick.step")]
        assert tick_ops == ["tick.step", "tick.step_observe"]  # one tick per action, snapshot on the last
        names = h.actuator.names()
        assert names == ["set_keys", "look", "select_slot", "drop"]  # keys unchanged on tick 2 -> not re-sent
        assert h.actuator.calls[1] == ("look", (2.0, -1.0, LookMode.REL))
    assert not backend.frozen
    assert h.actuator.names()[-1] == "release_all"


async def test_stepped_env_unfreezes_after_errors_and_refuses_misuse():
    h = build_test_harness()
    mode = TrainingMode(training_ruleset())
    stepper = mode.sync_stepper(lambda tok: ManualSyncStepper(tok, snapshot=_snapshot))
    env = mode.env(h.body, stepper)
    with pytest.raises(ContractViolation):
        await env.step(ActionChunk.of(PolicyAction()))  # not frozen
    with pytest.raises(ContractViolation):
        async with env:
            await env.step(ActionChunk.of(PolicyAction(cursor_px=(10.0, 10.0))))  # cursor replay unsupported
    assert stepper.freeze_calls == 1 and stepper.unfreeze_calls == 1 and not stepper.frozen
    no_obs = mode.env(h.body, stepper, observe=None, capture=False)
    async with no_obs:
        t = await no_obs.step(ActionChunk.of(PolicyAction(), PolicyAction()))
        assert t.snapshot is None and t.teacher is None and t.observation is None and t.ticks == 2


async def test_action_applier_toggles_inventory_and_records_failures():
    h = build_test_harness()
    h.actuator.fail_on.add("open_inventory")
    ap = ActionApplier(h.body)
    failed = await ap.apply(PolicyAction(inventory=True))
    assert failed == (("open_inventory", "core.verification_failed"),)
    assert not ap.inventory_open and ap.failures == [("open_inventory", "core.verification_failed")]  # a failed open is not open
    h.actuator.fail_on.clear()
    assert await ap.apply(PolicyAction(inventory=True, swap_offhand=True)) == ()
    assert ap.inventory_open
    assert await ap.apply(PolicyAction(inventory=True)) == () and not ap.inventory_open
    assert h.actuator.names() == ["set_keys", "open_inventory", "swap_offhand", "open_inventory", "close_screen"]


async def test_action_applier_resends_keys_after_a_refused_set_keys():
    h = build_test_harness()
    h.actuator.fail_on.add("set_keys")
    ap = ActionApplier(h.body)
    fwd = PolicyAction(keys=KeyState(forward=True))
    assert (await ap.apply(fwd))[0][0] == "set_keys"
    h.actuator.fail_on.clear()
    assert await ap.apply(fwd) == ()
    assert h.actuator.names() == ["set_keys", "set_keys"]  # re-sent: the first one never took effect


async def test_stepped_env_reports_failures_and_snapshot_errors():
    h = build_test_harness()
    h.actuator.fail_on.add("look")
    backend = FakeTickBackend(snapshot=_snapshot)
    stepper, _ = _practice_stepper(backend)
    mode = TrainingMode(training_ruleset())
    async with mode.env(h.body, stepper) as env:
        t0 = await env.reset()
        assert t0.teacher is not None and t0.teacher.tick == 1000  # reset snapshots without stepping
        t = await env.step(ActionChunk.of(PolicyAction(camera=(5.0, 0.0))))
        assert not t.applied and t.apply_failures == (("look", "core.verification_failed"),)
        backend.snapshot_error = "chunk unloaded"
        with pytest.raises(Unavailable):
            await env.step(ActionChunk.of(PolicyAction()))


async def test_student_observation_carries_pixel_readings_only():
    hud = ScriptedSource(ObsChannel.HUD, provenance=Provenance.PIXEL_HUD, value="hud")
    state_f3 = ScriptedSource(ObsChannel.F3, provenance=Provenance.STATE_LOS, value="state-f3")
    h = build_test_harness(sources=[hud, state_f3])
    mode = TrainingMode(training_ruleset())
    stepper = mode.sync_stepper(lambda tok: ManualSyncStepper(tok, snapshot=_snapshot))
    async with mode.env(h.body, stepper) as env:
        for t in (await env.reset(), await env.step(ActionChunk.of(PolicyAction()))):
            assert set(t.observation.readings) == {ObsChannel.HUD}
            assert t.dropped_channels == ("f3",)
    raw = await h.body.capture()
    view, dropped = student_view(raw)
    assert ObsChannel.F3 in raw.readings and ObsChannel.F3 not in view.readings and dropped == ("f3",)
    assert student_view(view) == (view, ())


class TaggedFrames:
    """FrameSource whose frames carry the mod's frame tag (a stale capture lags the step)."""

    def __init__(self, backend: FakeTickBackend, lag: int = 0) -> None:
        self.backend = backend
        self.lag = lag
        self.n = 0

    async def grab(self):
        self.n += 1
        px = np.full((8, 64, 3), 90, dtype=np.uint8)
        draw_frame_tag(px, self.backend.frame - self.lag, 1)
        return Frame(frame_id=self.n, pixels=px, wall=float(self.n))


async def test_frame_tag_check_refuses_stale_captures():
    h = build_test_harness()
    backend = FakeTickBackend(snapshot=_snapshot)
    stepper, _ = _practice_stepper(backend)
    mode = TrainingMode(training_ruleset())
    async with mode.env(h.body, stepper, frames=TaggedFrames(backend), frame_tag_scale=1.0) as env:
        await env.reset()
        t = await env.step(ActionChunk.of(PolicyAction()))
        assert t.frame_tag == t.step.frame
    async with mode.env(h.body, stepper, frames=TaggedFrames(backend, lag=2), frame_tag_scale=1.0) as env:
        await env.reset()
        with pytest.raises(Unavailable, match="stale"):
            await env.step(ActionChunk.of(PolicyAction()))
    with pytest.raises(ContractViolation):
        mode.env(h.body, stepper, frame_tag_scale=1.0)
