"""Shared plumbing for the calculators: fact access with bookkeeping, result building and
the calculator registry that :mod:`rsg.calculators.tools` exposes to the strategist.

Every calculator is a pure function ``fn(facts: FactBase, **kwargs) -> CalcResult``. It
reads game numbers only through a :class:`FactReader`, which records every fact id used,
every conservative value substituted for an untested or conflicting fact, and every local
default from :mod:`rsg.calculators.pending`. :meth:`FactReader.result` turns that record
into the ``fact_ids_used`` and ``notes`` of the :class:`~rsg.core.knowledge.CalcResult`.

The :func:`calculator` decorator registers a function under a tool-safe name
(``^[a-z0-9_]+$``, accepted by every LLM tool API) and derives a strict pydantic
parameter model from the function signature (``Annotated[..., Field(description=...)]``
parameters become documented JSON-schema properties). Parameters listed in
``context_params`` (for example the game-data source of the loot calculators) are
injected by the toolbox and never appear in the schema.

Tool descriptions (and parameter descriptions) may cite game numbers as ``{{fact.id}}``
placeholders; :func:`render_fact_placeholders` fills them from the fact base the toolbox
is bound to (or the pending local default), so prompt text never goes stale when a fact
or a validation overlay changes.

Errors: problems with the fact base or game data (a malformed fact, an inconsistent table,
a formula that does not evaluate) raise :class:`CalculatorDataError`, which the toolbox
keeps apart from argument errors so the strategist is not told to "fix its arguments"
when the configuration is at fault.
"""

import inspect
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, get_type_hints

from pydantic import BaseModel, ConfigDict, create_model

from rsg.core.errors import RsgError
from rsg.core.knowledge import CalcResult, FactBase, FactLookup, FactValue

from .pending import PENDING_FACTS

Method = Literal["closed_form", "monte_carlo", "lookup", "bayesian"]
TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
DEFAULT_SEED = 1161  # deterministic default; every Monte Carlo result records the seed it used
PLACEHOLDER_RE = re.compile(r"\{\{([a-z0-9_.]+)\}\}")


class CalculatorDataError(RsgError, ValueError):
    """The fact base or game data cannot support the calculation (not the caller's arguments).

    Subclasses :class:`ValueError` for callers that already catch it; the toolbox reports
    it separately from :class:`~rsg.calculators.tools.ToolArgumentError`.
    """


class FactShapeError(CalculatorDataError, TypeError):
    """A fact has the wrong shape for the calculator (e.g. a formula where a number is needed)."""


def survives(damage: float, hp: float, margin_hp: float) -> bool:
    """True when taking ``damage`` at ``hp`` leaves AT LEAST ``margin_hp`` health; with a zero
    margin the player must keep strictly positive health (0 HP is death, never "safe")."""
    left = hp - damage
    return left >= margin_hp if margin_hp > 0 else left > 0


def clamp_probability(p: float) -> float:
    """Clamp floating-point drift (e.g. 1.0000000000000249 after a long DP) into [0, 1]."""
    return min(1.0, max(0.0, float(p)))


class PendingFactMissing(CalculatorDataError, KeyError):
    """A calculator asked for a fact id that is neither in the fact base nor a pending default."""

    def __str__(self) -> str:  # KeyError would quote the message
        return str(self.args[0]) if self.args else ""


