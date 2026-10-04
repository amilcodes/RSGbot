"""Physical keys, logical key bindings, chord plans and the physical-key denylist.

Names
    Physical keys use the client's own ``options.txt`` vocabulary without the
    ``key.keyboard.`` / ``key.`` prefix: ``w``, ``space``, ``left.shift``, ``f3``,
    ``slash``, ``mouse.left`` ... :func:`normalise_physical` accepts either spelling.

    Logical actions are the client's key bindings in snake case: ``forward``, ``sneak``,
    ``inventory``, ``swap_offhand``, ``hotbar.1`` ... :func:`normalise_logical` also
    accepts the ``options.txt`` names (``key.swapOffhand``, ``key_key.forward``).

Bindings
    :class:`KeyMap` resolves every logical action to a physical key: the 1.16.1 client's
    default binding unless ``ClientSettingsProfile.key_bindings`` overrides it. The debug
    key (F3), the hide-HUD key (F1) and Escape are hard-coded in the client and cannot be
    rebound.

Chords
    :func:`chord_plan` turns a :class:`~rsg.core.input_policy.Chord` into the keys held
    and the key tapped (``f3+b``: hold ``f3``, tap ``b``). A chord is two (or three)
    physical keys pressed together, as a human would; never a macro.

Denylist (defence in depth below :class:`~rsg.core.input_policy.InputPolicy`)
    :class:`PhysicalDenylist` refuses, at the level of individual key presses, every
    physical key that would perform a ruleset-denied input under the CURRENT bindings:
    the keys bound to chat, command, screenshot, perspective and fullscreen, F1, Enter,
    the denied F3 combinations, and Escape outside the PauseController. A request that
    reached the input layer by any route other than ``press_chord`` is still refused.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Mapping

from rsg.core.config import ClientSettingsProfile
from rsg.core.input_policy import PAUSE_ONLY_CHORDS, Chord, InputPolicy

# ---------------------------------------------------------------------------------------------------------------
# physical keys

MOUSE_BUTTONS: frozenset[str] = frozenset({"mouse.left", "mouse.right", "mouse.middle"})

MODIFIER_KEYS: frozenset[str] = frozenset(
    {"left.shift", "right.shift", "left.control", "right.control", "left.alt", "right.alt", "left.win", "right.win"}
)

MAC_KEYCODES: dict[str, int] = {
    # letters (Carbon kVK_ANSI_*)
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06, "x": 0x07, "c": 0x08, "v": 0x09,
    "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10, "t": 0x11, "o": 0x1F, "u": 0x20, "i": 0x22,
    "p": 0x23, "l": 0x25, "j": 0x26, "k": 0x28, "n": 0x2D, "m": 0x2E,
    # digits
    "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17, "9": 0x19, "7": 0x1A, "8": 0x1C, "0": 0x1D,
    # punctuation
    "equal": 0x18, "minus": 0x1B, "right.bracket": 0x1E, "left.bracket": 0x21, "apostrophe": 0x27,
    "semicolon": 0x29, "backslash": 0x2A, "comma": 0x2B, "slash": 0x2C, "period": 0x2F, "grave.accent": 0x32,
    # control keys
    "enter": 0x24, "tab": 0x30, "space": 0x31, "backspace": 0x33, "escape": 0x35, "caps.lock": 0x39,
    "left.win": 0x37, "right.win": 0x36, "left.shift": 0x38, "left.alt": 0x3A, "left.control": 0x3B,
    "right.shift": 0x3C, "right.alt": 0x3D, "right.control": 0x3E,
    # function keys
    "f1": 0x7A, "f2": 0x78, "f3": 0x63, "f4": 0x76, "f5": 0x60, "f6": 0x61, "f7": 0x62, "f8": 0x64,
    "f9": 0x65, "f10": 0x6D, "f11": 0x67, "f12": 0x6F,
    # arrows
    "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E,
}  # fmt: skip
"""macOS virtual key codes (Carbon ``Events.h``, ANSI layout positions) for Quartz injection."""

KEYBOARD_KEYS: frozenset[str] = frozenset(MAC_KEYCODES)
PHYSICAL_KEYS: frozenset[str] = KEYBOARD_KEYS | MOUSE_BUTTONS

_PHYS_PREFIXES = ("key.keyboard.", "key.mouse.", "keyboard.")


def normalise_physical(name: str) -> str:
    """``key.keyboard.left.shift`` / ``LEFT.SHIFT`` -> ``left.shift``; ``key.mouse.left`` -> ``mouse.left``."""
    n = name.strip().lower()
    if n.startswith("key.mouse."):
        n = "mouse." + n[len("key.mouse.") :]
    else:
        for p in _PHYS_PREFIXES:
            if n.startswith(p):
                n = n[len(p) :]
                break
    if n not in PHYSICAL_KEYS:
        raise ValueError(f"unknown physical key {name!r}")
    return n


def is_mouse(key: str) -> bool:
    return key in MOUSE_BUTTONS


# ---------------------------------------------------------------------------------------------------------------
# logical bindings

DEFAULT_BINDINGS: dict[str, str] = {
    "forward": "w",
    "back": "s",
    "left": "a",
    "right": "d",
    "jump": "space",
    "sneak": "left.shift",
    "sprint": "left.control",
    "inventory": "e",
    "drop": "q",
    "swap_offhand": "f",
    "attack": "mouse.left",
    "use": "mouse.right",
    "pick_item": "mouse.middle",
    "chat": "t",
    "command": "slash",
    "playerlist": "tab",
    "screenshot": "f2",
    "toggle_perspective": "f5",
    "fullscreen": "f11",
    "advancements": "l",
    **{f"hotbar.{i}": str(i) for i in range(1, 10)},
}
"""The 1.16.1 client's default bindings for every action the shell drives or must refuse."""

