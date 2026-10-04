"""Reading the agent's run artefacts (event log, manifest, attempt record) after termination.

All of these live in the agent's run directory. Reading them needs a ``RUN_LOG_READ``
capability token, which the EVALUATOR role does **not** hold during a ruleset run (only
in EVAL_POSTRUN), so an evaluator can never peek at agent logs mid-run. The evaluator
process additionally runs under a filesystem guard on the run-log directory
(rsg.core.guards).

Events are parsed into :class:`LoggedEvent`, a generic record (kind, seq, run id, stamp,
payload). The evaluator does not import agent modules, so module-defined event kinds
(``nether.*`` ...) stay readable as data; core kinds can be re-typed with
:meth:`LoggedEvent.typed`.
"""

import json
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.events import EVENT_TYPES, Event, event_from_record
from rsg.core.records import AttemptRecord, RunManifest
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter
from rsg.core.version import TICKS_PER_SECOND

from .errors import WorldFileError


class LoggedEvent(BaseModel):
    """One line of an agent event log (JsonlSink format)."""

    model_config = ConfigDict(frozen=True)

    kind: str
    seq: int | None = None
    run_id: str | None = None
    tick: int | None = None
    wall: float | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    line: int | None = None  # 1-based line in the file (None when built in memory)

    @classmethod
    def from_record(cls, record: Mapping[str, Any], line: int | None = None) -> "LoggedEvent":
        rec = dict(record)
        kind = str(rec.pop("kind", "unknown"))
        seq = rec.pop("seq", None)
        run_id = rec.pop("run_id", None)
        stamp = rec.pop("stamp", None) or {}
        return cls(
            kind=kind,
            seq=seq,
            run_id=run_id,
            tick=stamp.get("tick") if isinstance(stamp, Mapping) else None,
            wall=stamp.get("wall") if isinstance(stamp, Mapping) else None,
            data=rec,
            line=line,
        )

    @classmethod
    def from_event(cls, event: Event) -> "LoggedEvent":
        return cls.from_record(event.to_record())

    @property
    def igt_seconds(self) -> float | None:
        """The agent's IGT estimate at the event (stamp tick / 20), when known."""
        return None if self.tick is None else self.tick / TICKS_PER_SECOND

    def typed(self) -> Event | None:
        """Re-type as the registered core/module Event class, or ``None`` if the kind is unknown here."""
        if self.kind not in EVENT_TYPES:
            return None
        rec: dict[str, Any] = dict(self.data)
        rec.update(kind=self.kind, seq=self.seq, run_id=self.run_id)
        if self.tick is not None or self.wall is not None:
            rec["stamp"] = {"tick": self.tick, "wall": self.wall or 0.0}
        return event_from_record(rec)

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)


def parse_event_lines(lines: Iterable[str]) -> tuple[list[LoggedEvent], list[str]]:
    """Parse JSONL lines; returns events and a list of problems (malformed lines are never dropped silently)."""
    events: list[LoggedEvent] = []
    problems: list[str] = []
    for i, raw in enumerate(lines, start=1):
        s = raw.strip()
        if not s:
            continue
        try:
            rec = json.loads(s)
        except json.JSONDecodeError as exc:
            problems.append(f"line {i}: not JSON ({exc.msg})")
            continue
        if not isinstance(rec, dict) or "kind" not in rec:
            problems.append(f"line {i}: not an event record")
            continue
        events.append(LoggedEvent.from_record(rec, line=i))
    return events, problems


def events_from_records(records: Iterable[Mapping[str, Any]]) -> list[LoggedEvent]:
    return [LoggedEvent.from_record(r) for r in records]


def of_kind(events: Iterable[LoggedEvent], *kinds: str) -> Iterator[LoggedEvent]:
    wanted = set(kinds)
    return (e for e in events if e.kind in wanted)


class RunArtifactReader(PrivilegedAdapter):
    """Reads an agent run directory after termination (``RUN_LOG_READ``)."""

    REQUIRED_CHANNELS = (Channel.RUN_LOG_READ,)

    EVENT_LOG_NAME = "events.jsonl"
    MANIFEST_NAME = "manifest.json"
    ATTEMPT_NAME = "attempt.json"

    def __init__(self, run_dir: Path | str, *tokens: CapabilityToken) -> None:
        super().__init__(*tokens)
        self.run_dir = Path(run_dir)

    def _path(self, name: str | Path | None, default: str) -> Path:
        if name is None:
            return self.run_dir / default
        p = Path(name)
        return p if p.is_absolute() else self.run_dir / p

    def event_log(self, path: str | Path | None = None) -> tuple[list[LoggedEvent], list[str]]:
        p = self._path(path, self.EVENT_LOG_NAME)
        if not p.is_file():
            raise WorldFileError(f"missing event log {p}")
        with p.open(encoding="utf-8") as fh:
            return parse_event_lines(fh)

    def manifest(self, path: str | Path | None = None) -> RunManifest:
        p = self._path(path, self.MANIFEST_NAME)
        if not p.is_file():
            raise WorldFileError(f"missing run manifest {p}")
        return RunManifest.model_validate_json(p.read_text(encoding="utf-8"))

    def attempt(self, path: str | Path | None = None) -> AttemptRecord:
        p = self._path(path, self.ATTEMPT_NAME)
        if not p.is_file():
            raise WorldFileError(f"missing attempt record {p}")
        return AttemptRecord.model_validate_json(p.read_text(encoding="utf-8"))

    def text(self, relative: str | Path) -> str:
        return self._path(relative, "").read_text(encoding="utf-8")
