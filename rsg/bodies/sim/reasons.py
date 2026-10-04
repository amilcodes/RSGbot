"""Reason codes and run-log events registered by the simulator body."""

from typing import Any, ClassVar

from rsg.core.events import Event
from rsg.core.outcome import register_reason_codes

__all__ = ["SIM_REASONS", "SimScenarioLoaded", "SimTruth"]

SIM_REASONS: dict[str, str] = {
    "player_dead": "the simulated player is dead (death screen); only respawn is possible",
    "no_screen": "a GUI action needs an open container or inventory screen",
    "bad_slot": "the slot id does not exist on the open screen",
    "unsupported": "the simulator does not implement this input",
    "widget_unknown": "unknown widget id for the simulator",
    "widget_unavailable": "the widget is not on screen right now",
    "widget_refused": "the simulator refuses this widget (save and quit; back-to-game, since resuming goes through Body.resume / PauseController)",
    "paused": "the simulated world is paused: world inputs need Body.resume (PauseController) first",
}
register_reason_codes("sim", SIM_REASONS)


class SimScenarioLoaded(Event):
    """A SimBody world was built (offline runs only).

    Carries only the scenario name, seed and a digest of the seed profile: the profile
    itself (stronghold chunk, portal-room depth, End arrival kind ...) is ground truth and
    stays off the shared bus."""

    kind: ClassVar[str] = "sim.scenario_loaded"
    scenario: str
    seed: int
    profile_hash: str


class SimTruth(Event):
    """Ground truth from the simulator (offline evaluation only; never agent input)."""

    kind: ClassVar[str] = "sim.truth"
    what: str
    tick: int
    data: dict[str, Any]
