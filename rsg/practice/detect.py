"""Detect the rsg-practice mod so a ruleset run can refuse to start (DESIGN.md section 6).

The mod is a privileged channel; a run made with it present cannot be certified. It leaves
traces this module looks for, without ever talking to the game:

==========================  ===========  ======================================================
finding                     severity     where
==========================  ===========  ======================================================
``game_marker``             blocking     ``<gamedir>/rsg-practice.marker.json`` (written at every
                                         start with the mod loaded; the mod never deletes it)
``mod_jar``                 blocking     a jar under ``<gamedir>/mods/`` whose
                                         ``fabric.mod.json`` id is ``rsg-practice`` or which
                                         carries the mod's classes / resources (a renamed jar
                                         is still found)
                                         (also nested jar-in-jar ``META-INF/jars/*.jar``)
``unreadable_jar``          blocking     a jar in ``mods/`` that cannot be inspected (fail closed)
``world_missing``           blocking     the world to certify is not a directory with
                                         ``level.dat`` (a typo must not certify anything)
``world_marker``            blocking*    ``<world>/data/rsg_practice.json``; blocking for the
                                         world being certified (:func:`scan_world`), a warning
                                         for old worlds in ``saves/`` (a ruleset run uses a new one)
``window_title`` / ``f3``   blocking     the announcement ``RSG PRACTICE`` in a window title or
                                         the F3 column (:func:`scan_announcements`)
``disabled_mod_jar``        warning      ``rsg-practice`` jar renamed ``*.jar.disabled``
``mod_config``              warning      ``<gamedir>/config/rsg-practice.json``
``mod_output``              warning      ``<gamedir>/rsg-practice/`` (labels, records, results)
``sentinel``                info         ``<gamedir>/rsg-ruleset-run.lock`` (the hard stop the
                                         runner creates; the mod refuses to start while it exists)
==========================  ===========  ======================================================

Run the scan in a separate process before the ruleset AGENT installs its guards
(``python -m rsg.practice.detect --game-dir DIR``; exit code 0 = clean, 3 = practice mod
found, 2 = usage error), so the agent process never imports this privileged package and
never reads the game directory itself. :class:`RulesetSentinel` creates and removes the
sentinel file around a ruleset run. Only the standard library, pydantic and ``rsg.core``
are used.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
import zipfile
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.errors import RulesetViolation
from rsg.core.events import Event

from .events import PracticeModDetected
from .protocol import ANNOUNCE_TAG, MOD_ID, SCHEMA_MARKER, SCHEMA_WORLD_MARKER

GAME_MARKER = "rsg-practice.marker.json"
WORLD_MARKER = Path("data") / "rsg_practice.json"
MOD_CONFIG = Path("config") / "rsg-practice.json"
MOD_OUTPUT_DIR = "rsg-practice"
SENTINEL = "rsg-ruleset-run.lock"
SENTINEL_SCHEMA = "rsg-agent/ruleset-sentinel@1"

MOD_CLASS_PREFIX = "com/rsgagent/practice/"
MOD_RESOURCE_PREFIX = "rsg_practice/"
MOD_MIXIN_CONFIG = "rsg-practice.mixins.json"

MAX_FABRIC_JSON_BYTES = 1 << 20
NESTED_JAR_PREFIX = "META-INF/jars/"
MAX_NESTED_JAR_BYTES = 256 << 20
MAX_NESTED_DEPTH = 2
LEVEL_DAT = "level.dat"

EXIT_CLEAN = 0
EXIT_USAGE = 2
EXIT_PRACTICE_FOUND = 3


class FindingKind(StrEnum):
    GAME_MARKER = "game_marker"
    MOD_JAR = "mod_jar"
    UNREADABLE_JAR = "unreadable_jar"
    WORLD_MISSING = "world_missing"
    DISABLED_MOD_JAR = "disabled_mod_jar"
    WORLD_MARKER = "world_marker"
    WINDOW_TITLE = "window_title"
    F3_TAG = "f3"
    MOD_CONFIG = "mod_config"
    MOD_OUTPUT = "mod_output"
    SENTINEL = "sentinel"


class Severity(StrEnum):
    BLOCKING = "blocking"
    WARNING = "warning"
    INFO = "info"


class PracticeFinding(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: FindingKind
    severity: Severity
    path: str | None = None
    detail: str = ""


class PracticeScan(BaseModel):
    """Result of a scan. ``clean`` is True when nothing blocking was found."""

    model_config = ConfigDict(frozen=True)

    location: str
    findings: tuple[PracticeFinding, ...] = ()
    jars_inspected: int = 0
    scanned_at: float = Field(default_factory=time.time)

    @property
    def blocking(self) -> tuple[PracticeFinding, ...]:
        return tuple(f for f in self.findings if f.severity is Severity.BLOCKING)

    @property
    def warnings(self) -> tuple[PracticeFinding, ...]:
        return tuple(f for f in self.findings if f.severity is Severity.WARNING)

    @property
    def clean(self) -> bool:
        return not self.blocking

    def refusal_message(self) -> str:
        if self.clean:
            return f"{self.location}: no rsg-practice traces that block a ruleset run"
        traces = [f for f in self.blocking if f.kind is not FindingKind.WORLD_MISSING]
        head = "the rsg-practice mod is present; " if traces else ""
        lines = [f"{self.location}: {head}a ruleset run cannot be certified here:"]
        lines += [f"  - {f.kind.value}: {f.path or ''} {f.detail}".rstrip() for f in self.blocking]
        if traces:
            lines.append("Remove the jar from mods/, delete rsg-practice.marker.json and use a freshly created world (docs/PRACTICE_MOD.md).")
        else:
            lines.append("Point the check at the run's real world directory (the one holding level.dat).")
        return "\n".join(lines)

    def merged(self, other: "PracticeScan") -> "PracticeScan":
        return PracticeScan(location=self.location, findings=self.findings + other.findings, jars_inspected=self.jars_inspected + other.jars_inspected)


# --- jars ------------------------------------------------------------------------------------------------------


def _fabric_mod_id(zf: zipfile.ZipFile) -> str | None:
    try:
        info = zf.getinfo("fabric.mod.json")
    except KeyError:
        return None
    if info.file_size > MAX_FABRIC_JSON_BYTES:
        return None
    try:
        doc = json.loads(zf.read(info).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    mid = doc.get("id") if isinstance(doc, dict) else None
    return mid if isinstance(mid, str) else None


def _inspect_zip(zf: zipfile.ZipFile, depth: int) -> tuple[bool | None, str]:
    mid = _fabric_mod_id(zf)
    if mid == MOD_ID:
        return True, f"fabric.mod.json id {MOD_ID!r}"
    nested: list[zipfile.ZipInfo] = []
    for info in zf.infolist():
        name = info.filename
        if name.startswith(MOD_CLASS_PREFIX) or name.startswith(MOD_RESOURCE_PREFIX) or name == MOD_MIXIN_CONFIG:
            return True, f"contains {name!r} (mod id {mid!r})"
        if name.startswith(NESTED_JAR_PREFIX) and name.lower().endswith(".jar") and not info.is_dir():
            nested.append(info)
    for info in nested:
        if depth >= MAX_NESTED_DEPTH or info.file_size > MAX_NESTED_JAR_BYTES:
            return None, f"nested jar {info.filename!r} not inspected (depth {depth + 1} or {info.file_size} bytes over the bound)"
        try:
            with zipfile.ZipFile(io.BytesIO(zf.read(info))) as inner:
                hit, why = _inspect_zip(inner, depth + 1)
        except (OSError, zipfile.BadZipFile, RuntimeError, ValueError) as exc:
            return None, f"nested jar {info.filename!r}: {type(exc).__name__}: {exc}"
        if hit is None:
            return None, f"nested jar {info.filename!r}: {why}"
        if hit:
            return True, f"contains nested {info.filename!r} ({why})"
    return False, f"mod id {mid!r}" + (f", {len(nested)} nested jar(s) clean" if nested else "")


def inspect_jar(path: Path | str) -> tuple[bool | None, str]:
    """Is ``path`` the rsg-practice mod? ``(True|False, why)``, or ``(None, error)`` if unreadable.

    A jar counts when its ``fabric.mod.json`` id is ``rsg-practice``, when it carries the
    mod's package, resources or mixin config (catches a jar whose id was edited), or when a
    jar-in-jar it bundles under ``META-INF/jars/`` (Fabric loads those too) does, checked
    recursively up to :data:`MAX_NESTED_DEPTH` levels. A nested jar that cannot be inspected
    (corrupt, too deep or too large) makes the whole jar unreadable, which blocks (fail closed).
    """
    p = Path(path)
    try:
        with zipfile.ZipFile(p) as zf:
            return _inspect_zip(zf, 0)
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _mod_jars(mods_dir: Path) -> Iterable[Path]:
    """Jars Fabric could load from ``mods/`` (top level and one nested level, conservatively)."""
    if not mods_dir.is_dir():
        return []
    out: list[Path] = []
    for p in sorted(mods_dir.iterdir()):
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            out.extend(sorted(q for q in p.iterdir() if q.is_file()))
    return out


def scan_mods(mods_dir: Path) -> tuple[list[PracticeFinding], int]:
    findings: list[PracticeFinding] = []
    inspected = 0
    for p in _mod_jars(mods_dir):
        name = p.name.lower()
        disabled = name.endswith(".jar.disabled")
        if not (name.endswith(".jar") or disabled):
            continue
        inspected += 1
        hit, why = inspect_jar(p)
        if hit is None:
            if disabled:
                findings.append(PracticeFinding(kind=FindingKind.DISABLED_MOD_JAR, severity=Severity.WARNING, path=str(p), detail=f"disabled jar could not be inspected ({why})"))
            else:
                findings.append(PracticeFinding(kind=FindingKind.UNREADABLE_JAR, severity=Severity.BLOCKING, path=str(p), detail=f"cannot rule out rsg-practice: {why}"))
        elif hit:
            if disabled:
                findings.append(PracticeFinding(kind=FindingKind.DISABLED_MOD_JAR, severity=Severity.WARNING, path=str(p), detail=why))
            else:
                findings.append(PracticeFinding(kind=FindingKind.MOD_JAR, severity=Severity.BLOCKING, path=str(p), detail=why))
    return findings, inspected


# --- markers -----------------------------------------------------------------------------------------------------


def _marker_detail(path: Path, expected_schema: str) -> str:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "present (unparseable)"
    if not isinstance(doc, dict):
        return "present (not an object)"
    schema = doc.get("schema")
    bits = [f"schema={schema!r}" if schema != expected_schema else expected_schema]
    for k in ("mod_version", "loaded_at", "last_loaded_at", "dev_mode", "features_used"):
        if k in doc:
            v = doc[k]
            bits.append(f"{k}={sorted(v) if isinstance(v, dict) else v!r}")
    return ", ".join(bits)


def scan_world(world_dir: Path | str) -> PracticeScan:
    """Scan one world directory: its rsg-practice world marker makes it uncertifiable.

    A path that is not a world (missing, not a directory, no ``level.dat``) is a blocking
    ``world_missing`` finding: certification fails closed on a typo or an unmounted disk.
    """
    w = Path(world_dir)
    findings: list[PracticeFinding] = []
    if not w.is_dir():
        findings.append(PracticeFinding(kind=FindingKind.WORLD_MISSING, severity=Severity.BLOCKING, path=str(w), detail="not a directory: nothing to certify"))
        return PracticeScan(location=str(w), findings=tuple(findings))
    if not (w / LEVEL_DAT).is_file():
        findings.append(PracticeFinding(kind=FindingKind.WORLD_MISSING, severity=Severity.BLOCKING, path=str(w / LEVEL_DAT), detail="no level.dat: not a Minecraft world"))
    marker = w / WORLD_MARKER
    if marker.exists():
        findings.append(PracticeFinding(kind=FindingKind.WORLD_MARKER, severity=Severity.BLOCKING, path=str(marker), detail=_marker_detail(marker, SCHEMA_WORLD_MARKER)))
    return PracticeScan(location=str(w), findings=tuple(findings))


def scan_game_dir(game_dir: Path | str, *, include_worlds: bool = True) -> PracticeScan:
    """Scan a game directory (instance root holding ``mods/``, ``config/``, ``saves/``)."""
    g = Path(game_dir)
    findings: list[PracticeFinding] = []
    marker = g / GAME_MARKER
    if marker.exists():
        findings.append(PracticeFinding(kind=FindingKind.GAME_MARKER, severity=Severity.BLOCKING, path=str(marker), detail=_marker_detail(marker, SCHEMA_MARKER)))
    jar_findings, inspected = scan_mods(g / "mods")
    findings += jar_findings
    cfg = g / MOD_CONFIG
    if cfg.exists():
        findings.append(PracticeFinding(kind=FindingKind.MOD_CONFIG, severity=Severity.WARNING, path=str(cfg), detail="the mod has run in this instance"))
    out = g / MOD_OUTPUT_DIR
    if out.is_dir():
        findings.append(PracticeFinding(kind=FindingKind.MOD_OUTPUT, severity=Severity.WARNING, path=str(out), detail="mod output directory"))
    sentinel = g / SENTINEL
    if sentinel.exists():
        findings.append(PracticeFinding(kind=FindingKind.SENTINEL, severity=Severity.INFO, path=str(sentinel), detail="ruleset sentinel present"))
    if include_worlds:
        saves = g / "saves"
        if saves.is_dir():
            for w in sorted(p for p in saves.iterdir() if p.is_dir()):
                m = w / WORLD_MARKER
                if m.exists():
                    findings.append(PracticeFinding(kind=FindingKind.WORLD_MARKER, severity=Severity.WARNING, path=str(m), detail="old practice world (never certifiable; a ruleset run must use a new world)"))
    return PracticeScan(location=str(g), findings=tuple(findings), jars_inspected=inspected)


def title_announces_practice(title: str | None) -> bool:
    """Does a window title carry the mod's ``| RSG PRACTICE`` suffix?"""
    return bool(title) and ANNOUNCE_TAG in title.upper()  # type: ignore[union-attr]


