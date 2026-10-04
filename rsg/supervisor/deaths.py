"""Death handling: attribution into ``DeathRecord`` and the answer to each death.

A death is seen either as the WorldModel's core ``Death`` event (debounced there) or, in a
stack without the WorldModel, as a death edge in the views (the death screen or
``DeathInfo.dead`` on consecutive views). Both feed one episode: while the player is dead,
further signals only refine the record (a better cause, a position).

Attribution: phase (the supervisor's), cause (death screen / message classification;
lava inferred by the world model), dimension and position (the last confident F3 fix
before the death), IGT, and recoverability: lava and void deaths destroy the items
(``DeathCause.items_lost``), and a death point the world model reports as despawned,
items-lost or out of time is unrecoverable too.

The answer, after the respawn (the supervisor clicks ``death.respawn`` itself, see the
executive):

* a death in the End: ``endgame.respawn_and_reenter`` (fallback ``dragon.respawn_reenter``);
  in the dragon phase the ``dragon.death`` deadline fires it through
  ``supervisor.died_in_end`` instead, so it is never queued twice;
* a recoverable death elsewhere: ``survival.death_recovery`` (fallback ``core.death_recovery``),
  unless the despawn clock leaves less than the risk policy's ``corpse_run_margin_s``. The
  clock is the world model's pessimistic one; when it is unknown (no death-point extra, or
  ``despawn_ticks_remaining`` missing) the supervisor uses its own pessimistic clock, fact
  ``items.despawn_ticks_loaded`` minus the IGT since the death. Without that fact the
  corpse run is not attempted (``NotConfiguredEncountered`` plus a re-plan);
* an unknown cause is chased only on positive evidence that the items survived: the world
  model's death point says ``items_lost: false``, or the death position is known and no
  lava/void record (``HAZARD`` entry, ``LAVA_POOL``) lies within
  ``unknown_cause_hazard_radius_blocks`` of it. Otherwise the run re-plans: a lava death is
  a lost run and is never chased;
* an unrecoverable death: a forced re-plan ("re-plan from the spare-kit chest").

Views are de-duplicated by ``(seq, stamp)``: one frame handed in twice (the monitor and the
step loop both see it) counts once toward every debounce.
"""

from dataclasses import dataclass, field
from typing import Any

from rsg.core.errors import FactNotFound
from rsg.core.events import Death, EventBus, NotConfiguredEncountered, Respawned
from rsg.core.knowledge import PhaseId
from rsg.core.ledger import CoordKind, EntryStatus
from rsg.core.observation import DeathCause, ScreenType
from rsg.core.records import DeathRecord
from rsg.core.units import Dimension, Vec3
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView
from rsg.gates.policy import confident_value, danger_value

from .config import DeathConfig
from .context import SupervisorContext
from .events import DeathAttributed
from .signals import EXTRA_DEATH_POINT

__all__ = ["DeathDecision", "DeathHandler", "DeathEpisode"]

RECOVERY_FALLBACK = "core.death_recovery"
END_FALLBACK = "dragon.respawn_reenter"
DESPAWN_FACT = "items.despawn_ticks_loaded"
LETHAL_HAZARDS = frozenset({"lava", "void"})


@dataclass
class DeathEpisode:
    phase: str | None
    cause: DeathCause
    dimension: Dimension | None
    position: Vec3 | None
    tick: int
    recoverable: bool
    recovered: bool | None = None
    respawned: bool = False
    answered: bool = False
    detail: list[str] = field(default_factory=list)

    def record(self) -> DeathRecord:
        return DeathRecord(
            phase=self.phase,
            cause=self.cause.value,
            dimension=self.dimension.value if self.dimension else None,
            position=None if self.position is None else (self.position.x, self.position.y, self.position.z),
            igt_seconds=self.tick / TICKS_PER_SECOND,
            recoverable=self.recoverable,
            recovered=self.recovered,
        )


@dataclass(frozen=True)
class DeathDecision:
    """What to do now that the player is alive again after ``episode``."""

    episode: DeathEpisode
    action: str  # "death_recovery" | "respawn_and_reenter" | "replan" | "deadline"
    fallback_id: str | None
    reason: str


