"""R6: layered stuck detection that reports named reasons (``commander.layered_stuck``; docs/STUDY_EARLY_GAME.md
section 8). OFF by default; it never acts.

:class:`StuckLayers` observes each view, each receipt and each decision and emits at most one :class:`StuckReport` per
layer per *episode* (a layer re-arms only after its own kind of progress):

====  ======================  ===================================================================  ========================
Layer Code                    Fires when (pixel-legal signals only)                                 Absorbs today's
====  ======================  ===================================================================  ========================
L1    STEP_STALLED            a running call changed nothing (position, facing, F3 target,         motor no_progress, the
                              inventory) for ``step_still_ticks`` (plus a dig allowance while the   step guard
                              crosshair is on a block), or ran past its expected ticks + overrun
L2    NO_NEARER               ``route_no_nearer`` (3) routes in a row (``Receipt.routes``) that     spatial oscillating
                              ended no nearer their goal than they started (minus ``route_slack_b``)
L3    REPEATED_FAILURE /      the same (op, target, code) failure ``repeat_n`` (2) times / the     supervisor loop, the
      REPEATED_TARGET         same target chosen again after it failed (hand-backs such as a time   failure index
                              slice, and partials that gained, are not failures)
L4    ANCHOR_STALL            ``anchor_s`` (20 s) IGT without a move of ``anchor_b`` from an       supervisor stall level
                              anchor, without any gain or break                                     1, spatial stuck_area
L5    NO_MILESTONE /          ``goal_s`` (120 s) IGT without a milestone / exit-gate progress; the  the IGT watchdog, the
      NO_EFFECT_DECISIONS     Direct no-effect streak (``no_effect_decisions``)                     loop breaker
====  ======================  ===================================================================  ========================

Signals are F3 position / facing / target, HUD inventory counts, our own receipts (breaks, routes, codes) and IGT;
nothing from the oracle. In advisory control the planner posts each report on the AdvisoryBus (source ``stuck``, key
``stuck:<layer>``; warn for L1-L4, warn then info for L5) and keys the old detectors' advisories to their layer
(:func:`layer_of_advisory`), so the model sees one line per layer. In guarded control nothing changes in what acts;
reports go to the next receipt's ``stuck`` field and ``commander.jsonl``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, fields
from typing import Any, Callable, Mapping

LAYERS = ("L1", "L2", "L3", "L4", "L5")
CODES = {"STEP_STALLED": "L1", "NO_NEARER": "L2", "REPEATED_FAILURE": "L3", "REPEATED_TARGET": "L3", "ANCHOR_STALL": "L4", "NO_MILESTONE": "L5", "NO_EFFECT_DECISIONS": "L5"}
DIG_ALLOWANCE_TICKS = 160
"""While the crosshair is on a block a call may be breaking it: stone by hand takes 7.5 s (150 ticks) in 1.16."""

_OPTIONS = {
    "L1": ("check what the action is waiting for (the frame, the F3 target)", "re-issue it differently or pick another action"),
    "L2": ("stop approaching that goal from here: pick a different target or route", "scan, then choose a goal on the visible side"),
    "L3": ("do not repeat it unchanged: change the target, tool or place", "blacklist that target in your notes"),
    "L4": ("leave this spot: walk somewhere new (a frontier, another tree / hillside)", "if digging, check the tool and the block"),
    "L5": ("change the approach for the current milestone (NEXT / TREE)", "say in your reasoning what will be different"),
}


@dataclass(frozen=True)
class StuckSettings:
    """The detector's copy of ``CommanderConfig.stuck`` (same names and defaults)."""

    step_still_ticks: int = 10
    step_overrun_ticks: int = 100
    route_no_nearer: int = 3
    route_slack_b: float = 1.0
    repeat_n: int = 2
    anchor_s: float = 20.0
    anchor_b: float = 1.0
    goal_s: float = 120.0
    no_effect_decisions: int = 3

    @classmethod
    def of(cls, cfg: Any) -> "StuckSettings":
        if cfg is None:
            return cls()
        if isinstance(cfg, Mapping):
            raw = dict(cfg)
        else:
            raw = {f.name: getattr(cfg, f.name) for f in fields(cls) if hasattr(cfg, f.name)}
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in names})