def f3_announces_practice(lines: Sequence[str]) -> bool:
    """Does the F3 left column carry the mod's ``RSG PRACTICE <version> ...`` tag line?"""
    return any(line.strip().upper().startswith(ANNOUNCE_TAG) for line in lines if isinstance(line, str))


def scan_announcements(*, window_titles: Sequence[str] = (), f3_lines: Sequence[str] = ()) -> PracticeScan:
    """Findings from what a running client shows (window titles, F3 text read from pixels)."""
    findings: list[PracticeFinding] = []
    for t in window_titles:
        if title_announces_practice(t):
            findings.append(PracticeFinding(kind=FindingKind.WINDOW_TITLE, severity=Severity.BLOCKING, detail=f"window title {t!r}"))
    if f3_announces_practice(f3_lines):
        tag = next(line for line in f3_lines if line.strip().upper().startswith(ANNOUNCE_TAG))
        findings.append(PracticeFinding(kind=FindingKind.F3_TAG, severity=Severity.BLOCKING, detail=f"F3 line {tag.strip()!r}"))
    return PracticeScan(location="client", findings=tuple(findings))


def require_no_practice_mod(game_dir: Path | str, *, window_titles: Sequence[str] = (), f3_lines: Sequence[str] = ()) -> PracticeScan:
    """Raise ``RulesetViolation`` if anything blocking is found; returns the (clean) scan otherwise."""
    scan = scan_game_dir(game_dir).merged(scan_announcements(window_titles=window_titles, f3_lines=f3_lines))
    if not scan.clean:
        raise RulesetViolation(scan.refusal_message())
    return scan


