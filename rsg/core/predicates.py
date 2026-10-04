"""Serializable predicates over a WorldView.

Used for skill preconditions, skill-call abort conditions, phase exit conditions and
deadline conditions. A predicate is referenced by name (``PredicateSpec``) so it can be
logged, put into a directive, or written in YAML; its implementation lives in a
:class:`PredicateRegistry`. Core registers generic predicates; modules register their
own under a namespace (``gates.``, ``nether.``, ``end.`` ...).

A predicate may be undeterminable (returns ``None``) when the reading it needs is
unknown. ``on_unknown`` decides what that means: abort conditions that protect the
player should normally treat unknown as TRUE; exit gates treat unknown as FALSE (a gate
is never passed on missing evidence).
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Callable, Mapping

from pydantic import BaseModel, ConfigDict, Field

from .units import Dimension
from .worldview import WorldView


class OnUnknown(StrEnum):
    TRUE = "true"
    FALSE = "false"


class PredicateSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    on_unknown: OnUnknown | None = None  # override the registered default


PredicateFn = Callable[[WorldView, Mapping[str, Any]], bool | None]


@dataclass(frozen=True)
class PredicateDef:
    name: str
    fn: PredicateFn
    description: str
    default_on_unknown: OnUnknown


@dataclass(frozen=True)
class PredicateResult:
    name: str
    value: bool | None  # raw result (None = undeterminable)
    effective: bool  # after on_unknown


class PredicateRegistry:
    def __init__(self) -> None:
        self._defs: dict[str, PredicateDef] = {}

    def register(
        self,
        name: str,
        fn: PredicateFn,
        description: str,
        default_on_unknown: OnUnknown = OnUnknown.FALSE,
        *,
        replace: bool = False,
    ) -> None:
        if name in self._defs and not replace:
            raise ValueError(f"predicate {name!r} already registered")
        self._defs[name] = PredicateDef(name, fn, description, default_on_unknown)

    def names(self) -> list[str]:
        return sorted(self._defs)

    def describe(self, name: str) -> str:
        return self._defs[name].description

    def validate(self, spec: PredicateSpec) -> None:
        if spec.name not in self._defs:
            raise KeyError(f"unknown predicate {spec.name!r}")

    def evaluate(self, spec: PredicateSpec, view: WorldView) -> PredicateResult:
        d = self._defs.get(spec.name)
        if d is None:
            raise KeyError(f"unknown predicate {spec.name!r}")
        try:
            value = d.fn(view, spec.args)
        except (KeyError, TypeError, ValueError):
            value = None
        policy = spec.on_unknown or d.default_on_unknown
        effective = bool(value) if value is not None else (policy is OnUnknown.TRUE)
        return PredicateResult(spec.name, value, effective)

    def all_true(self, specs: tuple[PredicateSpec, ...] | list[PredicateSpec], view: WorldView) -> bool:
        return all(self.evaluate(s, view).effective for s in specs)


# --- core predicates ---------------------------------------------------------------------------------------


def _health_below(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    h = v.health()
    return None if h is None else h < float(a["hp"])


def _hunger_at_most(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    h = v.hunger()
    return None if h is None else h <= int(a["n"])


def _in_dimension(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    return v.in_dimension(Dimension(a["dimension"]))


def _not_in_dimension(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    r = v.in_dimension(Dimension(a["dimension"]))
    return None if r is None else not r


def _item_at_least(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    c = v.item_count(a["item"], a.get("variant"))
    return None if c is None else c >= int(a["n"])


def _item_below(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    c = v.item_count(a["item"], a.get("variant"))
    return None if c is None else c < int(a["n"])


def _screen_is(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    s = v.screen.value_or_none()
    return None if s is None else s.screen.value == a["screen"]


def _subtitle_seen(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    return v.subtitle_seen(a["key"], a.get("within_s"))


def _detection_within(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    dets = v.detections.value_or_none()
    if dets is None:
        return None
    lim = float(a["blocks"])
    pre = a["cls_prefix"]
    return any(d.cls.startswith(pre) and d.distance_est is not None and d.distance_est <= lim for d in dets)


def _on_fire(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    hud = v.hud.value_or_none()
    return None if hud is None else hud.on_fire


def _dead(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    d = v.death.value_or_none()
    return None if d is None else d.dead


def _phase_is(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    return v.phase == a["phase"]


def _milestone_reached(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    return v.milestones.reached(a["milestone"])


def _igt_minutes_at_least(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    return v.clock.igt_ticks / 1200.0 >= float(a["minutes"])


def _day_time_at_least(v: WorldView, a: Mapping[str, Any]) -> bool | None:
    t = v.clock.day_time_ticks
    return None if t is None else t >= int(a["tick"])


CORE_PREDICATES: tuple[tuple[str, PredicateFn, str, OnUnknown], ...] = (
    ("core.always", lambda v, a: True, "always true", OnUnknown.FALSE),
    ("core.never", lambda v, a: False, "always false", OnUnknown.FALSE),
    ("core.health_below", _health_below, "HUD health < args.hp", OnUnknown.FALSE),
    ("core.hunger_at_most", _hunger_at_most, "HUD hunger <= args.n", OnUnknown.FALSE),
    ("core.in_dimension", _in_dimension, "dimension == args.dimension", OnUnknown.FALSE),
    ("core.not_in_dimension", _not_in_dimension, "dimension != args.dimension", OnUnknown.FALSE),
    ("core.item_at_least", _item_at_least, "verified count(args.item, args.variant) >= args.n", OnUnknown.FALSE),
    ("core.item_below", _item_below, "verified count(args.item, args.variant) < args.n", OnUnknown.FALSE),
    ("core.screen_is", _screen_is, "open screen type == args.screen", OnUnknown.FALSE),
    ("core.subtitle_seen", _subtitle_seen, "subtitle args.key seen (within args.within_s)", OnUnknown.FALSE),
    ("core.detection_within", _detection_within, "detection with class prefix within args.blocks", OnUnknown.FALSE),
    ("core.on_fire", _on_fire, "fire overlay visible", OnUnknown.FALSE),
    ("core.dead", _dead, "death screen visible", OnUnknown.FALSE),
    ("core.phase_is", _phase_is, "supervisor phase == args.phase", OnUnknown.FALSE),
    ("core.milestone_reached", _milestone_reached, "milestone args.milestone recorded", OnUnknown.FALSE),
    ("core.igt_minutes_at_least", _igt_minutes_at_least, "IGT >= args.minutes", OnUnknown.FALSE),
    ("core.day_time_at_least", _day_time_at_least, "estimated day time >= args.tick", OnUnknown.FALSE),
)


def default_registry() -> PredicateRegistry:
    reg = PredicateRegistry()
    for name, fn, desc, unk in CORE_PREDICATES:
        reg.register(name, fn, desc, unk)
    return reg
