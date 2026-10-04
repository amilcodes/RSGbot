import pytest

from rsg.core.body import BodyCapabilities, BodyKind, ComposedBody, KeyState
from rsg.core.bodylock import BodyLock, Priority
from rsg.core.clock import GameClock
from rsg.core.errors import BodyLockLost, ContractViolation, InputDenied
from rsg.core.input_policy import PIE_DIGITS, Chord, InputPolicy
from rsg.core.observation import HudState, ObsChannel, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.ruleset import CalculatorMode, Ruleset, TimingTier
from rsg.core.testing import ManualTickSource, RecordingActuator, ScriptedSource, make_composed_body


def test_input_policy_ruleset_denylist():
    pol = InputPolicy.for_ruleset(Ruleset.ruleset_run(TimingTier.PAUSE))
    for chord in (Chord.CHAT_OPEN, Chord.COMMAND_OPEN, Chord.F3_C, Chord.F3_N, Chord.F3_P, Chord.F1, Chord.F11):
        with pytest.raises(InputDenied):
            pol.check_chord(chord)
    for chord in (Chord.F3_B, Chord.SHIFT_F3, Chord.F3_G, *PIE_DIGITS):
        pol.check_chord(chord)
    with pytest.raises(InputDenied):
        pol.check_chord(Chord.ESC)  # pause chords only via the PauseController
    with pytest.raises(InputDenied):
        pol.check_widget("pause_menu.save_and_quit", "pause_menu")
    with pytest.raises(InputDenied):
        pol.check_widget("pause_menu.open_to_lan", "pause_menu")
    with pytest.raises(InputDenied):
        pol.check_widget("pause_menu.mystery", "pause_menu", known_widgets={"pause_menu.back_to_game"})
    pol.check_widget("pause_menu.back_to_game", "pause_menu", known_widgets={"pause_menu.back_to_game"})


def test_f3c_allowed_only_in_declared_human_parity_mode():
    pol = InputPolicy.for_ruleset(Ruleset.ruleset_run(TimingTier.PAUSE, calculator_mode=CalculatorMode.F3C_CLIPBOARD))
    pol.check_chord(Chord.F3_C)


async def test_composed_body_enforces_policy_and_capabilities():
    clock = GameClock(tick_source=ManualTickSource())
    clock.start()
    pol = InputPolicy.for_ruleset(Ruleset.ruleset_run(TimingTier.PAUSE))
    body, act = make_composed_body(clock=clock, input_policy=pol)
    with pytest.raises(InputDenied):
        await body.press_chord(Chord.CHAT_OPEN)
    assert (await body.press_chord(Chord.F3_B)).ok
    with pytest.raises(ContractViolation):
        await body.aim_at_screen(10, 10)  # capability not declared
    with pytest.raises(ValueError):
        await body.select_slot(9)


async def test_capture_degrades_to_unknown_on_source_failure():
    clock = GameClock(tick_source=ManualTickSource())

    def boom(frame, stamp):
        raise RuntimeError("parser crashed")

    src = ScriptedSource(ObsChannel.HUD, Provenance.PIXEL_HUD, fn=boom)
    body, _ = make_composed_body(clock=clock, sources=[src])
    obs = await body.capture()
    assert obs.hud.status is ReadingStatus.UNKNOWN


def test_composed_body_contract_checks():
    clock = GameClock()
    caps = BodyCapabilities(kind=BodyKind.SIM, channels=frozenset({ObsChannel.HUD}), has_frames=False)
    with pytest.raises(ContractViolation):
        ComposedBody(
            kind=BodyKind.SIM,
            capabilities=caps,
            actuator=RecordingActuator(),
            sources=[ScriptedSource(ObsChannel.F3)],
            clock=clock,
        )
    caps_frames = BodyCapabilities(kind=BodyKind.PIXEL, channels=frozenset(), has_frames=True)
    with pytest.raises(ContractViolation):
        ComposedBody(kind=BodyKind.PIXEL, capabilities=caps_frames, actuator=RecordingActuator(), sources=[], clock=clock)
    assert caps.has("can_pause") is False
    with pytest.raises(KeyError):
        caps.has("teleport")


async def test_body_lock_priorities_and_preemption():
    clock = GameClock(tick_source=ManualTickSource())
    clock.start()
    body, act = make_composed_body(clock=clock)
    lock = BodyLock(body)
    skill = await lock.acquire("skill:a", Priority.SKILL)
    await skill.body.move(KeyState(forward=True), 2)
    reflex = await lock.acquire("reflex:lava_guard", Priority.REFLEX)
    assert not skill.active and skill.revoked_by == "reflex:lava_guard"
    with pytest.raises(BodyLockLost):
        await skill.body.move(KeyState(forward=True), 2)
    assert "release_all" in act.names()  # keys released on preemption
    await reflex.body.move(KeyState(back=True), 2)
    assert not hasattr(reflex.body, "pause") and not hasattr(reflex.body, "resume")
    reflex.release()
    assert lock.current() is None


async def test_equal_priority_waits_with_timeout():
    clock = GameClock(tick_source=ManualTickSource())
    body, _ = make_composed_body(clock=clock)
    lock = BodyLock(body)
    await lock.acquire("skill:a", Priority.SKILL)
    with pytest.raises(BodyLockLost):
        await lock.acquire("skill:b", Priority.SKILL, timeout=0.01)


async def test_preempted_skill_cannot_release_new_owners_keys():
    clock = GameClock(tick_source=ManualTickSource())
    clock.start()
    body, act = make_composed_body(clock=clock)
    lock = BodyLock(body)
    skill = await lock.acquire("skill:a", Priority.SKILL)
    reflex = await lock.acquire("reflex:x", Priority.REFLEX)
    await reflex.body.set_keys(KeyState(back=True))
    n_release = act.names().count("release_all")
    res = await skill.body.release_all()
    assert res.ok and res.detail.get("skipped")
    assert act.names().count("release_all") == n_release
