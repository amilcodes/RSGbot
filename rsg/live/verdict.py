"""Incident-fixture verdicts (docs/STUDY_EARLY_GAME.md section 9.6, F1). Pure: no I/O, no game, no agent imports.

A trial is judged from two sides that must agree:

* the **oracle** (judge-only truth: the live ``oracle.jsonl`` samples or the simulator's world) decides whether the
  arranged hazard happened, whether the goal predicates hold and whether the guards held;
* the **agent's own completion** (its receipt as JSON, or the skill outcome) says what the agent claims.

==============  ==================  ===============  ===============
Oracle goal     Agent completion    Hazard happened  Verdict
==============  ==================  ===============  ===============
any             any                 no               ``unexercised`` (not a pass, not a failure; reported apart)
yes             claimed             yes              ``passed``
yes             not claimed         yes              ``unclaimed`` (a failure)
no              claimed             yes              ``false_claim`` (a failure, flagged)
no              not claimed         yes              ``failed``
==============  ==================  ===============  ===============

A guard that does not hold makes the goal "no" (anti-false-pass). A goal with no oracle predicate is "no": the agent's
claim alone never passes. **When the hazard counts.** A hazard predicate that already holds in the start state (the trace's ``start``) does not
count unless the fixture says the start IS the hazard (``hazard_at_start: true``, a ledge lip arranged by the start); and
a trial whose world substituted a block the hazard depends on (``hazard_blocks``; the sim renders no rose bush) is
``unexercised`` whatever the predicates say: the runner passes the substitutions (``judge(..., substituted=...)``).

A predicate the trace cannot decide (the live
oracle has no broken-block list, say) is *unknown*: unknown counts as "no" for the goal and the guards and as "did
not happen" for the hazard, and the judgement lists it. A fixture qualifies when ``passed >= pass_min`` among its
declared ``n`` trials; unexercised trials never count as passes. Failures are findings: nothing here retries.

The trace (built by the sim runner from the world's truth, or from a live attempt's oracle rows)::

    {"origin": [x, y, z],                       # the start feet block: relative predicates use it
     "start": {"pos": [x, y, z], "health": 20.0, "inventory": {"minecraft:oak_log": 2}, "tick": 0},
     "samples": [{"tick": 5, "pos": [...], "health": 20.0, "alive": true, "fall": 0.0, "inventory": {...}}, ...],
     "broken": [{"pos": [x, y, z], "block": "minecraft:oak_log", "by_player": true}, ...] | None,   # None: not observed
     "placed": [...] | None}
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Mapping, Sequence

VERDICTS: tuple[str, ...] = ("passed", "failed", "unexercised", "unclaimed", "false_claim")
FAILURE_VERDICTS: frozenset[str] = frozenset({"failed", "unclaimed", "false_claim"})

TAGS: dict[str, tuple[str, ...]] = {
    # suffix / exact rules for the item and block tags the fixtures use (1.16.1 names)
    "#logs": ("_log", "_wood", "_stem", "_hyphae"),
    "#leaves": ("_leaves",),
    "#planks": ("_planks",),
    "#flowers": ("poppy", "dandelion", "rose_bush", "peony", "lilac", "sunflower", "blue_orchid", "allium", "azure_bluet",
                 "red_tulip", "orange_tulip", "white_tulip", "pink_tulip", "oxeye_daisy", "cornflower", "lily_of_the_valley"),
    "#plants": ("grass", "tall_grass", "fern", "large_fern", "dead_bush", "sweet_berry_bush"),
    "#stone": ("stone", "cobblestone", "andesite", "diorite", "granite"),
}

REQUIRED = object()
"""Marks a required predicate argument in :data:`PREDICATES`."""

PREDICATES: dict[str, dict[str, Any]] = {
    # kind -> {arg: REQUIRED / optional default}
    "inventory_min": {"item": REQUIRED, "count": 1, "at": "end"},
    "inventory_gain_min": {"item": REQUIRED, "count": 1},
    "broke": {"ids": REQUIRED, "min_count": 1, "dy_min": None, "dy_max": None, "by_player": True},
    "fell": {"min_blocks": REQUIRED},
    "health_min": {"hp": REQUIRED},
    "health_lost_max": {"hp": REQUIRED},
    "alive": {},
    "y_at_most": {"y": None, "dy": None},
    "moved_min": {"blocks": REQUIRED, "at": "end"},
    "within": {"pos": REQUIRED, "radius": 1.5, "at": "any"},
    "gain_within_broken": {"item": REQUIRED},
    "max_ticks": {"ticks": REQUIRED},
}


def check_predicate(kind: str, args: Mapping[str, Any]) -> str | None:
    """None when ``kind`` / ``args`` are valid, else what is wrong."""
    spec = PREDICATES.get(kind)
    if spec is None:
        return f"unknown predicate kind (known: {', '.join(sorted(PREDICATES))})"
    extra = sorted(set(args) - set(spec))
    if extra:
        return f"unknown arguments {extra} (allowed: {sorted(spec)})"
    missing = [k for k, req in spec.items() if req is REQUIRED and args.get(k) is None]
    if missing:
        return f"missing arguments {missing}"
    if kind == "y_at_most" and (args.get("y") is None) == (args.get("dy") is None):
        return "give exactly one of y (absolute) or dy (relative to the origin)"
    if "at" in args and args["at"] not in ("end", "any"):
        return "at must be 'end' or 'any'"
    if kind == "within":
        pos = args.get("pos")
        if not (isinstance(pos, Sequence) and len(pos) == 3):
            return "pos must be [dx, dy, dz] relative to the origin"
    return None


# -- item matching -----------------------------------------------------------------------------------------------------------


def _ns(i: str) -> str:
    return i if ":" in i else f"minecraft:{i}"


def matches(item: str, pattern: str | Iterable[str]) -> bool:
    """``pattern``: an id, ``a|b`` alternatives, a tag (``#logs``), or a list of those."""
    pats = [pattern] if isinstance(pattern, str) else list(pattern)
    name = _ns(item).split(":", 1)[1]
    for pat in pats:
        for alt in str(pat).split("|"):
            alt = alt.strip()
            if alt.startswith("#"):
                rules = TAGS.get(alt)
                if rules is None:
                    continue
                if any(name == r or (r.startswith("_") and name.endswith(r)) for r in rules):
                    return True
            elif _ns(alt) == _ns(item):
                return True
    return False


def count_of(inventory: Mapping[str, int] | None, pattern: str) -> int | None:
    if inventory is None:
        return None
    return sum(int(n) for k, n in inventory.items() if matches(k, pattern))


# -- predicate evaluation ------------------------------------------------------------------------------------------------------


def _samples(trace: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return list(trace.get("samples") or [])


def _end(trace: Mapping[str, Any]) -> Mapping[str, Any]:
    s = _samples(trace)
    return s[-1] if s else (trace.get("start") or {})


def _origin(trace: Mapping[str, Any]) -> tuple[int, int, int]:
    o = trace.get("origin")
    if o is None:
        p = (trace.get("start") or {}).get("pos") or (0, 0, 0)
        return (math.floor(p[0]), math.floor(p[1]), math.floor(p[2]))
    return (int(o[0]), int(o[1]), int(o[2]))


def _hdist(a: Sequence[float], b: Sequence[float]) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[2]) - float(b[2]))


