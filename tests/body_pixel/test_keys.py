"""Physical keys, bindings, chord plans and the physical-key denylist."""

import pytest

from rsg.core.config import ClientSettingsProfile
from rsg.core.input_policy import PAUSE_ONLY_CHORDS, RULESET_DENIED_CHORDS, Chord, InputPolicy
from rsg.core.ruleset import CalculatorMode, ProcessRole, Ruleset, RunMode
from rsg.shell.keys import (
    DEFAULT_BINDINGS,
    MAC_KEYCODES,
    PHYSICAL_KEYS,
    KeyMap,
    PhysicalDenylist,
    chord_plan,
    normalise_logical,
    normalise_physical,
)


def ruleset_policy(calc: CalculatorMode = CalculatorMode.STRICT_PIXEL) -> InputPolicy:
    return InputPolicy.for_ruleset(Ruleset.ruleset_run(calculator_mode=calc))


def test_normalisation_accepts_options_txt_spellings():
    assert normalise_physical("key.keyboard.left.shift") == "left.shift"
    assert normalise_physical("key.mouse.left") == "mouse.left"
    assert normalise_physical("W") == "w"
    assert normalise_logical("key_key.swapOffhand") == "swap_offhand"
    assert normalise_logical("key.hotbar.3") == "hotbar.3"
    assert normalise_logical("key.togglePerspective") == "toggle_perspective"
    with pytest.raises(ValueError):
        normalise_physical("key.keyboard.world.1")
    with pytest.raises(ValueError):
        normalise_logical("key.flyUp")


def test_every_keyboard_key_has_a_mac_keycode_and_codes_are_unique():
    assert len(set(MAC_KEYCODES.values())) == len(MAC_KEYCODES)
    for v in DEFAULT_BINDINGS.values():
        assert v in PHYSICAL_KEYS


def test_keymap_from_profile_overrides_defaults():
    prof = ClientSettingsProfile(key_bindings={"key.drop": "key.keyboard.g", "sneak": "right.shift"})
    km = KeyMap.from_profile(prof)
    assert km.physical("drop") == "g" and km.physical("sneak") == "right.shift"
    assert km.physical("forward") == "w"
    assert km.hotbar(0) == "1" and km.hotbar(8) == "9"
    with pytest.raises(ValueError):
        km.hotbar(9)
    assert "drop" in km.actions_on("g")


@pytest.mark.parametrize("chord", list(Chord))
def test_every_chord_has_a_physical_plan(chord: Chord):
    plan = chord_plan(chord, KeyMap.default())
    assert plan.tap in PHYSICAL_KEYS and all(k in PHYSICAL_KEYS for k in plan.hold)


def test_chord_plans_are_two_keys_a_human_presses():
    km = KeyMap.default()
    assert chord_plan(Chord.F3_B, km).keys == ("f3", "b")
    assert chord_plan(Chord.SHIFT_F3, km).keys == ("left.shift", "f3")
    assert chord_plan(Chord.F3_SHIFT_F, km).keys == ("f3", "left.shift", "f")
    assert chord_plan(Chord.F3_ESC, km).keys == ("f3", "escape")
    assert chord_plan(Chord.PIE_4, km).keys == ("4",)
    assert chord_plan(Chord.CHAT_OPEN, km).keys == ("t",)
    assert chord_plan(Chord.COMMAND_OPEN, km).keys == ("slash",)


def test_ruleset_denylist_refuses_chat_command_and_debug_combos():
    d = PhysicalDenylist.build(ruleset_policy(), KeyMap.default())
    assert d.refusal("t", set()) is not None  # chat
    assert d.refusal("slash", set()) is not None  # command
    assert d.refusal("enter", set()) is not None  # would send a chat line
    for k in ("f1", "f2", "f5", "f11"):
        assert d.refusal(k, set()) is not None
    assert d.refusal("c", {"f3"}) is not None  # F3+C clipboard
    assert d.refusal("n", {"f3"}) is not None  # F3+N game mode
    assert d.refusal("c", set()) is None  # plain C is harmless
    assert d.refusal("b", {"f3"}) is None  # F3+B hitboxes allowed
    assert d.refusal("w", set()) is None
    assert d.refusal("escape", set()) is not None  # reserved for the PauseController
    assert d.refusal("escape", set(), reserved_ok=True) is None


def test_every_ruleset_denied_chord_is_refused_at_the_key_level():
    km = KeyMap.default()
    d = PhysicalDenylist.build(ruleset_policy(), km)
    for chord in RULESET_DENIED_CHORDS:
        plan = chord_plan(chord, km)
        assert d.refusal(plan.tap, set(plan.hold)) is not None, chord
    for chord in PAUSE_ONLY_CHORDS:
        plan = chord_plan(chord, km)
        assert d.refusal(plan.tap, set(plan.hold)) is not None, chord


def test_declared_f3c_mode_allows_the_clipboard_chord():
    d = PhysicalDenylist.build(ruleset_policy(CalculatorMode.F3C_CLIPBOARD), KeyMap.default())
    assert d.refusal("c", {"f3"}) is None
    assert d.refusal("t", set()) is not None


def test_rebinding_chat_moves_the_denial_with_it():
    km = KeyMap.from_overrides({"chat": "y"})
    d = PhysicalDenylist.build(ruleset_policy(), km)
    assert d.refusal("y", set()) is not None
    assert d.refusal("t", set()) is None
    assert d.refusal("t", {"f3"}) is not None  # F3+T (reload) stays denied


def test_command_keys_are_denied_in_every_mode():
    policy = InputPolicy.for_ruleset(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR))
    d = PhysicalDenylist.build(policy, KeyMap.default())
    assert not d.enforce
    assert d.refusal("left.win", set()) is not None  # Cmd+Q quits the client on macOS
    assert d.refusal("t", set()) is None  # outside ruleset runs the chat key is allowed
    assert d.refusal("escape", set()) is not None  # still reserved


def test_enter_is_denied_in_every_mode():
    for policy in (InputPolicy.for_ruleset(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)), InputPolicy(enforce=False)):
        d = PhysicalDenylist.build(policy, KeyMap.default())
        assert not d.enforce and d.refusal("enter", set()) is not None  # would send an open chat line
