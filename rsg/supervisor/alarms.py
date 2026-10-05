"""The frame-rate alarm watchdog over ``alarms.yaml``.

Each alarm has a trigger evaluated on every WorldView. Thresholds named in the trigger
params as ``risk_field_*`` are read from the RiskPolicy in force (so a validated directive
can move them only inside the core bounds); the rest (subtitle keys, bubbles, fall
height, detection class) are core data.

Evidence level: an alarm fires on *danger* evidence (any value-carrying reading, at any
confidence). An unknown reading never fires an alarm; unknown vitals are the invariants'
and gates' business (they fail closed). Each alarm then waits ``refire_s`` of IGT before
it can fire again, and a subtitle older than ``subtitle_fresh_s`` is a lingering line,
not a new sound.

Tier: in the pause tier the action is ``pause`` (the executive presses Esc through the
PauseController and the planner decides with the world frozen); in the realtime tier it is
the alarm's reflex skill, run by the executive under a REFLEX-priority lease.

Data errors fail loudly: every alarm's params are resolved against the default RiskPolicy
and checked for the keys its trigger kind needs when the watchdog is built (``ValueError``).
An evaluator that still raises at run time is reported once per alarm as
``supervisor.executive_error`` instead of being silently treated as "no alarm". A frame
handed in twice (same ``seq`` and stamp) is evaluated once.
"""

from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from rsg.core.catalogs import load_alarms
from rsg.core.directive import RiskPolicy
from rsg.core.events import AlarmRaised, EventBus
from rsg.core.observation import HazardKind
from rsg.core.ruleset import TimingTier
from rsg.core.supervision import AlarmSpec, AlarmTable
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView
from rsg.gates.policy import danger_value

from .config import AlarmConfig
from .events import ExecutiveError

__all__ = ["OVERLAYS", "REQUIRED_PARAMS", "AlarmHit", "AlarmWatchdog", "resolve_risk_params", "validate_alarm"]

PAUSE_ACTION = "pause"
OVERLAYS: frozenset[str] = frozenset({"on_fire", "in_lava", "underwater"})
REQUIRED_PARAMS: dict[str, tuple[str, ...]] = {
    "health_drop": ("hp", "window"),
    "health_below": ("hp",),
    "subtitle": ("key",),
    "hazard": ("hazard", "blocks"),
    "overlay": ("overlay",),
    "air_below": ("bubbles",),
    "falling": ("min_blocks",),
    "detection": ("cls_prefix", "blocks"),
}
"""Trigger kind -> params its evaluator reads (after ``risk_field_*`` resolution)."""
_NUMERIC = frozenset({"hp", "window", "blocks", "bubbles", "min_blocks"})


@dataclass(frozen=True)
class AlarmHit:
    alarm: AlarmSpec
    action: str  # "pause" or a reflex skill name
    detail: str
    tick: int

    @property
    def alarm_id(self) -> str:
        return self.alarm.id

    @property
    def is_pause(self) -> bool:
        return self.action == PAUSE_ACTION


def resolve_risk_params(params: dict[str, Any], risk: RiskPolicy) -> dict[str, Any]:
    """Replace ``risk_field_<x>: <RiskPolicy field>`` entries with ``<x>: value in force``."""
    out: dict[str, Any] = {}
    for k, v in params.items():
        if k.startswith("risk_field_"):
            name = str(v)
            if name not in RiskPolicy.model_fields:
                raise ValueError(f"alarm param {k} names an unknown RiskPolicy field {name!r}")
            out[k[len("risk_field_") :]] = getattr(risk, name)
        else:
            out[k] = v
    return out


