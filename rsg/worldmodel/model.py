"""WorldModel: the single writer of WorldView snapshots, the inventory ledger and the coordinate book.

One perception tick (docs/ARCHITECTURE.md section 8)::

    Body.capture() -> Observation -> WorldModel.update(obs) -> WorldView(seq, stage_epoch)

``update`` does, in order:

1. Refuse readings whose provenance the run mode does not allow (SIM, STATE_LOS and
   PRIVILEGED in ruleset runs; PRIVILEGED in rehearsal). They become UNAVAILABLE and a
   ``worldmodel.reading_refused`` + ``ruleset_violation_attempt`` event is published
   once per (channel, provenance).
2. Advance the per-death-point loaded-time despawn clocks with the state before this tick.
3. Loading screens (they break dimension continuity) and the debounced life state: a
   death edge needs ``death_confirm_frames`` consecutive frames showing death, a respawn
   ``respawn_confirm_frames`` frames showing the player alive (a game screen or
   ``DeathInfo.dead=False`` with a fresh HUD/F3 read, or an F3 fix far from the body).
   UNKNOWN and LOADING screens are neither. On the confirmed death edge: the death point
   from the last F3 fix with its dead-reckoned uncertainty, the cause (lava inferred from
   the lava overlay when unknown), the dropped inventory, the despawn clocks.
4. Fuse F3: position fix or dead reckoning, facing, dimension. A fix in a new dimension
   without a death in between is a portal transit: immediately after a loading screen,
   otherwise only once ``dimension_confirm_fixes`` fixes agree (one misread dimension
   line records nothing).
5. (the death edge, see 3)
6. Chat: the respawn message records the bed spawn (``confirmed_by_message``).
7. Eye throws, inventory reads (full / partial, pending resolution), chest contents,
   coordinate proposals.
8. Per-channel freshness, extras, and the immutable WorldView.

Phase and stage epoch are set only by the supervisor (``set_phase`` with the supervisor's
key, the same ``WriterKey`` that writes the MilestoneLedger; the pairing is checked and
binding closes at the first update). In ruleset modes, running without a bound
supervisor publishes a ``RulesetViolationAttempt`` alarm (and raises in strict mode).

Threading: ``update`` is synchronous and must be called from the event-loop thread that
awaits ``next_view``.
"""

import asyncio
import logging
import math
import time
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping, Sequence

from rsg.core.clock import GameClock
from rsg.core.errors import ContractViolation, EvidenceRequired, LedgerWriteForbidden
from rsg.core.events import Death, Event, EventBus, Respawned, RulesetViolationAttempt
from rsg.core.evidence import Evidence
from rsg.core.knowledge import FactBase
from rsg.core.ledger import (
    CoordinateBook,
    CoordinateBookSnapshot,
    CoordKind,
    InventoryLedger,
    LedgerDelta,
    MilestoneLedger,
    MilestoneSnapshot,
    WriterKey,
)
from rsg.core.observation import (
    DeathCause,
    DeathInfo,
    F3Readout,
    ObsChannel,
    Observation,
    Reading,
    ReadingStatus,
    ScreenState,
    ScreenType,
)
from rsg.core.outcome import Outcome
from rsg.core.provenance import Provenance
from rsg.core.ruleset import Ruleset, provenance_allowed
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Vec3
from rsg.core.worldview import WorldView

from .chat import ChatDeduper, ChatKeyResolver
from .config import WorldModelConfig
from .coords import CoordKeeper
from .death import DeathRecord, DeathTracker, DespawnPolicy, PlayerState
from .digest import (
    DEATH_POINT_EXTRA,
    PHASE_CLOCK_EXTRA,
    POSITION_UNCERTAINTY_EXTRA,
    VERTICAL_UNCERTAINTY_EXTRA,
    build_digest,
)
from .events import DeathItemsDespawned, DimensionChanged, PhaseSet, PositionJump, ReadingRefused
from .freshness import FreshnessTracker, age_ticks, is_fresh_value
from .inventory import ARMOR_WORN_EXTRA, ArmorTracker, InventoryTracker, key_label
from .reckoning import (
    BLOCK_ONLY_RADIUS,
    BLOCK_ONLY_VERTICAL_RADIUS,
    DimensionFusion,
    FacingFusion,
    Fix,
    FixHistory,
    PositionEstimate,
    PositionFusion,
    resolve_speed_bound,
    resolve_vertical_speed_bound,
)

log = logging.getLogger(__name__)

WRITER_OWNER = "rsg.worldmodel.WorldModel"
FIX_AGE_EXTRA = "worldmodel.fix_age_ticks"

NOT_ALIVE_SCREENS: frozenset[ScreenType] = frozenset({ScreenType.DEATH, ScreenType.UNKNOWN, ScreenType.LOADING, ScreenType.TITLE, ScreenType.CREDITS})
"""Screens that never count as evidence that the player is alive (respawn debounce)."""


@dataclass
class _PendingDeath:
    """A death edge seen on fewer than ``death_confirm_frames`` consecutive frames."""

    reading: Reading[Any]
    info: DeathInfo | None
    stamp: Stamp
    tick: int
    frames: int = 1

# WorldView field -> observation channel (position/dimension/facing are fused, not passed through).
PASSTHROUGH: tuple[tuple[str, ObsChannel], ...] = (
    ("f3", ObsChannel.F3),
    ("pie", ObsChannel.PIE_CHART),
    ("hud", ObsChannel.HUD),
    ("screen", ObsChannel.SCREEN),
    ("detections", ObsChannel.DETECTIONS),
    ("hazards", ObsChannel.HAZARDS),
    ("subtitles", ObsChannel.SUBTITLES),
    ("chat", ObsChannel.CHAT),
    ("bossbar", ObsChannel.BOSSBAR),
    ("eye", ObsChannel.EYE_TRACK),
    ("death", ObsChannel.DEATH),
)


