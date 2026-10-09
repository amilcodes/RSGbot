"""R1: one coded result shape (a *receipt*) for every skill exit (docs/STUDY_EARLY_GAME.md sections 3 and 10.1).

A receipt is ``status`` (succeeded | partial | failed | cancelled | yielded) + ``[CODE]`` + measured numbers + one
suggested fix + short evidence + ``unconfirmed`` marks + ``owes`` (what completion still needs). Skills fill the
per-call :class:`ReceiptBuilder` (``run.receipt``, None when no study flag is on) while they work; the run base hands
the built receipt to the :class:`ReceiptSink` (``ctx.extras["skills.receipts"]``) under the ``Outcome``'s ``call_id``,
from the skill's cancellation path too, so a sliced or preempted call still reports its progress. The planner takes
it, reconciles it with the authoritative ``Outcome`` (:meth:`Receipt.reconcile`) and shows :meth:`Receipt.text`.

The frozen core is not edited: the ``Outcome`` keeps its fields; numbers travel only here. This module imports
nothing from ``rsg.commander`` (skills never do). F1 reads receipts only as JSON rows (:meth:`Receipt.row`).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Iterable, Literal, Mapping

from rsg.core.outcome import Outcome, OutcomeStatus

ReceiptStatus = Literal["succeeded", "partial", "failed", "cancelled", "yielded"]
STATUSES: tuple[str, ...] = ("succeeded", "partial", "failed", "cancelled", "yielded")
RECEIPTS_EXTRAS_KEY = "skills.receipts"
"""``ctx.extras`` -> :class:`ReceiptSink` (installed by the Commander wiring when a study flag is on)."""
STUDY_FLAGS_EXTRAS_KEY = "commander.study_flags"
"""``ctx.extras`` -> frozenset of the study flag names that are on (absent: everything off)."""
ROW_KIND = "receipt"
ROW_VERSION = 1
MAX_EVIDENCE = 6
EVIDENCE_CHARS = 120
FIX_CHARS = 160

_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_CODES: dict[str, tuple[str, str, str]] = {}  # CODE -> (namespace, description, default fix)

_CORE_CODES = {
    "core.ok": "OK",
    "core.timeout": "TIMEOUT",
    "core.preempted": "PREEMPTED",
    "core.cancelled": "CANCELLED",
    "core.aborted": "GUARD_TRIPPED",
    "core.evidence_missing": "UNCONFIRMED",
    "core.partial_progress": "PARTIAL_PROGRESS",
    "core.no_progress": "NO_PROGRESS",
}


def register_receipt_codes(namespace: str, codes: Mapping[str, tuple[str, str]]) -> None:
    """``{CODE: (description, default fix)}``; CODE is UPPER_SNAKE and unique across namespaces. Registering the same
    code again from the same namespace is a no-op (idempotent imports); from another namespace it is an error."""
    for code, (desc, fix) in codes.items():
        if not _CODE_RE.match(code):
            raise ValueError(f"receipt code {code!r} is not UPPER_SNAKE")
        old = _CODES.get(code)
        if old is not None and old[0] != namespace:
            raise ValueError(f"receipt code {code} already registered by {old[0]}")
        _CODES[code] = (namespace, desc, fix[:FIX_CHARS])


def receipt_codes() -> dict[str, tuple[str, str, str]]:
    return dict(_CODES)


def default_fix(code: str) -> str:
    c = _CODES.get(code)
    return c[2] if c is not None else ""


def code_for(reason: str) -> str:
    """Default CODE for a reason: the core ones by table (``core.timeout`` -> ``TIMEOUT``, ``core.aborted`` ->
    ``GUARD_TRIPPED``), otherwise the reason's last part in upper case (``overworld.no_source`` -> ``NO_SOURCE``)."""
    if reason in _CORE_CODES:
        return _CORE_CODES[reason]
    tail = (reason or "unknown").rsplit(".", 1)[-1]
    code = re.sub(r"[^A-Za-z0-9]+", "_", tail).strip("_").upper() or "UNKNOWN"
    return code if code[0].isalpha() else "C_" + code