@dataclass(frozen=True)
class StuckReport:
    layer: str
    code: str
    what: str
    numbers: dict[str, Any] = field(default_factory=dict)
    evidence: str = ""
    options: tuple[str, ...] = ()
    igt_s: float | None = None

    def text(self) -> str:
        return f"[{self.layer} {self.code}] {self.what}"

    def row(self) -> dict[str, Any]:
        return {"kind": "stuck", "layer": self.layer, "code": self.code, "what": self.what[:300], "numbers": self.numbers, "evidence": self.evidence[:200], "igt_s": self.igt_s}


@dataclass
class Sample:
    """What one view shows (pixel-legal)."""

    igt_s: float
    pos: tuple[float, float, float] | None = None
    facing: tuple[float, float] | None = None
    target: Any = None  # the F3 targeted block (cell, or (cell, id)); None when nothing is targeted
    inv: Mapping[str, int] | None = None  # HUD / ledger counts


def _q(s: Sample) -> tuple[Any, ...]:
    p = None if s.pos is None else tuple(round(v / 0.05) for v in s.pos)
    f = None if s.facing is None else (round(s.facing[0]), round(s.facing[1]))
    inv = None if s.inv is None else tuple(sorted((k, int(v)) for k, v in s.inv.items()))
    return (p, f, s.target, inv)


def _gained(a: Mapping[str, int] | None, b: Mapping[str, int] | None) -> bool:
    if a is None or b is None:
        return False
    return any(int(b.get(k, 0)) > int(a.get(k, 0)) for k in b)