def require_certifiable_world(world_dir: Path | str) -> PracticeScan:
    """Raise ``RulesetViolation`` if the world was ever opened with the mod (post-run evaluator)."""
    scan = scan_world(world_dir)
    if not scan.clean:
        raise RulesetViolation(scan.refusal_message())
    return scan


def publish_scan(scan: PracticeScan, publish: Callable[[Event], Any]) -> PracticeModDetected | None:
    """Publish ``practice.mod_detected`` when ``scan`` found blocking traces or warnings."""
    if not scan.blocking and not scan.warnings:
        return None
    ev = PracticeModDetected(
        location=scan.location,
        blocking=[f"{f.kind.value}:{f.path or f.detail}" for f in scan.blocking],
        warnings=[f"{f.kind.value}:{f.path or f.detail}" for f in scan.warnings],
    )
    publish(ev)
    return ev


# --- the ruleset sentinel ---------------------------------------------------------------------------------------


class RulesetSentinel:
    """Creates ``<gamedir>/rsg-ruleset-run.lock`` for the duration of a ruleset run.

    While the file exists the mod refuses to let the game start and refuses every feature
    (``ruleset_run``). Use as a context manager around launching / attaching to the game.
    It removes only a sentinel it created itself (matching ``run_id`` and ``pid``).
    """

    def __init__(self, game_dir: Path | str, run_id: str) -> None:
        self.path = Path(game_dir) / SENTINEL
        self.run_id = run_id
        self._created = False

    def create(self) -> Path:
        if self.path.exists():
            raise RulesetViolation(f"{self.path} already exists: another ruleset run owns this instance (or a stale lock must be removed by hand)")
        doc = {"schema": SENTINEL_SCHEMA, "run_id": self.run_id, "pid": os.getpid(), "created_at": time.time()}
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        self._created = True
        return self.path

    def remove(self) -> bool:
        if not self._created or not self.path.exists():
            return False
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(doc, dict) or doc.get("run_id") != self.run_id or doc.get("pid") != os.getpid():
            return False
        self.path.unlink()
        self._created = False
        return True

    def __enter__(self) -> "RulesetSentinel":
        self.create()
        return self

    def __exit__(self, *exc: object) -> None:
        self.remove()