class FactReader:
    """Fact access for one calculator call; remembers what it read."""

    def __init__(self, facts: FactBase) -> None:
        self.facts = facts
        self._used: list[str] = []
        self._conservative: list[str] = []
        self._pending: list[str] = []

    # -- fact base ---------------------------------------------------------------------------------
    def lookup(self, fact_id: str) -> FactLookup:
        lk = self.facts.value(fact_id)
        if fact_id not in self._used:
            self._used.append(fact_id)
        if lk.used_conservative and fact_id not in self._conservative:
            self._conservative.append(fact_id)
        return lk

    def value(self, fact_id: str) -> FactValue:
        return self.lookup(fact_id).value

    def record(self, fact_id: str) -> None:
        """List ``fact_id`` as consulted without reading its value (e.g. replaced by an override)."""
        if fact_id not in self._used:
            self._used.append(fact_id)

    def num(self, fact_id: str) -> float:
        v = self.value(fact_id)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise FactShapeError(f"fact {fact_id} is not numeric (value {v!r})")
        return float(v)

    def pair(self, fact_id: str) -> tuple[float, float]:
        v = self.value(fact_id)
        if not isinstance(v, (list, tuple)) or len(v) != 2:
            raise FactShapeError(f"fact {fact_id} is not a two-element range (value {v!r})")
        lo, hi = float(v[0]), float(v[1])
        if hi < lo:
            raise CalculatorDataError(f"fact {fact_id} range is reversed: {v!r}")
        return lo, hi

    def mapping(self, fact_id: str) -> dict[str, Any]:
        v = self.value(fact_id)
        if not isinstance(v, dict):
            raise FactShapeError(f"fact {fact_id} is not a mapping (value {v!r})")
        return v

    def text(self, fact_id: str) -> str:
        v = self.value(fact_id)
        if not isinstance(v, str):
            raise FactShapeError(f"fact {fact_id} is not a string (value {v!r})")
        return v

    # -- local defaults pending a core fact ---------------------------------------------------------
    def pending(self, fact_id: str) -> FactValue:
        """Value of a fact the core base may not carry yet: the fact base wins when present."""
        if fact_id in self.facts:
            return self.value(fact_id)
        if fact_id not in PENDING_FACTS:
            raise PendingFactMissing(f"{fact_id} is neither a known fact nor a pending local default")
        if fact_id not in self._pending:
            self._pending.append(fact_id)
        return PENDING_FACTS[fact_id].value

    def pending_num(self, fact_id: str) -> float:
        v = self.pending(fact_id)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise FactShapeError(f"{fact_id} is not numeric (value {v!r})")
        return float(v)

    # -- results -----------------------------------------------------------------------------------
    @property
    def used(self) -> tuple[str, ...]:
        return tuple(self._used)

    @property
    def conservative(self) -> tuple[str, ...]:
        return tuple(self._conservative)

    @property
    def pending_used(self) -> tuple[str, ...]:
        return tuple(self._pending)

    def result(
        self,
        value: Any,
        method: Method,
        *,
        samples: int | None = None,
        seed: int | None = None,
        notes: str | list[str] = "",
    ) -> CalcResult:
        parts = [notes] if isinstance(notes, str) else list(notes)
        if self._conservative:
            parts.append("conservative values used for untested/conflicting facts: " + ", ".join(self._conservative))
        if self._pending:
            parts.append(
                "local defaults pending a core fact: "
                + ", ".join(f"{p}={PENDING_FACTS[p].value!r} ({PENDING_FACTS[p].kind})" for p in self._pending)
            )
        return CalcResult(
            value=_jsonable(value),
            fact_ids_used=self.used,
            method=method,
            samples=samples,
            seed=seed,
            notes="; ".join(p for p in parts if p),
        )


def _jsonable(v: Any, *, digits: int | None = None) -> Any:
    """Convert numpy scalars/arrays, models and tuples into plain JSON types.

    ``digits`` rounds floats to that many significant digits (the tool layer uses 6 to
    keep model context compact); ``None`` keeps full precision for programmatic callers.
    Non-finite floats become ``None`` (NaN) or the strings ``"inf"`` / ``"-inf"``.
    """
    if isinstance(v, BaseModel):
        return _jsonable(v.model_dump(mode="json"), digits=digits)
    if isinstance(v, dict):
        return {str(k): _jsonable(x, digits=digits) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x, digits=digits) for x in v]
    if hasattr(v, "tolist") and not isinstance(v, (str, bytes)):
        return _jsonable(v.tolist(), digits=digits)
    if isinstance(v, bool) or v is None or isinstance(v, (str, int)):
        return v
    if isinstance(v, float):
        if not math.isfinite(v):
            return None if math.isnan(v) else ("inf" if v > 0 else "-inf")
        if digits is None or abs(v) >= 10**digits:
            return v
        return float(f"{v:.{digits}g}")
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return _jsonable(f, digits=digits)


def compact(v: Any, digits: int = 6) -> Any:
    """JSON-ready copy of ``v`` with floats rounded to ``digits`` significant digits."""
    return _jsonable(v, digits=digits)


