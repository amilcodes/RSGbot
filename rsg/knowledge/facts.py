"""Fact loading for the whole stack, plus the knowledge lint entry point.

``load_fact_base(settings)`` is the one way modules get a :class:`FactBase`. It combines

1. the frozen core facts (``rsg/core/data/facts_core.yaml``),
2. the knowledge module's fact files (``<paths.data_dir>/facts/*.yaml``: recipes, tags,
   loot summaries, foods, acquisition rules, and whatever the offline importers wrote),
3. the validation overlays in ``paths.validation_results_dir`` (written only by the
   VALIDATION role).

Facts are read-only at run time. They are written only by the offline importers
(``rsg.knowledge.importers``, REVIEWER role, ``FACT_WRITE`` token) and by validation
overlays, never from model output.

``lint_knowledge(settings)`` runs every static check this module owns (fact files,
cross-file duplicates, overlays, rejected-claim patterns in our own notes, phase cards)
and is exposed as ``python -m rsg.knowledge lint``.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

import yaml

from rsg.core.config import Settings
from rsg.core.errors import FactLintError
from rsg.core.knowledge import (
    CORE_DATA_DIR,
    FactBase,
    FactStatus,
    RejectedClaim,
    ValidationResult,
    lint_fact_dict,
    lint_text_against_rejected_claims,
    load_rejected_claims,
)
from rsg.core.version import GAME_VERSION

CORE_FACTS_PATH = CORE_DATA_DIR / "facts_core.yaml"
FACTS_SUBDIR = "facts"
CARDS_SUBDIR = "cards"


def facts_dir(settings: Settings | None = None) -> Path:
    """``<paths.data_dir>/facts``: the knowledge module's fact files."""
    s = settings or Settings.load()
    return Path(s.paths.data_dir) / FACTS_SUBDIR


def cards_dir(settings: Settings | None = None) -> Path:
    """``<paths.data_dir>/cards``: the nine phase cards."""
    s = settings or Settings.load()
    return Path(s.paths.data_dir) / CARDS_SUBDIR


def lessons_dir(settings: Settings | None = None) -> Path:
    s = settings or Settings.load()
    return Path(s.paths.lessons_dir)


def fact_files(directory: Path) -> list[Path]:
    """Sorted ``*.yaml`` fact files in ``directory`` (empty when it does not exist)."""
    d = Path(directory)
    return sorted(d.glob("*.yaml")) if d.is_dir() else []


def load_fact_base(
    settings: Settings | None = None,
    *,
    extra_paths: Iterable[Path | str] = (),
    include_overlays: bool = True,
) -> FactBase:
    """Core facts + ``data/facts/*.yaml`` + validation overlays, as one read-only FactBase.

    Raises :class:`FactLintError` listing every problem when any file is malformed, a fact
    id is duplicated across files, or an overlay names an unknown fact.
    """
    s = settings or Settings.load()
    paths: list[Path] = [CORE_FACTS_PATH, *fact_files(facts_dir(s)), *(Path(p) for p in extra_paths)]
    overlays: list[Path] = []
    if include_overlays:
        overlays = fact_files(Path(s.paths.validation_results_dir))
    return FactBase.load(paths, overlays)


# --- rendering (used by retrieval and the review CLI) --------------------------------------------------------------------


def _compact(value: Any, limit: int = 220) -> str:
    text = yaml.safe_dump(value, default_flow_style=True, sort_keys=True, width=10_000).strip()
    if text.endswith("..."):
        text = text[:-3].strip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


def fact_snippet(facts: FactBase, fact_id: str, *, value_limit: int = 220) -> str:
    """One line for the strategist: id, value to USE (conservative when untested), unit, status, source.

    The value shown is ``FactBase.value()``, so an untested or conflicting safety fact shows its
    conservative value and says so; a rejected fact is never rendered as usable.
    """
    f = facts.get(fact_id)
    status = facts.effective_status(fact_id)
    if status is FactStatus.REJECTED:
        return f"- {fact_id}: REJECTED (do not use). {f.title}"
    lk = facts.value(fact_id)
    unit = f" {f.unit}" if f.unit else ""
    flag = " [conservative value; untested/conflicting]" if lk.used_conservative else ""
    delta = f" (changes in {f.changed_in})" if f.changed_in else ""
    return f"- {fact_id} = {_compact(lk.value, value_limit)}{unit} [{status.value}]{flag}{delta}: {f.title}"


# --- lint ------------------------------------------------------------------------------------------------------------------