class StuckLayers:
    """The five layers. Feed it; it calls ``emit(report)`` at most once per layer per episode and never acts."""

    def __init__(self, cfg: Any = None, emit: Callable[[StuckReport], None] | None = None) -> None:
        self.cfg = StuckSettings.of(cfg)
        self.emit = emit or (lambda r: None)
        self.armed: dict[str, bool] = {L: True for L in LAYERS}
        self.reports: list[StuckReport] = []
        self.l5_count = 0
        # L1
        self.step: dict[str, Any] | None = None
        # L2
        self.no_nearer = 0
        # L3
        self.failures: dict[tuple[str, Any, str], int] = {}
        self.failed_targets: set[Any] = set()
        # L4
        self.anchor: tuple[float, tuple[float, float, float]] | None = None
        self.anchor_inv: Mapping[str, int] | None = None
        self.last_break_s: float | None = None
        self.last_target: Any = None
        # L5
        self.progress_s: float | None = None
        self.no_effect = 0
        self._last_key: tuple[Any, ...] | None = None

    # -- emission ---------------------------------------------------------------------------------------------
    def _fire(self, rcode: str, what: str, igt: float | None, **numbers: Any) -> StuckReport | None:
        code = rcode
        layer = CODES[code]
        if not self.armed[layer]:
            return None
        self.armed[layer] = False
        r = StuckReport(layer, code, what, dict(numbers), options=_OPTIONS[layer], igt_s=igt)
        self.reports.append(r)
        if layer == "L5":
            self.l5_count += 1
        self.emit(r)
        return r

    def rearm(self, layer: str) -> None:
        self.armed[layer] = True

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.reports:
            out[r.code] = out.get(r.code, 0) + 1
        return out

    # -- L1: the running call -----------------------------------------------------------------------------------
    def step_started(self, label: str, s: Sample, *, expected_ticks: int | None = None, target: Any = None, op: str = "") -> None:
        self.step = {"label": label, "start": s.igt_s, "expected": expected_ticks, "last": _q(s), "since": s.igt_s}
        self.rearm("L1")
        if target is not None and target in self.failed_targets:
            self._fire("REPEATED_TARGET", f"{op or label[:40]} chose {target} again after it failed there", s.igt_s, target=str(target))

    def step_ended(self) -> None:
        self.step = None

    # -- every view -------------------------------------------------------------------------------------------
    def observe(self, s: Sample) -> list[StuckReport]:
        out: list[StuckReport] = []
        c = self.cfg
        key = _q(s) + (round(s.igt_s, 2),)
        if key == self._last_key:
            return out  # the monitor and the planner may both feed the same view
        self._last_key = key
        # L4 anchor (also the break proxy: the targeted block changed while standing still)
        if s.target != self.last_target and self.last_target is not None and s.pos is not None and self.anchor is not None and math.dist(s.pos, self.anchor[1]) < c.anchor_b:
            self.last_break_s = s.igt_s
        self.last_target = s.target
        if s.pos is not None:
            if self.anchor is None or math.dist(s.pos, self.anchor[1]) >= c.anchor_b:
                self.anchor = (s.igt_s, s.pos)
                self.anchor_inv = s.inv
                self.rearm("L4")
            elif _gained(self.anchor_inv, s.inv) or (self.last_break_s is not None and self.last_break_s > self.anchor[0]):
                self.anchor = (s.igt_s, self.anchor[1])  # working in place: a gain or a break restarts the clock
                self.anchor_inv = s.inv
                self.rearm("L4")
            elif s.igt_s - self.anchor[0] >= c.anchor_s:
                r = self._fire("ANCHOR_STALL", f"{s.igt_s - self.anchor[0]:.0f}s IGT within {c.anchor_b:g} b of {_fmt(self.anchor[1])} with no gain and no block broken", s.igt_s, seconds=round(s.igt_s - self.anchor[0], 1), anchor=_fmt(self.anchor[1]))
                if r:
                    out.append(r)
        # L1 step
        st = self.step
        if st is not None:
            q = _q(s)
            if q != st["last"]:
                st["last"], st["since"] = q, s.igt_s
                self.rearm("L1")
            else:
                still = (s.igt_s - st["since"]) * 20.0
                allow = c.step_still_ticks + (DIG_ALLOWANCE_TICKS if s.target is not None else 0)
                if still >= allow:
                    r = self._fire("STEP_STALLED", f"{st['label'][:60]}: nothing changed (position, facing, F3 target, inventory) for {still / 20.0:.1f}s IGT", s.igt_s, still_ticks=int(still), targeting=s.target is not None)
                    if r:
                        out.append(r)
            exp = st.get("expected")
            if exp is not None and not st.get("overran") and (s.igt_s - st["start"]) * 20.0 > exp + c.step_overrun_ticks:
                st["overran"] = True  # once per call, whatever else changes
                self.rearm("L1")
                r = self._fire("STEP_STALLED", f"{st['label'][:60]}: ran {s.igt_s - st['start']:.1f}s IGT, past its expected {exp / 20.0:.1f}s", s.igt_s, ran_ticks=int((s.igt_s - st["start"]) * 20.0), expected_ticks=exp)
                if r:
                    out.append(r)
        # L5 milestone clock
        if self.progress_s is None:
            self.progress_s = s.igt_s
        elif s.igt_s - self.progress_s >= c.goal_s:
            r = self._fire("NO_MILESTONE", f"no milestone / exit-gate progress for {s.igt_s - self.progress_s:.0f}s IGT", s.igt_s, seconds=round(s.igt_s - self.progress_s, 1))
            if r:
                out.append(r)
        return out

    # -- receipts (L1 breaks, L2 routes, L3 failures) ------------------------------------------------------------
    def on_receipt(self, rc: Any, *, op: str = "", igt_s: float | None = None) -> list[StuckReport]:
        out: list[StuckReport] = []
        c = self.cfg
        broke = sum(m.value for m in getattr(rc, "measures", ()) if m.name.startswith("broken.")) if rc is not None else 0
        if broke and igt_s is not None:
            self.last_break_s = igt_s
        for rt in getattr(rc, "routes", ()) or ():
            if rt.end_d < rt.start_d - c.route_slack_b or rt.ok:
                self.no_nearer = 0
                self.rearm("L2")
            else:
                self.no_nearer += 1
                if self.no_nearer >= c.route_no_nearer:
                    r = self._fire("NO_NEARER", f"{self.no_nearer} routes in a row ended no nearer their goal (last {rt.start_d:.1f} -> {rt.end_d:.1f} b to {_fmt(rt.goal)})", igt_s, routes=self.no_nearer, last_goal=_fmt(rt.goal))
                    if r:
                        out.append(r)
        status = getattr(rc, "status", "")
        if status in ("failed", "partial") and rc is not None and not _handed_back_or_gaining(rc):
            goal = rc.routes[-1].goal if getattr(rc, "routes", ()) else None
            tgt = None if goal is None else tuple(math.floor(v) for v in goal)
            key = (op or rc.skill, tgt, rc.code)
            n = self.failures.get(key, 0) + 1
            self.failures[key] = n
            if tgt is not None:
                self.failed_targets.add(tgt)
            if n >= c.repeat_n:
                r = self._fire("REPEATED_FAILURE", f"{key[0]} failed the same way {n}x ([{rc.code}]" + (f" at {tgt}" if tgt else "") + ")", igt_s, op=key[0], failed_code=rc.code, target=None if tgt is None else str(tgt), times=n)
                if r:
                    out.append(r)
        elif status == "succeeded":
            self.rearm("L3")
        return out

    def note_failure(self, op: str, target: Any, code: str, igt_s: float | None = None) -> StuckReport | None:
        """A failure the planner saw without a receipt (a primitive refusal, a verify failure)."""
        key = (op, target, code)
        n = self.failures.get(key, 0) + 1
        self.failures[key] = n
        if target is not None:
            self.failed_targets.add(target)
        if n >= self.cfg.repeat_n:
            return self._fire("REPEATED_FAILURE", f"{op} failed the same way {n}x ([{code}]" + (f" at {target}" if target is not None else "") + ")", igt_s, op=op, failed_code=code, times=n)
        return None

    # -- decisions and milestones (L5) -------------------------------------------------------------------------
    def on_decision(self, changed: bool, igt_s: float | None = None) -> StuckReport | None:
        self.no_effect = 0 if changed else self.no_effect + 1
        if changed:
            return None
        if self.no_effect >= self.cfg.no_effect_decisions:
            n = self.no_effect
            self.no_effect = 0
            return self._fire("NO_EFFECT_DECISIONS", f"{n} decisions in a row changed nothing observable", igt_s, decisions=n)
        return None

    def on_progress(self, igt_s: float) -> None:
        """A milestone or exit-gate count moved: the goal clock restarts and L5 re-arms."""
        self.progress_s = igt_s
        self.rearm("L5")


