"""The spatial memory inside the Commander loop (flag ``CommanderConfig.spatial_memory``, default OFF).

:class:`SpatialHook` owns one :class:`~rsg.worldmodel.spatial.SpatialMemory` per attempt and is the
only place the planner touches it:

* **feeding** - every WorldView the world model publishes (a background watcher on
  ``WorldModel.next_view``) plus every before-cycle view; skill outcomes (``motor.blocked`` /
  ``fell`` / ``water_ahead`` / ``lava_ahead`` ...), Commander failures (linked to the cell), deaths,
  the vision spotter's answered targets, and CoordinateBook landmarks. Only perception: readings
  with a privileged provenance (the practice oracle) are refused by the memory itself;
* **the MAP block** in the packet's volatile tail: every packet gets the compact view (<= ~120
  tokens: position + explored extent by 8 sectors, frontier / unsafe bearings, the nearest 3
  phase-relevant resources / landmarks, a one-line loop flag). The detail lines and the ASCII
  top-down map are added only on a loop / stall / no-progress replan or an explicit request
  (``request_map()`` or a ``map_request`` trigger), never every cycle;
* **loop warnings** -> the planner requests a ``loop_detected`` replan flagged
  ``no_progress_global`` (the existing Opus escalation path that must change strategy);
* **dead ends** -> a validator error for a movement step whose target lies in a dead-end cell;
* **the coded search** (flag ``commander.search_policy``) - one MAP line naming ``search.target`` and
  the searches in progress in this dimension (rsg/commander/search_skill.py);
* **persistence** - ``spatial.json`` + ``spatial.png`` in the attempt evidence directory
  (periodically and at the end); ``python -m rsg.worldmodel.spatial <dir>`` renders one.

Every method swallows its own errors: the map is advice and must never break a cycle.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Callable, Sequence

from rsg.worldmodel.spatial import LoopWarning, SpatialConfig, SpatialMemory

log = logging.getLogger(__name__)

ASCII_TRIGGERS = frozenset({"loop_detected", "no_progress_global", "map_request", "look_at_map"})
"""Trigger kinds whose packet carries the detail + ASCII map (plus supervisor stall / loop interrupts)."""
SUPERVISOR_ASCII = ("stall_detected", "loop_detected")  # ``supervisor_interrupt{stall_detected: ...}``
MOVE_OPS = frozenset({"goto", "walk_bearing", "approach", "tunnel"})
LOOP_ADVICE = "; change target/area"  # the tail of SpatialMemory's LOOP line


def _igt_s(view: Any) -> float | None:
    try:
        return float(view.clock.igt_ticks) / 20.0
    except Exception:  # noqa: BLE001
        return None


class SpatialHook:
    def __init__(self, cfg: SpatialConfig, *, spotter: Callable[[], Any] = lambda: None, out_dir: Callable[[], Path | None] = lambda: None, line: Callable[[str, str], None] | None = None) -> None:
        self.cfg = cfg
        self.mem = SpatialMemory(cfg)
        self._spotter = spotter
        self._out_dir = out_dir
        self._line = line
        self._task: asyncio.Task[Any] | None = None
        self._last_save_t: float | None = None
        self.loop_replans = 0
        self.dead_end_rejections = 0
        self.errors = 0
        self.ascii_shown = 0
        self._map_requested = False
        self.search_enabled = False  # set by the wiring when commander.search_policy registers search.target
        # (landmark id, kind, blocks away) of the objective's target when it is right here (set by the planner): the LOOP
        # line then says to change the approach there, not the area (live S2_portal 2026-10-09 105710)
        self.objective_near: Callable[[], tuple[str, str, float] | None] | None = None

    # -- feeding ---------------------------------------------------------------------------------------------
    def observe(self, view: Any) -> None:
        if view is None:
            return
        try:
            self.mem.observe_view(view)
        except Exception:  # noqa: BLE001
            self.errors += 1
            log.debug("spatial observe failed", exc_info=True)

    def on_cycle(self, view: Any, *, since_progress_s: float | None = None) -> LoopWarning | None:
        """Before-cycle: feed the view, landmarks and spotter; save now and then; check for loops."""
        self.observe(view)
        try:
            coords = getattr(view, "coords", None)
            if coords is not None:
                self.mem.sync_landmarks(getattr(coords, "entries", ()) or ())
            self.mem.observe_spotter(self._spotter())
        except Exception:  # noqa: BLE001
            self.errors += 1
            log.debug("spatial landmarks / spotter feed failed", exc_info=True)
        self._maybe_save()
        try:
            return self.mem.check_loop(since_progress_s=since_progress_s)
        except Exception:  # noqa: BLE001
            self.errors += 1
            log.debug("spatial loop check failed", exc_info=True)
            return None

    def on_outcome(self, outcome: Any, view: Any) -> None:
        self.observe(view)
        try:
            st = str(getattr(getattr(outcome, "status", None), "value", getattr(outcome, "status", "")))
            if st in ("succeeded",):
                return
            flag = self.mem.on_outcome(str(getattr(outcome, "reason", "") or ""))
            if flag is not None and self._line is not None and flag in ("blocked", "lava", "drop", "fell"):
                p = self.mem.pos
                self._line("MAP", f"{flag} noted near ({p[0]:.0f}, {p[2]:.0f}) from {getattr(outcome, 'reason', '')}" if p else f"{flag} noted")
        except Exception:  # noqa: BLE001
            self.errors += 1
            log.debug("spatial outcome feed failed", exc_info=True)

    def on_failure(self, view: Any, key: Sequence[str]) -> None:
        """Link a Commander failure-index entry (skill, reason class, cell) to the map cell here."""
        self.observe(view)
        try:
            skill = str(key[0]).split(".")[-1] if key else "?"
            cls = str(key[1]) if len(key) > 1 else "?"
            if cls == "perception":
                return  # unreadable perception is not a property of the place
            self.mem.note_failure(f"{skill}:{cls}")
        except Exception:  # noqa: BLE001
            self.errors += 1

    def on_death(self, cause: str = "") -> None:
        try:
            self.mem.on_death(cause=cause)
        except Exception:  # noqa: BLE001
            self.errors += 1

    # -- the background watcher (every published view, also during coded skills) ------------------------------
    def ensure_watcher(self, world_model: Any) -> None:
        if self._task is not None and not self._task.done():
            return
        nv = getattr(world_model, "next_view", None)
        if not callable(nv):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = loop.create_task(self._watch(world_model), name="commander.spatial_watch")

    async def _watch(self, wm: Any) -> None:
        seq = -1
        while True:
            try:
                v = await wm.next_view(seq, timeout_s=2.0)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                await asyncio.sleep(1.0)
                continue
            s = getattr(v, "seq", None)
            if s is None or s == seq:
                await asyncio.sleep(0.05)
                continue
            seq = s
            self.observe(v)

    def stop(self) -> None:
        t = self._task
        self._task = None
        if t is not None and not t.done():
            t.cancel()

    # -- the packet -------------------------------------------------------------------------------------------
    def request_map(self) -> None:
        """Show the detail lines + ASCII map in the next packet once (an explicit request)."""
        self._map_requested = True

    @staticmethod
    def wants_ascii(trigger: str) -> bool:
        head = str(trigger or "").split("\n", 1)[0]
        kind = head.split("{", 1)[0].strip()
        if kind in ASCII_TRIGGERS:
            return True
        return kind == "supervisor_interrupt" and any(k in head for k in SUPERVISOR_ASCII)

    def map_text(self, view: Any, trigger: str) -> str:
        """The MAP block text (``PacketContext.map_text``): compact; detail + ASCII only on demand."""
        self.observe(view)
        try:
            show = self._map_requested or self.wants_ascii(trigger)
            self._map_requested = False
            if show:
                self.ascii_shown += 1
            phase = getattr(view, "phase", None)
            text = self.mem.map_text(ascii_map=show, now=_igt_s(view), phase=str(getattr(phase, "value", phase) or "") or None)
            if LOOP_ADVICE in text and self.objective_near is not None:
                at = self.objective_near()
                if at is not None:
                    text = text.replace(LOOP_ADVICE, f"; the objective's target {at[0]} {at[1]} is {at[2]:.0f} b away: change the approach there, not the area")
            if self.search_enabled:
                from .search_skill import search_note

                text = "\n".join([text, *search_note(self.mem, max_n=2 if show else 1)])
            return text
        except Exception:  # noqa: BLE001
            self.errors += 1
            log.debug("spatial map_text failed", exc_info=True)
            return ""

    def dead_end_errors(self, plans: Sequence[Any]) -> list[str]:
        """Validator errors for movement steps that target a dead-end cell (blocked / failed twice there)."""
        out: list[str] = []
        for i, p in enumerate(plans):
            try:
                op = p.step.op
                tg = getattr(p, "target", None)
                if op not in MOVE_OPS or tg is None:
                    continue
                why = self.mem.is_dead_end(float(tg.x), float(tg.z))
                if why is None or why.startswith("died"):
                    continue  # a death cell may be worth going back to (items): not refused
                self.dead_end_rejections += 1
                fy = self.mem.frontier_yaw(heading=self.mem.yaw)
                alt = f"; MAP frontier yaw {fy:.0f}" if fy is not None else ""
                out.append(f"plan[{i}] {op}: avoid: target ({tg.x:.0f}, {tg.z:.0f}) is a known dead end ({why}); choose another target or bearing{alt}")
            except Exception:  # noqa: BLE001
                continue
        return out

    # -- persistence ------------------------------------------------------------------------------------------
    def _maybe_save(self) -> None:
        every = self.cfg.save_every_s
        if every <= 0:
            return
        t = self.mem.t
        if self._last_save_t is not None and t - self._last_save_t < every:
            return
        self._last_save_t = t
        self.save(png=False)

    def save(self, *, png: bool = True) -> Path | None:
        d = None
        try:
            d = self._out_dir()
        except Exception:  # noqa: BLE001
            d = None
        if d is None:
            return None
        try:
            jp, _pp = self.mem.save(d, png=png)
            return jp
        except Exception:  # noqa: BLE001
            self.errors += 1
            log.exception("spatial memory save failed")
            return None

    def finish(self) -> dict[str, Any]:
        """Stop the watcher, write spatial.json + spatial.png, return the summary."""
        self.stop()
        path = self.save(png=True)
        return self.summary(path)

    def summary(self, path: Path | None = None) -> dict[str, Any]:
        m = self.mem
        out: dict[str, Any] = {
            "dims": {k: {"cells": sum(1 for c in g.cells.values() if c.visited), "trail": len(g.trail)} for k, g in m.dims.items()},
            "loop_warnings": [w.to_json() for w in m.warnings[-10:]],
            "loop_replans": self.loop_replans,
            "dead_end_rejections": self.dead_end_rejections,
            "ascii_shown": self.ascii_shown,
            "deaths": len(m.deaths),
            "stats": dict(m.stats),
            "errors": self.errors,
        }
        if self.search_enabled or m.searches:
            out["searches"] = {k: (v.to_json() if hasattr(v, "to_json") else v) for k, v in m.searches.items()}
        if path is not None:
            out["path"] = str(path)
        if m.pos is not None:
            out["revisit_ratio_120s"] = round(m.revisit_ratio(120.0), 3)
        return out


__all__ = ["ASCII_TRIGGERS", "LOOP_ADVICE", "MOVE_OPS", "SUPERVISOR_ASCII", "SpatialHook"]
