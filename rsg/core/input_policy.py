"""Input safety policy (ruleset denylist) applied by every body before any input event.

In ruleset runs the agent may not open chat or type commands, copy F3 data to the
clipboard (unless the declared calculator mode is F3C_CLIPBOARD), switch game mode,
toggle pause-on-lost-focus, hide the HUD, change perspective, toggle fullscreen, reload
resources, or click Save and Quit / Open to LAN / difficulty controls. One key or
button event per game input: chords are two physical keys a human would press together.

PixelBody additionally binds input to the verified game window (focus check before
every event batch), releases all held keys on any exception or watchdog trip, and
provides an operator kill-switch hotkey (see docs/MODULES.md, body_pixel).
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from .errors import InputDenied
from .ruleset import CalculatorMode, Ruleset


class Chord(StrEnum):
    """Key chords and single control keys outside the movement/hotbar set."""

    ESC = "esc"
    F3 = "f3"  # toggle debug overlay
    F3_ESC = "f3+esc"  # pause without menu (PauseController only; V20)
    F3_B = "f3+b"  # hitboxes
    F3_G = "f3+g"  # chunk borders
    F3_H = "f3+h"  # advanced tooltips
    F3_F = "f3+f"  # render distance +1
    F3_SHIFT_F = "f3+shift+f"  # render distance -1
    F3_D = "f3+d"  # clear chat
    SHIFT_F3 = "shift+f3"  # profiler pie chart
    PIE_0 = "pie+0"
    PIE_1 = "pie+1"
    PIE_2 = "pie+2"
    PIE_3 = "pie+3"
    PIE_4 = "pie+4"
    PIE_5 = "pie+5"
    PIE_6 = "pie+6"
    PIE_7 = "pie+7"
    PIE_8 = "pie+8"
    PIE_9 = "pie+9"
    # denied in ruleset runs (see RULESET_DENIED_CHORDS)
    F3_C = "f3+c"  # clipboard: allowed only with CalculatorMode.F3C_CLIPBOARD
    F3_I = "f3+i"  # copy targeted block/entity data to clipboard
    F3_N = "f3+n"  # game-mode switch (cheats)
    F3_F4 = "f3+f4"  # game-mode switcher (cheats)
    F3_T = "f3+t"  # reload resource packs
    F3_P = "f3+p"  # pause-on-lost-focus toggle
    F3_A = "f3+a"  # reload all chunks
    CHAT_OPEN = "t"
    COMMAND_OPEN = "/"
    F1 = "f1"  # hide HUD (blinds perception)
    F2 = "f2"  # screenshot
    F5 = "f5"  # perspective toggle
    F11 = "f11"  # fullscreen toggle (changes capture geometry)


PIE_DIGITS: tuple[Chord, ...] = tuple(Chord(f"pie+{i}") for i in range(10))

RULESET_DENIED_CHORDS: frozenset[Chord] = frozenset(
    {
        Chord.F3_C,
        Chord.F3_I,
        Chord.F3_N,
        Chord.F3_F4,
        Chord.F3_T,
        Chord.F3_P,
        Chord.F3_A,
        Chord.CHAT_OPEN,
        Chord.COMMAND_OPEN,
        Chord.F1,
        Chord.F2,
        Chord.F5,
        Chord.F11,
    }
)

PAUSE_ONLY_CHORDS: frozenset[Chord] = frozenset({Chord.ESC, Chord.F3_ESC})
"""Pressed only through Body.pause/resume by the PauseController, never via press_chord."""

RULESET_DENIED_WIDGETS: frozenset[str] = frozenset(
    {
        "pause_menu.save_and_quit",
        "pause_menu.open_to_lan",
        "pause_menu.give_feedback",
        "pause_menu.report_bugs",
        "options.difficulty",
        "options.difficulty_lock",
        "options.language",
        "options.resource_packs",
        "title.multiplayer",
        "title.quit",
        "death.title_screen",
    }
)

SAFE_SCREENS_FOR_UNKNOWN_WIDGETS: frozenset[str] = frozenset(
    {"inventory", "crafting_table", "furnace", "chest_small", "chest_large"}
)
"""Unknown widget ids are refused on every other screen (pause menu, options, title, death)."""


class InputPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)

    enforce: bool
    calculator_mode: CalculatorMode = CalculatorMode.STRICT_PIXEL
    denied_chords: frozenset[Chord] = RULESET_DENIED_CHORDS
    denied_widgets: frozenset[str] = RULESET_DENIED_WIDGETS

    @classmethod
    def for_ruleset(cls, ruleset: Ruleset) -> "InputPolicy":
        denied = set(RULESET_DENIED_CHORDS)
        if ruleset.mode.is_ruleset and ruleset.calculator_mode is CalculatorMode.F3C_CLIPBOARD:
            denied.discard(Chord.F3_C)
        return cls(enforce=ruleset.mode.is_ruleset, calculator_mode=ruleset.calculator_mode, denied_chords=frozenset(denied))

    def check_chord(self, chord: Chord) -> None:
        if chord in PAUSE_ONLY_CHORDS:
            raise InputDenied(f"{chord.value} is reserved for the PauseController (Body.pause/resume)")
        if self.enforce and chord in self.denied_chords:
            raise InputDenied(f"{chord.value} is denied by the ruleset input policy")

    def check_widget(self, widget_id: str, screen: str | None, known_widgets: frozenset[str] | set[str] | None = None) -> None:
        if not self.enforce:
            return
        if widget_id in self.denied_widgets:
            raise InputDenied(f"widget {widget_id!r} is denied by the ruleset input policy")
        if known_widgets is not None and widget_id not in known_widgets and (screen not in SAFE_SCREENS_FOR_UNKNOWN_WIDGETS):
            raise InputDenied(f"unknown widget {widget_id!r} on screen {screen!r} refused")
