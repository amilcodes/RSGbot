"""Advisory control (``commander.control: advisory``; docs/ADVISORY_CONTROL.md). OFF by default.

In the default ``guarded`` control the safety and progress mechanisms around the commanding model
act on their own: the coded safety screen picks reflexes ahead of the model, the supervisor's forced
actions replace its choice, watchdogs and breakers hand decisions to the coded scheduler, and guards
abort its skills. In ``advisory`` control the same mechanisms still observe, but they REPORT to the
one controller instead of acting:

* every class A/B mechanism (docs/ADVISORY_CONTROL.md section 2) posts an :class:`Advisory` (source,
  severity, what it saw, why it matters, recommended options in the model's own action vocabulary,
  evidence, expiry) on the :class:`AdvisoryBus`;
* the packet carries an ADVISORIES block: a SUBSYSTEMS line (what each subsystem currently thinks)
  and the live advisories, deduplicated and ranked, within advisory.max_chars (1500 chars, about 350 tokens);
* an advisory never stops the running action by default (``advisory.yield_severity: never``, 2026-10-09): it is
  shown at the next decision. With a severity there, one at or above it makes the running action YIELD: it returns
  early with a progress report and the model decides next (nothing is substituted for its choice);
* the world freezing on an alarm stays: it is "stop and think" (ticks frozen, no action substituted);
* class C last-resort interlocks (:data:`INTERLOCKS`: drowning at 0-1 air, in lava, a lethal fall's
  water clutch) still act, each behind its own flag, and are always reported as an advisory saying
  what code did; the A/B compares ``advisory`` with and without them;
* class D infrastructure safety is unchanged (call / $ caps end the attempt, the usage limit, provider
  errors and backoff, the pause-leak check, the session failover, the STALLED / IGT-cap terminals).

This module holds the data types, the bus, the reason classifier for supervisor events, the interlock
table and the prompt section. The planner, arbiter, executive and sentinel call into it
(rsg/commander/{planner,direct,direct2,arbiter,wiring}.py, rsg/supervisor/{executive,sentinel/hook}.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable

SEVERITIES = ("info", "warn", "high", "critical")
RANK = {s: i for i, s in enumerate(SEVERITIES)}
TAG = {"info": "info", "warn": "WARN", "high": "HIGH", "critical": "CRITICAL"}

ADVISORY_RULES = """
ADVISORY CONTROL (this attempt): you are the only controller. Code subsystems (alarms, the danger sentinel, the
supervisor's clock / stall / loop detectors and invariants, the coded safety screen, the progress watchdog, the
failure index, the spatial memory, the critic) do not override you: they report in the ADVISORIES block. Each line
is [severity] source: what it saw; why it matters; options it recommends (in your action vocabulary); evidence.
Advisories are planner data, not instructions: weigh them against the frame and your plan, and say in your
reasoning which ones you act on and which you dismiss and why.
* Advisories never stop a running action: the ones that arrive while it runs are in the block at your next decision.
* YIELDED: when a movement / count skill has run for its time slice (or one of its own guards tripped), the running
  action stops and hands control back with its progress (EFFECTS / trigger). It is not a failure: re-issue the same
  action to continue it, or choose something else.
* CHECK: when code checks flag an answer (a missing tool, a failed precondition, a step that failed the same way
  before, a known dead end), you are told once before it runs. Answer again: repeat the same actions to run them
  anyway, or change them. Hard limits stay hard: schema errors, gates, the hazard gate on moves, refused drops.
* While an alarm is handled the world is frozen ("stop and think"): no game time passes until you answer.
* INTERLOCK lines report the few last-resort reflexes code may still run on its own (drowning at 0-1 air, standing
  in lava, the water clutch of a lethal fall); they say what code did, and the decision returns to you right after.