def validate_alarm(alarm: AlarmSpec, risk: RiskPolicy | None = None) -> dict[str, Any]:
    """Resolve and check one alarm's params (raises ``ValueError`` naming the alarm on a data error)."""
    kind = alarm.trigger.kind
    if kind not in REQUIRED_PARAMS:
        raise ValueError(f"{alarm.id}: no evaluator for alarm trigger kind {kind!r}")
    try:
        params = resolve_risk_params(dict(alarm.trigger.params), risk or RiskPolicy())
    except ValueError as exc:
        raise ValueError(f"{alarm.id}: {exc}") from exc
    missing = [k for k in REQUIRED_PARAMS[kind] if k not in params]
    if missing:
        raise ValueError(f"{alarm.id}: trigger {kind} needs params {missing}")
    for k in REQUIRED_PARAMS[kind]:
        if k in _NUMERIC:
            try:
                float(params[k])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{alarm.id}: param {k}={params[k]!r} is not a number") from exc
    if kind == "overlay" and str(params["overlay"]) not in OVERLAYS:
        raise ValueError(f"{alarm.id}: unknown overlay {params['overlay']!r} (known: {sorted(OVERLAYS)})")
    if kind == "hazard" and str(params["hazard"]) not in {h.value for h in HazardKind}:
        raise ValueError(f"{alarm.id}: unknown hazard kind {params['hazard']!r}")
    return params