register_receipt_codes(
    "core",
    {
        "OK": ("completed as intended", ""),
        "TIMEOUT": ("the call's tick budget ran out (an infrastructure limit)", "re-issue with a larger budget_s if progress was being made"),
        "PREEMPTED": ("a higher-priority owner took the body", "re-issue the same action when the interruption is over"),
        "CANCELLED": ("cancelled by the supervisor or operator", "re-issue it if it is still the right action"),
        "GUARD_TRIPPED": ("a guard of the call held", "change the approach the guard objected to"),
        "UNCONFIRMED": ("perception could not confirm the result", "re-read the inventory / F3 before relying on it"),
        "PARTIAL_PROGRESS": ("some but not all of the target was achieved", "re-issue for the rest, or change the source"),
        "NO_PROGRESS": ("no measurable progress within the skill's own window", "change the target or the place"),
        "TIME_SLICE": ("the action used its time slice and handed control back with its progress", "re-issue the same action to continue"),
        "HANDED_BACK": ("the action handed control back (an advisory or an interrupt)", "read the advisory, then re-issue or change course"),
    },
)


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else f"{v:.1f}"


def _short_item(item: str) -> str:
    return item.split(":", 1)[-1]


@dataclass(frozen=True)
class Measure:
    name: str  # dotted: gained.oak_log, broken.target, broken.soft, routes, routes.fruitless, blacklisted, drops.*, legs,
    # crafted.<item>, smelted.<item>, staircase.steps, staircase.depth, staircase.feet_y, broken.staircase
    value: float
    unit: str = ""
    confirmed: bool = True  # False: our perception has not confirmed it yet


@dataclass(frozen=True)
class Route:
    goal: tuple[float, float, float]
    start_d: float
    end_d: float
    ok: bool
    why: str = ""