def _handed_back_or_gaining(rc: Any) -> bool:
    """Not a failure for L3: a hand-back (a time slice, a preemption, an alarm: the request stays open and the model is
    told to re-issue the same action to resume) or a partial that gained something (progress, not a repeat)."""
    from rsg.skills.request import handed_back

    if getattr(rc, "status", "") == "yielded" or handed_back(str(getattr(rc, "reason", "") or "")):
        return True
    return getattr(rc, "status", "") == "partial" and any(m.name.startswith("gained.") and m.value > 0 for m in getattr(rc, "measures", ()))


def _fmt(p: Any) -> str:
    try:
        return ",".join(f"{float(v):.0f}" for v in p)
    except Exception:  # noqa: BLE001
        return str(p)


def layer_of_advisory(source: str, key: str, what: str = "") -> str | None:
    """The layer an old detector's advisory belongs to (advisory control with ``layered_stuck``), or None."""
    if source in ("watchdog", "loop_breaker") or key in ("watchdog", "loop_breaker"):
        return "L5"
    if source == "supervisor.stall":
        return "L4"
    if source in ("supervisor.loop", "failure_index") or key.startswith("failure:"):
        return "L3"
    if source == "spatial":
        return "L4" if "area" in what else "L2"
    return None


def sample_of(view: Any) -> Sample:
    """A :class:`Sample` from a WorldView: F3 position / facing / targeted block, inventory counts (the monitor's
    readers, so both see the same signals)."""
    from .monitor import _facing, _inv_counts, _pos, _target, igt_s

    _, tgt = _target(view)
    return Sample(igt_s(view), _pos(view), _facing(view), tgt, _inv_counts(view))


__all__ = ["CODES", "LAYERS", "Sample", "StuckLayers", "StuckReport", "StuckSettings", "layer_of_advisory", "sample_of"]
