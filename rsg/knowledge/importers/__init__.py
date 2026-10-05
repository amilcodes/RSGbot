"""Offline fact importers (REVIEWER role, ``Channel.FACT_WRITE`` token). Never imported by an agent.

The ruleset import guard (rsg.core.guards.AGENT_FORBIDDEN_MODULES) refuses this package in
the AGENT process of a ruleset run, and every writer here demands a ``FACT_WRITE``
capability token, which only the REVIEWER role (OFFLINE_SIM) and the VALIDATOR role hold.

Importers:

* :mod:`.minecraft_data` - PrismarineJS minecraft-data 1.16.1 (MIT): items, blocks,
  foods, entity sizes.
* :mod:`.mcmeta` - misode mcmeta ``1.16.1-data`` checkout: recipes, item tags, loot tables.
* :mod:`.jar` - the user's own 1.16.1 client jar data pack (read through JarAssetSource).

All of them write lint-clean ``data/facts/*.yaml`` (version 1.16.1, a source URL and a
status of ``cited`` or ``calculated`` on every fact), raise ``NotConfigured`` when their
source path is unset, and return an :class:`ImportReport`. Run them with
``python -m rsg.knowledge.importers <jar|mcmeta|minecraft_data>``.

Every importer is all-or-nothing: it builds and lints every output file in memory
(:meth:`FactFileWriter.stage`), compares the imported numbers with the core facts, and only
then writes all files together (:meth:`FactFileWriter.commit`). A core-fact cross-check
mismatch raises :class:`ImportMismatch` before anything is written unless the reviewer
passes ``accept_mismatches=True`` (CLI ``--accept-mismatches``); differences from a previous
seed (foods) are warnings only.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

import yaml

from rsg.core.errors import FactLintError, RsgError
from rsg.core.knowledge import Fact, FactStatus, lint_fact_dict
from rsg.core.ruleset import CapabilityToken, Channel, verify_token
from rsg.core.version import GAME_VERSION

__all__ = [
    "FactDraft",
    "FactFileWriter",
    "ImportMismatch",
    "ImportReport",
    "StagedFactFile",
    "commit_import",
    "require_fact_write",
    "sha256_of",
]


def require_fact_write(token: object) -> CapabilityToken:
    """Verify a ``FACT_WRITE`` capability token against the installed ruleset (raises otherwise)."""
    return verify_token(token, Channel.FACT_WRITE)


def sha256_of(path: Path, *, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


@dataclass(frozen=True)
class FactDraft:
    """A fact before it is written. Converted through :class:`rsg.core.knowledge.Fact` to lint it."""

    id: str
    title: str
    value: Any
    source_url: str
    status: FactStatus = FactStatus.CITED
    unit: str | None = None
    notes: str | None = None
    extra_sources: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "value": self.value,
            "version": GAME_VERSION,
            "source_url": self.source_url,
            "status": self.status.value,
        }
        if self.unit:
            d["unit"] = self.unit
        if self.extra_sources:
            d["extra_sources"] = list(self.extra_sources)
        if self.notes:
            d["notes"] = self.notes
        return d


@dataclass
class ImportReport:
    """What an importer did. ``cross_checks`` compares imported numbers with the core facts."""

    importer: str
    source: str
    files: dict[str, int] = field(default_factory=dict)  # written path -> fact count
    skipped: list[str] = field(default_factory=list)
    cross_checks: list[str] = field(default_factory=list)  # core-fact mismatches (block the write unless accepted)
    source_sha256: str | None = None
    warnings: list[str] = field(default_factory=list)  # differences from a previous seed (never block)
    written: bool = False

    @property
    def fact_count(self) -> int:
        return sum(self.files.values())

    def render(self) -> str:
        lines = [f"{self.importer}: {self.fact_count} facts from {self.source}"]
        if self.source_sha256:
            lines.append(f"  source sha256 {self.source_sha256}")
        lines += [f"  wrote {n:5d} facts -> {p}" for p, n in sorted(self.files.items())]
        lines += [f"  skipped: {s}" for s in self.skipped]
        lines += [f"  CROSS-CHECK: {c}" for c in self.cross_checks]
        lines += [f"  warning: {w}" for w in self.warnings]
        if not self.written:
            lines.append("  nothing written")
        return "\n".join(lines)


class ImportMismatch(RsgError):
    """Imported numbers disagree with the core facts; nothing was written (re-run with accept_mismatches)."""

    def __init__(self, report: ImportReport) -> None:
        self.report = report
        super().__init__(
            f"{report.importer}: {len(report.cross_checks)} core-fact cross-check mismatch(es); nothing written "
            "(review them, then pass --accept-mismatches to write anyway): " + "; ".join(report.cross_checks)
        )


@dataclass(frozen=True)
class StagedFactFile:
    """A linted, rendered fact file waiting to be committed."""

    filename: str
    text: str
    count: int


class FactFileWriter:
    """Writes lint-clean fact files. Construction requires a ``FACT_WRITE`` token.

    Every fact is validated through the core schema before anything touches the disk, so a
    failed import never leaves a half-written or lint-dirty file behind. Ids are unique per
    file and facts are sorted by id, so re-running an import yields a stable diff.
    """

    def __init__(self, token: CapabilityToken, out_dir: Path | str) -> None:
        self._token = require_fact_write(token)
        self.out_dir = Path(out_dir)

    def stage(self, filename: str, drafts: Iterable[FactDraft], *, header: str, provenance: dict[str, Any]) -> StagedFactFile:
        """Lint and render one file in memory (raises :class:`FactLintError`; touches no disk)."""
        require_fact_write(self._token)
        rows = [d.to_dict() for d in drafts]
        problems: list[str] = []
        ids: set[str] = set()
        for r in rows:
            problems += lint_fact_dict(r)
            if r["id"] in ids:
                problems.append(f"duplicate fact id {r['id']} in {filename}")
            ids.add(r["id"])
        if problems:
            raise FactLintError(problems)
        rows.sort(key=lambda r: r["id"])
        for r in rows:  # round-trip through the model once more (normalises enums / tuples)
            Fact.model_validate(r)
        doc = {
            "version": GAME_VERSION,
            "generated_by": provenance,
            "facts": rows,
        }
        comment = "".join(f"# {line}\n" if line else "#\n" for line in header.strip().splitlines())
        text = comment + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120)
        return StagedFactFile(filename=filename, text=text, count=len(rows))

    def commit(self, staged: Sequence[StagedFactFile]) -> dict[str, int]:
        """Write every staged file: all temp files first, then the renames (no mixed-source set on failure)."""
        require_fact_write(self._token)
        names = [f.filename for f in staged]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate staged file names {names}")
        self.out_dir.mkdir(parents=True, exist_ok=True)
        tmps: list[tuple[Path, Path]] = []
        try:
            for f in staged:
                path = self.out_dir / f.filename
                tmp = path.with_suffix(path.suffix + ".tmp")
                tmp.write_text(f.text, encoding="utf-8")
                tmps.append((tmp, path))
        except BaseException:
            for tmp, _ in tmps:
                tmp.unlink(missing_ok=True)
            raise
        for tmp, path in tmps:
            tmp.replace(path)
        return {str(self.out_dir / f.filename): f.count for f in staged}

    def write(self, filename: str, drafts: Iterable[FactDraft], *, header: str, provenance: dict[str, Any]) -> int:
        """Stage and commit one file."""
        staged = self.stage(filename, drafts, header=header, provenance=provenance)
        self.commit([staged])
        return staged.count


def commit_import(report: ImportReport, writer: FactFileWriter, staged: Sequence[StagedFactFile], *, accept_mismatches: bool = False) -> ImportReport:
    """Write ``staged`` unless the report carries core-fact mismatches that were not accepted."""
    if report.cross_checks and not accept_mismatches:
        raise ImportMismatch(report)
    report.files.update(writer.commit(staged))
    report.written = True
    return report


def provenance_block(importer: str, source: str, *, sha256: str | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """The ``generated_by`` mapping stamped into every generated file."""
    out: dict[str, Any] = {
        "importer": importer,
        "source": source,
        "date": _dt.date.today().isoformat(),
    }
    if sha256:
        out["source_sha256"] = sha256
    out.update(extra or {})
    return out


def dedupe_sorted(items: Sequence[str]) -> list[str]:
    return sorted(set(items))