def evaluate(kind: str, args: Mapping[str, Any], trace: Mapping[str, Any]) -> bool | None:
    """True / False, or None when the trace cannot decide."""
    a = {k: v for k, v in PREDICATES[kind].items() if v is not REQUIRED}
    a.update({k: v for k, v in args.items() if v is not None})
    start = trace.get("start") or {}
    samples = _samples(trace)
    end = _end(trace)
    if kind == "inventory_min":
        rows = samples if a["at"] == "any" else [end]
        vals = [count_of(r.get("inventory"), a["item"]) for r in rows]
        known = [v for v in vals if v is not None]
        if not known:
            return None
        return any(v >= int(a["count"]) for v in known)
    if kind == "inventory_gain_min":
        s0, s1 = count_of(start.get("inventory"), a["item"]), count_of(end.get("inventory"), a["item"])
        if s0 is None or s1 is None:
            return None
        return s1 - s0 >= int(a["count"])
    if kind == "broke":
        broken = trace.get("broken")
        if broken is None:
            return None
        oy = _origin(trace)[1]
        n = 0
        for b in broken:
            if a["by_player"] and not b.get("by_player", True):
                continue
            if not matches(str(b.get("block", "")), a["ids"]):
                continue
            dy = int(b["pos"][1]) - oy
            if a.get("dy_min") is not None and dy < int(a["dy_min"]):
                continue
            if a.get("dy_max") is not None and dy > int(a["dy_max"]):
                continue
            n += 1
        return n >= int(a["min_count"])
    if kind == "fell":
        falls = [float(r["fall"]) for r in samples if r.get("fall") is not None]
        if falls:
            return max(falls) >= float(a["min_blocks"])
        ys = [float(r["pos"][1]) for r in samples if r.get("pos") is not None]
        if len(ys) < 2:
            return None
        return max(y0 - y1 for y0, y1 in zip(ys, ys[1:])) >= float(a["min_blocks"])  # 1 Hz live samples: approximate
    if kind == "health_min":
        hs = [float(r["health"]) for r in samples if r.get("health") is not None]
        return None if not hs else min(hs) >= float(a["hp"])
    if kind == "health_lost_max":
        hs = [float(r["health"]) for r in samples if r.get("health") is not None]
        h0 = start.get("health")
        if not hs or h0 is None:
            return None
        return float(h0) - min(hs) <= float(a["hp"])
    if kind == "alive":
        al = [r.get("alive") for r in samples if r.get("alive") is not None]
        return None if not al else all(bool(x) for x in al)
    if kind == "y_at_most":
        lim = float(a["y"]) if a.get("y") is not None else _origin(trace)[1] + float(a["dy"])
        ys = [float(r["pos"][1]) for r in samples if r.get("pos") is not None]
        return None if not ys else min(ys) <= lim
    if kind == "moved_min":
        p0 = start.get("pos")
        rows = samples if a["at"] == "any" else [end]
        ps = [r.get("pos") for r in rows if r.get("pos") is not None]
        if p0 is None or not ps:
            return None
        return max(_hdist(p0, p) for p in ps) >= float(a["blocks"])
    if kind == "within":
        o = _origin(trace)
        dx, dy, dz = a["pos"]
        c = (o[0] + float(dx) + 0.5, o[1] + float(dy), o[2] + float(dz) + 0.5)
        rows = samples if a["at"] == "any" else [end]
        ps = [r.get("pos") for r in rows if r.get("pos") is not None]
        if not ps:
            return None
        return any(math.dist((float(p[0]), float(p[1]), float(p[2])), c) <= float(a["radius"]) for p in ps)
    if kind == "gain_within_broken":
        s0, s1 = count_of(start.get("inventory"), a["item"]), count_of(end.get("inventory"), a["item"])
        broken = trace.get("broken")
        if s0 is None or s1 is None or broken is None:
            return None
        got = sum(1 for b in broken if matches(str(b.get("block", "")), a["item"]))
        return s1 - s0 <= got
    if kind == "max_ticks":
        t0, t1 = start.get("tick"), end.get("tick")
        if t0 is None or t1 is None:
            return None
        return int(t1) - int(t0) <= int(a["ticks"])
    raise ValueError(f"unknown predicate kind {kind!r}")