HARDCODED_KEYS: dict[str, str] = {"debug": "f3", "hide_hud": "f1", "escape": "escape"}
"""Keys the 1.16.1 client hard-codes (not rebindable in ``options.txt``)."""

_CAMEL = re.compile(r"(?<!^)(?=[A-Z])")


def normalise_logical(name: str) -> str:
    """``key_key.swapOffhand`` / ``key.swapOffhand`` / ``swap_offhand`` -> ``swap_offhand``."""
    n = name.strip()
    for p in ("key_key.", "key."):
        if n.startswith(p):
            n = n[len(p) :]
            break
    n = _CAMEL.sub("_", n).lower()
    if n not in DEFAULT_BINDINGS:
        raise ValueError(f"unknown logical key binding {name!r}")
    return n


@dataclass(frozen=True)
class KeyMap:
    """Logical action -> physical key for one client profile."""

    bindings: Mapping[str, str]

    def __post_init__(self) -> None:
        missing = set(DEFAULT_BINDINGS) - set(self.bindings)
        if missing:
            raise ValueError(f"key map lacks bindings for {sorted(missing)}")
        for k, v in self.bindings.items():
            if v not in PHYSICAL_KEYS:
                raise ValueError(f"binding {k!r} -> {v!r} is not a physical key")

    @classmethod
    def default(cls) -> "KeyMap":
        return cls(dict(DEFAULT_BINDINGS))

    @classmethod
    def from_overrides(cls, overrides: Mapping[str, str]) -> "KeyMap":
        b = dict(DEFAULT_BINDINGS)
        for logical, physical in overrides.items():
            b[normalise_logical(logical)] = normalise_physical(physical)
        return cls(b)

    @classmethod
    def from_profile(cls, profile: ClientSettingsProfile) -> "KeyMap":
        return cls.from_overrides(profile.key_bindings)

    def physical(self, logical: str) -> str:
        try:
            return self.bindings[logical]
        except KeyError as exc:
            raise KeyError(f"no binding for logical action {logical!r}") from exc

    def actions_on(self, physical: str) -> frozenset[str]:
        """Every logical action bound to ``physical`` (conflicting bindings fire together)."""
        return frozenset(k for k, v in self.bindings.items() if v == physical)

    def hotbar(self, slot: int) -> str:
        """Physical key for hotbar slot 0..8."""
        if not 0 <= slot <= 8:
            raise ValueError("hotbar slot must be 0..8")
        return self.physical(f"hotbar.{slot + 1}")


# ---------------------------------------------------------------------------------------------------------------
# chords


@dataclass(frozen=True)
class ChordPlan:
    """Hold ``hold`` (in order), tap ``tap``, release ``hold`` in reverse order."""

    chord: Chord
    hold: tuple[str, ...]
    tap: str

    @property
    def keys(self) -> tuple[str, ...]:
        return (*self.hold, self.tap)


_F3_LETTER: dict[Chord, str] = {
    Chord.F3_B: "b",
    Chord.F3_G: "g",
    Chord.F3_H: "h",
    Chord.F3_F: "f",
    Chord.F3_D: "d",
    Chord.F3_C: "c",
    Chord.F3_I: "i",
    Chord.F3_N: "n",
    Chord.F3_F4: "f4",
    Chord.F3_T: "t",
    Chord.F3_P: "p",
    Chord.F3_A: "a",
    Chord.F3_ESC: "escape",
}