# --- CLI --------------------------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m rsg.practice.detect --game-dir DIR [--world W ...] [--title T ...] [--json]``."""
    ap = argparse.ArgumentParser(prog="python -m rsg.practice.detect", description="Refuse a ruleset run if the rsg-practice mod is present.")
    ap.add_argument("--game-dir", type=Path, help="game directory of the instance (mods/, config/, saves/)")
    ap.add_argument("--world", type=Path, action="append", default=[], help="a world directory to certify (repeatable)")
    ap.add_argument("--title", action="append", default=[], help="a window title of the running client (repeatable)")
    ap.add_argument("--no-worlds", action="store_true", help="do not list old practice worlds under saves/")
    ap.add_argument("--json", action="store_true", help="print the scan as JSON")
    try:
        args = ap.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code else EXIT_CLEAN
    if args.game_dir is None and not args.world and not args.title:
        ap.print_usage(sys.stderr)
        return EXIT_USAGE
    scans: list[PracticeScan] = []
    if args.game_dir is not None:
        if not args.game_dir.is_dir():
            print(f"not a directory: {args.game_dir}", file=sys.stderr)
            return EXIT_USAGE
        scans.append(scan_game_dir(args.game_dir, include_worlds=not args.no_worlds))
    for w in args.world:
        if not w.is_dir():
            print(f"not a directory: {w}", file=sys.stderr)
            return EXIT_USAGE
    scans += [scan_world(w) for w in args.world]
    if args.title:
        scans.append(scan_announcements(window_titles=args.title))
    clean = all(s.clean for s in scans)
    if args.json:
        print(json.dumps({"clean": clean, "scans": [s.model_dump(mode="json") for s in scans]}, indent=2))
    else:
        for s in scans:
            print(s.refusal_message())
            for f in s.warnings:
                print(f"  (warning) {f.kind.value}: {f.path or ''} {f.detail}".rstrip())
    return EXIT_CLEAN if clean else EXIT_PRACTICE_FOUND


if __name__ == "__main__":  # pragma: no cover - exercised through subprocess in tests
    raise SystemExit(main())
