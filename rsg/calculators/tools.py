"""The calculators as strategist tools: JSON-schema descriptions and a dispatcher.

The strategist (``rsg.strategist.tools``) exposes every registered calculator to the model,
so game numbers come from code over the fact base instead of recall:

* :func:`tool_descriptions` returns one description per calculator in the Anthropic
  (``name`` / ``description`` / ``input_schema``) or OpenAI (chat ``function`` or Responses
  ``function``) shape. Schemas are strict (``additionalProperties: false``) with every
  ``$ref`` inlined.
* :class:`CalculatorToolbox` binds a :class:`~rsg.core.knowledge.FactBase` (the runner passes
  the knowledge module's full fact base) and the optional game-data source used by the loot
  calculators, validates JSON arguments and returns the :class:`CalcResult`.
* :func:`call_tool` is the one-shot convenience (core facts unless given).

Tool and parameter descriptions cite game numbers as ``{{fact.id}}`` placeholders, rendered
from the bound fact base (:meth:`CalculatorToolbox.descriptions`) or the core facts
(:func:`tool_descriptions` without ``facts``), so prompt text follows facts and overlays.

Errors are typed so the caller can hand them back to the model: :class:`UnknownTool`,
:class:`ToolArgumentError` (schema or semantic validation of the arguments),
:class:`CalculatorDataError` (the fact base or game data cannot support the call: a malformed
or inconsistent fact, a formula that does not evaluate, a jar table that disagrees with the
facts; retrying with other arguments will not help) and ``NotConfigured`` (a loot
simulation without a usable client jar).

A configured client jar that cannot be used (not 1.16.1, corrupt, unreadable) is caught
once and cached: :meth:`CalculatorToolbox.availability` reports it UNAVAILABLE with the
reason, ``loot_scenario`` falls back to the calculated facts with a note, and
``loot_simulate`` raises ``NotConfigured`` naming the problem. When a jar is usable, its
``gameplay/piglin_bartering`` table is compared with ``barter.table_1_16_1`` once; on a
mismatch every barter tool raises :class:`CalculatorDataError` with the differences.
"""

import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from rsg.core.assets import GameDataSource, JarAssetSource
from rsg.core.availability import Availability, HealthReport, untested
from rsg.core.config import Settings
from rsg.core.errors import AssetVersionMismatch, FactNotFound, NotConfigured
from rsg.core.knowledge import CalcResult, FactBase

from . import barter, dragon, explosion, eyes, fall, kills, loot, strongholds, structures, triangulation  # noqa: F401  (registration)
from .base import REGISTRY, CalculatorDataError, CalculatorSpec, FactReader, compact, render_schema_placeholders
from .formula import FormulaError

ToolStyle = Literal["anthropic", "openai_chat", "openai_responses"]

JAR_ERRORS: tuple[type[BaseException], ...] = (NotConfigured, AssetVersionMismatch, zipfile.BadZipFile, OSError)
"""Everything opening the configured client jar may raise; caught and cached by the toolbox."""

DATA_ERRORS: tuple[type[BaseException], ...] = (CalculatorDataError, FormulaError, FactNotFound, loot.UnsupportedLootFeature)
"""Failures of the fact base or game data rather than of the caller's arguments."""


class UnknownTool(KeyError):
    """No calculator is registered under that name."""


class ToolArgumentError(ValueError):
    """The arguments failed the tool's schema or the calculator's own validation."""


def tool_names() -> list[str]:
    return sorted(REGISTRY)


def get_calculator(name: str) -> CalculatorSpec:
    try:
        return REGISTRY[name]
    except KeyError as exc:
        raise UnknownTool(f"unknown calculator tool {name!r}; known: {', '.join(tool_names())}") from exc


def tool_description(spec: CalculatorSpec, style: ToolStyle = "anthropic", facts: FactBase | None = None) -> dict[str, Any]:
    """One tool description; ``{{fact.id}}`` placeholders are rendered from ``facts`` (core facts by default)."""
    fb = facts if facts is not None else _core_facts()
    schema = render_schema_placeholders(spec.input_schema(), fb)
    description = render_schema_placeholders(spec.description, fb)
    if style == "anthropic":
        return {"name": spec.name, "description": description, "input_schema": schema}
    if style == "openai_chat":
        return {"type": "function", "function": {"name": spec.name, "description": description, "parameters": schema}}
    return {"type": "function", "name": spec.name, "description": description, "parameters": schema}