# --- registry --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CalculatorSpec:
    """A registered calculator. Satisfies :class:`rsg.core.knowledge.Calculator`."""

    name: str
    description: str
    fn: Callable[..., CalcResult]
    params_model: type[BaseModel]
    context_params: tuple[str, ...] = ()
    category: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)

    def __call__(self, facts: FactBase, **kwargs: Any) -> CalcResult:
        return self.fn(facts, **kwargs)

    def call_json(self, facts: FactBase, args: dict[str, Any], context: dict[str, Any] | None = None) -> CalcResult:
        """Validate JSON ``args`` against the parameter model, inject context, then call."""
        params = self.params_model.model_validate(args or {})
        kwargs = {name: getattr(params, name) for name in type(params).model_fields}
        for name in self.context_params:
            if context and name in context:
                kwargs[name] = context[name]
        return self.fn(facts, **kwargs)

    def input_schema(self) -> dict[str, Any]:
        return inline_refs(self.params_model.model_json_schema())


REGISTRY: dict[str, CalculatorSpec] = {}


def calculator(
    name: str,
    description: str,
    *,
    context_params: tuple[str, ...] = (),
    category: str = "",
) -> Callable[[Callable[..., CalcResult]], CalculatorSpec]:
    """Register ``fn(facts, **kwargs) -> CalcResult`` as a strategist tool named ``name``."""
    if not TOOL_NAME_RE.match(name):
        raise ValueError(f"calculator name {name!r} must match {TOOL_NAME_RE.pattern}")

    def deco(fn: Callable[..., CalcResult]) -> CalculatorSpec:
        if name in REGISTRY:
            raise ValueError(f"duplicate calculator name {name!r}")
        hints = get_type_hints(fn, include_extras=True)
        fields: dict[str, Any] = {}
        sig = inspect.signature(fn)
        params = list(sig.parameters.values())
        if not params or params[0].name != "facts":
            raise TypeError(f"calculator {name}: first parameter must be 'facts'")
        for p in params[1:]:
            if p.kind is not inspect.Parameter.KEYWORD_ONLY:
                raise TypeError(f"calculator {name}: parameter {p.name!r} must be keyword-only")
            if p.name in context_params:
                continue
            default = ... if p.default is inspect.Parameter.empty else p.default
            fields[p.name] = (hints.get(p.name, Any), default)
        model = create_model(  # type: ignore[call-overload]
            "".join(part.title() for part in name.split("_")) + "Params",
            __config__=ConfigDict(extra="forbid", arbitrary_types_allowed=False),
            **fields,
        )
        spec = CalculatorSpec(
            name=name,
            description=description,
            fn=fn,
            params_model=model,
            context_params=context_params,
            category=category or fn.__module__.rsplit(".", 1)[-1],
        )
        REGISTRY[name] = spec
        return spec

    return deco


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline ``$ref``/``$defs`` so every LLM tool API accepts the schema; drop titles."""
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                ref = node["$ref"].rsplit("/", 1)[-1]
                merged = {**walk(defs[ref]), **{k: walk(v) for k, v in node.items() if k != "$ref"}}
                return merged
            return {k: walk(v) for k, v in node.items() if k not in ("$defs", "title")}
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    out = walk(schema)
    out.setdefault("type", "object")
    out.setdefault("properties", {})
    out["additionalProperties"] = False
    return out


def _format_fact_value(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (list, tuple)):
        return "-".join(_format_fact_value(x) for x in v) if len(v) == 2 else ", ".join(_format_fact_value(x) for x in v)
    return f"{v:g}" if isinstance(v, float) else str(v)


def render_fact_placeholders(text: str, facts: FactBase) -> str:
    """Replace every ``{{fact.id}}`` in ``text`` with that fact's value (effective, conservative
    when needed) or, failing that, its pending local default. Unknown ids are left verbatim."""

    def sub(m: "re.Match[str]") -> str:
        fid = m.group(1)
        if fid in facts:
            return _format_fact_value(facts.value(fid).value)
        if fid in PENDING_FACTS:
            return _format_fact_value(PENDING_FACTS[fid].value)
        return m.group(0)

    return PLACEHOLDER_RE.sub(sub, text)


def render_schema_placeholders(node: Any, facts: FactBase) -> Any:
    """:func:`render_fact_placeholders` over every string in a JSON schema / description dict."""
    if isinstance(node, str):
        return render_fact_placeholders(node, facts)
    if isinstance(node, dict):
        return {k: render_schema_placeholders(v, facts) for k, v in node.items()}
    if isinstance(node, list):
        return [render_schema_placeholders(x, facts) for x in node]
    return node


def quantile_from_cdf(cdf: Any, q: float) -> int | None:
    """Smallest n >= 1 with ``cdf[n-1] >= q`` (``cdf[i]`` = P(done within i+1 steps)); None if never."""
    for i, c in enumerate(cdf):
        if c >= q - 1e-12:
            return i + 1
    return None
