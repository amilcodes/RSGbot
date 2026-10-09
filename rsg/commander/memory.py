"""CommanderMemory: what the Commander remembers between calls (code-owned, docs/COMMANDER.md 7).

* objective stack: the segment / run goal, the phase objective (exit gate have/need, filled
  by the packet builder), the program intent (quoted planner data);
* landmarks ``L1..L32``: verified entries mirror the CoordinateBook; model proposals and
  spot targets are unverified until the CoordinateBook commits a matching entry;
* the step log (last 8 steps, written by code only);
* the failure index ([R2]): ``(compiled skill, reason class, target cell) -> count, last
  reason, state fingerprint, largest budget tried``; a perception-UNKNOWN failure does not count against
  the plan; a retry of a step that ran out of budget is a different attempt when its budget is
  :data:`BUDGET_RETRY_FACTOR` x the largest that failed, :data:`BUDGET_RETRIES` time(s) per key
  (2026-10-08 [early-fixes]);
* the strategy slot ([R10]): one plan of record per phase, written only by an Opus call.

No other free model text is fed back: only the intent and the critic's reason, both quoted.
"""

from __future__ import annotations

import json
import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable

from .dsl import Strategy

MAX_LANDMARKS = 32
SHOWN_LANDMARKS = 12
STEP_LOG = 8


def quote(text: str, limit: int = 200) -> str:
    """JSON-quote planner / game text so it can never break out of its data line."""
    t = " ".join(str(text).split())
    if len(t) > limit:
        t = t[: limit - 3] + "..."
    return json.dumps(t, ensure_ascii=False)


CUT = " ...: "  # where clip() cut the middle of a text out (kept by a later clip)