class DeathHandler:
    """One death episode at a time; publishes ``supervisor.death_attributed``."""

    def __init__(self, ctx: SupervisorContext, bus: EventBus, *, config: DeathConfig | None = None) -> None:
        self.ctx = ctx
        self.bus = bus
        self.config = config or DeathConfig()
        self.episodes: list[DeathEpisode] = []
        self._current: DeathEpisode | None = None
        self._dead_views = 0
        self._alive_views = 0
        self._last_dim: Dimension | None = None
        self._last_pos: Vec3 | None = None
        self._pending_events: list[Death] = []
        self._respawn_seen = False
        self._last_view: tuple[int, object] | None = None

    # -- inputs ----------------------------------------------------------------------------------------------------
    def on_death_event(self, event: Death) -> None:
        """Bus handler for the WorldModel's core ``Death`` event (queued; applied on the next observe)."""
        self._pending_events.append(event)

    def on_respawn_event(self, event: Respawned) -> None:
        """Bus handler for the WorldModel's core ``Respawned`` event: the respawn is confirmed there."""
        self._respawn_seen = True

    @property
    def dead(self) -> bool:
        return self._current is not None and not self._current.respawned

    @property
    def current(self) -> DeathEpisode | None:
        return self._current

    def records(self) -> tuple[DeathRecord, ...]:
        return tuple(e.record() for e in self.episodes)

    @staticmethod
    def death_visible(view: WorldView) -> bool | None:
        info = danger_value(view.death)
        if info is not None and info.dead:
            return True
        scr = danger_value(view.screen)
        if scr is not None and scr.screen is ScreenType.DEATH:
            return True
        if info is not None or scr is not None:
            return False
        return None

    @staticmethod
    def alive_visible(view: WorldView) -> bool:
        """A positive sign of life: ``dead=False``, a game screen (not death / loading / title /
        credits), or a HUD read with health above zero (the death screen hides the HUD)."""
        info = danger_value(view.death)
        if info is not None and not info.dead:
            return True
        scr = danger_value(view.screen)
        if scr is not None and scr.screen not in (ScreenType.DEATH, ScreenType.UNKNOWN, ScreenType.LOADING, ScreenType.TITLE, ScreenType.CREDITS):
            return True
        hud = danger_value(view.hud)
        return hud is not None and hud.health is not None and hud.health > 0

    def _cause(self, view: WorldView | None, raw: str | None) -> DeathCause:
        if raw:
            try:
                return DeathCause(raw)
            except ValueError:
                pass
        if view is not None:
            info = danger_value(view.death)
            if info is not None and info.cause is not None:
                return info.cause
        return DeathCause.UNKNOWN

    def _death_point(self, view: WorldView) -> dict[str, Any] | None:
        r = view.extra(EXTRA_DEATH_POINT)
        v = danger_value(r) if r is not None else None
        return v if isinstance(v, dict) else None

    def _start(self, view: WorldView, *, cause: str | None = None, dimension: str | None = None, position: tuple[float, float, float] | None = None) -> DeathEpisode:
        tick = view.clock.igt_ticks
        dim = self._last_dim
        if dimension:
            try:
                dim = Dimension(dimension)
            except ValueError:
                pass
        pos = self._last_pos if position is None else Vec3(*position)
        c = self._cause(view, cause)
        ep = DeathEpisode(phase=self.ctx.phase.value, cause=c, dimension=dim, position=pos, tick=tick, recoverable=not c.items_lost)
        if c.items_lost:
            ep.detail.append(f"{c.value}: items destroyed")
        self._current = ep
        self.episodes.append(ep)
        self._alive_views = 0
        if dim is Dimension.END:
            self.ctx.end_death_pending = True
        if self.config.publish_core_death:
            self.bus.publish(
                Death(
                    stamp=view.stamp,
                    cause=c.value,
                    dimension=dim.value if dim else None,
                    position=None if pos is None else (pos.x, pos.y, pos.z),
                    phase=ep.phase,
                    recoverable=ep.recoverable,
                )
            )
        return ep

    def _refine(self, ep: DeathEpisode, view: WorldView, cause: str | None) -> None:
        if ep.cause is DeathCause.UNKNOWN:
            c = self._cause(view, cause)
            if c is not DeathCause.UNKNOWN:
                ep.cause = c
                if c.items_lost:
                    ep.recoverable = False
                    ep.detail.append(f"{c.value}: items destroyed")

    # -- per view -----------------------------------------------------------------------------------------------
    def observe(self, view: WorldView) -> DeathDecision | None:
        """Update the episode from ``view``; returns a decision once the player is alive again.

        A view already observed (same ``seq`` and stamp) only drains queued bus events; it
        never counts twice toward the death, respawn or alive debounces.
        """
        key = (view.seq, view.stamp)
        repeat = key == self._last_view
        self._last_view = key
        if repeat:
            if not self._pending_events:
                return None
            # a core Death event arrived between two deliveries of the same frame: apply it only
            for ev in self._take_events():
                self._apply_event(view, ev)
            return None
        floor = self.ctx.floor()
        f3 = confident_value(view.f3, floor)
        dead_now = self.death_visible(view)
        if f3 is not None and not dead_now:
            if f3.dimension is not None:
                self._last_dim = f3.dimension
            if f3.xyz is not None:
                self._last_pos = f3.xyz
        for ev in self._take_events():
            self._apply_event(view, ev)
        if dead_now:
            self._dead_views += 1
            self._alive_views = 0
            if (self._current is None or self._current.respawned) and self._dead_views >= self.config.death_confirm_views:
                self._start(view)
            elif self._current is not None and not self._current.respawned:
                self._refine(self._current, view, None)
            return None
        self._dead_views = 0
        ep = self._current
        if ep is None or ep.respawned:
            return None
        if self.alive_visible(view):
            self._alive_views += 1
        if self._alive_views < self.config.alive_confirm_views and not self._respawn_seen:
            return None
        self._respawn_seen = False
        ep.respawned = True
        return self._decide(ep, view)

    def _take_events(self) -> list[Death]:
        events, self._pending_events = self._pending_events, []
        return events

    def _apply_event(self, view: WorldView, ev: Death) -> None:
        if self._current is None or self._current.respawned:
            self._start(view, cause=ev.cause, dimension=ev.dimension, position=ev.position)
            self._respawn_seen = False
        else:
            self._refine(self._current, view, ev.cause)

    def _lethal_hazard_near(self, view: WorldView, ep: DeathEpisode) -> bool:
        """A recorded lava/void hazard (or lava pool) within the configured radius of the death position."""
        if ep.position is None:
            return True  # nothing rules lava out
        radius = self.config.unknown_cause_hazard_radius_blocks
        for e in view.coords.entries:
            if e.status is EntryStatus.RETIRED or (ep.dimension is not None and e.dimension is not ep.dimension):
                continue
            lethal = e.kind is CoordKind.LAVA_POOL or (
                e.kind is CoordKind.HAZARD and str(e.attrs.get("hazard", e.attrs.get("kind", ""))).lower() in LETHAL_HAZARDS
            )
            if lethal and e.pos.distance(ep.position) <= radius:
                return True
        return False

    def _despawn_too_close(self, ep: DeathEpisode, view: WorldView, dp: dict[str, Any] | None) -> str | None:
        """Why the corpse run is out of time (``None``: inside the window with the margin to spare)."""
        margin = self.ctx.risk_policy().corpse_run_margin_s * TICKS_PER_SECOND
        rem = None if dp is None else dp.get("despawn_ticks_remaining")
        if isinstance(rem, (int, float)) and not isinstance(rem, bool):
            return f"despawn in {rem / TICKS_PER_SECOND:.0f} s, under the corpse-run margin" if rem <= margin else None
        try:
            total = self.ctx.facts.num(DESPAWN_FACT)
        except (FactNotFound, TypeError, ValueError) as exc:
            self.bus.publish(NotConfiguredEncountered(component="supervisor.deaths", what_to_set=f"fact {DESPAWN_FACT} ({exc})"))
            return f"despawn time unknown (fact {DESPAWN_FACT} unavailable): no corpse run on an unknown clock"
        left = total - max(0, view.clock.igt_ticks - ep.tick)
        if left <= margin:
            return f"pessimistic despawn clock: {left / TICKS_PER_SECOND:.0f} s left, under the corpse-run margin"
        return None

    def _assess_recovery(self, ep: DeathEpisode, view: WorldView) -> None:
        dp = self._death_point(view)
        if dp is not None and (dp.get("items_lost") is True or dp.get("despawned") is True):
            ep.recoverable = False
            ep.detail.append("world model: items lost or despawned")
            return
        if ep.cause is DeathCause.UNKNOWN:
            survived = dp is not None and dp.get("items_lost") is False
            if not survived and self._lethal_hazard_near(view, ep):
                ep.recoverable = False
                ep.detail.append("unknown cause and lava/void not ruled out near the death point")
                return
        why = self._despawn_too_close(ep, view, dp)
        if why is not None:
            ep.recoverable = False
            ep.detail.append(why)

    def _decide(self, ep: DeathEpisode, view: WorldView) -> DeathDecision:
        if ep.recoverable and ep.dimension is not Dimension.END:
            self._assess_recovery(ep, view)
        if ep.dimension is Dimension.END:
            if self.ctx.phase is PhaseId.DRAGON:
                d = DeathDecision(ep, "deadline", None, "dragon.death deadline answers an End death in the dragon phase")
            else:
                d = DeathDecision(ep, "respawn_and_reenter", END_FALLBACK, "died in the End: respawn at the stronghold bed and re-enter")
        elif ep.recoverable:
            d = DeathDecision(ep, "death_recovery", RECOVERY_FALLBACK, "recoverable death: corpse run inside the despawn window")
        else:
            ep.recovered = False
            d = DeathDecision(ep, "replan", None, "unrecoverable death (" + "; ".join(ep.detail or [ep.cause.value]) + "): re-plan from the spare-kit chest")
        ep.answered = True
        self.bus.publish(
            DeathAttributed(
                stamp=view.stamp,
                phase=ep.phase,
                cause=ep.cause.value,
                dimension=ep.dimension.value if ep.dimension else None,
                recoverable=ep.recoverable,
                action=d.action,
                detail=d.reason,
            )
        )
        return d

    # -- resolution -------------------------------------------------------------------------------------------------
    def mark_recovered(self, recovered: bool) -> None:
        """The death-recovery skill finished (credited success or final failure)."""
        for ep in reversed(self.episodes):
            if ep.recoverable and ep.recovered is None:
                ep.recovered = recovered
                return

    def note_end_reentered(self) -> None:
        if self.ctx.end_death_pending:
            self.ctx.end_death_pending = False
            for ep in reversed(self.episodes):
                if ep.dimension is Dimension.END and ep.recovered is None:
                    ep.recovered = True
                    return

    def respawn_due(self, view: WorldView) -> bool:
        """The death screen is up long enough for the supervisor to click respawn."""
        return self.config.auto_respawn and self.dead and self._dead_views >= self.config.respawn_after_views
