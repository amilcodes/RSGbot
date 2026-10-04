"""Death points and the item-despawn clocks.

Dropped items despawn after ``items.despawn_ticks_loaded`` ticks of *loaded* time (the
chunk processing entities). The world model cannot see chunk loading, so it keeps TWO
loaded-time integrals per death point, both advanced with IGT (paused and loading time
never count) under sample-and-hold:

``loaded_ticks_max`` (pessimistic: "how long do I have")
    Runs in every case except a Nether death while the player is in the Overworld when
    the fact ``nether.frozen_while_player_in_overworld`` holds and the player's dimension
    comes from a recent F3 read. Any unknown runs it. It drives
    ``despawn_ticks_remaining`` and ``despawn_deadline_tick``: the latest safe arrival.

``loaded_ticks_min`` (certain: "are the items gone")
    Runs only while loading is certain: the player is dead on the death screen at this
    death point, or alive in the death point's dimension with the position (plus its
    uncertainty) within ``despawn_certain_radius_blocks`` of it.

A death point is retired as despawned (``worldmodel.death_items_despawned``) only when
the *certain* integral reaches the despawn time. When only the pessimistic one has, the
entry stays ACCEPTED with ``possibly_despawned=True`` and ``recoverable="uncertain"``:
for example End items left while re-gearing in the Overworld are retrievable on
re-entry (the End is not loaded meanwhile), and the fallback route must keep its target.

Lava and void deaths destroy the items (``DeathCause.items_lost``): the death point is
recorded with ``items_lost=True`` and no timer. A missing despawn fact leaves the
deadline unknown (``despawn_deadline_tick=None``), never a guessed number.
"""

from dataclasses import dataclass, field
from typing import Any

from rsg.core.errors import FactNotFound
from rsg.core.knowledge import FactBase
from rsg.core.observation import DeathCause
from rsg.core.units import Dimension, Vec3

from .config import WorldModelConfig

RECOVERABLE_UNCERTAIN = "uncertain"
"""``recoverable`` value when the pessimistic clock has expired but the certain one has not."""


@dataclass
class DeathRecord:
    """World-model-side state of one death point (the CoordEntry holds the published copy)."""

    entry_id: str | None
    dimension: Dimension | None
    position: Vec3 | None
    cause: DeathCause
    cause_inferred: bool
    items_lost: bool
    death_tick: int
    items_dropped: dict[str, int] = field(default_factory=dict)
    position_uncertainty: float | None = None
    loaded_ticks: float = 0.0
    """Pessimistic integral (``loaded_ticks_max``)."""
    loaded_ticks_min: float = 0.0
    """Certain integral: only ticks where the death point was surely loaded."""
    clock_running: bool = True
    clock_certain: bool = True
    despawned: bool = False
    recovered: bool = False
    last_attr_tick: int | None = None
    last_published: dict[str, Any] = field(default_factory=dict)

    @property
    def live(self) -> bool:
        """Items may still be on the ground."""
        return not (self.items_lost or self.despawned or self.recovered)


@dataclass(frozen=True)
class PlayerState:
    """What the world model knows about the player for the despawn clocks.

    ``dimension`` is the dimension for the Nether-freeze decision: None unless it comes
    from a recent F3 read. ``position`` / ``position_radius`` are the current estimate
    (None when unknown). ``dead`` is True while the death screen is up.
    """

    dimension: Dimension | None
    position: Vec3 | None = None
    position_radius: float | None = None
    dead: bool = False


class DespawnPolicy:
    """Loaded-time rules from the fact base (fail closed when facts are missing)."""

    def __init__(self, facts: FactBase, config: WorldModelConfig) -> None:
        self.config = config
        self.despawn_ticks: float | None = None
        self.despawn_problem: str | None = None
        try:
            self.despawn_ticks = facts.num(config.despawn_fact_id)
        except FactNotFound:
            self.despawn_problem = f"fact {config.despawn_fact_id} not in the fact base"
        except TypeError:
            self.despawn_problem = f"fact {config.despawn_fact_id} is not numeric"
        self.nether_frozen_in_overworld = False
        try:
            self.nether_frozen_in_overworld = facts.value(config.nether_freeze_fact_id).value is True
        except FactNotFound:
            self.nether_frozen_in_overworld = False  # conservative: keep the clock running

    def clock_runs(self, death_dim: Dimension | None, player_dim: Dimension | None, *, dead: bool) -> bool:
        """Pessimistic clock: runs unless the cited Nether freeze surely applies."""
        if dead or player_dim is None or death_dim is None or death_dim is player_dim:
            return True
        if death_dim is Dimension.NETHER and player_dim is Dimension.OVERWORLD and self.nether_frozen_in_overworld:
            return False
        return True

    def clock_certain(self, record: DeathRecord, player: PlayerState, *, at_this_death: bool) -> bool:
        """Certain clock: the death point is surely loaded and processing entities."""
        if record.position is None or record.dimension is None:
            return False
        if player.dead:
            return at_this_death
        if player.dimension is not record.dimension or player.position is None or player.position_radius is None:
            return False
        d = player.position.horizontal_distance(record.position) + player.position_radius + (record.position_uncertainty or 0.0)
        return d <= self.config.despawn_certain_radius_blocks


