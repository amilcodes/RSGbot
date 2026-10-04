"""Fact status overlays in ``data/validation_results/`` (written only by the VALIDATION role).

One file per validation fact, ``<root>/<V-id>.yaml``::

    version: "1.16.1"
    validation_id: V03
    scenario: rsg.validation.scenarios.v03_projectile_damage
    updated_at: 2026-10-10T18:02:12Z
    results:
      - {fact_id, validation_id, status, measured_value, evidence_refs, date, scenario, notes}

``FactBase.load`` (and ``rsg.knowledge.load_fact_base``) reads every ``*.yaml`` here and lets
each ``results`` row override its fact's status (validated / conflicting) and, when
validated, its value. Writing needs a ``FACT_WRITE`` capability token
(:class:`OverlayWriter` is a :class:`~rsg.core.ruleset.PrivilegedAdapter`). A writer only
accepts rows for facts its validation id owns (``validation_facts.yaml``), merges them into
the existing file by fact id (a newer decision replaces an older one; facts the new verdict
left inconclusive keep their previous row) and writes atomically. Nothing here ever invents a
result: rows come only from :class:`~rsg.validation.results.ScenarioVerdict` objects.

A ``conflicting`` row is refused for a fact without a ``conservative_value``: ``FactBase.value``
would fall back to the recorded (refuted) value there. Such a refutation must be recorded as
``validated`` with the measured worst case (:meth:`FactScenario.refute` does this), and a
``validated`` row must carry a measured value.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Iterable

import yaml
from pydantic import ValidationError as PydanticValidationError

from rsg.core.errors import FactLintError
from rsg.core.knowledge import FactBase, FactStatus, ValidationResult
from rsg.core.ruleset import CapabilityToken, Channel, PrivilegedAdapter
from rsg.core.version import GAME_VERSION

from .results import utc_now_iso
from .spec import ValidationCatalog


def overlay_path(root: Path | str, validation_id: str) -> Path:
    return Path(root) / f"{validation_id}.yaml"


def read_overlay_file(path: Path | str) -> list[ValidationResult]:
    p = Path(path)
    if not p.exists():
        return []
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if doc.get("version") not in (None, GAME_VERSION):
        raise FactLintError([f"{p.name}: overlay file version must be {GAME_VERSION!r}"])
    out: list[ValidationResult] = []
    problems: list[str] = []
    for raw in doc.get("results", []) or []:
        try:
            out.append(ValidationResult.model_validate(raw))
        except PydanticValidationError as exc:
            problems.append(f"{p.name}: {exc.errors()[0]['msg']}")
    if problems:
        raise FactLintError(problems)
    return out


def read_overlays(root: Path | str) -> dict[str, list[ValidationResult]]:
    """All overlay rows under ``root`` keyed by file stem (the V-id)."""
    d = Path(root)
    if not d.is_dir():
        return {}
    return {p.stem: read_overlay_file(p) for p in sorted(d.glob("*.yaml"))}


def lint_overlays(root: Path | str, facts: FactBase, catalog: ValidationCatalog | None = None) -> list[str]:
    """Problems with the overlay directory: unparsable rows, unknown facts, wrong owners."""
    cat = catalog or ValidationCatalog.load()
    problems: list[str] = []
    try:
        files = read_overlays(root)
    except FactLintError as exc:
        return list(exc.problems)
    seen: dict[str, str] = {}
    for stem, rows in files.items():
        for row in rows:
            if row.fact_id not in facts:
                problems.append(f"{stem}.yaml: result for unknown fact {row.fact_id}")
                continue
            owner = cat.owner_of(row.fact_id)
            if owner is not None and owner != row.validation_id:
                problems.append(f"{stem}.yaml: {row.fact_id} is decided by {owner}, not {row.validation_id}")
            if row.validation_id != stem and stem in cat.ids():
                problems.append(f"{stem}.yaml: row for {row.validation_id} in the wrong file")
            if row.fact_id in seen:
                problems.append(f"{stem}.yaml: {row.fact_id} also has a row in {seen[row.fact_id]}.yaml")
            seen[row.fact_id] = stem
    return problems


class OverlayWriter(PrivilegedAdapter):
    """Writes validation overlays; construction needs a ``FACT_WRITE`` token."""

    REQUIRED_CHANNELS: ClassVar[tuple[Channel, ...]] = (Channel.FACT_WRITE,)

    def __init__(self, root: Path | str, *tokens: CapabilityToken, facts: FactBase, catalog: ValidationCatalog | None = None) -> None:
        super().__init__(*tokens)
        self.root = Path(root)
        self.facts = facts
        self.catalog = catalog or ValidationCatalog.load()

    def write(self, validation_id: str, rows: Iterable[ValidationResult]) -> Path | None:
        """Merge ``rows`` into ``<root>/<validation_id>.yaml``; returns the path (``None`` if no rows)."""
        new = list(rows)
        if not new:
            return None
        spec = self.catalog.get(validation_id)
        problems: list[str] = []
        for r in new:
            if r.validation_id != spec.id:
                problems.append(f"{r.fact_id}: row says {r.validation_id}, writer is {spec.id}")
            if r.fact_id not in spec.fact_ids:
                problems.append(f"{r.fact_id} is not decided by {spec.id} (validation_facts.yaml)")
            if r.fact_id not in self.facts:
                problems.append(f"{r.fact_id} is not in the fact base")
            elif self.facts.get(r.fact_id).status is FactStatus.REJECTED:
                problems.append(f"{r.fact_id} is a rejected fact and cannot be validated")
            elif r.status == "conflicting" and self.facts.get(r.fact_id).conservative_value is None:
                problems.append(f"{r.fact_id}: no conservative branch; record the measured worst case as validated")
            elif r.status == "validated" and r.measured_value is None:
                problems.append(f"{r.fact_id}: a validated row needs a measured value")
        if problems:
            raise FactLintError(problems)
        path = overlay_path(self.root, spec.id)
        merged: dict[str, ValidationResult] = {r.fact_id: r for r in read_overlay_file(path)}
        for r in new:
            merged[r.fact_id] = r
        doc: dict[str, Any] = {
            "version": GAME_VERSION,
            "validation_id": spec.id,
            "scenario": spec.scenario_ref,
            "updated_at": utc_now_iso(),
            "results": [merged[k].model_dump(mode="json") for k in sorted(merged)],
        }
        # The merged overlays must still load into the fact base before anything is replaced.
        FactBase([self.facts.get(i) for i in self.facts.ids()], list(merged.values()))
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{spec.id}.", suffix=".yaml.tmp", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(f"# Validation overlay for {spec.id} ({spec.title}). Written by rsg.validation; do not edit by hand.\n")
                yaml.safe_dump(doc, fh, sort_keys=False, allow_unicode=True)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return path


@dataclass(frozen=True)
class FactStatusRow:
    validation_id: str
    fact_id: str
    recorded_status: str
    effective_status: str
    value_in_use: Any
    used_conservative: bool
    overlay_date: str | None
    overlay_value: Any


def status_table(facts: FactBase, catalog: ValidationCatalog | None = None, overlay_root: Path | str | None = None) -> list[FactStatusRow]:
    """Every fact of every validation row with its recorded and effective status.

    ``facts`` should be loaded with the overlays of ``overlay_root`` applied (as
    ``rsg.knowledge.load_fact_base`` does); the overlay rows are read again only to show
    their date and measured value.
    """
    cat = catalog or ValidationCatalog.load()
    rows: list[FactStatusRow] = []
    overlays = {o.fact_id: o for rs in (read_overlays(overlay_root) if overlay_root else {}).values() for o in rs}
    for spec in cat:
        for fid in spec.fact_ids:
            if fid not in facts:
                continue
            f = facts.get(fid)
            eff = facts.effective_status(fid)
            try:
                lk = facts.value(fid)
                value, cons = lk.value, lk.used_conservative
            except Exception:  # a rejected fact has no usable value
                value, cons = None, False
            o = overlays.get(fid)
            rows.append(
                FactStatusRow(
                    validation_id=spec.id,
                    fact_id=fid,
                    recorded_status=f.status.value,
                    effective_status=eff.value,
                    value_in_use=value,
                    used_conservative=cons,
                    overlay_date=o.date if o else None,
                    overlay_value=o.measured_value if o else None,
                )
            )
    return rows