def tool_descriptions(style: ToolStyle = "anthropic", names: list[str] | None = None, facts: FactBase | None = None) -> list[dict[str, Any]]:
    """One tool description per calculator (all, or the named subset), sorted by name."""
    return [tool_description(get_calculator(n), style, facts) for n in (names if names is not None else tool_names())]


@lru_cache(maxsize=1)
def _core_facts() -> FactBase:
    return FactBase.load_core()


@untested("reads loot tables from the user's own 1.16.1 client jar, which is not available in this environment")
def open_client_jar(jar_path: Path | str | None) -> GameDataSource:
    """The user's client jar as a :class:`GameDataSource`.

    Raises ``NotConfigured`` when unset or missing, ``AssetVersionMismatch`` when it is not
    1.16.1, ``zipfile.BadZipFile`` / ``OSError`` when it cannot be read.
    """
    return JarAssetSource(jar_path)


class CalculatorToolbox:
    """Calculator tools bound to one fact base and an optional game-data source."""

    def __init__(
        self,
        facts: FactBase,
        *,
        game_data: GameDataSource | None = None,
        jar_path: Path | str | None = None,
    ) -> None:
        self.facts = facts
        self._game_data = game_data
        self._jar_path = jar_path
        self._jar_error: BaseException | None = None
        self._barter_diffs: list[str] | None = None
        self._barter_check_error: str | None = None

    @classmethod
    def from_settings(cls, settings: Settings, facts: FactBase) -> "CalculatorToolbox":
        """Loot calculators read the jar named by ``paths.client_jar_path`` (opened lazily)."""
        return cls(facts, jar_path=settings.paths.client_jar_path)

    # -- game data -----------------------------------------------------------------------------------
    def game_data(self) -> GameDataSource | None:
        """The configured game-data source, or None (no jar, or a jar that was rejected; see :attr:`jar_error`)."""
        if self._game_data is None and self._jar_path is not None and self._jar_error is None:
            try:
                self._game_data = open_client_jar(self._jar_path)
            except JAR_ERRORS as exc:
                self._jar_error = exc
        return self._game_data

    @property
    def jar_error(self) -> BaseException | None:
        """Why the configured jar could not be opened (None when it opened or none is configured)."""
        return self._jar_error

    def _jar_rejected(self) -> bool:
        """A jar was configured but is unusable (as opposed to not configured / missing)."""
        return self._jar_error is not None and not isinstance(self._jar_error, NotConfigured)

    def barter_table_diffs(self) -> list[str] | None:
        """Differences between the barter fact table and the jar's table (None: no jar or not checkable)."""
        data = self.game_data()
        if data is None:
            return None
        if self._barter_diffs is None and self._barter_check_error is None:
            try:
                self._barter_diffs = barter.verify_barter_table(FactReader(self.facts), data)
            except (CalculatorDataError, KeyError, ValueError, TypeError) as exc:
                self._barter_check_error = str(exc)
        return self._barter_diffs

    # -- tools ---------------------------------------------------------------------------------------
    def descriptions(self, style: ToolStyle = "anthropic") -> list[dict[str, Any]]:
        """Tool descriptions with placeholders rendered from this toolbox's fact base."""
        return tool_descriptions(style, facts=self.facts)

    def call(self, name: str, args: dict[str, Any] | None = None) -> CalcResult:
        spec = get_calculator(name)
        context: dict[str, Any] = {}
        if "data" in spec.context_params:
            context["data"] = self.game_data()
            if context["data"] is None and self._jar_rejected() and name == "loot_simulate":
                raise NotConfigured(
                    "calculators.loot",
                    f"the configured client jar was rejected ({self._jar_error}); point paths.client_jar_path at your own 1.16.1 client jar",
                    env_var="RSG__PATHS__CLIENT_JAR_PATH",
                    config_key="paths.client_jar_path",
                    doc="docs/ENABLING.md#client-jar",
                )
        if spec.category == "barter":
            diffs = self.barter_table_diffs()
            if diffs:
                raise CalculatorDataError(f"{name}: barter.table_1_16_1 disagrees with the client jar: " + "; ".join(diffs))
        try:
            result = spec.call_json(self.facts, dict(args or {}), context)
        except ValidationError as exc:
            raise ToolArgumentError(f"{name}: invalid arguments: {exc.errors(include_url=False)}") from exc
        except NotConfigured:
            raise
        except DATA_ERRORS as exc:
            if isinstance(exc, CalculatorDataError):
                raise
            raise CalculatorDataError(f"{name}: fact base or game data problem: {exc}") from exc
        except KeyError as exc:
            if name == "loot_scenario":  # fixed table names: a missing table is a data problem
                raise CalculatorDataError(f"{name}: game data lacks {exc}") from exc
            raise ToolArgumentError(f"{name}: {exc}") from exc
        except (ValueError, TypeError, ArithmeticError) as exc:
            raise ToolArgumentError(f"{name}: {exc}") from exc
        if "data" in spec.context_params and context.get("data") is None and self._jar_rejected():
            note = f"configured client jar rejected ({self._jar_error})"
            result = result.model_copy(update={"notes": f"{result.notes}; {note}" if result.notes else note})
        return result

    def call_json(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        """Like :meth:`call` but returns a compact JSON-ready dict (floats to 6 significant
        digits) for a tool_result block."""
        return compact(self.call(name, args).model_dump(mode="json"))

    def availability(self) -> list[HealthReport]:
        reports = [HealthReport(component="calculators", availability=Availability.AVAILABLE, detail=f"{len(REGISTRY)} tools")]
        data = self.game_data()
        if data is not None:
            reports.append(HealthReport(component="calculators.loot", availability=Availability.UNTESTED, detail="loot tables from the client jar"))
        elif self._jar_rejected():
            reports.append(
                HealthReport(
                    component="calculators.loot",
                    availability=Availability.UNAVAILABLE,
                    detail=f"configured client jar rejected: {type(self._jar_error).__name__}: {self._jar_error}; "
                    "loot_scenario answers from calculated facts, loot_simulate is unavailable",
                    enable_hint="point paths.client_jar_path (RSG__PATHS__CLIENT_JAR_PATH) at your own Minecraft 1.16.1 client jar",
                )
            )
        else:
            hint = self._jar_error.what_to_set if isinstance(self._jar_error, NotConfigured) else "set paths.client_jar_path"
            reports.append(
                HealthReport(
                    component="calculators.loot",
                    availability=Availability.DEGRADED,
                    detail="no client jar: loot_scenario answers from calculated facts, loot_simulate is unavailable",
                    enable_hint=hint,
                )
            )
        diffs = self.barter_table_diffs()
        if diffs:
            reports.append(
                HealthReport(
                    component="calculators.barter",
                    availability=Availability.UNAVAILABLE,
                    detail="barter.table_1_16_1 disagrees with the client jar: " + "; ".join(diffs),
                    enable_hint="use a 1.16.1 client jar, or correct barter.table_1_16_1 through a validation overlay",
                )
            )
        elif self._barter_check_error is not None:
            reports.append(
                HealthReport(
                    component="calculators.barter",
                    availability=Availability.DEGRADED,
                    detail=f"could not cross-check the barter table against the jar: {self._barter_check_error}",
                )
            )
        elif diffs is not None:
            reports.append(
                HealthReport(component="calculators.barter", availability=Availability.UNTESTED, detail="barter table matches the client jar")
            )
        return reports


def call_tool(
    name: str,
    args: dict[str, Any] | None = None,
    *,
    facts: FactBase | None = None,
    game_data: GameDataSource | None = None,
) -> CalcResult:
    """Dispatch one calculator tool call with JSON arguments (core facts unless given)."""
    return CalculatorToolbox(facts or _core_facts(), game_data=game_data).call(name, args)
