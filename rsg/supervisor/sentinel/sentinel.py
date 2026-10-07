"""The danger sentinel's decision core: signals -> episodes -> at most one decision per frame.

Pure and synchronous (no awaits, no body): :meth:`DangerSentinel.update` takes one WorldView,
the AlarmWatchdog's hits for it and the running skill's name, and returns the decision (or
None) plus the hits it did not consume. The async side (release, first aid, freeze, note)
is :mod:`.hook`.

Episodes (one per threat, or per threat and key: a structure kind, an item family):

* a signal PRESENT on ``confirm[threat]`` consecutive frames opens an episode and fires;
* while the episode is open nothing fires again for it (one response, one note), except one
  re-fire (``max_refires``) when the first aid failed and the signal is still PRESENT
  ``refire_after_s`` IGT seconds later;
* HOLD (inside the hysteresis band: lava between the enter and exit distance, health between
  the threshold and threshold + margin) keeps an episode open but never opens one;
* ABSENT, or no PRESENT signal, for ``clear_s[threat]`` IGT seconds closes it; it re-arms
  ``cooldown_s`` later (``false_alarm_cooldown_s`` after a first aid said "no threat");
* lava ahead never fires within ``same_spot_radius_blocks`` of an earlier lava episode for
  ``same_spot_cooldown_s``, and never while a lava-work skill runs (``portal.*`` ...).

Freezes and notes are rate-limited (``max_freezes`` per ``freeze_window_s`` IGT): a danger
over the limit still gets its first aid, but no freeze and no note (counted; the next note
says how many were withheld). Need-for-thought threats over the limit are dropped.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence

from rsg.core.directive import RiskPolicy
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView
from rsg.gates.policy import danger_value

from .config import SentinelConfig
from .signals import (
    DANGER,
    OWNED_ALARMS,
    SEVERITY,
    THOUGHT,
    FallTracker,
    Sig,
    Signal,
    Threat,
    aggro_signal,
    exempt_for,
    fire_signal,
    fireball_signal,
    hotbar_families,
    lava_signals,
    low_health_signal,
    matches_any,
    screen_signal,
    structure_signal,
)
from .signals import STRUCTURE_PHASES, STRUCTURE_SKILL_GLOBS
from .table import FIRST_AID

__all__ = ["DangerSentinel", "Decision", "Episode", "UpdateStats"]


@dataclass
class Episode:
    threat: Threat
    key: str = ""
    streak: int = 0  # consecutive frames with PRESENT (before the episode opened)
    open: bool = False
    opened_tick: int = 0
    fired_tick: int = 0
    last_signal_tick: int = 0  # last PRESENT or HOLD
    refires: int = 0
    aid_ok: bool | None = None  # outcome of the last first aid (None: not run / unknown)
    rearm_tick: int = 0  # cannot open before this IGT tick
    where: Any = None


@dataclass(frozen=True)
class Decision:
    threat: Threat
    detail: str
    tick: int
    view_seq: int
    key: str = ""
    refire: int = 0
    freeze: bool = True  # freeze + note allowed by the rate limit
    signal: Signal | None = None
    also: tuple[str, ...] = ()  # other threats / alarms on the same frame (for the note)
    consumed: tuple[str, ...] = ()  # alarm ids consumed on this frame
    withheld: int = 0  # notes withheld by the rate limit since the last note

    @property
    def is_danger(self) -> bool:
        return self.threat in DANGER

    @property
    def episode_key(self) -> tuple[Threat, str]:
        return (self.threat, self.key)


@dataclass
class UpdateStats:
    n: int = 0
    over_budget: int = 0
    max_ms: float = 0.0
    samples: deque = field(default_factory=lambda: deque(maxlen=2048))

    def add(self, ms: float, budget_ms: float) -> None:
        self.n += 1
        self.samples.append(ms)
        self.max_ms = max(self.max_ms, ms)
        if ms > budget_ms:
            self.over_budget += 1

    def pct(self, q: float) -> float:
        if not self.samples:
            return 0.0
        s = sorted(self.samples)
        return s[min(len(s) - 1, int(q * (len(s) - 1) + 0.5))]

    def as_dict(self) -> dict[str, Any]:
        return {"updates": self.n, "p50_ms": round(self.pct(0.5), 3), "p99_ms": round(self.pct(0.99), 3), "max_ms": round(self.max_ms, 3), "over_budget": self.over_budget}


class DangerSentinel:
    def __init__(self, config: SentinelConfig, *, risk: Callable[[], RiskPolicy] = RiskPolicy) -> None:
        self.cfg = config
        self.risk = risk
        self.fall = FallTracker(
            config.fall_onset_blocks,
            config.fall_min_speed_bpt,
            config.teleport_blocks,
            config.fall_fast_speed_bpt,
            slack_ticks=config.fall_plausible_slack_ticks,
            slack_factor=config.fall_plausible_slack_factor,
            slack_blocks=config.fall_plausible_slack_blocks,
        )
        self.fall.harmless_hp = config.fall_harmless_hp
        self.fall.keep_hp = config.fall_keep_hp
        self.episodes: dict[tuple[Threat, str], Episode] = {}
        self.lava_spots: deque[tuple[int, Any]] = deque(maxlen=16)  # (tick, where) of lava episodes
        self.structure_sites: dict[str, tuple[int, Any]] = {}  # kind -> (tick, where) of the last fire
        self.freezes: deque[int] = deque()
        self.withheld = 0
        self.baseline: set[str] = set()  # item families seen in the hotbar
        self.stats = UpdateStats()
        self.counts: dict[str, int] = {}
        self._last_view: tuple[int, Any] | None = None

    # -- helpers ------------------------------------------------------------------------------------------------------
    def _policy(self) -> RiskPolicy:
        try:
            r = self.risk()
        except Exception:  # noqa: BLE001 - playbook defaults (the floors)
            return RiskPolicy()
        return r if isinstance(r, RiskPolicy) else RiskPolicy()

    def _count(self, key: str) -> None:
        self.counts[key] = self.counts.get(key, 0) + 1

    def episode(self, threat: Threat, key: str = "") -> Episode:
        ep = self.episodes.get((threat, key))
        if ep is None:
            ep = self.episodes[(threat, key)] = Episode(threat, key)
        return ep

    def _ticks(self, s: float) -> int:
        return int(round(s * TICKS_PER_SECOND))

    # -- outcomes reported back by the hook ------------------------------------------------------------------------------
    def first_aid_result(self, d: Decision, ok: bool | None, *, false_alarm: bool = False, tick: int | None = None) -> None:
        ep = self.episode(d.threat, d.key)
        ep.aid_ok = ok
        if false_alarm:
            # perception disagreed with the trigger: close the episode and stay quiet for a while
            ep.open = False
            ep.streak = 0
            ep.rearm_tick = (tick if tick is not None else ep.fired_tick) + self._ticks(self.cfg.false_alarm_cooldown_s)
            self._count(f"false_alarm.{d.threat.value}")

    def note_freeze(self, tick: int) -> None:
        self.freezes.append(tick)
        self.withheld = 0

    def _freeze_allowed(self, tick: int) -> bool:
        win = self._ticks(self.cfg.freeze_window_s)
        while self.freezes and (tick - self.freezes[0] > win or tick < self.freezes[0]):
            self.freezes.popleft()
        return len(self.freezes) < self.cfg.max_freezes

    # -- signals ------------------------------------------------------------------------------------------------------
    def _signals(self, view: WorldView, hits: Sequence[Any], running: str | None, *, thought: bool) -> list[Signal]:
        cfg = self.cfg
        pol = self._policy()
        out: list[Signal] = []
        s = self.fall.update(view)
        if s is not None:
            out.append(s)
        enter = float(cfg.lava_enter_blocks if cfg.lava_enter_blocks is not None else pol.lava_avoid_margin_blocks)
        out.extend(lava_signals(view, enter=enter, exit_=enter + cfg.lava_exit_extra_blocks, half_width=cfg.lava_below_half_width_blocks, depth=cfg.lava_below_depth_blocks))
        for fn in (fire_signal,):
            s = fn(view)
            if s is not None:
                out.append(s)
        s = fireball_signal(view, hits, blocks=cfg.fireball_blocks, classes=cfg.fireball_classes)
        if s is not None:
            out.append(s)
        s = aggro_signal(hits)
        if s is not None:
            out.append(s)
        hp = float(cfg.low_health_hp if cfg.low_health_hp is not None else pol.retreat_health_hp)
        s = low_health_signal(view, enter_hp=hp, exit_hp=hp + cfg.low_health_exit_margin_hp)
        if s is not None:
            out.append(s)
        for h in hits:  # alarm.falling: the watchdog's own fall evidence counts as a fall signal ...
            if h.alarm_id == "alarm.falling":
                if self.fall.last_state in ("implausible", "teleport"):
                    # ... unless this very sample is a misread / teleport by the physics check (the
                    # watchdog has no such check: one wrong F3 digit reads as a 4-block drop)
                    self._count("suppressed.fall.implausible_alarm")
                    continue
                if self.fall.last_harmless:
                    # a drop that costs at most fall_harmless_hp at this health (live S1 2026-10-07: 3.3 / 4.0-block
                    # steps down a mountain froze the game and escalated): no freeze, no escalation
                    self._count("suppressed.fall.harmless")
                    continue
                out.append(Signal(Threat.FALL, Sig.PRESENT, h.detail[:60], alarm_id=h.alarm_id, hit=h))
        if thought and cfg.thought_triggers:
            for fn2 in (screen_signal, structure_signal):
                s = fn2(view)
                if s is not None:
                    out.append(s)
            out.extend(self._inventory_signals(view, running))
        return out

    def _inventory_signals(self, view: WorldView, running: str | None) -> list[Signal]:
        death = danger_value(view.death)
        if death is not None and death.dead:
            self.baseline.clear()  # a death empties the hotbar: the death handler and the planner know
            return []
        got = hotbar_families(view)
        if got is None:
            return []
        fams, complete = got
        if running is None:
            # between calls the planner is deciding anyway: only a change during a call is news; the
            # baseline follows the hotbar here so a call starts from what the planner last saw
            if complete:
                self.baseline = set(fams)
            return []
        scr = danger_value(view.screen)
        if scr is not None and getattr(scr.screen, "value", "") not in ("in_game", "pause_menu", "pause_f3esc"):
            return []  # a screen is open: items move legitimately
        out: list[Signal] = []
        for fam in sorted(self.baseline):
            if fam in fams:
                out.append(Signal(Threat.INVENTORY_CHANGE, Sig.ABSENT, key=fam))
            elif not complete:
                continue  # an unread slot may still hold it: no evidence either way
            elif exempt_for(fam, running, self.cfg.inventory_family_exempt_globs, self.cfg.inventory_exempt_globs):
                self.baseline.discard(fam)  # an expected use: the new state is the baseline
            else:
                out.append(Signal(Threat.INVENTORY_CHANGE, Sig.PRESENT, f"{fam} no longer in the hotbar (during {running or 'no skill'})", key=fam))
        self.baseline |= set(fams)
        return out

    # -- the update ----------------------------------------------------------------------------------------------------
    def update(self, view: WorldView, hits: Sequence[Any] = (), *, running: str | None = None, thought: bool = True, escalate_over: Threat | None = None) -> tuple[Decision | None, list[Any]]:
        """One frame. Returns (decision or None, hits not consumed). ``escalate_over``: a first aid
        for that threat is running; only a strictly more severe danger may fire."""
        t0 = time.perf_counter()
        try:
            return self._update(view, hits, running, thought, escalate_over)
        finally:
            self.stats.add((time.perf_counter() - t0) * 1000.0, self.cfg.budget_ms)

    def _update(self, view: WorldView, hits: Sequence[Any], running: str | None, thought: bool, escalate_over: Threat | None) -> tuple[Decision | None, list[Any]]:
        key = (view.seq, view.stamp)
        consumed = [h for h in hits if h.alarm_id in OWNED_ALARMS]
        rest = [h for h in hits if h.alarm_id not in OWNED_ALARMS]
        if key == self._last_view:
            return None, rest
        self._last_view = key
        tick = int(view.clock.igt_ticks)
        signals = self._signals(view, hits, running, thought=thought and escalate_over is None)
        seen: set[tuple[Threat, str]] = set()
        fired: list[tuple[Episode, Signal, int]] = []
        lava_work = matches_any(running, self.cfg.lava_work_skill_globs)
        for s in signals:
            k = (s.threat, s.key)
            if k in seen and s.sig is not Sig.PRESENT:
                continue  # several sources for one threat: PRESENT wins
            seen.add(k)
            ep = self.episode(s.threat, s.key)
            if s.sig is Sig.PRESENT:
                ep.last_signal_tick = tick
                ep.streak += 1
                ep.where = s.where if s.where is not None else ep.where
                if ep.open:
                    if self._refire_due(ep, tick):
                        ep.refires += 1
                        ep.fired_tick = tick
                        fired.append((ep, s, ep.refires))
                    continue
                if ep.streak < self.cfg.confirm_for(s.threat.value) or tick < ep.rearm_tick:
                    continue
                why = self._suppressed(s, running, lava_work, tick, view.phase)
                if why is not None:
                    self._count(f"suppressed.{s.threat.value}.{why}")
                    ep.streak = 0
                    continue
                ep.open, ep.opened_tick, ep.fired_tick, ep.refires, ep.aid_ok = True, tick, tick, 0, None
                fired.append((ep, s, 0))
            elif s.sig is Sig.HOLD:
                ep.streak = 0
                if ep.open:
                    ep.last_signal_tick = tick
            else:
                ep.streak = 0
        self._close_quiet(tick)
        if not fired:
            return None, rest
        fired.sort(key=lambda f: -SEVERITY[f[1].threat])
        ep, sig, refire = fired[0]
        if escalate_over is not None and SEVERITY[sig.threat] <= SEVERITY[escalate_over]:
            # a first aid is running for a threat at least as severe: let it finish; these fire on
            # their next PRESENT frame (the hook re-evaluates the newest frame after the first aid)
            for e, _s, _r in fired:
                self._rearm_now(e)
            return None, rest
        for e, _s2, r in fired[1:]:
            if r == 0:
                self._rearm_now(e)  # named in this note; answered on its next PRESENT frame (a chained first aid)
        also = tuple(dict.fromkeys([f"{s2.threat.value}" for _e, s2, _r in fired[1:]] + [h.alarm_id for h in rest]))[:4]
        if sig.threat is Threat.LAVA_AHEAD or sig.threat is Threat.LAVA_BELOW:
            self.lava_spots.append((tick, sig.where))
        if sig.threat is Threat.STRUCTURE:
            self.structure_sites[sig.key] = (tick, sig.where)
        if sig.threat is Threat.INVENTORY_CHANGE:
            self.baseline.discard(sig.key)
        freeze = self._freeze_allowed(tick)
        if not freeze:
            self.withheld += 1
            self._count(f"rate_limited.{sig.threat.value}")
            if sig.threat in THOUGHT:
                ep.open = False
                return None, rest
        self._count(f"fired.{sig.threat.value}")
        d = Decision(
            threat=sig.threat,
            detail=sig.detail,
            tick=tick,
            view_seq=view.seq,
            key=sig.key,
            refire=refire,
            freeze=freeze,
            signal=sig,
            also=also,
            consumed=tuple(h.alarm_id for h in consumed),
            withheld=self.withheld if freeze else 0,
        )
        # every hit of the firing frame is answered by this response (the note lists them)
        return d, []

    def rearm(self, d: Decision) -> None:
        """A fired decision that was not answered (superseded by a more severe one, or the operator
        holds the game): its episode re-opens on its next PRESENT frame."""
        self._rearm_now(self.episode(d.threat, d.key))

    def _rearm_now(self, ep: Episode) -> None:
        ep.open = False
        ep.streak = max(0, self.cfg.confirm_for(ep.threat.value) - 1)

    def _refire_due(self, ep: Episode, tick: int) -> bool:
        if ep.refires >= self.cfg.max_refires or ep.aid_ok is not False or ep.threat in THOUGHT:
            return False
        return tick - ep.fired_tick >= self._ticks(self.cfg.refire_after_s)

    def _suppressed(self, s: Signal, running: str | None, lava_work: bool, tick: int, phase: str | None = None) -> str | None:
        if s.threat in DANGER and running is not None and matches_any(running, self._handlers(s.threat)):
            return "already_handling"  # the running call is this threat's own first aid (or an equivalent)
        if s.threat is Threat.LAVA_AHEAD:
            if lava_work:
                return "lava_work_skill"
            if s.where is not None:
                win = self._ticks(self.cfg.same_spot_cooldown_s)
                for t, w in self.lava_spots:
                    if w is not None and 0 <= tick - t <= win and _dist(w, s.where) <= self.cfg.same_spot_radius_blocks:
                        return "same_spot"
        if s.threat is Threat.STRUCTURE:
            if matches_any(running, STRUCTURE_SKILL_GLOBS.get(s.key, ())):
                return "structure_skill"
            if phase is not None and phase in STRUCTURE_PHASES.get(s.key, ()):
                return "structure_phase"
            last = self.structure_sites.get(s.key)
            if last is not None:
                t, w = last
                near = w is None or s.where is None or _dist(w, s.where) < self.cfg.structure_new_site_blocks
                if near and 0 <= tick - t <= self._ticks(self.cfg.structure_cooldown_s):
                    return "same_structure"
        if s.threat is Threat.UNKNOWN_SCREEN and running is None:
            return "no_skill_running"
        return None

    def _handlers(self, threat: Threat) -> tuple[str, ...]:
        """Skills that already answer ``threat``: the primary first aid of its reflex-table row (not the
        fallbacks: extinguish running is no answer to standing in lava) plus ``handling_skill_globs``."""
        row = FIRST_AID.get(threat)
        own = (row.aids[0].skill,) if row is not None and row.aids else ()
        return own + tuple(self.cfg.handling_skill_globs.get(threat.value, ()))

    def _close_quiet(self, tick: int) -> None:
        for ep in self.episodes.values():
            if not ep.open:
                continue
            if tick - ep.last_signal_tick >= self._ticks(self.cfg.clear_for(ep.threat.value)) or tick < ep.last_signal_tick:
                ep.open = False
                ep.streak = 0
                ep.rearm_tick = max(ep.rearm_tick, tick + self._ticks(self.cfg.cooldown_s))

    def summary(self) -> dict[str, Any]:
        return {"update": self.stats.as_dict(), "counts": dict(sorted(self.counts.items())), "open": sorted(f"{t.value}:{k}" if k else t.value for (t, k), e in self.episodes.items() if e.open)}


def _dist(a: Any, b: Any) -> float:
    return float(((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2) ** 0.5)


def owned(hits: Iterable[Any]) -> list[Any]:
    return [h for h in hits if h.alarm_id in OWNED_ALARMS]
