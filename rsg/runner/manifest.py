"""Run artefacts: the run directory, the manifest, RULESET.md and the attempt record.

Layout of ``<paths.runs_dir>/<run_id>/`` (what ``rsg.eval.logs.RunArtifactReader`` reads):

    events.jsonl   every typed event of the run (``JsonlSink``)
    manifest.json  :class:`~rsg.core.records.RunManifest`, written before the first tick
    RULESET.md     the declaration (``Ruleset.declaration_markdown``) with the source and config hashes
    attempt.json   :class:`~rsg.core.records.AttemptRecord`, written after termination

The manifest carries the ruleset and its hash, the config hash (``Settings.config_hash``),
the source hash of the frozen build (``source_tree_hash`` over ``rsg``, ``bridge`` and
``pyproject.toml``), the model ids and the guards that were installed. The attempt record
never contains the seed (the evaluator fills it post-run) and never credits a split that
the supervisor's MilestoneLedger did not record.
"""

from __future__ import annotations

import datetime as _dt
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from rsg.core.clock import ClockAccountant, GameClock
from rsg.core.config import PROJECT_ROOT, Settings
from rsg.core.ledger import MilestoneSnapshot
from rsg.core.records import (
    AttemptOutcome,
    AttemptRecord,
    DeathRecord,
    LlmUsage,
    MilestoneSplit,
    RunManifest,
    source_tree_hash,
)
from rsg.core.ruleset import Ruleset
from rsg.core.version import TICKS_PER_SECOND

__all__ = [
    "RunDirectory",
    "build_attempt_record",
    "build_manifest",
    "splits_from_milestones",
    "utc_now",
]

EVENT_LOG = "events.jsonl"
MANIFEST = "manifest.json"
ATTEMPT = "attempt.json"
DECLARATION = "RULESET.md"


def utc_now() -> str:
    return _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class RunDirectory:
    """``<runs_dir>/<run_id>``; files are named as the evaluator expects."""

    root: Path

    @classmethod
    def for_run(cls, runs_dir: Path | str, run_id: str) -> "RunDirectory":
        if not run_id or "/" in run_id or run_id.startswith("."):
            raise ValueError(f"unusable run id {run_id!r}")
        return cls(Path(runs_dir) / run_id)

    def create(self) -> "RunDirectory":
        self.root.mkdir(parents=True, exist_ok=True)
        return self

    @property
    def events(self) -> Path:
        return self.root / EVENT_LOG

    @property
    def manifest(self) -> Path:
        return self.root / MANIFEST

    @property
    def attempt(self) -> Path:
        return self.root / ATTEMPT

    @property
    def declaration(self) -> Path:
        return self.root / DECLARATION

    def write_manifest(self, manifest: RunManifest) -> Path:
        self.manifest.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
        return self.manifest

    def write_declaration(self, text: str) -> Path:
        self.declaration.write_text(text, encoding="utf-8")
        return self.declaration

    def write_attempt(self, attempt: AttemptRecord) -> Path:
        self.attempt.write_text(attempt.model_dump_json(indent=2), encoding="utf-8")
        return self.attempt

    def write_json(self, name: str, payload: Any) -> Path:
        p = self.root / name
        p.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str), encoding="utf-8")
        return p


def build_manifest(
    ruleset: Ruleset,
    settings: Settings,
    *,
    body_kind: str,
    model_ids: Mapping[str, str] | None = None,
    guards: Mapping[str, Any] | None = None,
    campaign_id: str | None = None,
    source_root: Path | str = PROJECT_ROOT,
    source_hash: str | None = None,
    frozen_build: bool = True,
    notes: str = "",
) -> RunManifest:
    """The run manifest (written before the first tick)."""
    return RunManifest(
        run_id=ruleset.run_id,
        created_utc=utc_now(),
        ruleset=ruleset.model_dump(mode="json"),
        ruleset_hash=ruleset.ruleset_hash(),
        config_hash=settings.config_hash(),
        source_hash=source_hash or source_tree_hash(source_root),
        model_ids=dict(model_ids or {}),
        body_kind=body_kind,
        game_version=ruleset.game_version,
        campaign_id=campaign_id,
        frozen_build=frozen_build,
        guards=dict(guards or {}),
        notes=notes,
    )


def declaration(ruleset: Ruleset, manifest: RunManifest) -> str:
    """RULESET.md for this attempt: the declaration with the manifest's hashes and model ids."""
    return ruleset.declaration_markdown(source_hash=manifest.source_hash, config_hash=manifest.config_hash, model_ids=manifest.model_ids)


def splits_from_milestones(snapshot: MilestoneSnapshot, *, rta_seconds: float | None = None) -> tuple[MilestoneSplit, ...]:
    """One split per ledger record (IGT from the record's stamp tick; RTA only when known)."""
    out: list[MilestoneSplit] = []
    for r in snapshot.records:
        tick = r.reached_at.tick
        if tick is None:
            continue
        out.append(MilestoneSplit(milestone_id=r.milestone_id, phase=r.phase, igt_seconds=tick / TICKS_PER_SECOND, rta_seconds=rta_seconds if rta_seconds is not None else None))
    return tuple(out)


def build_attempt_record(
    ruleset: Ruleset,
    *,
    outcome: AttemptOutcome,
    source_hash: str,
    clock: GameClock | None,
    accountant: ClockAccountant | None,
    terminal_phase: str | None = None,
    milestones: MilestoneSnapshot | None = None,
    deaths: Sequence[DeathRecord] = (),
    llm: Iterable[LlmUsage] = (),
    not_configured: Iterable[str] = (),
    campaign_id: str | None = None,
    attempt_index: int | None = None,
    event_log: str | None = EVENT_LOG,
    option_set_log: str | None = EVENT_LOG,
    wall_clock_total_s: float | None = None,
    notes: str = "",
) -> AttemptRecord:
    """The attempt record after termination (timing from the run's clock and accountant)."""
    acc = accountant or ClockAccountant()
    if clock is not None and clock.started:
        igt = clock.igt_seconds()
        rta = clock.rta_seconds()
        source = "agent_exact" if clock.exact else "agent_estimate"
    else:
        igt, rta, source = 0.0, 0.0, "agent_estimate"
    timing = acc.summary(igt_seconds=igt, igt_source=source, rta_seconds=rta, igt_cap_minutes=ruleset.igt_cap_minutes)
    nc = tuple(dict.fromkeys(not_configured))
    return AttemptRecord(
        run_id=ruleset.run_id,
        campaign_id=campaign_id,
        attempt_index=attempt_index,
        regime=ruleset.reset_regime.value,
        timing_tier=ruleset.timing_tier.value,
        outcome=outcome,
        terminal_phase=terminal_phase,
        timing=timing,
        deaths=tuple(deaths),
        splits=splits_from_milestones(milestones) if milestones is not None else (),
        llm=tuple(llm),
        not_configured=nc,
        option_set_log=option_set_log,
        event_log=event_log,
        wall_clock_total_s=wall_clock_total_s,
        source_hash=source_hash,
        notes=notes,
    )