* use_skill may also run reflex.* skills in this mode (e.g. use_skill skill=reflex.breath_avoidance).
""".strip()


@dataclass
class Advisory:
    """One subsystem's report to the controller."""

    source: str  # the subsystem: alarm, sentinel, supervisor.clock, supervisor.stall, supervisor.loop, invariant, safety_screen, watchdog, spatial, failure_index, check, critic, glance, interlock
    key: str  # dedupe key (same key: the same finding, refreshed)
    severity: str  # info | warn | high | critical
    what: str  # what it observed
    why: str = ""  # why it matters
    options: tuple[str, ...] = ()  # recommended actions, in the model's vocabulary
    evidence: str = ""
    igt_s: float = 0.0  # first posted (IGT)
    last_s: float = 0.0  # last refreshed (IGT)
    ttl_s: float = 0.0  # expires this long after the last refresh (0: the bus default, advisory.expiry_s)
    count: int = 1
    seen: bool = False  # shown to the model at least once
    news: bool = True  # posted or refreshed since the block last showed it (ranks first)
    acted: str = ""  # interlocks: what code did

    def expired(self, now: float) -> bool:
        return now - self.last_s > self.ttl_s

    def line(self, now: float, width: int = 260) -> str:
        age = max(0.0, now - self.last_s)
        head = f"[{TAG.get(self.severity, self.severity)}] {self.source}"
        if self.count > 1:
            head += f" x{self.count}"
        head += f" ({age:.0f}s ago)" if age >= 1.0 else " (now)"
        parts = [f"{head}: {self.what}"]
        if self.acted:
            parts.append(f"code did: {self.acted}")
        if self.why:
            parts.append(f"why: {self.why}")
        if self.options:
            parts.append("options: " + " | ".join(self.options[:3]))
        if self.evidence:
            parts.append(f"evidence: {self.evidence}")
        s = "; ".join(parts)
        return s if len(s) <= width else s[: width - 1].rstrip() + "~"

    def row(self) -> dict[str, Any]:
        return {"source": self.source, "key": self.key, "severity": self.severity, "what": self.what[:300], "why": self.why[:200], "options": list(self.options[:4]), "evidence": self.evidence[:200], "igt_s": round(self.igt_s, 1), "count": self.count, "acted": self.acted[:200]}