class WorldModel:
    """Implements ``rsg.core.skill.WorldViewProvider``; see the module docstring."""

    def __init__(
        self,
        ruleset: Ruleset,
        clock: GameClock,
        bus: EventBus,
        facts: FactBase,
        *,
        config: WorldModelConfig | None = None,
        milestones: MilestoneLedger | None = None,
        supervisor_key: WriterKey | None = None,
        lang: Mapping[str, str] | None = None,
    ) -> None:
        self.ruleset = ruleset
        self.mode = ruleset.mode
        self.config = cfg = config or WorldModelConfig()
        self._clock = clock
        self._bus = bus
        self._facts = facts
        self._writer = WriterKey(WRITER_OWNER)
        self._inventory = InventoryLedger(self._writer, self.mode)
        self._coords = CoordinateBook(self._writer, self.mode)
        self._milestones: MilestoneLedger | None = None
        self._supervisor_key: WriterKey | None = None
        self._started = False
        if milestones is not None or supervisor_key is not None:
            if milestones is None or supervisor_key is None:
                raise ContractViolation("pass both milestones and supervisor_key, or neither")
            self.bind_supervisor(milestones, supervisor_key)

        speed, self.speed_fact_ids = resolve_speed_bound(facts, cfg)
        vspeed, self.vertical_speed_fact_ids = resolve_vertical_speed_bound(facts, cfg)
        self._history = FixHistory(cfg.fix_history_ticks)
        self._position = PositionFusion(cfg, speed, vspeed)
        self._facing = FacingFusion(cfg)
        self._dimension = DimensionFusion(cfg)
        self._fresh = FreshnessTracker(cfg)
        self._inv = InventoryTracker(self._inventory, self._writer, self.mode, cfg, self._publish)
        self._armor = ArmorTracker(cfg)
        self._keeper = CoordKeeper(self._coords, self._writer, self.mode, cfg, self._history, self._publish)
        self._deaths = DeathTracker(DespawnPolicy(facts, cfg))
        self._chat_keys = ChatKeyResolver(cfg.respawn_set_keys + cfg.spawn_cleared_keys, lang, cfg.watched_chat_kinds)
        self._chat_dedupe = ChatDeduper(cfg.chat_dedupe_tolerance_ticks, cfg.chat_continuity_ticks, cfg.chat_memory_ticks)

        self._seq = 0
        self._phase: str | None = None
        self._epoch = 0
        self._phase_started_tick: int | None = None
        self._supervisor_alarmed = False
        self._dead = False
        self._pending_death: _PendingDeath | None = None
        self._alive_streak = 0
        self._dead_ref: tuple[Vec3, float, Dimension | None] | None = None  # body position, radius, dimension
        self._respawn_seen_away = True
        self._dim_candidate: list[Fix] = []
        self._tentative_dim = False
        self._respawn_pending = False
        self._loading_seen = False
        self._last_lava_tick: int | None = None
        self._last_estimate: PositionEstimate | None = None
        self._recent_f3: Reading[Any] | None = None
        self._refused: set[tuple[str, str]] = set()
        self._event: asyncio.Event | None = None
        self.stats: Counter[str] = Counter()
        self._latest = WorldView.unavailable(self.mode, clock=clock.snapshot(), source="worldmodel.start")

    # ------------------------------------------------------------------------------------------------
    # wiring and accessors
    # ------------------------------------------------------------------------------------------------
    @property
    def inventory(self) -> InventoryLedger:
        """The ledger, for ``SkillContext`` (skills may only ``propose_delta``)."""
        return self._inventory

    @property
    def coords(self) -> CoordinateBook:
        """The coordinate book, for ``SkillContext`` (skills and perception may only ``propose``)."""
        return self._coords

    def bind_supervisor(self, milestones: MilestoneLedger, key: WriterKey) -> None:
        """Attach the supervisor's MilestoneLedger and key (once, before the first update).

        ``key`` must be the ledger's writer key: whoever can bind gains phase authority, so
        a fresh ledger with a self-made key is refused once the run has started, and the
        pairing is checked (see the core change request for ``MilestoneLedger.is_writer``).
        """
        if self._supervisor_key is not None:
            raise ContractViolation("the supervisor is already bound to this WorldModel")
        if self._started:
            raise ContractViolation("bind the supervisor at construction, before the first update")
        if not isinstance(key, WriterKey) or not isinstance(milestones, MilestoneLedger):
            raise ContractViolation("bind_supervisor needs the supervisor's MilestoneLedger and its WriterKey")
        if not _is_writer(milestones, key):
            raise ContractViolation(f"{key!r} is not the writer of the given MilestoneLedger")
        self._milestones = milestones
        self._supervisor_key = key

    def set_phase(self, phase: str | None, stage_epoch: int, *, key: object) -> WorldView:
        """Supervisor only: set the phase and stage epoch; returns the re-issued view."""
        if self._supervisor_key is None or key is not self._supervisor_key:
            raise LedgerWriteForbidden("phase and stage epoch may only be set by the supervisor")
        if stage_epoch < self._epoch:
            raise ContractViolation(f"stage epoch may not go backwards ({self._epoch} -> {stage_epoch})")
        if phase != self._phase:
            self._phase_started_tick = self._clock.igt_ticks()
        self._phase = phase
        self._epoch = stage_epoch
        self._publish(PhaseSet(phase=phase, stage_epoch=stage_epoch))
        return self.refresh()

    @property
    def phase(self) -> str | None:
        return self._phase

    @property
    def stage_epoch(self) -> int:
        return self._epoch

    def latest(self) -> WorldView:
        return self._latest

    async def next_view(self, after_seq: int, timeout_s: float | None = None) -> WorldView:
        """Wait for a view with ``seq > after_seq``. On timeout, returns the latest view."""
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        while self._latest.seq <= after_seq:
            if self._event is None:
                self._event = asyncio.Event()
            ev = self._event
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                break
            try:
                await asyncio.wait_for(ev.wait(), remaining)
            except TimeoutError:
                break
        return self._latest

    def refresh(self) -> WorldView:
        """Re-issue the latest view with the current ledgers, clock, phase and a new seq."""
        self._started = True
        self._seq += 1
        extras = dict(self._latest.extras)
        extras.update(self._phase_extra(self._clock.stamp()))
        view = self._latest.evolve(
            seq=self._seq,
            clock=self._clock.snapshot(),
            phase=self._phase,
            stage_epoch=self._epoch,
            inventory=self._inventory.snapshot(),
            coords=self._coords_snapshot(),
            milestones=self._milestone_snapshot(),
            extras=extras,
        )
        self._publish_view(view)
        return view

    def current_ledgers(self, view: WorldView | None = None) -> WorldView:
        """``view`` (default: the latest) with the coordinate book and the milestones as they stand now: same seq,
        nothing published. The view an outcome is handed with is taken before the supervisor credits the call's
        milestones, and a skill's coordinate proposals publish no view; whoever judges the outcome reads this. (The
        inventory is not touched: every capture re-issues the view with it.)"""
        v = view or self._latest
        return v.evolve(coords=self._coords_snapshot(), milestones=self._milestone_snapshot())

    def digest(self, view: WorldView | None = None) -> dict[str, Any]:
        """Compact state digest (stable key order) of ``view`` or the latest view."""
        return build_digest(view or self._latest, self.config)

    def ingest_outcome(self, outcome: Outcome, stamp: Stamp | None = None) -> list[str]:
        """Propose an outcome's predicted ledger deltas (unverified until a read confirms them)."""
        st = stamp or self._clock.stamp()
        return [self._inventory.propose_delta(d, proposer=outcome.skill, stamp=st) for d in outcome.ledger_deltas]

    def propose_delta(self, delta: LedgerDelta, proposer: str, stamp: Stamp | None = None) -> str:
        return self._inventory.propose_delta(delta, proposer=proposer, stamp=stamp or self._clock.stamp())

    def seed_declared_inventory(self, slots: Mapping[str, tuple[str, int] | None], *, source: str, summary: str = "") -> WorldView:
        """Practice segments only: start from an operator-declared inventory (the scenario's kit
        as static data, never read from the game or an oracle). It is committed as a full
        inventory read with ``Provenance.PRIVILEGED`` evidence, which only non-ruleset modes
        accept; a ruleset run refuses it (``ContractViolation``), so a ruleset agent always
        establishes its inventory from pixels. Slots are player slot ids (``hotbar.0`` ..
        ``main.35``, ``armor.*``, ``offhand``); values are ``(item_id, count)`` or None (empty).
        Returns the re-issued view."""
        if self.mode.is_ruleset:
            raise ContractViolation("a declared start inventory is never accepted in a ruleset run")
        from rsg.core.evidence import EvidenceKind

        st = self._clock.stamp()
        ev = Evidence(
            kind=EvidenceKind.STATE,
            provenance=Provenance.PRIVILEGED,
            stamp=st,
            source=source,
            summary=(summary or f"declared start kit: {sum(1 for v in slots.values() if v)} slots")[:200],
        )
        keyed = {s: (None if v is None else ((v[0], None), int(v[1]))) for s, v in slots.items()}
        self._inv.seed_declared(keyed, ev, st)
        self.stats["declared_inventory"] += 1
        return self.refresh()

    def mark_death_point_recovered(self, entry_id: str, evidence: Sequence[Evidence]) -> None:
        """The dropped items were picked up (evidence: e.g. the inventory read afterwards)."""
        if not evidence or not any(e.accepted_in(self.mode) for e in evidence):
            raise EvidenceRequired("marking a death point recovered needs observational evidence")
        rec = self._deaths.by_entry(entry_id)
        if rec is None:
            raise KeyError(entry_id)
        if rec.recovered:
            return
        rec.recovered = True
        self._keeper.update_attrs(entry_id, self._deaths.attrs(rec, self._clock.igt_ticks()))
        self._keeper.retire(entry_id, "items recovered")

    def diagnostics(self) -> dict[str, Any]:
        return {
            "seq": self._seq,
            "dead": self._dead,
            "death_pending": self._pending_death is not None,
            "supervisor_bound": self._supervisor_key is not None,
            "speed_fact_ids": list(self.speed_fact_ids),
            "vertical_speed_fact_ids": list(self.vertical_speed_fact_ids),
            "dead_reckoning_enabled": self._position.speed_per_tick is not None,
            "despawn_problem": self._deaths.policy.despawn_problem,
            "chat_text_matching": self._chat_keys.text_matching_available,
            "inventory": dict(self._inv.stats),
            "armor": dict(self._armor.stats),
            "stats": dict(self.stats),
        }

    # ------------------------------------------------------------------------------------------------
    # the tick
    # ------------------------------------------------------------------------------------------------
    def update(self, observation: Observation) -> WorldView:
        """Fuse one observation into a new immutable WorldView (see the module docstring)."""
        cfg = self.config
        self._started = True
        now = observation.stamp
        now_tick = now.tick if now.tick is not None else self._clock.igt_ticks()
        if self._supervisor_key is None and self.mode.is_ruleset:
            self._alarm_unbound_supervisor()
        readings = self._filter_readings(observation, now)
        extras_in = self._filter_extras(observation.extras)

        def cur(ch: ObsChannel) -> Reading[Any]:
            return readings.get(ch) or Reading.unavailable(provenance=Provenance.ASSUMED, stamp=now, source=f"observation.{ch.value}")

        f3_r, hud_r, scr_r, death_r = cur(ObsChannel.F3), cur(ObsChannel.HUD), cur(ObsChannel.SCREEN), cur(ObsChannel.DEATH)
        f3 = f3_r.value if is_fresh_value(f3_r) else None
        hud = hud_r.value if is_fresh_value(hud_r) else None
        scr: ScreenState | None = scr_r.value if is_fresh_value(scr_r) else None
        fix = self._make_fix(f3_r, f3) if f3 is not None else None
        if fix is not None and fix.dimension is None:
            held = self._dimension.held()
            if held is not None:
                fix = replace(fix, dimension=held)

        # 2. despawn clocks (state before this tick)
        self._step("despawn", lambda: self._advance_deaths(now_tick))

        # 3. loading screens and the debounced life state (death edge / respawn)
        if scr is not None:
            if scr.screen is ScreenType.LOADING:
                self._loading_seen = True
                self._dimension.invalidate("loading screen")
                if cfg.drive_loading_clock and not self._clock.loading:
                    self._clock.begin_loading()
            elif cfg.drive_loading_clock and self._clock.loading:
                self._clock.end_loading()
        if hud is not None and hud.in_lava_overlay:
            self._last_lava_tick = now_tick
        self._step("life", lambda: self._life_signals(death_r, scr_r, scr, hud is not None, fix, now, now_tick))

        # 4. F3 fusion
        est = self._fuse_f3(fix, now)
        if f3 is not None and f3.dimension is None and f3.xyz is not None and est.jump is None and est.accepted_fix is not None and not self._loading_seen and not self._tentative_dim:
            self._dimension.reaffirm(now)
        facing_r = self._facing.observe(f3.facing if f3 is not None else None, f3_r if f3 is not None else None, now)
        dim_r = self._dimension.observe(
            f3.dimension if f3 is not None else None, f3_r if f3 is not None else None, now, tentative=self._tentative_dim
        )

        # 6. chat
        chat_r = cur(ObsChannel.CHAT)
        if is_fresh_value(chat_r):
            self._step("chat", lambda: self._on_chat(chat_r, f3_r if f3 is not None else self._recent_f3, now, now_tick))
        if f3 is not None:
            self._recent_f3 = f3_r

        # 7. eye throws, inventory, chests, proposals
        eye_r = cur(ObsChannel.EYE_TRACK)
        if is_fresh_value(eye_r):
            self._step("eye", lambda: self._keeper.record_eye(eye_r, self._history.latest(), self._dimension.held(), now))
        if not self._dead and self._pending_death is None:
            self._step("inventory_pending", lambda: self._inv.note_pending(now))
            contents = self._step(
                "inventory",
                lambda: self._inv.observe(hud_r if hud is not None else None, scr_r if scr is not None else None),
            )
            if contents is not None:
                self._step("container", lambda: self._keeper.record_container(contents, self._recent_fix(now)))
            self._step("armor", lambda: self._armor.observe(scr_r if scr is not None else None, hud_r if hud is not None else None))
        self._step("proposals", lambda: self._keeper.review_proposals(now))
        self._deaths.set_state(self._player_state(est, now))
        self._step("death_attrs", lambda: self._refresh_death_attrs(now_tick))

        # 8. assemble the view
        fields: dict[str, Reading[Any]] = {"position": est.reading, "dimension": dim_r, "facing": facing_r}
        for name, ch in PASSTHROUGH:
            fields[name] = self._fresh.fuse(name, ch, cur(ch), now)
        extras = dict(extras_in)
        extras.update(self._own_extras(est, now))
        self._seq += 1
        view = WorldView(
            mode=self.mode,
            seq=self._seq,
            stamp=now,
            clock=self._clock.snapshot(),
            phase=self._phase,
            stage_epoch=self._epoch,
            **fields,
            inventory=self._inventory.snapshot(),
            coords=self._coords_snapshot(),
            milestones=self._milestone_snapshot(),
            extras=extras,
        )
        self._publish_view(view)
        return view

    # ------------------------------------------------------------------------------------------------
    # steps
    # ------------------------------------------------------------------------------------------------
    def _step(self, name: str, fn: Callable[[], Any]) -> Any:
        """Run one sub-step; in non-strict mode a bug degrades the step, never the tick."""
        if self.config.strict:
            return fn()
        try:
            return fn()
        except (ContractViolation, LedgerWriteForbidden):
            raise
        except Exception:  # noqa: BLE001 - a world-model bug must not stop perception
            self.stats[f"step_error.{name}"] += 1
            log.exception("worldmodel step %s failed", name)
            return None

    def _publish(self, event: Event) -> Any:
        return self._bus.publish(event)

    def _alarm_unbound_supervisor(self) -> None:
        if self._supervisor_alarmed:
            return
        self._supervisor_alarmed = True
        self.stats["supervisor_unbound"] += 1
        detail = f"WorldModel updating in {self.mode.value} without a bound supervisor: phase authority is unverified"
        log.error(detail)
        self._publish(RulesetViolationAttempt(detail=detail))
        if self.config.strict:
            raise ContractViolation(detail)

    def _publish_view(self, view: WorldView) -> None:
        self._latest = view
        if self._event is not None:
            self._event.set()
            self._event = None

    def _filter_readings(self, obs: Observation, now: Stamp) -> dict[ObsChannel, Reading[Any]]:
        out: dict[ObsChannel, Reading[Any]] = {}
        for ch, r in obs.readings.items():
            if provenance_allowed(self.mode, r.provenance):
                out[ch] = r
                continue
            self.stats["readings_refused"] += 1
            out[ch] = Reading.unavailable(
                provenance=Provenance.ASSUMED, stamp=now, source=f"worldmodel.refused.{ch.value}",
                detail=f"provenance {r.provenance.value} is not allowed in mode {self.mode.value}",
            )
            self._report_refusal(ch.value, r.provenance)
        return out

    def _filter_extras(self, extras: Mapping[str, Reading[Any]]) -> dict[str, Reading[Any]]:
        out: dict[str, Reading[Any]] = {}
        for k, r in extras.items():
            if k.startswith("worldmodel."):
                continue  # our namespace
            if provenance_allowed(self.mode, r.provenance):
                out[k] = r
            else:
                self.stats["readings_refused"] += 1
                self._report_refusal(f"extras[{k}]", r.provenance)
        return out

    def _report_refusal(self, channel: str, provenance: Provenance) -> None:
        key = (channel, provenance.value)
        if key in self._refused:
            return
        self._refused.add(key)
        self._publish(ReadingRefused(channel=channel, provenance=provenance.value, mode=self.mode.value))
        self._publish(RulesetViolationAttempt(detail=f"{channel} reading with provenance {provenance.value} refused in {self.mode.value}"))

    def _coords_snapshot(self) -> CoordinateBookSnapshot:
        snap = self._coords.snapshot()
        ok = tuple(e for e in snap.entries if provenance_allowed(self.mode, e.provenance))
        if len(ok) != len(snap.entries):
            self.stats["coord_entries_hidden"] = len(snap.entries) - len(ok)
        return CoordinateBookSnapshot(entries=ok)

    def _milestone_snapshot(self) -> MilestoneSnapshot:
        if self._milestones is None:
            return MilestoneSnapshot()
        snap = self._milestones.snapshot()
        recs = []
        for r in snap.records:
            ev = tuple(e for e in r.evidence if provenance_allowed(self.mode, e.provenance))
            recs.append(r if len(ev) == len(r.evidence) else r.model_copy(update={"evidence": ev}))
        return MilestoneSnapshot(records=tuple(recs))

    # -- F3 ---------------------------------------------------------------------------------------------
    def _make_fix(self, f3_r: Reading[F3Readout], f3: F3Readout) -> Fix | None:
        cfg = self.config
        if f3.xyz is not None:
            pos, radius, vradius, conf = f3.xyz, 0.0, 0.0, f3_r.confidence
        elif f3.block is not None:
            b = f3.block
            pos, radius, vradius = Vec3(b.x + 0.5, float(b.y), b.z + 0.5), BLOCK_ONLY_RADIUS, BLOCK_ONLY_VERTICAL_RADIUS
            conf = f3_r.confidence * cfg.block_only_confidence_factor
        else:
            return None
        return Fix(pos=pos, dimension=f3.dimension, stamp=f3_r.stamp, confidence=conf, provenance=f3_r.provenance, source=f3_r.source,
                   radius=radius, vradius=vradius)

    def _fuse_f3(self, fix: Fix | None, now: Stamp) -> PositionEstimate:
        cfg = self.config
        self._tentative_dim = False
        if fix is None:
            est = self._position.observe(None, now)
            self._last_estimate = est
            return est
        if self._dead:
            # The death screen shows the body: never a transit, a new place or a history fix.
            est = self._position.observe(fix, now, discontinuity=True)
            self._last_estimate = est
            return est
        prev = self._history.latest()
        via: str | None = None
        arrival: Fix | None = None
        if self._dim_candidate and age_ticks(now, self._dim_candidate[-1].stamp) > cfg.freshness_for(ObsChannel.F3).expire_ticks:
            self._dim_candidate = []
        if self._respawn_pending:
            via = "respawn"
            self._dim_candidate = []
        elif prev is not None and fix.dimension is not None and prev.dimension is not None and fix.dimension is not prev.dimension:
            if self._loading_seen:
                via, arrival = "portal", fix
                self._dim_candidate = []
            else:
                cands = [c for c in self._dim_candidate if c.dimension is fix.dimension] + [fix]
                if len(cands) >= cfg.dimension_confirm_fixes:
                    via, arrival = "portal", cands[0]
                    self._dim_candidate = []
                else:
                    self._dim_candidate = cands
                    return self._tentative_estimate(fix)
        elif self._dim_candidate:
            self.stats["dimension_misreads_discarded"] += 1
            self._dim_candidate = []
        discontinuity = via is not None or self._loading_seen
        est = self._position.observe(fix, now, discontinuity=discontinuity)
        if est.jump is not None:
            self._publish(PositionJump(distance=est.jump.distance, bound=est.jump.bound, confirmed=est.jump.confirmed))
        acc = est.accepted_fix
        if acc is not None:
            if via == "portal" and prev is not None and arrival is not None:
                if arrival is not acc:
                    self._history.add(arrival)
                self._step("portal", lambda: self._keeper.record_dimension_change(prev, arrival))
                self._publish(DimensionChanged(old=prev.dimension.value if prev.dimension else None, new=acc.dimension.value if acc.dimension else "", via="portal"))
            elif via == "respawn":
                self._publish(Respawned(dimension=acc.dimension.value if acc.dimension else None, position=(acc.pos.x, acc.pos.y, acc.pos.z)))
                if prev is not None and acc.dimension is not None and prev.dimension is not acc.dimension:
                    self._publish(DimensionChanged(old=prev.dimension.value if prev.dimension else None, new=acc.dimension.value, via="respawn"))
                self._respawn_pending = False
            self._history.add(acc)
            self._loading_seen = False
            self._note_away_from_death(acc)
            self._step("world_spawn", lambda: self._keeper.maybe_record_world_spawn(acc))
            self._step("pending_bed", lambda: self._keeper.resolve_pending_bed(acc))
        self._last_estimate = est
        return est

    def _tentative_estimate(self, fix: Fix) -> PositionEstimate:
        """A fix in a new dimension without a loading screen: reported, not accepted."""
        self._tentative_dim = True
        self.stats["dimension_change_candidates"] += 1
        reading = Reading(
            value=fix.pos,
            status=ReadingStatus.LOW_CONFIDENCE,
            confidence=max(0.0, min(1.0, fix.confidence * self.config.jump_confidence_factor)),
            provenance=fix.provenance,
            stamp=fix.stamp,
            source=f"worldmodel.position<-{fix.source}",
            detail="fix in a new dimension without a loading screen; awaiting a second fix",
        )
        est = PositionEstimate(reading=reading, radius=None, fix_age_ticks=0.0, vertical_radius=None, vertical_detail="unconfirmed dimension change")
        self._last_estimate = est
        return est

    def _note_away_from_death(self, fix: Fix) -> None:
        """A fix placing the player away from the last death point confirms the respawn."""
        if self._respawn_seen_away:
            return
        last = self._deaths.latest()
        if last is None or last.position is None:
            self._respawn_seen_away = True
        elif fix.dimension is not None and last.dimension is not None and fix.dimension is not last.dimension:
            self._respawn_seen_away = True
        elif fix.pos.horizontal_distance(last.position) > self.config.death_rearm_radius_blocks:
            self._respawn_seen_away = True

    def _recent_fix(self, now: Stamp) -> Fix | None:
        f = self._history.latest()
        if f is None or age_ticks(now, f.stamp) > self.config.proposal_anchor_window_ticks:
            return None
        return f

    # -- life state (debounced death / respawn) ----------------------------------------------------------
    def _classify_life(
        self, death_r: Reading[Any], scr_r: Reading[Any], scr: ScreenState | None, hud_fresh: bool, fix: Fix | None
    ) -> tuple[bool, bool, Reading[Any] | None, DeathInfo | None]:
        """(dead indicated, alive indicated, the dead reading, its DeathInfo) for this frame."""
        info: DeathInfo | None = death_r.value if is_fresh_value(death_r) else None
        if info is not None and info.dead:
            return True, False, death_r, info
        if scr is not None and scr.screen is ScreenType.DEATH:
            return True, False, scr_r, None
        game_screen = scr is not None and scr.screen not in NOT_ALIVE_SCREENS
        says_alive = (info is not None and not info.dead) or game_screen
        return False, says_alive and (hud_fresh or fix is not None), None, None

    def _fix_contradicts_death(self, fix: Fix | None) -> bool:
        """An F3 fix that cannot be the body on the death screen (far away or another dimension)."""
        if fix is None or self._dead_ref is None:
            return False
        pos, radius, dim = self._dead_ref
        if fix.dimension is not None and dim is not None and fix.dimension is not dim:
            return True
        return fix.pos.horizontal_distance(pos) > radius + fix.radius + self.config.jump_tolerance_blocks

    def _life_signals(
        self, death_r: Reading[Any], scr_r: Reading[Any], scr: ScreenState | None, hud_fresh: bool, fix: Fix | None, now: Stamp, now_tick: int
    ) -> None:
        cfg = self.config
        dead_ind, alive_ind, reading, info = self._classify_life(death_r, scr_r, scr, hud_fresh, fix)
        if self._dead:
            if dead_ind:
                self._alive_streak = 0
                if fix is not None and not self._fix_contradicts_death(fix):
                    self._dead_ref = (fix.pos, fix.radius, fix.dimension or (self._dead_ref[2] if self._dead_ref else None))
                return
            if alive_ind or self._fix_contradicts_death(fix):
                self._alive_streak += 1
                if self._alive_streak >= cfg.respawn_confirm_frames:
                    self._on_respawn_signal()
            return
        pend = self._pending_death
        if dead_ind and reading is not None:
            if pend is None:
                self._pending_death = pend = _PendingDeath(reading=reading, info=info, stamp=now, tick=now_tick)
            else:
                pend.frames += 1
                if info is not None and (pend.info is None or pend.info.cause is None):
                    pend.info = info
            if pend.frames >= cfg.death_confirm_frames:
                self._pending_death = None
                self._confirm_death(pend, now, now_tick)
            return
        if pend is not None and (alive_ind or now_tick - pend.tick > cfg.death_confirm_window_ticks):
            self.stats["death_edges_unconfirmed"] += 1
            self._pending_death = None

    def _confirm_death(self, pend: _PendingDeath, now: Stamp, now_tick: int) -> None:
        cfg = self.config
        last = self._deaths.latest()
        if last is not None and not self._respawn_seen_away and pend.tick - last.death_tick <= cfg.death_rearm_ticks:
            here = self._position.anchor
            same_place = (
                last.position is None
                or here is None
                or (
                    (here.dimension is None or last.dimension is None or here.dimension is last.dimension)
                    and here.pos.horizontal_distance(last.position) <= cfg.death_rearm_radius_blocks
                )
            )
            if same_place:
                # The respawn that preceded this was spurious (no fix ever placed the player
                # away from the death point): this is still the same death.
                self.stats["death_edges_rearmed"] += 1
                self._dead = True
                self._alive_streak = 0
                self._dead_ref = None if last.position is None else (last.position, last.position_uncertainty or 0.0, last.dimension)
                return
        self._step("death", lambda: self._on_death(pend.reading, pend.info, pend.stamp, pend.tick, now_tick))

    def _on_respawn_signal(self) -> None:
        self._dead = False
        self._alive_streak = 0
        self._dead_ref = None
        self._respawn_pending = True
        self._respawn_seen_away = False
        self._dim_candidate = []
        self._position.invalidate()
        self._facing.invalidate()
        self._dimension.invalidate("respawned")
        for name in ("f3", "hud"):
            self._fresh.forget(name)

    def _death_position(self, at: Stamp) -> tuple[Vec3 | None, Dimension | None, str, float, Provenance, Stamp, float | None]:
        """(position, dimension, basis, confidence, provenance, stamp, horizontal uncertainty) at death."""
        cfg = self.config
        anchor = self._position.anchor
        if anchor is None:
            return None, None, "unknown", 0.0, Provenance.DEAD_RECKONED, at, None
        dt = age_ticks(at, anchor.stamp)
        pred = self._position.predict(at)
        radius: float | None = pred[1] if pred is not None else (anchor.radius if dt <= 0 else None)
        dim = anchor.dimension or self._dimension.held()
        if radius is not None and radius > cfg.death_max_uncertainty_blocks:
            return None, None, "unknown", 0.0, Provenance.DEAD_RECKONED, at, radius
        if dt <= cfg.death_fix_max_age_ticks:
            # The last fix itself, but with the distance the player may have moved since.
            conf = anchor.confidence * (math.exp(-radius / cfg.dr_radius_scale_blocks) if radius is not None else 0.5)
            return anchor.pos, dim, "last_fix", conf, anchor.provenance, anchor.stamp, radius
        if pred is not None and radius is not None:
            conf = anchor.confidence * math.exp(-radius / cfg.dr_radius_scale_blocks)
            return pred[0], dim, "dead_reckoned", conf, Provenance.DEAD_RECKONED, at, radius
        return None, None, "unknown", 0.0, Provenance.DEAD_RECKONED, at, radius

    def _on_death(self, reading: Reading[Any], info: DeathInfo | None, death_stamp: Stamp, death_tick: int, now_tick: int) -> None:
        cfg = self.config
        self._dead = True
        self._alive_streak = 0
        pos, dim, basis, conf, prov, pos_stamp, radius = self._death_position(death_stamp)
        cause = info.cause if info is not None and info.cause is not None else DeathCause.UNKNOWN
        inferred = False
        if cause is DeathCause.UNKNOWN and self._last_lava_tick is not None and death_tick - self._last_lava_tick <= cfg.lava_overlay_inference_ticks:
            cause, inferred = DeathCause.LAVA, True
        dropped = self._inv.on_death(reading)
        self._armor.forget()
        dead_for = float(max(0, now_tick - death_tick))  # dead on the spot since the first death frame: surely loaded
        rec = DeathRecord(
            entry_id=None,
            dimension=dim,
            position=pos if dim is not None else None,
            cause=cause,
            cause_inferred=inferred,
            items_lost=cause.items_lost,
            death_tick=death_tick,
            items_dropped={} if dropped is None else {key_label(k): n for k, n in sorted(dropped.items(), key=lambda kv: (kv[0][0], kv[0][1] or ""))},
            position_uncertainty=radius if pos is not None else None,
            loaded_ticks=dead_for,
            loaded_ticks_min=dead_for,
        )
        if rec.position is not None and dim is not None:
            attrs = self._deaths.attrs(rec, now_tick)
            attrs.update({"position_basis": basis, "items_dropped": rec.items_dropped, "items_dropped_known": dropped is not None, "phase": self._phase})
            rec.entry_id = self._keeper.add(CoordKind.DEATH_POINT, dim, rec.position, confidence=conf, provenance=prov, stamp=pos_stamp, attrs=attrs)
            rec.last_attr_tick = now_tick
            rec.last_published = self._attr_key(attrs)
            self._dead_ref = (rec.position, radius or 0.0, dim)
        else:
            self._dead_ref = None
        self._deaths.add(rec)
        self.stats["deaths"] += 1
        self._publish(
            Death(
                cause=cause.value,
                dimension=None if rec.dimension is None else rec.dimension.value,
                position=None if rec.position is None else (rec.position.x, rec.position.y, rec.position.z),
                phase=self._phase,
                recoverable=rec.live and rec.position is not None,
            )
        )

    @staticmethod
    def _attr_key(attrs: Mapping[str, Any]) -> dict[str, Any]:
        return {k: attrs.get(k) for k in ("clock_running", "clock_certain", "despawned", "recoverable", "possibly_despawned")}

    def _player_state(self, est: PositionEstimate, now: Stamp) -> PlayerState:
        """Player state for the despawn clocks; the freeze only trusts a recent F3 dimension."""
        dim = self._dimension.recent(now, self.config.freeze_requires_f3_dimension_within_ticks)
        if self._dead:
            return PlayerState(dimension=dim, dead=True)
        pos = est.reading.value if est.reading.known and est.radius is not None else None
        return PlayerState(dimension=dim, position=pos, position_radius=est.radius if pos is not None else None, dead=False)

    def _advance_deaths(self, now_tick: int) -> None:
        for r in self._deaths.advance(now_tick):
            if r.entry_id is None:
                continue
            self._keeper.update_attrs(r.entry_id, self._deaths.attrs(r, now_tick))
            self._keeper.retire(r.entry_id, "items despawned")
            self._publish(DeathItemsDespawned(entry_id=r.entry_id, loaded_ticks=int(r.loaded_ticks_min)))

    def _refresh_death_attrs(self, now_tick: int) -> None:
        for r in self._deaths.records:
            if r.entry_id is None or not r.live:
                continue
            attrs = self._deaths.attrs(r, now_tick)
            key = self._attr_key(attrs)
            due = r.last_attr_tick is None or now_tick - r.last_attr_tick >= self.config.death_attr_refresh_ticks
            if key != r.last_published or due:
                self._keeper.update_attrs(r.entry_id, attrs)
                r.last_attr_tick = now_tick
                r.last_published = key

    # -- chat ---------------------------------------------------------------------------------------------
    def _on_chat(self, chat_r: Reading[Any], f3_r: Reading[Any] | None, now: Stamp, now_tick: int) -> None:
        cfg = self.config
        for line in self._chat_dedupe.new_lines(chat_r.value, float(now_tick)):
            key = self._chat_keys.resolve(line)
            if key is None:
                continue
            if key in cfg.respawn_set_keys:
                self._keeper.respawn_point_set(now, self._recent_fix(now), f3_r, chat_r, key)
                self.stats["respawn_messages"] += 1
            elif key in cfg.spawn_cleared_keys:
                self._keeper.spawn_cleared(key)
                self.stats["spawn_cleared_messages"] += 1

    # -- extras ---------------------------------------------------------------------------------------------
    def _phase_extra(self, now: Stamp) -> dict[str, Reading[Any]]:
        return {
            PHASE_CLOCK_EXTRA: Reading.ok(
                {"phase": self._phase, "stage_epoch": self._epoch, "started_tick": self._phase_started_tick},
                provenance=Provenance.LEDGER, stamp=now, source="worldmodel.phase_clock",
            )
        }

    def _own_extras(self, est: PositionEstimate, now: Stamp) -> dict[str, Reading[Any]]:
        out: dict[str, Reading[Any]] = {}
        if est.reading.known and est.radius is not None:
            out[POSITION_UNCERTAINTY_EXTRA] = Reading.ok(
                round(est.radius, 3), provenance=Provenance.CALCULATED, stamp=now,
                source="worldmodel.position_uncertainty", confidence=est.reading.confidence,
            )
        if est.reading.known:
            if est.vertical_radius is not None:
                out[VERTICAL_UNCERTAINTY_EXTRA] = Reading(
                    value=round(est.vertical_radius, 3), status=ReadingStatus.OK, confidence=est.reading.confidence,
                    provenance=Provenance.CALCULATED, stamp=now, source="worldmodel.vertical_uncertainty", detail=est.vertical_detail,
                )
            else:
                out[VERTICAL_UNCERTAINTY_EXTRA] = Reading.unknown(
                    provenance=Provenance.CALCULATED, stamp=now, source="worldmodel.vertical_uncertainty",
                    detail=f"vertical position unbounded: {est.vertical_detail}",
                )
        if est.fix_age_ticks is not None:
            out[FIX_AGE_EXTRA] = Reading.ok(float(est.fix_age_ticks), provenance=Provenance.DEAD_RECKONED, stamp=now, source="worldmodel.fix_age")
        out.update(self._phase_extra(now))
        armor = self._armor.extra() if not self._dead else None
        if armor is not None:
            out[ARMOR_WORN_EXTRA] = armor
        rec = self._deaths.latest()
        if rec is not None:
            now_tick = now.tick if now.tick is not None else self._clock.igt_ticks()
            summary = self._deaths.summary(rec, now_tick)
            if rec.position is None:
                summary["recoverable"] = False
            out[DEATH_POINT_EXTRA] = Reading.ok(
                {
                    "entry_id": rec.entry_id,
                    "cause": rec.cause.value,
                    "dimension": None if rec.dimension is None else rec.dimension.value,
                    "xyz": None if rec.position is None else [round(rec.position.x, 1), round(rec.position.y, 1), round(rec.position.z, 1)],
                    **summary,
                },
                provenance=Provenance.DEAD_RECKONED,
                stamp=now,
                source="worldmodel.death_point",
            )
        return out


def _is_writer(milestones: MilestoneLedger, key: WriterKey) -> bool:
    """Whether ``key`` writes ``milestones``.

    Core has no public accessor yet (core change request: ``MilestoneLedger.is_writer``);
    until then the private writer slot is compared by identity, and a ledger without it
    (a future core version) is accepted only through ``is_writer``.
    """
    check = getattr(milestones, "is_writer", None)
    if callable(check):
        return bool(check(key))
    return getattr(milestones, "_writer", None) is key