# -- trial verdict ----------------------------------------------------------------------------------------------------------------


def trial_verdict(*, hazard: bool, goal: bool, claimed: bool) -> str:
    """The table in the module docstring."""
    if not hazard:
        return "unexercised"
    if goal:
        return "passed" if claimed else "unclaimed"
    return "false_claim" if claimed else "failed"


def completion_claimed(required: Mapping[str, Any], actual: Mapping[str, Any] | None) -> bool:
    """``required`` = ``{"status": [...], "code": str | None}``; ``actual`` = ``{"status": ..., "code": ...}`` (a receipt
    row or the outcome mapped by the runner). No completion at all claims nothing."""
    if not actual or not actual.get("status"):
        return False
    if str(actual["status"]) not in list(required.get("status") or ["succeeded"]):
        return False
    code = required.get("code")
    return code is None or str(actual.get("code") or "") == str(code)


def _pred_list(preds: Iterable[Any]) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for p in preds or ():
        if isinstance(p, Mapping):
            out.append((str(p["kind"]), {k: v for k, v in p.items() if k not in ("kind", "note")}))
        else:
            out.append((p.kind, p.args()))
    return out


def _get(fx: Any, name: str) -> Any:
    return fx.get(name) if isinstance(fx, Mapping) else getattr(fx, name)


def _start_trace(trace: Mapping[str, Any]) -> dict[str, Any]:
    """The trace cut to its start state (one sample: ``start``; nothing broken or placed yet)."""
    st = dict(trace.get("start") or {})
    return {"origin": trace.get("origin"), "start": st, "samples": [st], "broken": [] if trace.get("broken") is not None else None, "placed": [] if trace.get("placed") is not None else None}