@dataclass(frozen=True)
class Receipt:
    call_id: str
    skill: str
    status: ReceiptStatus
    code: str
    reason: str
    measures: tuple[Measure, ...] = ()
    fix: str = ""
    evidence: tuple[str, ...] = ()
    unconfirmed: tuple[str, ...] = ()
    owes: str = ""
    routes: tuple[Route, ...] = ()
    request_id: str | None = None
    attempt: int = 1
    interruptions: tuple[str, ...] = ()
    stuck: tuple[str, ...] = ()
    igt_s: float | None = None
    resume: str = ""  # R2: what a re-issue resumes ("3 known targets, 1 blacklisted"); set by the run base / planner
    resumed: str = ""  # R2: how this resumed attempt started ("2 targets kept, 3 dropped: 3 above the descent")

    def measure(self, name: str) -> Measure | None:
        for m in self.measures:
            if m.name == name:
                return m
        return None

    def value(self, name: str, default: float = 0.0) -> float:
        m = self.measure(name)
        return m.value if m is not None else default

    # -- rendering -----------------------------------------------------------------------------------------------
    def _measure_bits(self) -> list[str]:
        bits: list[str] = []
        used: set[str] = set()
        for prefix, word in (("crafted.", "crafted"), ("smelted.", "smelted"), ("gained.", "gained")):
            group = [m for m in self.measures if m.name.startswith(prefix)]
            if group:
                parts = [f"{_short_item(m.name[len(prefix):])} {_num(m.value)}" + ("" if m.confirmed else " (unconfirmed)") for m in group]
                bits.append(f"{word} " + ", ".join(parts))
                used |= {m.name for m in group}
        st = self._staircase_bit()
        if st:
            bits.append(st)
            used |= {m.name for m in self.measures if m.name.startswith("staircase.")} | {"broken.staircase"}
        bt, bs = self.measure("broken.target"), self.measure("broken.soft")
        rt, rf = self.measure("routes"), self.measure("routes.fruitless")
        # a gathering loop's counters, all zero, beside work another way explains (a staircase dug, items crafted):
        # "broke 0 target; routes 0" would read as nothing done (eval 2026-10-08: 6-8 items gained that way)
        idle = all(m is None or not m.value for m in (bt, bs, rt, rf))
        other = any(m.name.startswith(("staircase.", "crafted.", "smelted.")) and m.value for m in self.measures)
        if idle and other:
            used |= {"broken.target", "broken.soft", "routes", "routes.fruitless"}
        if (bt is not None or bs is not None) and "broken.target" not in used:
            s = f"broke {_num(bt.value if bt else 0)} target"
            if bs is not None and bs.value:
                s += f" + {_num(bs.value)} soft"
            bits.append(s)
            used |= {"broken.target", "broken.soft"}
        if rt is not None and "routes" not in used:
            bits.append(f"routes {_num(rt.value)}" + (f" ({_num(rf.value)} fruitless)" if rf is not None and rf.value else ""))
            used |= {"routes", "routes.fruitless"}
        drops = [m for m in self.measures if m.name.startswith("drops.")]
        if drops:
            bits.append("drops " + ", ".join(f"{_num(m.value)} {m.name[6:]}" for m in drops))
            used |= {m.name for m in drops}
        for m in self.measures:
            if m.name in used:
                continue
            bits.append(f"{m.name.replace('.', ' ')} {_num(m.value)}{(' ' + m.unit) if m.unit and m.unit not in ('items', 'blocks', 'routes') else ''}" + ("" if m.confirmed else " (unconfirmed)"))
        return bits

    def _staircase_bit(self) -> str:
        """``staircase 4 steps, 4b down to y 65, broke 9``: a dug staircase (the stone gather's dig, overworld.staircase_down)."""
        steps, depth, feet, broke = (self.measure(n) for n in ("staircase.steps", "staircase.depth", "staircase.feet_y", "broken.staircase"))
        if steps is None and depth is None and broke is None:
            return ""
        s = f"staircase {_num(steps.value if steps else 0)} steps"
        if depth is not None:
            s += f", {_num(depth.value)}b down" + (f" to y {_num(feet.value)}" if feet is not None else "")
        if broke is not None:
            s += f", broke {_num(broke.value)}"
        return s

    def text(self, width: int = 320) -> str:
        """The one rendering the model sees: ``[CODE] status: numbers; fix: ...; owes ...`` (cut to ``width``)."""
        bits = self._measure_bits()
        extra = [u for u in self.unconfirmed if not any(m.name == u for m in self.measures)]
        if extra:
            bits.append("unconfirmed: " + ", ".join(extra[:3]))
        if self.request_id is not None and (self.attempt > 1 or self.resume):
            s = f"attempt {self.attempt} of request {self.request_id}"
            if self.resumed:
                s += f", resumed ({self.resumed})"
            if self.resume:
                s += f" (resumes: {self.resume})"
            bits.append(s)
        if self.stuck:
            bits.append("stuck " + ", ".join(self.stuck[:3]))
        if self.fix:
            bits.append(f"fix: {self.fix}")
        if self.owes:
            bits.append(f"owes {self.owes}")
        body = "; ".join(bits) if bits else (self.reason if self.reason and self.code != "OK" else "")
        out = f"[{self.code}] {self.status}" + (f": {body}" if body else "")
        return out if len(out) <= width else out[: max(0, width - 3)] + "..."

    # -- JSON row (commander.jsonl; F1 parses this, never imports this module) ------------------------------------
    def row(self) -> dict[str, Any]:
        d = asdict(self)
        out: dict[str, Any] = {"kind": ROW_KIND, "v": ROW_VERSION}
        for k, v in d.items():
            if k == "measures":
                out[k] = [dict(m) for m in v]
            elif k == "routes":
                out[k] = [{**r, "goal": list(r["goal"])} for r in v]
            elif isinstance(v, tuple):
                out[k] = list(v)
            else:
                out[k] = v
        return out

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Receipt":
        if row.get("kind") != ROW_KIND:
            raise ValueError("not a receipt row")
        return cls(
            call_id=str(row["call_id"]),
            skill=str(row["skill"]),
            status=row["status"],
            code=str(row["code"]),
            reason=str(row.get("reason", "")),
            measures=tuple(Measure(str(m["name"]), float(m["value"]), str(m.get("unit", "")), bool(m.get("confirmed", True))) for m in row.get("measures", ())),
            fix=str(row.get("fix", "")),
            evidence=tuple(row.get("evidence", ())),
            unconfirmed=tuple(row.get("unconfirmed", ())),
            owes=str(row.get("owes", "")),
            routes=tuple(Route(tuple(r["goal"]), float(r["start_d"]), float(r["end_d"]), bool(r["ok"]), str(r.get("why", ""))) for r in row.get("routes", ())),  # type: ignore[arg-type]
            request_id=row.get("request_id"),
            attempt=int(row.get("attempt", 1)),
            interruptions=tuple(row.get("interruptions", ())),
            stuck=tuple(row.get("stuck", ())),
            igt_s=row.get("igt_s"),
            resume=str(row.get("resume", "")),
            resumed=str(row.get("resumed", "")),
        )

    # -- from / against an Outcome ----------------------------------------------------------------------------------
    @classmethod
    def from_outcome(cls, outcome: Outcome, *, status: ReceiptStatus | None = None) -> "Receipt":
        """A receipt for a skill that built none: status and code from the outcome, no measures."""
        st = status or status_of(outcome, gained=False)
        code = code_for(outcome.reason)
        unconf = ("result",) if outcome.status is OutcomeStatus.UNVERIFIED else ()
        return cls(call_id=outcome.call_id, skill=outcome.skill, status=st, code=code, reason=outcome.reason, fix=default_fix(code), unconfirmed=unconf, igt_s=_igt(outcome))

    def reconcile(self, outcome: Outcome) -> "Receipt":
        """The planner's view: status and reason from the authoritative ``Outcome`` (the override path of
        ``run_skill_call`` decides them after the skill was cancelled); the skill's own code stays when the reasons
        agree, otherwise the outcome's code (and its default fix when the skill gave none)."""
        gained = any(m.name.startswith("gained.") and m.confirmed and m.value > 0 for m in self.measures)
        st = status_of(outcome, gained=gained)
        if outcome.reason == self.reason:
            code, fix = self.code, self.fix
        else:
            code = code_for(outcome.reason)
            fix = default_fix(code) or self.fix
        unconf = self.unconfirmed + (("result",) if outcome.status is OutcomeStatus.UNVERIFIED and "result" not in self.unconfirmed else ())
        return replace(self, status=st, code=code, reason=outcome.reason, fix=fix, unconfirmed=unconf, igt_s=_igt(outcome) if _igt(outcome) is not None else self.igt_s)

    def with_status(self, status: ReceiptStatus, *, code: str | None = None, fix: str | None = None) -> "Receipt":
        """The planner's re-labelling (``yielded`` is set only there)."""
        c = code or self.code
        return replace(self, status=status, code=c, fix=fix if fix is not None else (default_fix(c) if code else self.fix))


