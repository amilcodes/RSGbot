"""Run memory of the endgame skills: measured throws, the stronghold room tree, crystal states.

The coordinate book is the shared record (the supervisor, the strategist and the run log read
it), but under the WorldModel a skill's proposal cannot change an accepted entry: a
re-proposal at the same place is merged as a duplicate and its attrs are dropped, and
``EYE_THROW`` proposals are retired (the WorldModel records throws from the eye-track readings
itself). State that later calls of the same run must see as it last was (which exits of a
room were explored, which pillar's crystal fell, the aligned yaw and honest sigma of each
throw) is therefore also kept here, in process:

* ``SkillContext.extras["endgame_memory"]`` when the runner passes one (one per run), else
* one per event bus (one bus per run), held weakly so a finished run's memory goes with it.

Readers merge this memory with the coordinate book (memory first), so a call after a restart
(a fresh process, an empty memory) still continues from the book. Nothing here is a reading:
it is the skills' own bookkeeping of what they observed.
"""

from __future__ import annotations

import weakref
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from .base import EndgameRun

MEMORY_EXTRA_KEY = "endgame_memory"


@dataclass
class EndgameMemory:
    """Per-run state of the endgame skills (see the module docstring)."""

    throws: dict[int, Any] = field(default_factory=dict)
    """throw id -> :class:`~.eyes.ThrowRecord` (only aligned or behaviour-known throws)."""
    rooms: dict[int, Any] = field(default_factory=dict)
    """room id -> :class:`~.stronghold.Room` (the depth-first search tree)."""
    crystals: dict[int, tuple[str, bool]] = field(default_factory=dict)
    """pillar index -> (``standing`` | ``destroyed``, caged)."""
    climb_only: set[int] = field(default_factory=set)
    """Pillars whose crystal was seen only from a climb and missed from there."""
    next_throw_key: int = -1
    """Keys for throws without a throw id (negative, so they never collide with ids)."""
    excluded_chunks: set[tuple[int, int]] = field(default_factory=set)
    """Chunks dug to bedrock without stone bricks: never the stronghold estimate again."""
    spawner_broken: bool = False
    """The portal room's silverfish spawner was broken (F3-verified) by an earlier call."""
    hitbox_pressed: bool = False
    """F3+B was pressed once this run (a toggle: it is never pressed blind a second time)."""
    hitboxes_seen: bool = False
    """An entity detection carried the ``hitbox_visible`` tag this run (hitboxes known on)."""
    dragon_dying_tick: int | None = None
    """IGT tick at which the dragon was first observed dying (tag or boss bar at zero)."""

    def add_throw(self, rec: Any) -> None:
        key = rec.throw_id if isinstance(rec.throw_id, int) else self.next_throw_key
        if not isinstance(rec.throw_id, int):
            self.next_throw_key -= 1
        self.throws[key] = rec


_BY_BUS: "weakref.WeakKeyDictionary[Any, EndgameMemory]" = weakref.WeakKeyDictionary()


def memory_for(run: "EndgameRun") -> EndgameMemory:
    """The run's memory: the one passed in ``extras``, else the one kept for this event bus."""
    given = run.ctx.extras.get(MEMORY_EXTRA_KEY)
    if isinstance(given, EndgameMemory):
        return given
    bus = run.ctx.bus
    mem = _BY_BUS.get(bus)
    if mem is None:
        mem = EndgameMemory()
        _BY_BUS[bus] = mem
    return mem


__all__ = ["EndgameMemory", "MEMORY_EXTRA_KEY", "memory_for"]