class AlarmWatchdog:
    """Evaluates every alarm on every view; returns the hits and publishes ``AlarmRaised``."""

    def __init__(
        self,
        tier: TimingTier,
        bus: EventBus,
        *,
        risk: Callable[[], RiskPolicy] = RiskPolicy,
        table: AlarmTable | None = None,
        config: AlarmConfig | None = None,
    ) -> None:
        self.tier = tier
        self.bus = bus
        self.risk = risk
        self.table = table or load_alarms()
        self.config = config or AlarmConfig()
        self._last_fire: dict[str, int] = {}
        self._health: deque[tuple[int, float]] = deque()
        self._fall_top: float | None = None
        self._fall_prev: float | None = None
        self._fall_still = 0
        self._evaluators: dict[str, Callable[[WorldView, dict[str, Any], int], str | None]] = {
            "health_drop": self._health_drop,
            "health_below": self._health_below,
            "subtitle": self._subtitle,
            "hazard": self._hazard,
            "overlay": self._overlay,
            "air_below": self._air_below,
            "falling": self._falling,
            "detection": self._detection,
        }
        for a in self.table.alarms:
            if a.trigger.kind not in self._evaluators:
                raise ValueError(f"no evaluator for alarm trigger kind {a.trigger.kind!r}")
            validate_alarm(a)
        self._reported: set[str] = set()
        self._last_view: tuple[int, object] | None = None

    def _policy(self) -> RiskPolicy:
        try:
            r = self.risk()
        except Exception:  # noqa: BLE001 - fall back to the playbook defaults (the floors)
            return RiskPolicy()
        return r if isinstance(r, RiskPolicy) else RiskPolicy()

    def reset(self) -> None:
        self._last_fire.clear()
        self._health.clear()
        self._fall_top = self._fall_prev = None
        self._fall_still = 0

    # -- triggers ------------------------------------------------------------------------------------------------
    @staticmethod
    def _hud(view: WorldView) -> Any | None:
        return danger_value(view.hud)

    def _health_drop(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        hud = self._hud(view)
        if hud is None or hud.health is None:
            return None
        window = int(float(p["window"]) * TICKS_PER_SECOND)
        while self._health and tick - self._health[0][0] > window:
            self._health.popleft()
        self._health.append((tick, float(hud.health)))
        peak = max(h for _t, h in self._health)
        drop = peak - float(hud.health)
        if drop >= float(p["hp"]):
            self._health.clear()
            self._health.append((tick, float(hud.health)))
            return f"health {peak:g} -> {hud.health:g} within {p['window']:g} s"
        return None

    def _health_below(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        hud = self._hud(view)
        if hud is None or hud.health is None:
            return None
        return f"health {hud.health:g} < {p['hp']:g}" if hud.health < float(p["hp"]) else None

    def _subtitle(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        subs = danger_value(view.subtitles)
        if not subs:
            return None
        key = str(p["key"])
        short = key[len("subtitles.") :] if key.startswith("subtitles.") else key
        for s in subs:
            if s.key in (key, short) and (s.age_s is None or s.age_s <= self.config.subtitle_fresh_s):
                return f"subtitle {key} ({s.direction.value})"
        return None

    def _hazard(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        kind = str(p["hazard"])
        limit = float(p["blocks"])
        hz = danger_value(view.hazards) or ()
        for h in hz:
            if h.kind.value == kind and h.distance_est is not None and h.distance_est <= limit:
                return f"{kind} at {h.distance_est:.1f} blocks (margin {limit:g})"
        for d in danger_value(view.detections) or ():
            if d.cls == f"hazard.{kind}" and d.distance_est is not None and d.distance_est <= limit:
                return f"{kind} detection at {d.distance_est:.1f} blocks (margin {limit:g})"
        return None

    def _overlay(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        hud = self._hud(view)
        if hud is None:
            return None
        name = str(p["overlay"])
        flags = {
            "on_fire": bool(hud.on_fire) or bool(hud.in_lava_overlay),
            "in_lava": bool(hud.in_lava_overlay),
            "underwater": bool(hud.underwater),
        }
        if name not in flags:
            raise ValueError(f"unknown overlay {name!r}")
        return f"overlay {name}" if flags[name] else None

    def _air_below(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        hud = self._hud(view)
        if hud is None or hud.air is None:
            return None
        return f"air {hud.air} < {p['bubbles']}" if hud.air < int(p["bubbles"]) else None

    def _falling(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        """F3 Y dropping across samples with no ground: the drop since the top of the descent."""
        f3 = danger_value(view.f3)
        y = None if f3 is None or f3.xyz is None else f3.xyz.y
        hud = self._hud(view)
        if y is None or (hud is not None and hud.mounted):
            self._fall_top = self._fall_prev = None
            self._fall_still = 0
            return None
        prev = self._fall_prev
        self._fall_prev = y
        if prev is None or self._fall_top is None:
            self._fall_top = y
            return None
        if y >= prev - self.config.fall_epsilon_blocks:
            self._fall_still += 1
            if self._fall_still >= self.config.fall_reset_samples:
                self._fall_top = y  # landed: the next descent is measured from here
            return None
        self._fall_still = 0
        drop = self._fall_top - y
        if drop >= float(p["min_blocks"]):
            self._fall_top = y
            return f"falling {drop:.1f} blocks"
        return None

    def _detection(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        pre = str(p["cls_prefix"])
        limit = float(p["blocks"])
        for d in danger_value(view.detections) or ():
            if d.cls.startswith(pre) and d.distance_est is not None and d.distance_est <= limit:
                return f"{d.cls} within {d.distance_est:.1f} blocks"
        return None

    # -- evaluation -------------------------------------------------------------------------------------------------
    def check(self, view: WorldView) -> list[AlarmHit]:
        """Evaluate every alarm on ``view`` (call at frame rate)."""
        key = (view.seq, view.stamp)
        if key == self._last_view:
            return []  # the same frame again (monitor and step loop): already evaluated
        self._last_view = key
        tick = view.clock.igt_ticks
        risk = self._policy()
        refire = int(self.config.refire_s * TICKS_PER_SECOND)
        hits: list[AlarmHit] = []
        for a in self.table.alarms:
            try:
                params = resolve_risk_params(a.trigger.params, risk)
                detail = self._evaluators[a.trigger.kind](view, params, tick)
            except Exception as exc:  # noqa: BLE001 - reported (once per alarm), never silently "no alarm"
                if a.id not in self._reported:
                    self._reported.add(a.id)
                    self.bus.publish(ExecutiveError(step=f"alarm.{a.id}", error=repr(exc)))
                detail = None
            if detail is None:
                continue
            last = self._last_fire.get(a.id)
            if last is not None and tick - last < refire and tick >= last:
                continue
            self._last_fire[a.id] = tick
            action = a.action_for(self.tier)
            self.bus.publish(AlarmRaised(stamp=view.stamp, alarm_id=a.id, action=action, detail=detail))
            hits.append(AlarmHit(alarm=a, action=action, detail=detail, tick=tick))
        return hits