def _igt(outcome: Outcome) -> float | None:
    return round(outcome.ticks_used / 20.0, 2) if outcome.ticks_used is not None else None


def status_of(outcome: Outcome, *, gained: bool) -> ReceiptStatus:
    """SUCCEEDED -> succeeded; PARTIAL -> partial; FAILED -> failed; CANCELLED -> cancelled; UNVERIFIED -> partial
    when any confirmed gain else failed; UNAVAILABLE -> failed. ``yielded`` comes only from the planner."""
    s = outcome.status
    if s is OutcomeStatus.SUCCEEDED:
        return "succeeded"
    if s is OutcomeStatus.PARTIAL:
        return "partial"
    if s is OutcomeStatus.CANCELLED:
        return "cancelled"
    if s is OutcomeStatus.UNVERIFIED:
        return "partial" if gained else "failed"
    return "failed"


@dataclass
class ReceiptBuilder:
    """``run.receipt``: what a skill measured while it worked. Skills never build a :class:`Receipt` themselves."""

    call_id: str
    skill: str
    measures: dict[str, Measure] = field(default_factory=dict)
    routes: list[Route] = field(default_factory=list)
    evidence_: list[str] = field(default_factory=list)
    unconfirmed_: list[str] = field(default_factory=list)
    stuck_: list[str] = field(default_factory=list)
    exit_code: str | None = None
    exit_fix: str = ""
    exit_owes: str = ""
    request_id: str | None = None
    attempt: int = 1
    interruptions: tuple[str, ...] = ()
    resume: str = ""
    resumed: str = ""
    scope_: tuple[str, ...] = ()
    gain_base: dict[str, float] = field(default_factory=dict)

    def scope(self, *prefixes: str) -> None:
        """Keep only the measures named by ``prefixes`` (``"gained."``, ``"crafted."``, ``"broken.staircase"``) in the
        built receipt: a skill that runs another skill's loop (craft_kit's gathers) reports its own measures, not that
        loop's counters (eval 2026-10-08: craft_kit said "broke 0 target; routes 0"). Empty: keep everything."""
        self.scope_ = tuple(prefixes)

    def carry_gains(self) -> None:
        """A gathering loop ended inside a longer skill: its gains so far become the base the next loop's
        :meth:`gained` adds to (each loop reports its own gain since its start; the skill's receipt sums them)."""
        for name, m in self.measures.items():
            if name.startswith("gained."):
                self.gain_base[name] = m.value

    def count(self, name: str, delta: float = 1, unit: str = "") -> None:
        m = self.measures.get(name)
        self.measures[name] = Measure(name, (m.value if m else 0.0) + delta, unit or (m.unit if m else ""), m.confirmed if m else True)

    def set(self, name: str, value: float, unit: str = "", *, confirmed: bool = True) -> None:
        self.measures[name] = Measure(name, float(value), unit, confirmed)
        if confirmed and name in self.unconfirmed_:
            self.unconfirmed_.remove(name)
        elif not confirmed and name not in self.unconfirmed_:
            self.unconfirmed_.append(name)

    def gained(self, item: str, n: int, *, confirmed: bool) -> None:
        name = f"gained.{_short_item(item)}"
        self.set(name, self.gain_base.get(name, 0.0) + n, "items", confirmed=confirmed)

    def route(self, goal: Iterable[float], start_d: float, end_d: float, ok: bool, why: str = "") -> None:
        g = tuple(float(v) for v in goal)
        self.routes.append(Route((g[0], g[1], g[2]), round(float(start_d), 2), round(float(end_d), 2), bool(ok), why[:80]))
        del self.routes[:-32]

    def evidence(self, text: str) -> None:
        self.evidence_.append(text[:EVIDENCE_CHARS])
        del self.evidence_[:-MAX_EVIDENCE]

    def unconfirmed(self, claim: str) -> None:
        if claim not in self.unconfirmed_:
            self.unconfirmed_.append(claim)

    def stuck(self, code: str) -> None:
        if code not in self.stuck_:
            self.stuck_.append(code)

    def exit(self, code: str, *, fix: str = "", owes: str = "") -> None:
        """How this call ends (last call wins): a registered CODE, an optional remedy, what completion still needs."""
        if code not in _CODES:
            raise ValueError(f"receipt code {code!r} is not registered")
        self.exit_code, self.exit_fix, self.exit_owes = code, fix[:FIX_CHARS], owes[:120]

    def absorb(self, data: Mapping[str, Any]) -> None:
        """A skill's ``run.data`` / ``SkillFailure.data`` numbers (they never reached the model before): numbers become
        measures unless the skill already set them; ``item`` + ``gained`` becomes ``gained.<item>`` (an
        inventory-counted gain)."""
        item, got = data.get("item"), data.get("gained")
        if isinstance(item, str) and isinstance(got, (int, float)) and not isinstance(got, bool):
            name = f"gained.{_short_item(item)}"
            if name not in self.measures:
                self.gained(item, int(got), confirmed=True)
        for k, v in data.items():
            if k in ("item", "gained") or isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            if k not in self.measures:
                self.set(k, float(v))

    def _in_scope(self, name: str) -> bool:
        return not self.scope_ or name.startswith(self.scope_)

    def build(self, outcome: Outcome | None = None, *, reason: str | None = None, status: ReceiptStatus | None = None) -> Receipt:
        """The receipt of this call (the run base calls it; skills do not). Without an outcome (the cancellation path)
        ``reason`` / ``status`` say how the call is being ended; the planner reconciles with the real outcome."""
        gained = any(m.name.startswith("gained.") and m.confirmed and m.value > 0 for m in self.measures.values() if self._in_scope(m.name))
        if outcome is not None:
            st = status or status_of(outcome, gained=gained)
            r = outcome.reason
            igt = _igt(outcome)
        else:
            r = reason or "core.cancelled"
            st = status or ("failed" if r == "core.timeout" else "cancelled")
            igt = None
        own = outcome is not None and self.exit_code is not None  # the cancellation path ends the call, not the skill
        code = self.exit_code if own and self.exit_code is not None else code_for(r)
        fix = (self.exit_fix if own else "") or default_fix(code)
        unconf = [u for u in self.unconfirmed_ if self._in_scope(u) or u not in self.measures]
        if outcome is not None and outcome.status is OutcomeStatus.UNVERIFIED and "result" not in unconf:
            unconf.append("result")
        return Receipt(
            call_id=self.call_id,
            skill=self.skill,
            status=st,
            code=code,
            reason=r,
            measures=tuple(m for m in self.measures.values() if self._in_scope(m.name)),
            fix=fix,
            evidence=tuple(self.evidence_),
            unconfirmed=tuple(unconf),
            owes=self.exit_owes if own else "",
            routes=tuple(self.routes),
            request_id=self.request_id,
            attempt=self.attempt,
            interruptions=self.interruptions,
            stuck=tuple(self.stuck_),
            igt_s=igt,
            resume=self.resume,
            resumed=self.resumed,
        )


