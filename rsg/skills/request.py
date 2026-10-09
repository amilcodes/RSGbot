"""R2: resumable skills (docs/STUDY_EARLY_GAME.md sections 4 and 10.2).

A long skill is split into **request state** (what the job has learned) and **attempts** (one skill call each). The
:class:`RequestStore` (``ctx.extras["skills.requests"]``, owned by the planner) keeps open requests keyed by the
skill and its identity params (``overworld.gather item=minecraft:oak_log``; ``overworld.walk_to x=12 z=-40``).

**When an attempt resumes.** A skill opens its request at its start (``await run.open_request(...)``). An open request
with the same key is resumed (attempt + 1) only when it is *fresh*:

* its last attempt ended by a **hand-back** (time slice, preemption, an alarm / operator / Commander cancel, a guard),
  never by the skill's own decision (succeeded, a coded failure: those close the request) and never by the loop
  detector (``supervisor.loop``: resuming would continue the loop);
* same dimension; moved at most ``max_move_b`` (16 b) from the last checkpoint; at most ``max_age_s`` (120 s IGT)
  since it; fewer than ``max_attempts`` attempts; the position is known (an unread F3 restarts: fail closed).

Otherwise a new request starts and the receipt's evidence says why the old one was dropped. Death, respawn and a
dimension change close every request (:meth:`RequestStore.close_all`, called by the planner).

**What survives** (``RequestState``): the count baseline per counted item; the blacklist (target cells and drop
landing cells never chosen again); known targets (not yet broken); ``interruptions`` (why each earlier attempt
ended); namespaced loop state in ``state``: ``progress`` (R3 counters), ``collect.*`` (R4: stance, column), ``drops.*``
(R5: pending drops), ``gather.*`` (legs walked, the trunk column), ``scan`` (the last camera scan: IGT, facing, cells),
``walk.*`` (detours tried). The skill decides what it writes; nothing else is kept.

**What is re-verified instead of trusted** (:attr:`RequestState.reverify`, filled when an attempt resumes):

* known targets are never trusted blind: each one gets one F3 probe before use (the world may have changed: the model
  or a reflex may have broken it, a drop may have moved). Always, whatever ``reverify`` says;
* ``moved``: moved more than ``reverify_move_b`` (2 b) since the checkpoint: a stance / path / walk route is
  recomputed (targets are kept, then probed);
* ``inventory``: a counted item changed between the checkpoint and now by something other than this request (crafted
  away, dropped, another skill gathered): :meth:`RequestState.rebase` moves the baseline so the gain so far is kept;
* ``scan``: the last scan is older than ``max_age_s / 2``, or the player moved: its cells are candidates, not facts.

**What a resumed attempt drops before it trusts anything** (:meth:`RequestState.revalidate`, FIX-4 2026-10-08: the eval
of R2 saw resumed stone slices walk back up the staircase to targets found before it descended, and 7 of 23 resumed
stone slices break nothing). Every known target and last-scan cell carries where it was seen (:attr:`RequestState.marks`:
the IGT and the feet level). Before the first probe a resumed attempt drops a cell that is

* ``stale``: seen more than ``target_max_age_s`` (45 s IGT) ago: saved targets have a short life of their own, whatever
  the request's age;
* ``above the descent``: seen from a feet level at least ``descent_b`` (2 b) above the feet now (a staircase or a
  fall committed the player downwards), above the head now and out of reach: going back for it climbs back up;
* ``beyond a fresh scan``: not among the cells the skill's own fresh scan from here would find first (``near``, given
  by the skill: the stone probe ring is cheap and finds the stone round the feet first, and the farther ring cells
  again when there is none, so a farther saved stone cell only costs a walk round the stone in between; seed 5 of the
  FIX-4 A/B spent a whole slice on one, 2 b away behind another block); no limit for a skill whose scan is a camera
  sweep (logs).

The kept cells are still probed once before use. When nothing is kept the attempt re-scans as a new request would
(``rescan``). When the last scan was taken elsewhere (more than ``reverify_move_b`` away, e.g. the slice ended at the end
of an explore leg), the resumed attempt's first scan is the full one a new request would make, not the cheaper
after-a-leg scan its carried leg count would give (``full_scan``: FIX-4 A/B seed 5, R2 alone, missed the trunk a
restart found 1.4 b away). The receipt says ``resumed (n targets kept, m dropped: why)`` (:attr:`ResumeCheck.text`).

**How the model is told.** The receipt carries ``request_id``, ``attempt``, ``interruptions`` and ``resume`` (what a
re-issue resumes: "3 known targets, 1 blacklisted, 2 legs walked"); a YIELDED trigger says "re-issue the same action
to continue: it resumes (...)". A different item or a far move starts fresh, and the receipt says it restarted.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field, fields
from typing import Any, Mapping

REQUESTS_EXTRAS_KEY = "skills.requests"
"""``ctx.extras`` -> :class:`RequestStore` (installed by the Commander wiring with ``commander.resumable_skills``)."""
RESUME_EXTRAS_KEY = "commander.resume"
"""``ctx.extras`` -> mapping of :class:`ResumeSettings` fields (``CommanderConfig.resume``)."""

Cell = tuple[int, int, int]
Vec = tuple[float, float, float]

HANDBACK_REASONS = frozenset({"core.preempted", "core.cancelled", "core.timeout", "core.aborted", "supervisor.alarm", "supervisor.preempted"})
"""How an attempt can end without the skill deciding: the request stays open for the next attempt."""
CLOSING_REASONS = frozenset({"supervisor.loop"})
"""Cancels that close the request anyway (the loop detector: resuming would repeat the loop)."""
_IDENTITY_SKIP = frozenset({"count", "n", "tol", "budget_s", "target_pearls", "target_rods"})


@dataclass(frozen=True)
class ResumeSettings:
    """The skill-side copy of ``CommanderConfig.resume`` (same names and defaults)."""

    max_move_b: float = 16.0
    max_age_s: float = 120.0
    max_attempts: int = 8
    reverify_move_b: float = 2.0
    target_max_age_s: float = 45.0
    descent_b: float = 2.0

    @classmethod
    def from_extras(cls, extras: Mapping[str, Any] | None) -> "ResumeSettings":
        raw = (extras or {}).get(RESUME_EXTRAS_KEY)
        if not raw:
            return cls()
        names = {f.name for f in fields(cls)}
        if not isinstance(raw, Mapping):
            raw = {n: getattr(raw, n) for n in names if hasattr(raw, n)}
        return cls(**{k: v for k, v in raw.items() if k in names})


def request_key(skill: str, params: Mapping[str, Any]) -> str:
    """The identity of a request: the skill and its params minus the amount / tolerance ones (a re-issued gather asks
    for ``count - have``; a walk's goal is rounded to the block)."""
    bits = []
    for k in sorted(params):
        if k in _IDENTITY_SKIP:
            continue
        v = params[k]
        if isinstance(v, float):
            v = round(v)
        bits.append(f"{k}={v}")
    return " ".join([skill, *bits])


@dataclass
class RequestState:
    request_id: str
    skill: str
    key: str
    attempt: int = 1
    baseline: dict[str, int] = field(default_factory=dict)
    blacklist: set[Cell] = field(default_factory=set)
    targets: list[Cell] = field(default_factory=list)
    state: dict[str, Any] = field(default_factory=dict)
    interruptions: list[str] = field(default_factory=list)
    # bookkeeping (the store's freshness rule and the re-verification)
    dim: str | None = None
    pos: Vec | None = None
    igt_s: float = 0.0
    counts: dict[str, int] = field(default_factory=dict)  # counted items at the last checkpoint
    reverify: set[str] = field(default_factory=set)  # why this attempt must re-verify (empty on attempt 1)
    open: bool = True
    marks: dict[Cell, tuple[float, float | None]] = field(default_factory=dict)  # cell -> (IGT seen, feet y then)
    check: "ResumeCheck | None" = None  # what this (resumed) attempt kept and dropped (:meth:`revalidate`)

    @property
    def resumed(self) -> bool:
        return self.attempt > 1

    def checkpoint(self, pos: Any | None, igt: float, *, counts: Mapping[str, int] | None = None) -> None:
        """Where and when the request stands now (the freshness reference of the next attempt)."""
        p = _vec(pos)
        if p is not None:
            self.pos = p
        self.igt_s = float(igt)
        if counts is not None:
            self.counts = {k: int(v) for k, v in counts.items()}

    def set_baseline(self, counts: Mapping[str, int]) -> None:
        """Attempt 1: the counted items before anything was gathered (later attempts keep it)."""
        if not self.baseline:
            self.baseline = {k: int(v) for k, v in counts.items()}
        self.counts = {k: int(v) for k, v in counts.items()}

    def gained(self, counts: Mapping[str, int]) -> int:
        """What this request gained so far, from a count read now."""
        return sum(int(counts.get(k, 0)) - int(v) for k, v in self.baseline.items())

    def rebase(self, counts: Mapping[str, int]) -> int:
        """A resumed attempt reads the counted items again: if they changed since the checkpoint (crafted away,
        dropped, gathered by another action) the baseline moves by the same amount so the gain so far is kept, and
        ``inventory`` is added to :attr:`reverify`. Returns the gain so far."""
        if not self.baseline:
            self.set_baseline(counts)
            return 0
        changed = {k for k in set(self.counts) | set(counts) if int(counts.get(k, 0)) != int(self.counts.get(k, 0))}
        if changed and self.counts:
            for k in changed:
                self.baseline[k] = int(self.baseline.get(k, 0)) + int(counts.get(k, 0)) - int(self.counts.get(k, 0))
            self.reverify.add("inventory")
        self.counts = {k: int(v) for k, v in counts.items()}
        return self.gained(counts)

    def remember_scan(self, cells: list[Cell], igt: float, facing: tuple[float, float] | None = None, *, at: Any = None) -> None:
        """The last scan: when, the facing, the cells it found and where the feet were (``at``, FIX-4: its cells are
        marked as seen from there, and a resumed attempt that stands elsewhere scans in full first)."""
        a = _vec(at)
        self.state["scan"] = {"igt_s": float(igt), "facing": facing, "cells": [tuple(c) for c in cells], "at": a}
        self.mark(cells, igt, a[1] if a is not None else None)

    def mark(self, cells: Any, igt: float, feet_y: float | None = None) -> None:
        """Where ``cells`` were seen (IGT, feet level): what :meth:`revalidate` judges them by. A cell seen again is
        re-marked (a fresh sighting resets its age)."""
        for c in cells:
            t = tuple(int(v) for v in c)
            self.marks[t] = (float(igt), None if feet_y is None else float(feet_y))  # type: ignore[index]

    def mark_unmarked(self, igt: float, feet_y: float | None) -> None:
        """Targets added without a mark (a column neighbour, a test) are marked at the checkpoint: seen by then."""
        for t in self.targets:
            if tuple(t) not in self.marks:
                self.marks[tuple(t)] = (float(igt), None if feet_y is None else float(feet_y))  # type: ignore[index]

    def revalidate(self, feet: Any, igt: float, *, reach: Any = None, near: Any = None, done: Any = (), settings: "ResumeSettings | None" = None) -> "ResumeCheck":
        """A resumed attempt re-checks its saved targets (known targets and the last scan's cells) against where the
        player stands now, before any of them is probed or walked to (see the module docstring): drops the ``stale``,
        the ``above the descent`` and the ``beyond a fresh scan`` ones from :attr:`targets` and the saved scan, and
        says what it kept. ``reach(cell) -> bool``: the cell can be broken from here (the skill's reach rule; None:
        never). ``near(cell) -> bool``: the skill's own fresh scan from here would find the cell first (None: no limit).
        ``done``: cells the request already broke (never counted as saved). Attempt 1 checks nothing (an empty check)."""
        s = settings or ResumeSettings()
        if not self.resumed:
            self.check = ResumeCheck()
            return self.check
        p = _vec(feet)
        sc = self.state.get("scan") or {}
        scan_igt = float(sc.get("igt_s", self.igt_s)) if sc else self.igt_s
        cells: list[Cell] = []
        done = {tuple(c) for c in done}
        for c in [*self.targets, *(tuple(x) for x in sc.get("cells", ()))]:
            t = tuple(int(v) for v in c)
            if t not in cells and t not in self.blacklist and t not in done:
                cells.append(t)  # type: ignore[arg-type]
        dropped: dict[Cell, str] = {}
        for t in cells:
            seen_igt, seen_y = self.marks.get(t, (scan_igt, None))
            if float(igt) - seen_igt > s.target_max_age_s:
                dropped[t] = "stale"
                continue
            if p is None:
                continue
            in_reach = bool(reach(t)) if reach is not None else False
            feet_y = math.floor(p[1] + 1e-3)
            if seen_y is not None and seen_y - p[1] >= s.descent_b and t[1] > feet_y + 1 and not in_reach:
                dropped[t] = "above the descent"
                continue
            if near is not None and not near(t):
                dropped[t] = "beyond a fresh scan"
        if dropped:
            self.targets[:] = [t for t in self.targets if tuple(t) not in dropped]
            if sc:
                sc["cells"] = [tuple(c) for c in sc.get("cells", ()) if tuple(c) not in dropped]
            for t in dropped:
                self.marks.pop(t, None)
        why: dict[str, int] = {}
        for w in dropped.values():
            why[w] = why.get(w, 0) + 1
        kept = len(cells) - len(dropped)
        at = sc.get("at") if sc else None
        elsewhere = p is None or at is None or math.dist(p, tuple(at)) > s.reverify_move_b
        self.check = ResumeCheck(kept=kept, dropped=why, rescan=kept == 0 and bool(dropped), full_scan=elsewhere)
        return self.check

    def scan_cells(self) -> list[Cell]:
        """The last scan's cells that are not blacklisted: candidates to probe, never facts (see :attr:`reverify`)."""
        sc = self.state.get("scan") or {}
        return [c for c in (tuple(x) for x in sc.get("cells", ())) if c not in self.blacklist]  # type: ignore[misc]

    def known_targets(self) -> list[Cell]:
        """Known targets that are not blacklisted. Each must be re-probed (one F3 probe) before it is used."""
        return [t for t in self.targets if t not in self.blacklist]

    def summary(self) -> str:
        """What a re-issue resumes, for the model ("3 known targets, 1 blacklisted, 2 legs walked")."""
        bits = []
        k = len(set(self.known_targets()) | set(self.scan_cells()))
        if k:
            bits.append(f"{k} known target{'s' if k != 1 else ''}")
        if self.blacklist:
            bits.append(f"{len(self.blacklist)} blacklisted")
        legs = self.state.get("gather.legs")
        if legs:
            bits.append(f"{legs} legs walked")
        prog = self.state.get("progress") or {}
        if prog.get("fruitless"):
            bits.append(f"{prog['fruitless']} fruitless routes in a row")
        det = self.state.get("walk.detours")
        if det:
            bits.append(f"{len(det)} detours tried")
        return ", ".join(bits) or "from where it stopped"


@dataclass(frozen=True)
class ResumeCheck:
    """What a resumed attempt kept of its saved targets and what it dropped, by why (:meth:`RequestState.revalidate`)."""

    kept: int = 0
    dropped: dict[str, int] = field(default_factory=dict)
    rescan: bool = False  # nothing kept: the attempt scans as a new request would
    full_scan: bool = False  # the last scan was taken elsewhere (or never): this attempt's first scan is a full one
    @property
    def n_dropped(self) -> int:
        return sum(self.dropped.values())

    def text(self) -> str:
        """``2 targets kept, 3 dropped: 2 above the descent, 1 stale`` (the receipt's ``resumed (...)``)."""
        if not self.kept and not self.dropped:
            return "no saved targets"
        s = f"{self.kept} target{'s' if self.kept != 1 else ''} kept"
        if self.dropped:
            s += f", {self.n_dropped} dropped: " + ", ".join(f"{n} {w}" for w, n in sorted(self.dropped.items(), key=lambda kv: (-kv[1], kv[0])))
        if self.rescan:
            s += "; re-scanned"
        return s


def _vec(p: Any) -> Vec | None:
    if p is None:
        return None
    if hasattr(p, "x"):
        return (float(p.x), float(p.y), float(p.z))
    t = tuple(float(v) for v in p)
    return (t[0], t[1], t[2]) if len(t) >= 3 else None


class RequestStore:
    """``ctx.extras["skills.requests"]``: the open requests, by key (one per key)."""

    def __init__(self, settings: ResumeSettings | None = None) -> None:
        self.settings = settings or ResumeSettings()
        self._open: dict[str, RequestState] = {}
        self._ids = itertools.count(1)
        self.log: list[dict[str, Any]] = []  # what happened to requests (resumed / restarted / closed), newest last
        self.last_restart: dict[str, str] = {}  # key -> why the previous open request was not resumed

    def _note(self, **row: Any) -> None:
        self.log.append(row)
        del self.log[:-64]

    def fresh(self, r: RequestState, pos: Any | None, igt: float, dim: str | None) -> tuple[bool, str]:
        """(fresh, why not). See the module docstring for the rule."""
        s = self.settings
        if r.attempt >= s.max_attempts:
            return False, f"{r.attempt} attempts already"
        if dim is not None and r.dim is not None and dim != r.dim:
            return False, f"dimension {r.dim} -> {dim}"
        p = _vec(pos)
        if p is None or r.pos is None:
            return False, "position unknown"
        moved = math.dist(p, r.pos)
        if moved > s.max_move_b:
            return False, f"moved {moved:.0f} b"
        age = float(igt) - r.igt_s
        if age > s.max_age_s:
            return False, f"{age:.0f} s IGT later"
        return True, ""

    def open(self, skill: str, key: str, *, pos: Any | None, igt: float, dim: str | None) -> RequestState:
        """The request for a new attempt: the open one with this key when fresh (attempt + 1, :attr:`reverify` filled),
        otherwise a new one (the stale one is dropped; :attr:`last_restart` says why)."""
        r = self._open.get(key)
        self.last_restart.pop(key, None)
        if r is not None:
            ok, why = self.fresh(r, pos, igt, dim)
            if ok:
                r.attempt += 1
                r.reverify = set()
                p = _vec(pos)
                if p is not None and r.pos is not None and math.dist(p, r.pos) > self.settings.reverify_move_b:
                    r.reverify.add("moved")
                sc = r.state.get("scan")
                if sc and (float(igt) - float(sc.get("igt_s", 0.0)) > self.settings.max_age_s / 2.0 or "moved" in r.reverify):
                    r.reverify.add("scan")
                r.checkpoint(pos, igt)
                self._note(event="resumed", key=key, request_id=r.request_id, attempt=r.attempt, reverify=sorted(r.reverify))
                return r
            del self._open[key]
            self.last_restart[key] = why
            self._note(event="restarted", key=key, request_id=r.request_id, why=why)
        r = RequestState(request_id=f"r{next(self._ids)}", skill=skill, key=key, dim=dim, pos=_vec(pos), igt_s=float(igt))
        self._open[key] = r
        return r

    def end(self, r: RequestState, *, reason: str, handed_back: bool, pos: Any | None, igt: float) -> None:
        """An attempt ended. A hand-back keeps the request open (checkpointed, the interruption recorded); the skill's
        own decision closes it."""
        if handed_back and reason not in CLOSING_REASONS:
            r.interruptions.append(_why(reason))
            del r.interruptions[:-8]
            r.checkpoint(pos, igt)
            p = _vec(pos)
            r.mark_unmarked(igt, p[1] if p is not None else None)
            r.open = True
            self._open[r.key] = r
            self._note(event="handed_back", key=r.key, request_id=r.request_id, attempt=r.attempt, reason=reason)
            return
        self.close(r, reason)

    def close(self, r: RequestState, why: str) -> None:
        r.open = False
        if self._open.get(r.key) is r:
            del self._open[r.key]
        self._note(event="closed", key=r.key, request_id=r.request_id, attempt=r.attempt, why=why)

    def close_all(self, why: str) -> int:
        """Death, respawn, a dimension change: nothing learned before still holds."""
        n = len(self._open)
        for r in list(self._open.values()):
            self.close(r, why)
        return n

    def get(self, key: str) -> RequestState | None:
        return self._open.get(key)

    def __len__(self) -> int:
        return len(self._open)


def _why(reason: str) -> str:
    return {"core.timeout": "time slice", "core.preempted": "preempted", "core.aborted": "guard", "core.cancelled": "cancelled", "supervisor.alarm": "alarm", "supervisor.preempted": "preempted"}.get(reason, reason)


def handed_back(reason: str) -> bool:
    """Whether an attempt that ended with ``reason`` leaves its request open."""
    return reason in HANDBACK_REASONS and reason not in CLOSING_REASONS


__all__ = ["CLOSING_REASONS", "HANDBACK_REASONS", "REQUESTS_EXTRAS_KEY", "RESUME_EXTRAS_KEY", "RequestState", "ResumeCheck", "RequestStore", "ResumeSettings", "handed_back", "request_key"]