def chord_plan(chord: Chord, keymap: KeyMap) -> ChordPlan:
    """The physical keys of ``chord`` under ``keymap``."""
    f3 = HARDCODED_KEYS["debug"]
    if chord is Chord.ESC:
        return ChordPlan(chord, (), HARDCODED_KEYS["escape"])
    if chord is Chord.F3:
        return ChordPlan(chord, (), f3)
    if chord in _F3_LETTER:
        return ChordPlan(chord, (f3,), _F3_LETTER[chord])
    if chord is Chord.F3_SHIFT_F:
        return ChordPlan(chord, (f3, "left.shift"), "f")
    if chord is Chord.SHIFT_F3:
        return ChordPlan(chord, ("left.shift",), f3)
    if chord.value.startswith("pie+"):
        return ChordPlan(chord, (), chord.value.split("+", 1)[1])
    logical = {
        Chord.CHAT_OPEN: "chat",
        Chord.COMMAND_OPEN: "command",
        Chord.F2: "screenshot",
        Chord.F5: "toggle_perspective",
        Chord.F11: "fullscreen",
    }.get(chord)
    if logical is not None:
        return ChordPlan(chord, (), keymap.physical(logical))
    if chord is Chord.F1:
        return ChordPlan(chord, (), HARDCODED_KEYS["hide_hud"])
    raise ValueError(f"no physical plan for chord {chord.value!r}")


# ---------------------------------------------------------------------------------------------------------------
# denylist

SYSTEM_DENIED_KEYS: frozenset[str] = frozenset({"left.win", "right.win"})
"""Denied in every mode (also outside ruleset runs)."""

ALWAYS_DENIED_KEYS: frozenset[str] = frozenset({"enter"}) | SYSTEM_DENIED_KEYS
"""Denied in every mode, ruleset or not. Enter sends an open chat line; Command (``win``) chords are system shortcuts on macOS (Cmd+Q
quits the client, Cmd+Tab moves focus). On macOS the client's "control" modifier IS Command,
so drop-stack (Ctrl+Q elsewhere) would be Cmd+Q: it is never pressed. No game input the agent
needs uses these keys."""


@dataclass(frozen=True)
class PhysicalDenylist:
    """Per-press refusal rules derived from the ruleset policy and the current bindings."""

    enforce: bool
    denied_solo: frozenset[str]  # never pressed on their own
    denied_with_f3: frozenset[str]  # never pressed while the debug key is held
    reserved: frozenset[str]  # only with a reservation token (Escape: PauseController / screen close)
    debug_key: str = HARDCODED_KEYS["debug"]

    @classmethod
    def build(cls, policy: InputPolicy, keymap: KeyMap) -> "PhysicalDenylist":
        reserved = frozenset(chord_plan(c, keymap).tap for c in PAUSE_ONLY_CHORDS)
        if not policy.enforce:
            return cls(enforce=False, denied_solo=ALWAYS_DENIED_KEYS, denied_with_f3=frozenset(), reserved=reserved)
        solo: set[str] = set(ALWAYS_DENIED_KEYS)
        with_f3: set[str] = set()
        for chord in policy.denied_chords:
            plan = chord_plan(chord, keymap)
            if not plan.hold:
                solo.add(plan.tap)
            elif plan.hold[0] == HARDCODED_KEYS["debug"]:
                with_f3.add(plan.tap)
        # an allowed binding that shares a key with a denied action fires the denied action too
        return cls(enforce=True, denied_solo=frozenset(solo), denied_with_f3=frozenset(with_f3), reserved=reserved)

    def refusal(self, key: str, held: Iterable[str], *, reserved_ok: bool = False) -> str | None:
        """Why pressing ``key`` with ``held`` keys down is refused, or None when it is allowed."""
        if key in self.reserved and not reserved_ok:
            return f"{key} is reserved for the PauseController"
        if key in SYSTEM_DENIED_KEYS:
            return f"{key} (Command) chords are system shortcuts (Cmd+Q quits the client)"
        if key in self.denied_solo:
            return f"{key} performs a ruleset-denied input (chat, command, screenshot, perspective, fullscreen, hide HUD or Enter)"
        if not self.enforce:
            return None
        if key in self.denied_with_f3 and self.debug_key in set(held):
            return f"{self.debug_key}+{key} is a ruleset-denied debug chord"
        return None


__all__ = [
    "ALWAYS_DENIED_KEYS",
    "ChordPlan",
    "DEFAULT_BINDINGS",
    "HARDCODED_KEYS",
    "KEYBOARD_KEYS",
    "KeyMap",
    "MAC_KEYCODES",
    "MODIFIER_KEYS",
    "MOUSE_BUTTONS",
    "PHYSICAL_KEYS",
    "PhysicalDenylist",
    "SYSTEM_DENIED_KEYS",
    "chord_plan",
    "is_mouse",
    "normalise_logical",
    "normalise_physical",
]
