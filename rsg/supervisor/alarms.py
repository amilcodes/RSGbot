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

Subtitle keys. ``alarms.yaml`` writes keys with the ``subtitles.`` prefix; pixel perception
emits the stem (``entity.zombie.ambient``), or the sound event when its sound-event index
maps the stem to exactly one event, or ``None`` when the rendered text is shared by several
keys or the stem by several events (the magma cube's squish and jump). :class:`SubtitleMatcher`
therefore accepts the prefixed key, the stem, every event listed in the alarm's ``events``
and, only for a reading whose key is ``None``, the rendered text from the client's own
language table (``AlarmWatchdog(lang=...)``, ``JarAssetSource.lang()``; never typed in).

Hostile-mob subtitle alarms (``alarm.hostile.*``) carry ``mob_class``, ``threat_kind``,
``severity`` (``attack`` / ``presence``), ``max_age_s`` and ``refire_s`` in their params. A hit
keeps the matched :class:`~rsg.core.observation.Subtitle` (its arrow and age) with the facing
yaw and position at the hit frame, which the threat response needs to localise the sound.
Presence alarms stay quiet while the ``survival.enclosure`` reading confidently says the
player is walled in and roofed (the mob cannot reach; it is heard through the walls), and
:meth:`AlarmWatchdog.suppress` silences the *presence* alarms of a mob class (or one alarm id)
for a quiet window after the threat response resolved it, only while the player stays within
``radius`` blocks of where the window was opened. Attack lines (shoots, angry, attacks), the
``seen_*`` sightings and the damage alarms are never suppressed: a mob that was walled off and
re-angers, or one that walks up after the shelter was reopened, raises its alarm as usual.

Data errors fail loudly: every alarm's params are resolved against the default RiskPolicy
and checked for the keys its trigger kind needs when the watchdog is built (``ValueError``).
An evaluator that still raises at run time is reported once per alarm as
``supervisor.executive_error`` instead of being silently treated as "no alarm". A frame
handed in twice (same ``seq`` and stamp) is evaluated once.
"""

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from rsg.core.catalogs import load_alarms
from rsg.core.directive import RiskPolicy
from rsg.core.events import AlarmRaised, EventBus
from rsg.core.observation import HazardKind, Subtitle
from rsg.core.ruleset import TimingTier
from rsg.core.supervision import AlarmSpec, AlarmTable
from rsg.core.units import Vec3
from rsg.core.version import TICKS_PER_SECOND
from rsg.core.worldview import WorldView
from rsg.gates.policy import confident_value, danger_value

from .config import AlarmConfig
from .events import ExecutiveError

__all__ = [
    "HOSTILE_PREFIX",
    "OVERLAYS",
    "REQUIRED_PARAMS",
    "SEVERITIES",
    "THREAT_KINDS",
    "AlarmHit",
    "AlarmWatchdog",
    "SubtitleMatcher",
    "resolve_risk_params",
    "subtitle_stem",
    "validate_alarm",
]

PAUSE_ACTION = "pause"
HOSTILE_PREFIX = "alarm.hostile."
ENCLOSURE_EXTRA = "survival.enclosure"
SUBTITLE_PREFIX = "subtitles."
SEVERITIES: frozenset[str] = frozenset({"attack", "presence", "seen"})
QUIET_SEVERITIES: frozenset[str] = frozenset({"presence", "seen"})
"""Severities that do not interrupt a protected skill and stay quiet inside a verified shelter."""
THREAT_KINDS: frozenset[str] = frozenset(
    {"melee", "melee_climber", "melee_launch", "melee_wither", "ranged", "ranged_magic", "neutral_aggro", "contact", "swarm", "explosive"}
)
"""``threat_kind`` values of the hostile subtitle alarms (the threat response's mob classes)."""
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
_OPTIONAL_NUMERIC = ("max_age_s", "refire_s")


def subtitle_stem(key: str) -> str:
    """``subtitles.entity.zombie.ambient`` -> ``entity.zombie.ambient`` (other keys unchanged)."""
    return key[len(SUBTITLE_PREFIX) :] if key.startswith(SUBTITLE_PREFIX) else key


class SubtitleMatcher:
    """Does a subtitle reading show an alarm's key, in any of the forms perception emits?

    ``lang`` is the client's own language table (``subtitles.*`` key -> rendered text); it is
    consulted only for readings whose ``key`` is ``None`` (shared text or shared stem)."""

    def __init__(self, lang: Mapping[str, str] | None = None) -> None:
        self.lang: Mapping[str, str] = dict(lang or {})

    @staticmethod
    def accepted_keys(params: Mapping[str, Any]) -> frozenset[str]:
        key = str(params["key"])
        stem = subtitle_stem(key)
        keys = {key, stem, SUBTITLE_PREFIX + stem}
        for ev in params.get("events") or ():
            keys.add(str(ev))
        return frozenset(keys)

    def text_for(self, params: Mapping[str, Any]) -> str | None:
        key = str(params["key"])
        return self.lang.get(key if key.startswith(SUBTITLE_PREFIX) else SUBTITLE_PREFIX + key)

    def matches(self, sub: Subtitle, params: Mapping[str, Any]) -> bool:
        if sub.key is not None:
            return sub.key in self.accepted_keys(params)
        text = self.text_for(params)
        return text is not None and sub.text == text


@dataclass(frozen=True)
class AlarmHit:
    alarm: AlarmSpec
    action: str  # "pause" or a reflex skill name
    detail: str
    tick: int
    subtitle: Subtitle | None = None  # the matched subtitle line (its arrow and age), subtitle alarms only
    facing_yaw: float | None = None  # F3 yaw at the hit frame (the arrow is relative to it)
    facing_pitch: float | None = None  # F3 pitch at the hit frame (the vanilla arrow is computed from the 3-D look vector)
    position: Vec3 | None = None  # F3 position at the hit frame
    params: Mapping[str, Any] = field(default_factory=dict)  # the trigger params resolved at the hit

    @property
    def alarm_id(self) -> str:
        return self.alarm.id

    @property
    def is_pause(self) -> bool:
        return self.action == PAUSE_ACTION

    @property
    def is_hostile(self) -> bool:
        """A hostile-mob subtitle alarm (``alarm.hostile.*``)."""
        return self.alarm.id.startswith(HOSTILE_PREFIX)

    @property
    def mob_class(self) -> str | None:
        v = self.params.get("mob_class")
        return None if v is None else str(v)

    @property
    def severity(self) -> str | None:
        v = self.params.get("severity")
        return None if v is None else str(v)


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
    for k in _OPTIONAL_NUMERIC:
        if k in params:
            try:
                v = float(params[k])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{alarm.id}: param {k}={params[k]!r} is not a number") from exc
            if not math.isfinite(v) or v < 0:
                raise ValueError(f"{alarm.id}: param {k}={v} must be a finite number >= 0")
    if alarm.id.startswith(HOSTILE_PREFIX):
        missing = [k for k in ("mob_class", "threat_kind", "severity") if k not in params]
        if missing:
            raise ValueError(f"{alarm.id}: a hostile alarm needs params {missing}")
        if str(params["severity"]) not in SEVERITIES:
            raise ValueError(f"{alarm.id}: unknown severity {params['severity']!r} (known: {sorted(SEVERITIES)})")
        if str(params["threat_kind"]) not in THREAT_KINDS:
            raise ValueError(f"{alarm.id}: unknown threat_kind {params['threat_kind']!r} (known: {sorted(THREAT_KINDS)})")
    if kind == "subtitle":
        ev = params.get("events", [])
        if not isinstance(ev, (list, tuple)) or not all(isinstance(e, str) and e for e in ev):
            raise ValueError(f"{alarm.id}: param events must be a list of sound-event names")
        if "severity" in params and str(params["severity"]) not in SEVERITIES:
            raise ValueError(f"{alarm.id}: unknown severity {params['severity']!r} (known: {sorted(SEVERITIES)})")
        if "threat_kind" in params and str(params["threat_kind"]) not in THREAT_KINDS:
            raise ValueError(f"{alarm.id}: unknown threat_kind {params['threat_kind']!r} (known: {sorted(THREAT_KINDS)})")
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
        lang: Mapping[str, str] | None = None,
    ) -> None:
        self.tier = tier
        self.bus = bus
        self.risk = risk
        self.table = table or load_alarms()
        self.config = config or AlarmConfig()
        self.matcher = SubtitleMatcher(lang)
        self._suppressed: dict[str, tuple[int, Vec3 | None, float | None]] = {}  # mob class or alarm id -> (end tick, where, radius)
        self._pos: Vec3 | None = None  # F3 position of the frame being evaluated
        self._matched: Subtitle | None = None  # the subtitle the last subtitle evaluation matched
        self._last_fire: dict[str, int] = {}
        self._healths: dict[str, deque[tuple[int, float]]] = {}  # per health_drop alarm: (tick, health) samples in its window
        self._current: str = ""  # the alarm being evaluated (per-alarm evaluator state)
        self._fall_top: float | None = None
        self._fall_prev: float | None = None
        self._fall_still = 0
        self._descent_top: float | None = None  # top of the current descent (any size), for explained damage
        self._descent_prev: float | None = None
        self.last_landing: tuple[int, float] | None = None  # (IGT tick, blocks fallen) of the last landing after 2+ blocks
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

    @property
    def _health(self) -> deque[tuple[int, float]]:
        """The health samples of ``alarm.health_drop`` (tests and diagnostics)."""
        return self._healths.setdefault("alarm.health_drop", deque())

    def reset(self) -> None:
        self._last_fire.clear()
        self._healths.clear()
        self._fall_top = self._fall_prev = None
        self._fall_still = 0
        self._descent_top = self._descent_prev = None
        self.last_landing = None
        self._suppressed.clear()

    def set_lang(self, lang: Mapping[str, str] | None) -> None:
        """Install the client's language table (the runner passes ``JarAssetSource.lang()``)."""
        self.matcher = SubtitleMatcher(lang)

    # -- quiet windows ---------------------------------------------------------------------------------------------
    def suppress(self, target: str, until_tick: int, *, at: Vec3 | None = None, radius: float | None = None) -> None:
        """Silence the presence alarms of a mob class (``"zombie"``) or one alarm id until IGT ``until_tick``,
        and only while the player stays within ``radius`` blocks of ``at`` (both given).

        Only presence-severity hostile alarms are ever silenced: an attack line, a sighting
        (``seen_*``), a damage, fire or fall alarm is not."""
        cur = self._suppressed.get(target)
        if at is not None or cur is None:
            self._suppressed[target] = (int(until_tick), at, radius)  # a new window where the player stands now
        elif until_tick > cur[0]:
            self._suppressed[target] = (int(until_tick), cur[1], cur[2])

    def suppressed(self, alarm: AlarmSpec, params: Mapping[str, Any], tick: int, pos: Vec3 | None = None) -> bool:
        if not alarm.id.startswith(HOSTILE_PREFIX) or str(params.get("severity")) != "presence":
            return False
        here = pos if pos is not None else self._pos
        for target in (alarm.id, str(params.get("mob_class", ""))):
            entry = self._suppressed.get(target)
            if entry is None:
                continue
            until, at, radius = entry
            moved = at is not None and radius is not None and here is not None and here.distance(at) > radius
            if tick < until and until - tick <= 24000 * 10 and not moved:
                return True
            del self._suppressed[target]  # expired, the player left the spot (or the clock went backwards)
        return False

    def _enclosed(self, view: WorldView) -> bool:
        """The ``survival.enclosure`` reading confidently says walled in and roofed."""
        v = confident_value(view.extra(ENCLOSURE_EXTRA), self._policy().min_perception_confidence)
        if v is None:
            return False
        get = v.get if isinstance(v, dict) else (lambda k, d=None: getattr(v, k, d))
        return get("walled_in") is True and get("roofed") is True

    # -- triggers ------------------------------------------------------------------------------------------------
    @staticmethod
    def _hud(view: WorldView) -> Any | None:
        return danger_value(view.hud)

    def _health_drop(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        hud = self._hud(view)
        if hud is None or hud.health is None:
            return None
        window = int(float(p["window"]) * TICKS_PER_SECOND)
        samples = self._healths.setdefault(self._current, deque())
        while samples and tick - samples[0][0] > window:
            samples.popleft()
        samples.append((tick, float(hud.health)))
        peak = max(h for _t, h in samples)
        drop = peak - float(hud.health)
        if drop >= float(p["hp"]):
            samples.clear()
            samples.append((tick, float(hud.health)))
            return f"health {peak:g} -> {hud.health:g} within {p['window']:g} s"
        return None

    def _health_below(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        hud = self._hud(view)
        if hud is None or hud.health is None:
            return None
        return f"health {hud.health:g} < {p['hp']:g}" if hud.health < float(p["hp"]) else None

    def _subtitle(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        self._matched = None
        subs = danger_value(view.subtitles)
        if not subs:
            return None
        key = str(p["key"])
        fresh = float(p["max_age_s"]) if "max_age_s" in p else self.config.subtitle_fresh_s
        best: Subtitle | None = None
        for s in subs:
            if not self.matcher.matches(s, p):
                continue
            if s.age_s is not None and s.age_s > fresh:
                continue
            if best is None or (s.age_s or 0.0) < (best.age_s or 0.0):
                best = s
        if best is None:
            return None
        self._matched = best
        return f"subtitle {key} ({best.direction.value})"

    def _hazard(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        kind = str(p["hazard"])
        limit = float(p["blocks"])
        hz = danger_value(view.hazards) or ()
        if kind == HazardKind.LAVA.value and hz:
            from .sentinel.signals import pixel_lava_refuted

            if pixel_lava_refuted(view, danger_value(view.f3), limit):
                hz = ()  # the F3 block light rules out lava this close: a pixel false positive (a rose bush)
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

    def _track_descent(self, y: float | None, tick: int) -> None:
        """Remember the last landing after a fall of 2+ blocks (fall damage explains a health drop then)."""
        if y is None:
            self._descent_top = self._descent_prev = None
            return
        prev = self._descent_prev
        self._descent_prev = y
        if prev is None or self._descent_top is None:
            self._descent_top = y
            return
        if y < prev - self.config.fall_epsilon_blocks:
            return  # still descending
        drop = self._descent_top - y
        if drop >= 2.0:
            self.last_landing = (tick, drop)
        self._descent_top = y

    def descent_blocks(self) -> float:
        """Blocks dropped so far in the descent still in progress (0 when level or unknown). The frame
        that shows the landing is still "descending" for :meth:`_track_descent` (its Y is below the
        previous sample's), so ``last_landing`` is only set one sample later; damage read on that very
        frame (live S1b 2026-10-07: a 6-block fall, alarm.hit_taken 4 ticks after alarm.falling) is
        explained by this instead."""
        if self._descent_top is None or self._descent_prev is None:
            return 0.0
        return max(0.0, self._descent_top - self._descent_prev)

    def _falling(self, view: WorldView, p: dict[str, Any], tick: int) -> str | None:
        """F3 Y dropping across samples with no ground: the drop since the top of the descent."""
        f3 = danger_value(view.f3)
        y = None if f3 is None or f3.xyz is None else f3.xyz.y
        self._track_descent(y, tick)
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
            from .sentinel.signals import fall_is_harmless

            health = getattr(hud, "health", None) if hud is not None else None
            if fall_is_harmless(drop, health, keep_hp=self._policy().retreat_health_hp):
                # a step down a ledge that costs at most a heart at this health (live S1 2026-10-07: 3.3 / 4.0-block
                # drops down a mountain paused the game): no alarm; the top is kept, so a deeper fall still fires
                return None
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
        default_refire = int(self.config.refire_s * TICKS_PER_SECOND)
        enclosed: bool | None = None
        f3 = danger_value(view.f3)
        yaw = None if f3 is None or f3.facing is None else f3.facing.yaw
        pitch = None if f3 is None or f3.facing is None else f3.facing.pitch
        pos = None if f3 is None else f3.xyz
        self._pos = pos
        hits: list[AlarmHit] = []
        for a in self.table.alarms:
            params: dict[str, Any] = {}
            self._matched = None
            self._current = a.id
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
            matched = self._matched
            if self.suppressed(a, params, tick, pos):
                continue
            if a.id.startswith(HOSTILE_PREFIX) and params.get("severity") in QUIET_SEVERITIES:
                if enclosed is None:
                    enclosed = self._enclosed(view)
                if enclosed:
                    continue  # heard through the walls of a verified shelter
            refire = int(float(params["refire_s"]) * TICKS_PER_SECOND) if "refire_s" in params else default_refire
            last = self._last_fire.get(a.id)
            if last is not None and tick - last < refire and tick >= last:
                continue
            self._last_fire[a.id] = tick
            action = a.action_for(self.tier)
            self.bus.publish(AlarmRaised(stamp=view.stamp, alarm_id=a.id, action=action, detail=detail))
            hits.append(AlarmHit(alarm=a, action=action, detail=detail, tick=tick, subtitle=matched, facing_yaw=yaw, facing_pitch=pitch, position=pos, params=params))
        return hits

