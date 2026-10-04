"""Run artefacts: manifest, attempt record, frozen-build hashing.

Every run writes a :class:`RunManifest` before the first tick (ruleset + its hash,
config hash, source hash of the frozen build, model ids) and an :class:`AttemptRecord`
after termination. The seed is filled in only by the evaluator post-run. Results from
the no-reset regime and the seed-selection regime are never mixed in one table.
"""

import hashlib
import json
from enum import StrEnum
from pathlib import Path
from typing import Any, Iterable

from pydantic import BaseModel, ConfigDict, Field

from .clock import TimingSummary

DEFAULT_HASH_INCLUDE = ("rsg", "bridge", "pyproject.toml")
DEFAULT_HASH_EXCLUDE_DIRS = frozenset({".venv", "__pycache__", ".pytest_cache", "node_modules", ".git", "runs", "calibration"})


def canonical_hash(obj: Any) -> str:
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def source_tree_hash(root: Path | str, include: Iterable[str] = DEFAULT_HASH_INCLUDE) -> str:
    """SHA-256 over (relative path, content) of every file under ``include`` (sorted)."""
    root = Path(root)
    h = hashlib.sha256()
    files: list[Path] = []
    for inc in include:
        p = root / inc
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            for f in p.rglob("*"):
                if f.is_file() and not (set(f.relative_to(root).parts) & DEFAULT_HASH_EXCLUDE_DIRS) and f.suffix != ".pyc":
                    files.append(f)
    for f in sorted(files, key=lambda x: x.relative_to(root).as_posix()):
        h.update(f.relative_to(root).as_posix().encode())
        h.update(b"\0")
        h.update(f.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


class RunManifest(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    created_utc: str
    ruleset: dict[str, Any]
    ruleset_hash: str
    config_hash: str
    source_hash: str
    model_ids: dict[str, str] = Field(default_factory=dict)
    body_kind: str
    game_version: str = "1.16.1"
    campaign_id: str | None = None
    frozen_build: bool = True
    guards: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""


class AttemptOutcome(StrEnum):
    COMPLETED = "completed"  # exit portal entered, credits began
    DIED_UNRECOVERABLE = "died_unrecoverable"  # e.g. irreplaceables lost to lava/void with no route back
    TIMEOUT_CAP = "timeout_cap"  # IGT cap reached
    STALLED = "stalled"  # supervisor abort after repeated stalls
    ABORTED_OPERATOR = "aborted_operator"
    NOT_CONFIGURED = "not_configured"  # a required dependency missing: never counted as an attempt result
    CRASHED = "crashed"


class DeathRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    phase: str | None
    cause: str
    dimension: str | None
    position: tuple[float, float, float] | None
    igt_seconds: float | None
    recoverable: bool
    recovered: bool | None = None


class MilestoneSplit(BaseModel):
    model_config = ConfigDict(frozen=True)

    milestone_id: str
    phase: str
    igt_seconds: float
    rta_seconds: float | None = None


class LlmUsage(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str
    model: str
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cached_tokens: int = 0
    cost_usd: float = 0.0


class AttemptRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    campaign_id: str | None = None
    attempt_index: int | None = None
    regime: str  # ResetRegime value; never mix regimes in one table
    timing_tier: str
    seed: str | None = None  # evaluator-only, filled post-run
    outcome: AttemptOutcome
    terminal_phase: str | None
    timing: TimingSummary
    deaths: tuple[DeathRecord, ...] = ()
    splits: tuple[MilestoneSplit, ...] = ()
    llm: tuple[LlmUsage, ...] = ()
    not_configured: tuple[str, ...] = ()
    resets: int = 0  # discarded worlds (seed-selection regime only)
    discarded_worlds: tuple[str, ...] = ()
    wall_clock_total_s: float | None = None  # all wall time incl. discarded worlds (seed selection)
    option_set_log: str | None = None
    event_log: str | None = None
    verified: bool | None = None  # verify-run result (eval)
    source_hash: str
    notes: str = ""