class DeathTracker:
    """Advances the despawn clocks of all death points."""

    def __init__(self, policy: DespawnPolicy) -> None:
        self.policy = policy
        self.records: list[DeathRecord] = []
        self._last_tick: int | None = None

    def add(self, record: DeathRecord) -> None:
        self.records.append(record)

    def latest(self) -> DeathRecord | None:
        return self.records[-1] if self.records else None

    def by_entry(self, entry_id: str) -> DeathRecord | None:
        for r in self.records:
            if r.entry_id == entry_id:
                return r
        return None

    def advance(self, now_tick: int) -> list[DeathRecord]:
        """Integrate loaded time up to ``now_tick`` with the clock state set at the previous
        sample (:meth:`set_state`). Returns the records that surely despawned on this call."""
        prev = self._last_tick
        self._last_tick = now_tick
        dt = 0 if prev is None else max(0, now_tick - prev)
        despawned: list[DeathRecord] = []
        for r in self.records:
            if not r.live:
                continue
            if dt and r.clock_running:
                r.loaded_ticks += dt
            if dt and r.clock_certain:
                r.loaded_ticks_min += dt
            if self.policy.despawn_ticks is not None and r.loaded_ticks_min >= self.policy.despawn_ticks:
                r.despawned = True
                despawned.append(r)
        return despawned

    def set_state(self, player: PlayerState) -> None:
        """Record which live clocks run from now until the next sample."""
        latest = self.latest()
        for r in self.records:
            if r.live:
                r.clock_running = self.policy.clock_runs(r.dimension, player.dimension, dead=player.dead)
                r.clock_certain = self.policy.clock_certain(r, player, at_this_death=r is latest)

    def remaining(self, r: DeathRecord) -> float | None:
        """Pessimistic loaded ticks left before the items may despawn; None when not applicable or unknown."""
        if r.items_lost or r.recovered or self.policy.despawn_ticks is None:
            return None
        return max(0.0, self.policy.despawn_ticks - r.loaded_ticks)

    def remaining_optimistic(self, r: DeathRecord) -> float | None:
        """Loaded ticks left by the certain clock: after this many more, the items are surely gone."""
        if r.items_lost or r.recovered or self.policy.despawn_ticks is None:
            return None
        return max(0.0, self.policy.despawn_ticks - r.loaded_ticks_min)

    def possibly_despawned(self, r: DeathRecord) -> bool:
        rem = self.remaining(r)
        return r.live and rem is not None and rem <= 0

    def recoverable(self, r: DeathRecord) -> bool | str:
        """True, False, or :data:`RECOVERABLE_UNCERTAIN` (the pessimistic clock expired)."""
        if not r.live:
            return False
        return RECOVERABLE_UNCERTAIN if self.possibly_despawned(r) else True

    def summary(self, r: DeathRecord, now_tick: int) -> dict[str, Any]:
        """Timer state shared by the CoordEntry attrs and the ``worldmodel.death_point`` extra."""
        rem = self.remaining(r)
        rem_opt = self.remaining_optimistic(r)
        out: dict[str, Any] = {
            "items_lost": r.items_lost,
            "recoverable": self.recoverable(r),
            "possibly_despawned": self.possibly_despawned(r),
            "despawned": r.despawned,
            "recovered": r.recovered,
            "clock_running": r.clock_running if r.live else False,
            "clock_certain": r.clock_certain if r.live else False,
            "despawn_ticks_remaining": None if rem is None else int(rem),
            "despawn_ticks_remaining_optimistic": None if rem_opt is None else int(rem_opt),
            "despawn_deadline_tick": None if rem is None or not r.live else int(now_tick + rem),
            "position_uncertainty_blocks": None if r.position_uncertainty is None else round(r.position_uncertainty, 2),
        }
        if self.policy.despawn_problem and not r.items_lost:
            out["despawn_unknown_reason"] = self.policy.despawn_problem
        return out

    def attrs(self, r: DeathRecord, now_tick: int) -> dict[str, Any]:
        """The CoordEntry attrs that describe the timer state."""
        out: dict[str, Any] = {
            "cause": r.cause.value,
            "cause_inferred": r.cause_inferred,
            "death_tick": r.death_tick,
            "loaded_ticks": int(r.loaded_ticks),
            "loaded_ticks_min": int(r.loaded_ticks_min),
        }
        out.update(self.summary(r, now_tick))
        return out