class ReceiptSink:
    """``ctx.extras["skills.receipts"]``: receipts by ``call_id`` until the planner takes them (bounded)."""

    def __init__(self, keep: int = 64) -> None:
        self._by_call: dict[str, Receipt] = {}
        self.keep = keep
        self.put_count = 0

    def put(self, r: Receipt) -> None:
        self._by_call[r.call_id] = r
        self.put_count += 1
        while len(self._by_call) > self.keep:
            self._by_call.pop(next(iter(self._by_call)))

    def take(self, call_id: str) -> Receipt | None:
        return self._by_call.pop(call_id, None)

    def peek(self, call_id: str) -> Receipt | None:
        return self._by_call.get(call_id)

    def __len__(self) -> int:
        return len(self._by_call)


def study_flags(extras: Mapping[str, Any] | None) -> frozenset[str]:
    """The study flags that are on for this call (absent key: none)."""
    v = (extras or {}).get(STUDY_FLAGS_EXTRAS_KEY)
    return frozenset(v) if v else frozenset()


__all__ = [
    "Measure",
    "RECEIPTS_EXTRAS_KEY",
    "Receipt",
    "ReceiptBuilder",
    "ReceiptSink",
    "ReceiptStatus",
    "Route",
    "STUDY_FLAGS_EXTRAS_KEY",
    "code_for",
    "default_fix",
    "receipt_codes",
    "register_receipt_codes",
    "status_of",
    "study_flags",
]