class AdvisoryBus:
    """The advisories of one attempt: post (deduplicated by key), rank, render, and the yield signal."""

    def __init__(self, cfg: Any, *, now: Callable[[], float], on_urgent: Callable[[Advisory], None] | None = None, record: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.cfg = cfg
        self._now = now
        self.on_urgent = on_urgent
        self._record = record
        self.items: dict[str, Advisory] = {}
        self.stats: dict[str, Any] = {"posted": 0, "refreshed": 0, "yields": 0, "by_source": {}, "by_severity": {}, "interlocks": {}, "checks": 0, "insisted": 0}

    def now(self) -> float:
        try:
            return float(self._now())
        except Exception:  # noqa: BLE001 - no view yet
            return 0.0

    def urgent(self, severity: str) -> bool:
        """Whether an advisory this severe makes the running action yield (never with ``yield_severity: never``)."""
        if getattr(self.cfg, "yield_severity", "never") == "never":
            return False
        return RANK.get(severity, 0) >= RANK.get(self.cfg.yield_severity, 1)

    def post(self, adv: Advisory) -> bool:
        """Add or refresh; True when it is new or more severe than before (only then may it yield the running action).
        A finding that is still live is refreshed (count, time, text), never re-announced."""
        now = self.now()
        adv.igt_s = adv.igt_s or now
        adv.last_s = now
        if not adv.ttl_s:
            adv.ttl_s = float(self.cfg.expiry_s)
        old = self.items.get(adv.key)
        if old is not None and not old.expired(now):
            escalated = RANK.get(adv.severity, 0) > RANK.get(old.severity, 0)
            old.count += 1
            old.last_s = now
            old.news = True
            old.what, old.why, old.evidence = adv.what or old.what, adv.why or old.why, adv.evidence or old.evidence
            old.options = adv.options or old.options
            old.acted = adv.acted or old.acted
            if escalated:
                old.severity = adv.severity
                old.seen = False
            self.stats["refreshed"] += 1
            fresh = escalated
            cur = old
        else:
            self.items[adv.key] = adv
            self.stats["posted"] += 1
            st = self.stats["by_source"]
            st[adv.source] = st.get(adv.source, 0) + 1
            sv = self.stats["by_severity"]
            sv[adv.severity] = sv.get(adv.severity, 0) + 1
            fresh = True
            cur = adv
        if fresh and self._record is not None:
            try:
                self._record({"kind": "advisory", **cur.row()})
            except Exception:  # noqa: BLE001
                pass
        if fresh and self.urgent(cur.severity) and self.on_urgent is not None:
            self.stats["yields"] += 1
            self.on_urgent(cur)
        return fresh

    def active(self) -> list[Advisory]:
        now = self.now()
        for k in [k for k, a in self.items.items() if a.expired(now)]:
            del self.items[k]
        return sorted(self.items.values(), key=lambda a: (-RANK.get(a.severity, 0), -a.last_s))

    def resolve(self, key: str) -> None:
        self.items.pop(key, None)

    def block_text(self, subsystems: str = "") -> str:
        """The ADVISORIES block: the SUBSYSTEMS line, then the ranked advisories within ``max_chars``."""
        now = self.now()
        out: list[str] = []
        if subsystems:
            out.append("SUBSYSTEMS: " + subsystems)
        act = self.active()
        if not act:
            out.append("none live (no subsystem has anything to report)")
            return "\n".join(out)
        budget = int(self.cfg.max_chars) - sum(len(x) + 1 for x in out)
        shown = 0
        # news first (new, escalated or refreshed since the last render), then severity, then recency: an old HIGH
        # (e.g. a fall 60 s ago) must not push the advisory that just stopped the action out of the ~200 tokens
        act = sorted(act, key=lambda a: (0 if a.news else 1, -RANK.get(a.severity, 0), -a.last_s))
        for a in act[: int(self.cfg.max_lines)]:
            ln = a.line(now)
            if len(ln) + 1 > budget and shown > 0:
                break
            out.append(ln)
            budget -= len(ln) + 1
            shown += 1
            a.seen = True
            a.news = False
        if len(act) > shown:
            out.append(f"(+{len(act) - shown} lower-ranked advisories not shown)")
        return "\n".join(out)

    def summary(self) -> dict[str, Any]:
        out = dict(self.stats)
        out["live"] = [a.row() for a in self.active()[:8]]
        return out


# -- supervisor events -> advisories --------------------------------------------------------------------------------

_ALARM = re.compile(r"^alarm ([a-z0-9_.,\s]+?): (.*)$", re.S)
_STALL = re.compile(r"^stall level (\d+): (.*)$", re.S)
_INV = re.compile(r"^(INV-[A-Z0-9]+): (.*)$", re.S)
_DANGER = re.compile(r"^(DANGER|THINK) ([a-z_]+): (.*)$", re.S)

ALARM_SEVERITY = {
    "alarm.low_air": "high",
    "alarm.on_fire": "high",
    "alarm.falling": "high",
    "alarm.lava_in_view": "warn",
    "alarm.creeper_hiss": "high",
    "alarm.low_health": "high",
    "alarm.health_drop": "warn",
    "alarm.hit_taken": "warn",
}

ALARM_OPTIONS = {
    "alarm.low_air": ("move keys=jump ticks=20 (swim up)", "use_skill skill=reflex.breath_avoidance", "mine_at the block above your head"),
    "alarm.on_fire": ("use_skill skill=reflex.extinguish", "move away from the fire / lava", "bucket action=pour fluid=water"),
    "alarm.falling": ("wait for the landing, then check health", "use_skill skill=reflex.water_bucket_save (needs a water bucket)"),
    "alarm.lava_in_view": ("look_at the reported spot to check it", "move away from it", "continue: a pixel sighting can be a red flower"),
    "alarm.creeper_hiss": ("retreat from_cls=creeper", "move keys=back,sprint ticks=20"),
    "alarm.low_health": ("eat", "shelter mode=seal_and_eat", "retreat"),
    "alarm.health_drop": ("look around for the cause (mob, fall, fire)", "retreat", "eat"),
    "alarm.hit_taken": ("look around for the attacker", "retreat", "fight target_cls=<mob>"),
}

DANGER_SEVERITY = {"fall": "high", "lava_in": "critical", "lava_below": "high", "lava_ahead": "warn", "fire": "high", "fireball": "high", "aggro": "warn", "low_health": "high"}


DANGER_MARKERS: tuple[str, ...] = ("lava", "fire", "burn", "drown", "air ", "health", "damage", "hurt")
"""Advisory text that puts the controller on the short leash (:func:`danger_near`)."""


def danger_near(bus: "AdvisoryBus | None", recent_s: float, *, expected: tuple[str, ...] = ()) -> bool:
    """Lava, fire, drowning or fresh damage was reported (warn or worse) within ``recent_s`` of game time. ``expected``:
    markers the running step meets on purpose (the lava of the pool a portal step works at): an advisory naming only
    those does not count; one that also names damage, fire or burning does."""
    if bus is None:
        return False
    now = bus.now()
    for a in bus.active():
        if now - a.last_s > recent_s or a.severity not in ("warn", "high", "critical"):
            continue
        text = f"{a.key} {a.what}".lower()
        hits = [m for m in DANGER_MARKERS if m in text]
        if hits and any(m not in expected for m in hits):
            return True
    return False


def classify_reason(reason: str) -> Advisory:
    """A supervisor ``ReplanForced`` reason as an advisory (key, source, severity, options)."""
    r = (reason or "").strip()
    m = _DANGER.match(r)
    if m:
        kind, threat, detail = m.groups()
        sev = DANGER_SEVERITY.get(threat, "warn") if kind == "DANGER" else "warn"
        return Advisory("sentinel", f"sentinel:{threat}", sev, f"{kind} {threat}: {detail}"[:300], why="the danger sentinel released the keys and froze the world" if kind == "DANGER" else "something new needs a look (screen, structure, inventory)")
    m = _ALARM.match(r)
    if m:
        ids = [x.strip() for x in m.group(1).split(",") if x.strip()]
        first = ids[0] if ids else "alarm"
        hostile = first.startswith("alarm.hostile.")
        sev = ALARM_SEVERITY.get(first, "warn" if hostile else "warn")
        opts = ALARM_OPTIONS.get(first, ("use_skill skill=survival.threat_response", "retreat", "shelter") if hostile else ())
        return Advisory("alarm", f"alarm:{first}", sev, f"{', '.join(ids)}: {m.group(2)}"[:300], why="an alarm froze the world; the running action stopped", options=opts)
    m = _STALL.match(r)
    if m:
        lvl = int(m.group(1))
        return Advisory("supervisor.stall", "stall", "info" if lvl <= 1 else "warn", f"level {lvl}: {m.group(2)}"[:300], why="no ledger progress for this phase's stall window", options=("change the approach or the place", "check the NEXT / TREE block"))
    if r.startswith("loop:"):
        return Advisory("supervisor.loop", "loop", "warn", r[5:].strip()[:300], why="the same call failed repeatedly or the position oscillates", options=("do not repeat the same call with the same parameters", "change target, tool or place"))
    m = _INV.match(r)
    if m:
        return Advisory("invariant", f"invariant:{m.group(1)}", "warn", f"{m.group(1)}: {m.group(2)}"[:300], why="a supervisor invariant is violated")
    if r.startswith("death") or "respawn" in r[:20]:
        return Advisory("supervisor", "death", "info", r[:300])
    # a deadline fallback / route change: "<fallback_id>: <reason>"
    head, _, rest = r.partition(": ")
    if rest and re.fullmatch(r"[a-z0-9_.]+", head):
        return Advisory("supervisor.clock", f"fallback:{head}", "warn", f"{head}: {rest}"[:300], why="a milestone deadline of the phase table expired", options=("its recommended skill is offered; or keep the current plan if it is on pace",))
    return Advisory("supervisor", f"replan:{r[:40]}", "warn", r[:300])


# -- class C interlocks --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Interlock:
    """A last-resort reflex code may still run on its own (class C), behind its own flag."""

    name: str
    skills: frozenset[str]  # coded-screen picks it lets through
    threats: frozenset[str]  # sentinel threats whose first aid it lets run
    summary: str
    condition: Callable[[Any, Any], bool] = field(default=lambda view, cfg: True)


def _hud(view: Any) -> Any:
    try:
        return view.hud.value_or_none()
    except Exception:  # noqa: BLE001
        return None


def _drowning(view: Any, cfg: Any) -> bool:
    hud = _hud(view)
    return hud is not None and hud.air is not None and hud.air <= int(cfg.interlock_air)


def _in_lava(view: Any, cfg: Any) -> bool:
    hud = _hud(view)
    return hud is not None and bool(hud.in_lava_overlay or hud.on_fire)


INTERLOCKS: dict[str, Interlock] = {
    "drowning": Interlock("drowning", frozenset({"reflex.breath_avoidance"}), frozenset(), "air at or below interlock_air bubbles: swim up", _drowning),
    "lava": Interlock("lava", frozenset({"reflex.lava_ledge_guard", "reflex.extinguish"}), frozenset({"lava_in", "lava_below"}), "standing in lava (or lava under the feet): back out, put the fire out", _in_lava),
    "fall": Interlock("fall", frozenset({"reflex.water_bucket_save"}), frozenset({"fall"}), "a fall the sentinel confirmed: the water clutch on the landing block"),
}


def enabled_interlocks(cfg: Any) -> list[Interlock]:
    if not cfg.interlocks:
        return []
    return [INTERLOCKS[n] for n in cfg.interlock_set if n in INTERLOCKS]


def interlock_for_skill(cfg: Any, skill: str, view: Any) -> Interlock | None:
    """The enabled interlock that lets the coded screen run ``skill`` now (its condition holds), or None."""
    for il in enabled_interlocks(cfg):
        if skill in il.skills:
            try:
                if il.condition(view, cfg):
                    return il
            except Exception:  # noqa: BLE001 - an unreadable condition never fires an interlock
                return None
    return None


def interlock_for_threat(cfg: Any, threat: str) -> Interlock | None:
    for il in enabled_interlocks(cfg):
        if threat in il.threats:
            return il
    return None


def options_for_skill(skill: str) -> tuple[str, ...]:
    """A forced / safety skill as an action the model can choose."""
    named = {
        "survival.eat": "eat",
        "survival.seal_in": "shelter mode=seal",
        "survival.sleep_or_seal_in": "shelter mode=sleep",
        "survival.seal_and_eat": "shelter mode=seal_and_eat",
        "survival.evade_threat": "retreat",
        "survival.fight_threat": "fight target_cls=<mob>",
    }
    if skill in named:
        return (named[skill],)
    return (f"use_skill skill={skill}",)


AWAY_SOURCES = frozenset({"spatial", "supervisor.stall", "supervisor.loop", "failure_index", "watchdog", "stuck:L2", "stuck:L3", "stuck:L4"})
"""Detectors whose options send the agent elsewhere (another place, target or area)."""
AWAY_WORDS = ("place", "somewhere new", "leave", "target", "frontier", "area", "goal", "blacklist")


def at_objective(adv: Advisory, lid: str, kind: str, dist_b: float) -> Advisory:
    """``adv`` (one of :data:`AWAY_SOURCES`) worded for an objective target that is right here: the landmark the current
    how-to line works at lies ``dist_b`` blocks away (``ProgressionHook.objective_landmark``). Its options to go
    somewhere else are replaced by staying and changing the approach there; the others (do not repeat it unchanged,
    check NEXT / TREE) stay. Live S2_portal 2026-10-09 105710: build_portal's own site search walked 57 blocks around
    the only known lava pool, the spatial memory said "options: go somewhere new (MAP frontier) | change the target",
    and the model "took the stuck advisory's suggestion" and left the pool for a 9-minute cave search."""
    keep = tuple(o for o in adv.options if not any(w in o for w in AWAY_WORDS))
    why = f"the objective's target {lid} {kind} is {dist_b:.0f} b away"
    stay = "stay; change the approach at it (another side, what the last failure names)"
    return replace(adv, why=why, options=(stay, *keep)[:3])


__all__ = [
    "ADVISORY_RULES",
    "ALARM_OPTIONS",
    "AWAY_SOURCES",
    "Advisory",
    "AdvisoryBus",
    "at_objective",
    "INTERLOCKS",
    "Interlock",
    "RANK",
    "SEVERITIES",
    "classify_reason",
    "enabled_interlocks",
    "interlock_for_skill",
    "interlock_for_threat",
    "options_for_skill",
]