def _head(t: str, n: int) -> str:
    """The first ``n`` characters of ``t``, ending at a word boundary when one is near."""
    c = t[:n]
    i = c.rfind(" ")
    return (c[:i] if i >= n // 2 else c).rstrip()


def _tail(t: str, n: int) -> str:
    """The last ``n`` characters of ``t``, starting at a word boundary when one is near."""
    c = t[len(t) - n :] if n < len(t) else t
    j = c.find(" ")
    return (c[j + 1 :] if 0 <= j <= n // 2 and n < len(t) else c).lstrip()


def _advice_at(t: str) -> int:
    """The index of the ':' that starts the advice: a text clipped before keeps its ' ...: ', else the first ': '
    outside brackets; -1 when there is none."""
    k = t.find(CUT)
    if k >= 0:
        return k + len(CUT) - 2
    depth = 0
    for i, ch in enumerate(t):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == ":" and depth == 0 and t[i + 1 : i + 2] == " ":
            return i
    return -1


def _clip_advice(t: str, limit: int) -> str:
    if len(t) <= limit:
        return t
    i = _advice_at(t)
    if i >= 0:
        tail = t[i + 2 :]
        if len(tail) <= limit - 24:
            return _head(t[:i], limit - len(tail) - len(CUT)) + CUT + tail
    keep = limit - 5
    a = keep * 2 // 5
    return _head(t, a) + " ... " + _tail(t, keep - a)


def clip(text: str, limit: int) -> str:
    """``text`` (whitespace folded) cut to ``limit`` characters keeping what to do next.

    Skill outcomes say what happened, then what to do after the first ': ' outside brackets ("19 frame sites tried, none
    usable (<three reasons>): goto flat ground 8-12 b from the pool on another side, then build_portal"); a safety
    note follows after ' | '. A plain cut at the end dropped exactly that advice (live S2_portal 2026-10-09 105710 and
    111915: the model never saw where to go after build_portal's no_site): the middle is cut instead."""
    t = " ".join(str(text).split())
    if len(t) <= limit:
        return t
    main, sep, extra = t.partition(" | ")
    if sep:
        room = max(limit * 2 // 3, limit - len(sep) - len(extra))
        t = _clip_advice(main, room) + sep + extra
        return t if len(t) <= limit else t[: limit - 3] + "..."
    return _clip_advice(t, limit)


@dataclass
class Landmark:
    lid: str
    name: str
    kind: str
    x: float
    y: float | None
    z: float
    dimension: str | None
    radius: float = 0.0
    verified: bool = False
    source: str = "proposal"  # coordinate_book | proposal | spot | pixel_estimate
    created_igt_s: float = 0.0
    entry_id: str | None = None

    def line(self, here: tuple[float, float] | None, now_s: float) -> str:
        y = "?" if self.y is None else f"{self.y:.0f}"
        dist = ""
        if here is not None:
            dist = f" {math.hypot(self.x - here[0], self.z - here[1]):.0f}b away"
        v = "verified" if self.verified else f"unverified r{self.radius:.0f}"
        return f"{self.lid} {self.kind} {quote(self.name, 40)} ({self.x:.0f}, {y}, {self.z:.0f}) {self.dimension or '?'} {v}{dist} age {max(0.0, now_s - self.created_igt_s):.0f}s"


@dataclass
class Spot:
    sid: str  # t0..
    cls: str
    yaw: float | None
    pitch: float | None
    distance: float | None
    confidence: float
    igt_s: float


@dataclass
class StepRecord:
    program: int
    index: int
    op: str
    args: str
    outcome: str  # VERIFIED / FAILED / SKIPPED / CANCELLED ...
    reason: str = ""
    igt_used_s: float = 0.0
    verify: str = ""
    note: str = ""
    receipt: str = ""  # R1 coded result (commander.coded_results only; empty otherwise)

    def line(self) -> str:
        bits = [f"P{self.program}.{self.index + 1} {self.op} {self.args}".strip(), f"-> {self.outcome}"]
        if self.reason:
            bits.append(f"({self.reason})")
        bits.append(f"[{self.igt_used_s:.0f}s]")
        if self.verify:
            bits.append(f"verify: {self.verify}")
        if self.note:
            bits.append(f"note: {quote(self.note, 120)}")
        if self.receipt:
            bits.append(f"receipt: {self.receipt[:240]}")
        return " ".join(bits)


@dataclass
class FailureEntry:
    count: int = 0
    perception: int = 0  # failures from unreadable perception (not counted against the plan)
    last_reason: str = ""
    fingerprint: tuple[Any, ...] = ()
    last_igt_s: float = 0.0
    budget_ticks: int = 0  # the largest step budget that failed under this key (0: not recorded)
    pos: tuple[float, float] | None = None  # (x, z) where the last failed call started (REPLAN_SKILLS: a move is a change)


def reason_class(reason: str | None, *, guard: str | None = None, verify: str | None = None) -> str:
    """``overworld.no_tool`` -> ``no_tool``; guard trips -> ``guard:<kind>``; verify fails -> ``verify:<kind>``."""
    if guard:
        return f"guard:{guard}"
    if verify:
        return "perception" if verify == "unknown" else f"verify:{verify}"
    r = (reason or "unknown").strip()
    if r.endswith("perception_unknown") or r.endswith("f3_unreadable") or r == "verify.unknown":
        return "perception"
    return r.split(".", 1)[1] if "." in r else r


FailureKey = tuple[str, str, str]

BUDGET_CLASSES = frozenset({"timeout", "budget"})
"""Reason classes that mean the step ran out of its IGT budget (``core.timeout``; the Commander's / Direct's
``budget`` when the step budget is spent before a later call). More budget is a real change for these only."""

BUDGET_RETRY_FACTOR = 1.5
"""A retry after a budget failure is a different attempt when its budget is at least this many times the largest
budget that failed: 20 s -> 30 s or 60 s -> 90 s passes, 60 s -> 61 s does not."""

BUDGET_RETRIES = 1
"""How many retries past the failure limit a larger budget may unlock on one failure key (unchanged state). The
escalation alone was not a bound (review 2026-10-08 [early-fixes]): 1.5x steps within gather's 300 s cap allowed 8
attempts / 663 s IGT at the same target (20, 20, 30, 45, 67.5, 101, 152, 228 s), and the outer protections (the
planners' ``count >= 3`` coded takeover, the supervisor's same-call loop cool-down) are enforced in guarded control
only: in advisory control they are advisories. So after two budget failures the model gets one real retry with more
budget, in either control mode; then the key is refused until the state changes."""

REPLAN_SKILLS: dict[str, tuple[str, str]] = {
    "portal.prepare_pool": ("build_portal", "it plans again from where you stand and resumes a recorded frame: do what its last reason names (stand on another side of the pool, clear the blocks or water it names), then build_portal again at the same pool; never leave a known 10+ source pool for another"),
    "portal.cast": ("build_portal", "build_portal again resumes the recorded frame (do first what its last reason names)"),
    "portal.find_lava": ("find_lava", "it reads again from where you stand: re-issue it from a new spot (10+ blocks on, or higher up) or follow the cue its last reason names"),
}
"""Skills that plan again from what they read where they start (the pool, its banks, the frame sites) and resume what
they recorded (a frame): skill -> (the action the model issues, what to do next). Their next try is not the failed one
repeated, so a failure is listed as a RETRY line saying how to go on, not as an AVOID line (live S2_portal 2026-10-09
105710: 'AVOID portal.prepare_pool at -: no_site x1' after one build_portal at the only known pool; the model left
the pool "because build_portal is on the AVOID list"), and a retry started :data:`MOVED_B` blocks from where the
failed one started is a change of state for the 'nothing relevant changed' check (111915: build_portal from the
pool's other side, 11 b away, was flagged 'nothing relevant changed')."""

MOVED_B = 4.0
"""Blocks between the start of a failed :data:`REPLAN_SKILLS` call and the start of its retry that make the retry a
different attempt (it reads the pool and ranks the frame sites from where it starts)."""

MOVED_RETRIES = 2
"""How many retries past the failure limit a start :data:`MOVED_B` blocks away may unlock on one failure key (two more
sides of the pool); then the key is flagged again until the state changes, as for :data:`BUDGET_RETRIES`."""

OK_RESULTS = frozenset({"OK", "VERIFIED", "ALREADY", "UNVERIFIED"})
NEUTRAL_RESULTS = frozenset({"DROPPED", "SKIPPED", "CANCELLED", "YIELDED"})  # YIELDED: advisory control handed back (docs/ADVISORY_CONTROL.md)


@dataclass
class SkillRecord:
    """How one action (DSL op or Direct primitive) fared this attempt (the NEXT block's skill record)."""

    ok: int = 0
    failed: int = 0
    last_reason: str = ""


@dataclass
class CommanderMemory:
    goal: str = ""
    intents: deque[tuple[int, str, str]] = field(default_factory=lambda: deque(maxlen=6))  # (program, intent, outcome)
    landmarks: dict[str, Landmark] = field(default_factory=dict)
    spots: dict[str, Spot] = field(default_factory=dict)
    steps: deque[StepRecord] = field(default_factory=lambda: deque(maxlen=STEP_LOG))
    failures: dict[FailureKey, FailureEntry] = field(default_factory=dict)
    strategy: dict[str, Strategy] = field(default_factory=dict)  # phase -> plan of record
    critic_notes: deque[str] = field(default_factory=lambda: deque(maxlen=3))
    skills: dict[str, SkillRecord] = field(default_factory=dict)  # action -> ok / failed this attempt
    _next_lid: int = 1
    _by_entry: dict[str, str] = field(default_factory=dict)

    # -- landmarks -----------------------------------------------------------------------------------------
    def _new_lid(self) -> str | None:
        if len(self.landmarks) >= MAX_LANDMARKS:
            # drop the oldest unverified entry to make room, else the oldest code-observed one (the progression
            # context's auto-landmarks: up to 3 per kind x 9 kinds, all verified) so they never lock out a
            # CoordinateBook mirror; CoordinateBook entries are never dropped
            old = sorted((l for l in self.landmarks.values() if not l.verified), key=lambda l: l.created_igt_s)
            if not old:
                old = sorted((l for l in self.landmarks.values() if l.source == "auto"), key=lambda l: l.created_igt_s)
            if not old:
                return None
            self.remove_landmark(old[0].lid)
        lid = f"L{self._next_lid}"
        self._next_lid += 1
        return lid

    def add_landmark(self, name: str, kind: str, x: float, y: float | None, z: float, dimension: str | None, *, radius: float = 0.0, verified: bool = False, source: str = "proposal", igt_s: float = 0.0, entry_id: str | None = None) -> Landmark | None:
        lid = self._new_lid()
        if lid is None:
            return None
        lm = Landmark(lid, name[:40], kind[:24], float(x), None if y is None else float(y), float(z), dimension, radius, verified, source, igt_s, entry_id)
        self.landmarks[lid] = lm
        if entry_id is not None:
            self._by_entry[entry_id] = lid
        return lm

    def sync_coords(self, entries: Iterable[Any], igt_s: float) -> list[str]:
        """Mirror CoordinateBook entries (verified landmarks); promote matching proposals. Returns new ids."""
        new: list[str] = []
        for e in entries:
            eid = getattr(e, "entry_id", None)
            if eid is None or eid in self._by_entry:
                continue
            status = getattr(getattr(e, "status", None), "value", str(getattr(e, "status", "")))
            if status in ("retired", "rejected"):
                continue
            kind = getattr(getattr(e, "kind", None), "value", str(getattr(e, "kind", "place")))
            pos = getattr(e, "pos", None)
            if pos is None:
                continue
            dim = getattr(getattr(e, "dimension", None), "value", None)
            match = next(
                (l for l in self.landmarks.values() if not l.verified and l.dimension in (dim, None) and math.hypot(l.x - pos.x, l.z - pos.z) <= max(8.0, l.radius)),
                None,
            )
            if match is not None:
                match.verified, match.source, match.entry_id = True, "coordinate_book", eid
                match.x, match.y, match.z, match.kind = pos.x, pos.y, pos.z, kind
                self._by_entry[eid] = match.lid
                continue
            lm = self.add_landmark(kind, kind, pos.x, pos.y, pos.z, dim, verified=True, source="coordinate_book", igt_s=igt_s, entry_id=eid)
            if lm is not None:
                new.append(lm.lid)
        return new

    def landmark(self, lid: str) -> Landmark | None:
        return self.landmarks.get(lid)

    def upsert_landmark(self, kind: str, x: float, y: float | None, z: float, dimension: str | None, *, verified: bool, igt_s: float, radius: float = 0.0, source: str = "auto", merge_blocks: float = 3.0, per_kind: int = 3) -> Landmark | None:
        """A code-observed landmark (a station the agent placed, a resource it saw): refresh a same-kind
        entry within ``merge_blocks`` (an exact F3 reading replaces an estimate), else add one, keeping
        at most ``per_kind`` code-observed entries of a kind (the oldest goes)."""
        near = [l for l in self.landmarks.values() if l.kind == kind and l.dimension in (dimension, None) and math.hypot(l.x - x, l.z - z) <= max(merge_blocks, l.radius) and (y is None or l.y is None or abs(l.y - y) <= max(merge_blocks, l.radius))]
        if near:
            lm = min(near, key=lambda l: math.hypot(l.x - x, l.z - z))
            if (verified and not lm.verified) or (verified == lm.verified and lm.source == source):
                lm.x, lm.y, lm.z, lm.radius = float(x), None if y is None else float(y), float(z), radius
                lm.verified = lm.verified or verified
            return lm
        mine = sorted((l for l in self.landmarks.values() if l.kind == kind and l.source == source), key=lambda l: l.created_igt_s)
        while len(mine) >= per_kind:
            self.remove_landmark(mine.pop(0).lid)
        return self.add_landmark(kind, kind, x, y, z, dimension, radius=radius, verified=verified, source=source, igt_s=igt_s)

    def remove_landmark(self, lid: str) -> None:
        lm = self.landmarks.pop(lid, None)
        if lm is not None and lm.entry_id is not None:
            self._by_entry.pop(lm.entry_id, None)

    # -- the skill record ----------------------------------------------------------------------------------------
    def note_skill(self, name: str, result: str, reason: str = "") -> None:
        """Count one action result (OK / VERIFIED / ALREADY / UNVERIFIED are successes; DROPPED / SKIPPED /
        CANCELLED are neutral, and so is a failure the supervisor or a replan caused, reason ``interrupted (...)``:
        not the action's fault; anything else failed)."""
        if not name or result in NEUTRAL_RESULTS or (result not in OK_RESULTS and reason.startswith("interrupted")):
            return
        r = self.skills.setdefault(name, SkillRecord())
        if result in OK_RESULTS:
            r.ok += 1
        else:
            r.failed += 1
            r.last_reason = (reason or result)[:80]

    def landmark_lines(self, here: tuple[float, float] | None, now_s: float, phase_kinds: Iterable[str] = ()) -> list[str]:
        kinds = set(phase_kinds)

        def key(l: Landmark) -> tuple[int, float]:
            d = math.hypot(l.x - here[0], l.z - here[1]) if here is not None else 0.0
            return (0 if l.kind in kinds or l.verified else 1, d)

        ls = sorted(self.landmarks.values(), key=key)[:SHOWN_LANDMARKS]
        return [l.line(here, now_s) for l in ls] or ["none"]

    # -- the step log and failures --------------------------------------------------------------------------
    def log_step(self, rec: StepRecord) -> None:
        self.steps.append(rec)

    def note_failure(self, key: FailureKey, reason: str, fingerprint: tuple[Any, ...], igt_s: float, *, budget_ticks: int | None = None, pos: tuple[float, float] | None = None) -> FailureEntry:
        """Count one failure of ``key``; ``budget_ticks`` is the failed step's budget (kept as the largest tried); ``pos``
        the (x, z) where the failed call started."""
        e = self.failures.setdefault(key, FailureEntry())
        if key[1] == "perception":
            e.perception += 1
        else:
            e.count += 1
        e.last_reason, e.fingerprint, e.last_igt_s = clip(reason, 160), fingerprint, igt_s
        if budget_ticks:
            e.budget_ticks = max(e.budget_ticks, int(budget_ticks))
        if pos is not None:
            e.pos = (float(pos[0]), float(pos[1]))
        return e

    def blocked(self, key: FailureKey, fingerprint: tuple[Any, ...], limit: int = 2, *, budget_ticks: int | None = None, pos: tuple[float, float] | None = None) -> tuple[FailureKey, FailureEntry] | None:
        """The ``(key, entry)`` of a failure that blocks a retry: ``key`` failed ``limit`` times and the cause has not
        changed. The cause changed when the state fingerprint differs, or, for a budget failure
        (:data:`BUDGET_CLASSES`), when the retry's ``budget_ticks`` is at least :data:`BUDGET_RETRY_FACTOR` x the
        largest budget that failed and fewer than ``limit`` + :data:`BUDGET_RETRIES` attempts failed. More budget does
        not unblock any other failure class. For :data:`REPLAN_SKILLS` a retry starting at ``pos`` (x, z) at least
        :data:`MOVED_B` blocks from where the failed call started is a change too (:data:`MOVED_RETRIES` times)."""
        for k, e in self.failures.items():
            if k[0] == key[0] and k[2] == key[2] and k[1] != "perception" and e.count >= limit and e.fingerprint == fingerprint:
                if budget_retry_left(k, e, limit) and budget_ticks and budget_ticks >= escalated_budget(e.budget_ticks):
                    continue
                if moved_retry_left(k, e, limit) and pos is not None and e.pos is not None and math.hypot(pos[0] - e.pos[0], pos[1] - e.pos[1]) >= MOVED_B:
                    continue
                return k, e
        return None

    def avoid_lines(self, limit: int = 6) -> list[str]:
        """AVOID lines for the failure index; a :data:`REPLAN_SKILLS` failure is a RETRY line that says how to go on."""
        rows = sorted(((k, e) for k, e in self.failures.items() if e.count > 0), key=lambda t: -t[1].last_igt_s)[:limit]
        out = []
        for k, e in rows:
            rp = REPLAN_SKILLS.get(k[0])
            if rp is None:
                out.append(f"AVOID {k[0]} at {k[2]}: {k[1]} x{e.count} (last: {quote(e.last_reason, 80)})")
            else:
                out.append(f"RETRY {rp[0]} after {k[1]} x{e.count}: {rp[1]} (last: {quote(clip(e.last_reason, 150), 160)})")
        return out

    # -- intents -------------------------------------------------------------------------------------------
    def note_intent(self, program: int, intent: str) -> None:
        self.intents.append((program, intent, "running"))

    def close_intent(self, program: int, outcome: str) -> None:
        for i, (p, it, _o) in enumerate(self.intents):
            if p == program:
                self.intents[i] = (p, it, outcome)

    def last_intents(self, n: int = 3) -> list[str]:
        return [f"P{p}: {quote(it)} -> {o}" for p, it, o in list(self.intents)[-n:]]


def budget_retry_left(key: FailureKey, e: FailureEntry, limit: int = 2) -> bool:
    """A larger budget may still unlock ``key``: a budget failure with its budget recorded and fewer than ``limit`` +
    :data:`BUDGET_RETRIES` failures."""
    return key[1] in BUDGET_CLASSES and bool(e.budget_ticks) and e.count < limit + BUDGET_RETRIES


def moved_retry_left(key: FailureKey, e: FailureEntry, limit: int = 2) -> bool:
    """A start elsewhere may still unlock ``key``: a :data:`REPLAN_SKILLS` failure with fewer than ``limit`` +
    :data:`MOVED_RETRIES` failures."""
    return key[0] in REPLAN_SKILLS and e.count < limit + MOVED_RETRIES


def escalated_budget(ticks: int) -> int:
    """The smallest budget (ticks) that counts as a different attempt after a budget failure at ``ticks``."""
    return int(math.ceil(ticks * BUDGET_RETRY_FACTOR))


def fingerprint(view: Any, trust_suspects: Iterable[str] = ()) -> tuple[Any, ...]:
    """State the 'cause changed' check compares: tools held, dimension, time-of-day bucket, suspect fields."""
    from .dsl import ITEM_GROUPS

    tools: list[str] = []
    try:
        inv = view.inventory
        if inv.known:
            for item in (*ITEM_GROUPS["#pickaxes"], *ITEM_GROUPS["#axes"], "minecraft:flint_and_steel", "minecraft:bucket", "minecraft:water_bucket", "minecraft:lava_bucket"):
                c = inv.count(item)
                if c:
                    tools.append(item.removeprefix("minecraft:"))
    except Exception:  # noqa: BLE001
        pass
    dim = None
    try:
        d = view.dimension.value_or_none()
        dim = getattr(d, "value", None)
    except Exception:  # noqa: BLE001
        pass
    tod = None
    t = getattr(getattr(view, "clock", None), "day_time_ticks", None)
    if t is not None:
        t %= 24000
        tod = "day" if t < 12000 else "dusk" if t < 13800 else "night" if t < 22300 else "dawn"
    return (tuple(sorted(tools)), dim, tod, tuple(sorted(trust_suspects)))


__all__ = ["BUDGET_CLASSES", "BUDGET_RETRIES", "BUDGET_RETRY_FACTOR", "MOVED_B", "MOVED_RETRIES", "REPLAN_SKILLS", "budget_retry_left", "moved_retry_left", "CommanderMemory", "FailureEntry", "FailureKey", "Landmark", "SkillRecord", "Spot", "StepRecord", "clip", "escalated_budget", "fingerprint", "quote", "reason_class"]