def _opt(fx: Any, name: str, default: Any) -> Any:
    v = fx.get(name, default) if isinstance(fx, Mapping) else getattr(fx, name, default)
    return default if v is None else v


def judge(fixture: Any, trace: Mapping[str, Any], completion: Mapping[str, Any] | None, *, substituted: Mapping[str, Any] | Iterable[str] | None = None) -> dict[str, Any]:
    """One trial: ``{"verdict", "hazard", "goal", "claimed", "checks": [{where, kind, result}], "unknown": [...]}``.

    ``fixture``: an :class:`rsg.live.incident.IncidentFixture` or its JSON document. ``substituted``: the block ids the
    trial's world replaced (the sim's ``report["substituted"]``); a hazard block among them makes it ``unexercised``."""
    checks: list[dict[str, Any]] = []
    unknown: list[str] = []

    def run(where: str, preds: Iterable[Any]) -> list[bool | None]:
        res = []
        for kind, args in _pred_list(preds):
            r = evaluate(kind, args, trace)
            checks.append({"where": where, "kind": kind, "args": args, "result": r})
            if r is None:
                unknown.append(f"{where}:{kind}")
            res.append(r)
        return res

    hz = run("hazard", _get(fixture, "hazard"))
    if hz and not _opt(fixture, "hazard_at_start", False):
        # a hazard already true in the start state says nothing about this trial (unless the start IS the hazard)
        st = _start_trace(trace)
        for i, (kind, args) in enumerate(_pred_list(_get(fixture, "hazard"))):
            if hz[i] is True and evaluate(kind, args, st) is True:
                hz[i] = False
                checks[i].update(result=False, why="already true at the start (hazard_at_start is false)")  # hazard checks come first
    subs = sorted(substituted or ())
    lost = sorted({b for b in subs for pat in _opt(fixture, "hazard_blocks", ()) if matches(b, pat)})
    if lost:
        unknown.append(f"hazard:substituted {', '.join(lost)}")
    goal_doc = _get(fixture, "goal")
    oracle_preds = goal_doc.get("oracle") if isinstance(goal_doc, Mapping) else goal_doc.oracle
    req = goal_doc.get("completion") if isinstance(goal_doc, Mapping) else goal_doc.completion.model_dump()
    gl = run("goal", oracle_preds)
    gd = run("guard", _get(fixture, "guards"))
    hazard = (True if not hz else any(r is True for r in hz)) and not lost  # no hazard declared: every trial is exercised
    if not gl:
        unknown.append("goal:no oracle predicate")  # nothing judged from outside the agent: never a pass on its claim
    goal = bool(gl) and all(r is True for r in gl) and all(r is True for r in gd)
    claimed = completion_claimed(req or {}, completion)
    return {
        "verdict": trial_verdict(hazard=hazard, goal=goal, claimed=claimed),
        "hazard": hazard,
        "goal": goal,
        "guards_held": all(r is True for r in gd),
        "claimed": claimed,
        "completion": dict(completion) if completion else None,
        "checks": checks,
        "unknown": unknown,
    }


def qualify(n: int, pass_min: int, verdicts: Sequence[str]) -> dict[str, Any]:
    """Counts for one declared run of ``n`` trials. ``qualifies`` needs all ``n`` trials judged and
    ``passed >= pass_min``; unexercised trials are counted apart (never as passes)."""
    counts = {v: 0 for v in VERDICTS}
    for v in verdicts:
        if v not in counts:
            raise ValueError(f"unknown verdict {v!r}")
        counts[v] += 1
    complete = len(verdicts) == n
    return {
        "n": n,
        "pass_min": pass_min,
        "judged": len(verdicts),
        "complete": complete,
        "exercised": len(verdicts) - counts["unexercised"],
        "counts": counts,
        "failures": sum(counts[v] for v in FAILURE_VERDICTS),
        "qualifies": complete and counts["passed"] >= pass_min,
    }


__all__ = [
    "FAILURE_VERDICTS",
    "PREDICATES",
    "TAGS",
    "VERDICTS",
    "check_predicate",
    "completion_claimed",
    "count_of",
    "evaluate",
    "judge",
    "matches",
    "qualify",
    "trial_verdict",
]