@dataclass
class LintReport:
    """Problems block (CI fails); warnings are surfaced for the reviewer."""

    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files_checked: int = 0
    facts_checked: int = 0

    @property
    def ok(self) -> bool:
        return not self.problems

    def extend(self, other: "LintReport") -> None:
        self.problems += other.problems
        self.warnings += other.warnings
        self.files_checked += other.files_checked
        self.facts_checked += other.facts_checked

    def render(self) -> str:
        lines = [f"checked {self.files_checked} files, {self.facts_checked} facts"]
        lines += [f"PROBLEM {p}" for p in self.problems]
        lines += [f"warning {w}" for w in self.warnings]
        return "\n".join(lines)


def _fact_prose(raw: dict[str, Any]) -> str:
    return " ".join(str(raw.get(k) or "") for k in ("title", "notes"))


def lint_fact_files(
    paths: Sequence[Path],
    *,
    known_ids: Iterable[str] = (),
    claims: Sequence[RejectedClaim] | None = None,
) -> LintReport:
    """Schema, version pin, duplicate ids (also against ``known_ids``) and rejected-claim prose.

    Our own fact prose (titles, notes) must not re-state a rejected claim, except in a fact
    whose status is ``rejected`` (that is where the claim is recorded on purpose).
    """
    rep = LintReport()
    claims = list(claims) if claims is not None else load_rejected_claims()
    seen: dict[str, str] = {i: "core" for i in known_ids}
    for path in paths:
        rep.files_checked += 1
        try:
            doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            rep.problems.append(f"{Path(path).name}: unreadable ({exc})")
            continue
        if not isinstance(doc, dict):
            rep.problems.append(f"{Path(path).name}: top level must be a mapping")
            continue
        if doc.get("version") != GAME_VERSION:
            rep.problems.append(f"{Path(path).name}: file version must be {GAME_VERSION!r}")
        raws = doc.get("facts", [])
        if not isinstance(raws, list):
            rep.problems.append(f"{Path(path).name}: 'facts' must be a list")
            continue
        for raw in raws:
            rep.facts_checked += 1
            if not isinstance(raw, dict):
                rep.problems.append(f"{Path(path).name}: fact entries must be mappings")
                continue
            errs = lint_fact_dict(raw)
            rep.problems += [f"{Path(path).name}: {e}" for e in errs]
            fid = str(raw.get("id", "<no id>"))
            if fid in seen:
                rep.problems.append(f"{Path(path).name}: duplicate fact id {fid} (also in {seen[fid]})")
            else:
                seen[fid] = Path(path).name
            if raw.get("status") != FactStatus.REJECTED.value:
                hits = lint_text_against_rejected_claims(_fact_prose(raw), claims)
                if hits:
                    rep.problems.append(f"{Path(path).name}: {fid} prose matches rejected claims {hits}")
    return rep


def lint_overlays(directory: Path, fact_ids: Iterable[str]) -> LintReport:
    """Validation overlays parse and name known facts."""
    rep = LintReport()
    known = set(fact_ids)
    for path in fact_files(directory):
        rep.files_checked += 1
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for raw in doc.get("results", []) or []:
            try:
                res = ValidationResult.model_validate(raw)
            except Exception as exc:  # pydantic ValidationError and malformed rows alike
                rep.problems.append(f"{path.name}: invalid validation result ({exc})")
                continue
            if res.fact_id not in known:
                rep.problems.append(f"{path.name}: result for unknown fact {res.fact_id}")
    return rep


def lint_knowledge(settings: Settings | None = None) -> LintReport:
    """Every static check this module owns: fact files, overlays, a full load, phase cards."""
    from rsg.knowledge.cards import lint_cards  # local import: cards imports this module

    s = settings or Settings.load()
    core = FactBase.load([CORE_FACTS_PATH])
    rep = lint_fact_files(fact_files(facts_dir(s)), known_ids=core.ids())
    try:
        fb = load_fact_base(s)
    except FactLintError as exc:
        rep.problems += [f"load: {p}" for p in exc.problems]
        fb = core
    rep.extend(lint_overlays(Path(s.paths.validation_results_dir), fb.ids()))
    rep.extend(lint_cards(cards_dir(s), facts=fb))
    return rep


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m rsg.knowledge lint [--config rsg.yaml]``; exit 1 on problems."""
    parser = argparse.ArgumentParser(prog="rsg.knowledge", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["lint", "show"])
    parser.add_argument("fact_ids", nargs="*", help="fact ids for 'show'")
    parser.add_argument("--config", default=None, help="rsg.yaml path (default: RSG_CONFIG or ./rsg.yaml)")
    args = parser.parse_args(argv)
    settings = Settings.load(args.config)
    if args.command == "lint":
        rep = lint_knowledge(settings)
        sys.stdout.write(rep.render() + "\n")
        return 0 if rep.ok else 1
    fb = load_fact_base(settings)
    for fid in args.fact_ids:
        sys.stdout.write(fact_snippet(fb, fid) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI shim
    raise SystemExit(main())
