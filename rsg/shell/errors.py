"""Shell-level errors. All subclass the core hierarchy so callers can catch the core types.

* :class:`WindowNotFound` / :class:`AmbiguousWindow`: exactly one game window is required.
* :class:`WindowRefused`: a window the ruleset forbids (the practice mod announces itself in the
  title, so its window is refused in ruleset runs).
* :class:`GeometryChanged`: the verified window moved, resized or disappeared since it was located.
* :class:`FocusLost`: the game window is not the frontmost window; the event batch was aborted and
  every held key released.
* :class:`InputKilled`: the operator kill switch fired; no further input is injected in this process.
"""

from rsg.core.errors import RulesetViolation, Unavailable


class WindowNotFound(Unavailable):
    """No on-screen window matches ``input.window_title_regex``."""


class AmbiguousWindow(Unavailable):
    """More than one window matches; the shell never guesses which one to drive."""


class WindowRefused(RulesetViolation):
    """A matching window is forbidden in this run (for example the practice mod's window)."""


class GeometryChanged(Unavailable):
    """The game window moved, resized or closed after it was verified."""


class FocusLost(Unavailable):
    """The game window lost focus; the batch was aborted and held keys released."""


class InputKilled(Unavailable):
    """The operator kill switch fired; input injection is disabled for the rest of the process."""
