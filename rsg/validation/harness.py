"""The validation harness (build B1): VALIDATION role only.

:class:`ValidationHarness` runs fact scenarios on a :class:`~rsg.validation.driver.ValidationDriver`,
stores each run's evidence (``run.json``, ``log.jsonl``, frames) under
``<paths.runs_dir>/validation/<V-id>/<run_id>/``, applies the row's pass criterion and writes the
resulting ``ValidationResult`` overlays to ``paths.validation_results_dir`` with a ``FACT_WRITE``
token. It also evaluates runs produced elsewhere: stored runs, and the rsg-practice mod's
``validation-result@1`` files (:meth:`ValidationHarness.ingest_practice_results`).

Refusals and failure modes:

* any ruleset other than ``RunMode.VALIDATION`` / ``ProcessRole.VALIDATOR`` raises
  :class:`~rsg.core.errors.RulesetViolation` (and the import guard keeps this package out of
  ruleset AGENT processes altogether);
* :func:`build_validation_harness` raises ``NotConfigured`` without the local server jar or the
  RCON password (and the bridge, when a subject body is requested), or for a non-loopback
  ``bridge.rcon_host``; every scenario reports ``not_configured`` when the server jar's
  ``version.json`` does not say 1.16.1 (``GameVersionUnverified``);
* a scenario whose capabilities the driver lacks is reported ``not_configured`` with the
  enabling hint; no overlay is written and nothing is simulated in its place;
* only ``validated`` / ``conflicting`` decisions write overlays; inconclusive facts keep
  whatever overlay they had.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field
from pydantic import ValidationError as PydanticValidationError

from rsg.core.assets import GameDataSource
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, PrivilegedChannelForbidden, RulesetViolation
from rsg.core.events import EventBus, NotConfiguredEncountered
from rsg.core.knowledge import FactBase
from rsg.core.ruleset import CapabilityToken, Channel, ProcessRole, Ruleset, RunMode

from .driver import DriverCapability, ValidationDriver
from .errors import CommandFailed, RconError, ReplyParseError
from .events import ValidationOverlayWritten, ValidationScenarioFinished, ValidationScenarioStarted
from .evidence import EvidenceStore, relative_ref
from .overlays import OverlayWriter
from .results import PRACTICE_RESULT_SCHEMA, ScenarioRun, ScenarioVerdict, new_run_id
from .scenarios import FactScenario, load_scenarios
from .spec import ValidationCatalog


def require_validation_ruleset(ruleset: Ruleset) -> None:
    """Refuse every ruleset but VALIDATION / VALIDATOR."""
    if ruleset.mode is not RunMode.VALIDATION or ruleset.role is not ProcessRole.VALIDATOR:
        raise RulesetViolation(
            f"the validation harness runs only as validator in VALIDATION mode, not {ruleset.role.value} in {ruleset.mode.value}"
        )


class ScenarioReport(BaseModel):
    """Outcome of running or evaluating one scenario."""

    model_config = ConfigDict(frozen=True)

    validation_id: str
    scenario: str
    status: Literal["evaluated", "not_configured", "error"]
    run_ids: tuple[str, ...] = ()
    run_files: tuple[str, ...] = ()
    verdict: ScenarioVerdict | None = None
    overlay_path: str | None = None
    calibration_path: str | None = None
    detail: str = ""
    decisions: dict[str, str] = Field(default_factory=dict)


class ValidationHarness:
    """Runs and evaluates the 21 fact scenarios and writes fact overlays."""

    def __init__(
        self,
        *,
        settings: Settings,
        ruleset: Ruleset,
        bus: EventBus,
        driver: ValidationDriver,
        facts: FactBase,
        overlays: OverlayWriter | None,
        evidence: EvidenceStore,
        catalog: ValidationCatalog | None = None,
        subject: Any | None = None,
    ) -> None:
        require_validation_ruleset(ruleset)
        self.settings = settings
        self.ruleset = ruleset
        self.bus = bus
        self.driver = driver
        self.facts = facts
        self.overlays = overlays
        self.evidence = evidence
        self.catalog = catalog or ValidationCatalog.load()
        self.subject = subject
        self.scenarios: dict[str, FactScenario] = load_scenarios(self.catalog)

    def scenario(self, key: str) -> FactScenario:
        return self.scenarios[self.catalog.get(key).id]

    # -- running ---------------------------------------------------------------------------------------------
    async def run(
        self,
        key: str,
        *,
        params: Mapping[str, Any] | None = None,
        runs: int | None = None,
        write: bool = True,
        operator: str | None = None,
    ) -> ScenarioReport:
        """Run a scenario ``runs`` times (fresh world between runs when the driver can rotate), evaluate, write."""
        sc = self.scenario(key)
        if write and self.overlays is None:
            raise PrivilegedChannelForbidden("writing validation overlays needs a FACT_WRITE token")
        n = runs if runs is not None else sc.default_runs
        collected: list[ScenarioRun] = []
        files: list[str] = []
        try:
            for i in range(n):
                if i > 0 and self.driver.has(DriverCapability.WORLD_ROTATION):
                    await self.driver.new_world(None)
                rid = new_run_id(sc.experiment)
                self.bus.publish(ValidationScenarioStarted(validation_id=sc.validation_id, scenario=sc.scenario_ref, driver=self.driver.name, run_id=rid))
                ev = self.evidence.for_run(sc.validation_id, rid)
                try:
                    run = await sc.run(self.driver, params=params, evidence=ev, run_id=rid, operator=operator, facts=self.facts, subject=self.subject)
                    files.append(ev.write_run(run))
                finally:
                    ev.close()
                collected.append(run)
        except NotConfigured as exc:
            self.bus.publish(NotConfiguredEncountered(component=exc.component, what_to_set=exc.what_to_set))
            self.bus.publish(ValidationScenarioFinished(validation_id=sc.validation_id, scenario=sc.scenario_ref, run_ids=tuple(r.run_id for r in collected), passed=None, decisions={}, status="not_configured", detail=str(exc)))
            return ScenarioReport(validation_id=sc.validation_id, scenario=sc.scenario_ref, status="not_configured", run_ids=tuple(r.run_id for r in collected), run_files=tuple(files), detail=str(exc))
        except (CommandFailed, ReplyParseError, RconError) as exc:
            self.bus.publish(ValidationScenarioFinished(validation_id=sc.validation_id, scenario=sc.scenario_ref, run_ids=tuple(r.run_id for r in collected), passed=None, decisions={}, status="error", detail=str(exc)))
            return ScenarioReport(validation_id=sc.validation_id, scenario=sc.scenario_ref, status="error", run_ids=tuple(r.run_id for r in collected), run_files=tuple(files), detail=str(exc))
        return self.evaluate(sc.validation_id, collected, run_files=files, write=write)

    async def run_all(self, keys: Iterable[str] | None = None, *, write: bool = True, params: Mapping[str, Mapping[str, Any]] | None = None) -> list[ScenarioReport]:
        """Run every scenario (or ``keys``); scenarios the driver cannot run report ``not_configured``."""
        out = []
        for key in keys if keys is not None else self.catalog.ids():
            vid = self.catalog.get(key).id
            out.append(await self.run(vid, write=write, params=(params or {}).get(vid)))
        return out

    # -- evaluation -------------------------------------------------------------------------------------------
    def evaluate(self, key: str, runs: Sequence[ScenarioRun], *, run_files: Sequence[str] = (), write: bool = True) -> ScenarioReport:
        """Apply the pass criterion to ``runs`` and (optionally) write the overlays."""
        sc = self.scenario(key)
        if write and self.overlays is None:
            raise PrivilegedChannelForbidden("writing validation overlays needs a FACT_WRITE token")
        verdict = sc.evaluate(runs, self.facts)
        overlay_path: str | None = None
        calibration_path: str | None = None
        if write:
            overlay_path = self._write_overlays(verdict, runs, run_files)
            if verdict.calibration:
                calibration_path = self._write_calibration(verdict)
        self.bus.publish(ValidationScenarioFinished(validation_id=sc.validation_id, scenario=sc.scenario_ref, run_ids=verdict.run_ids, passed=verdict.passed, decisions=verdict.decisions))
        return ScenarioReport(
            validation_id=sc.validation_id, scenario=sc.scenario_ref, status="evaluated", run_ids=verdict.run_ids,
            run_files=tuple(run_files), verdict=verdict, overlay_path=overlay_path, calibration_path=calibration_path,
            decisions=verdict.decisions,
        )

    def _write_overlays(self, verdict: ScenarioVerdict, runs: Sequence[ScenarioRun], run_files: Sequence[str]) -> str | None:
        assert self.overlays is not None
        refs: list[str] = [*run_files]
        for r in runs:
            refs.extend(r.evidence_refs)
            refs.append(r.run_id)
        dates = [r.date for r in runs if r.status == "completed"] or [r.date for r in runs]
        if not dates:
            return None
        rows = verdict.overlays(refs, max(dates))
        path = self.overlays.write(verdict.validation_id, rows)
        if path is None:
            return None
        self.bus.publish(ValidationOverlayWritten(validation_id=verdict.validation_id, path=relative_ref(path), fact_ids=tuple(r.fact_id for r in rows), statuses={r.fact_id: r.status for r in rows}))
        return relative_ref(path)

    def _write_calibration(self, verdict: ScenarioVerdict) -> str:
        assert verdict.calibration is not None
        name = str(verdict.calibration.get("name", verdict.validation_id.lower()))
        d = Path(self.settings.paths.calibration_dir)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{name}.{self.settings.client.calibration_key()}.json"
        payload = {"validation_id": verdict.validation_id, "run_ids": list(verdict.run_ids), "client_settings": self.settings.client.model_dump(mode="json"), **verdict.calibration}
        path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        return relative_ref(path)

    # -- stored and external runs -------------------------------------------------------------------------------
    def stored_runs(self, key: str) -> list[tuple[str, ScenarioRun]]:
        """Runs previously stored by this harness for ``key`` (path, run)."""
        vid = self.catalog.get(key).id
        return [(relative_ref(p), ScenarioRun.load(p)) for p in self.evidence.runs(vid)]

    def evaluate_stored(self, key: str, *, write: bool = True) -> ScenarioReport:
        pairs = self.stored_runs(key)
        return self.evaluate(key, [r for _, r in pairs], run_files=[p for p, _ in pairs], write=write)

    def ingest_practice_results(self, root: Path | str, *, write: bool = True) -> list[ScenarioReport]:
        """Evaluate the rsg-practice mod's ``<root>/<V-id>/*.json`` result files (Python decides).

        A malformed result document (unknown validation id, missing fields, another game version)
        is reported as an ``error`` report naming its file; the other files are still evaluated.
        """
        by_vid: dict[str, list[tuple[str, ScenarioRun]]] = {}
        bad: list[ScenarioReport] = []
        for p in sorted(Path(root).rglob("*.json")):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(doc, dict) or doc.get("schema") != PRACTICE_RESULT_SCHEMA:
                continue
            ref = relative_ref(p)
            try:
                run = ScenarioRun.from_practice_result(doc, path=ref)
                vid = self.catalog.get(run.validation_id).id
            except (KeyError, ValueError, TypeError, PydanticValidationError) as exc:
                vid_hint = str(doc.get("validation_id") or "?")
                bad.append(ScenarioReport(validation_id=vid_hint, scenario=str(doc.get("experiment") or "?"), status="error", run_files=(ref,), detail=f"{ref}: unusable practice result: {exc!r}"))
                continue
            by_vid.setdefault(vid, []).append((ref, run))
        good = [self.evaluate(vid, [r for _, r in pairs], run_files=[f for f, _ in pairs], write=write) for vid, pairs in sorted(by_vid.items())]
        return good + bad


def build_validation_harness(
    settings: Settings,
    ruleset: Ruleset,
    bus: EventBus,
    *tokens: CapabilityToken,
    driver: ValidationDriver | None = None,
    facts: FactBase | None = None,
    subject: Any | None = None,
    with_bridge: bool = False,
    with_server: bool = False,
    data: GameDataSource | None = None,
    env: Mapping[str, str] | None = None,
) -> ValidationHarness:
    """Wire a harness from settings.

    Tokens: ``FACT_WRITE`` (overlays), ``RCON`` + ``COMMANDS`` (the RCON driver), and for
    ``with_bridge`` the bridge's ``MINEFLAYER_STATE_LOS``, ``INPUT_PROTOCOL`` and
    ``MINEFLAYER_STATE_FULL``. Without ``driver`` the RCON driver is built, which needs
    ``bridge.server_jar_path`` and the RCON password env var (``NotConfigured`` otherwise).
    """
    require_validation_ruleset(ruleset)
    if facts is None:
        from rsg.knowledge.facts import load_fact_base

        facts = load_fact_base(settings)
    writer = None
    if any(t.channel is Channel.FACT_WRITE for t in tokens):
        writer = OverlayWriter(settings.paths.validation_results_dir, *tokens, facts=facts)
    if driver is None:
        from .rcon import RconClient
        from .rcon_driver import RconBridgeDriver, build_bridge_subject

        settings.require("bridge.server_jar_path", component="validation.harness", what="set bridge.server_jar_path to your own local 1.16.1 server jar")
        rcon = RconClient.from_settings(settings, *tokens, env=env)
        body = clock = None
        if with_bridge:
            body, clock = build_bridge_subject(settings, ruleset, bus, *tokens, facts=facts)
        server = None
        if with_server:
            from .server import ServerController

            server = ServerController(settings)
        driver = RconBridgeDriver(
            rcon, player=settings.bridge.bot_username, body=body, clock=clock, server=server, data=data,
            server_jar=settings.bridge.server_jar_path,  # its version.json is checked before any scenario runs
        )
    evidence = EvidenceStore(Path(settings.paths.runs_dir) / "validation")
    return ValidationHarness(settings=settings, ruleset=ruleset, bus=bus, driver=driver, facts=facts, overlays=writer, evidence=evidence, subject=subject)
