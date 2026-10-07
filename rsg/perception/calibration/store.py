"""Per-machine calibration store.

Perception thresholds depend on the machine (capture offsets, display scaling) and on
the client settings (GUI scale, render distance, entity distance, FOV ...). Records are
therefore keyed by ``(machine_id, ClientSettingsProfile.calibration_key())`` and stored
as JSON under ``paths.calibration_dir``::

    <calibration_dir>/<machine_id>/<calibration_key>.json

A record holds:

* glyph geometry: GUI scale override and whole-pixel origin offsets of the game image
  inside the captured frame;
* the overlay layout (:class:`~rsg.perception.calibration.layout.OverlayLayout`) and the
  F3 plausibility limits / parser policy;
* the bastion entity-counter threshold (validation fact V09) and the pie-chart spawner
  thresholds (V10), with the validation evidence that produced them;
* boss-bar reference colours.

Unset calibrated values fall back to the fact base (``bastion.entity_counter_threshold``,
``pie_chart.spawner_signal``), whose conservative values apply until validated. A
missing file is not an error: :meth:`CalibrationStore.load` returns the default record
(``is_default=True``) so a fresh machine starts from documented defaults.

Writes are atomic (temp file + rename). The store is read-only at run time by
convention; calibration scenarios (M20) and the doctor write it.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from rsg.core.config import ClientSettingsProfile, Settings
from rsg.core.knowledge import FactBase

from .layout import OverlayLayout, ParserPolicy, PlausibilityLimits

SCHEMA_VERSION = 1
MACHINE_ID_ENV = "RSG_MACHINE_ID"
MACHINE_ID_FILE_ENV = "RSG_MACHINE_ID_FILE"
_SAFE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def machine_id_file() -> Path:
    """Where the machine id is kept once chosen: ``$RSG_MACHINE_ID_FILE`` or ``~/.rsg/machine_id``."""
    env = os.environ.get(MACHINE_ID_FILE_ENV)
    return Path(env).expanduser() if env else Path.home() / ".rsg" / "machine_id"


def _hashed_machine_id() -> str:
    raw = f"{platform.node()}|{uuid.getnode():012x}|{platform.system()}"
    return "m-" + hashlib.sha256(raw.encode()).hexdigest()[:12]


def default_machine_id() -> str:
    """Stable id for this machine: ``$RSG_MACHINE_ID``, else the id kept in :func:`machine_id_file`,
    else a hash of hostname + MAC address, which is then kept in that file.

    The hash alone is NOT stable on macOS: ``uuid.getnode()`` can return a per-boot (private)
    MAC address and the hostname can follow the network, so after the 2026-10-07 13:03 reboot
    every calibration record (aim gain, overlay layout) sat under the old id and the live runs
    re-measured from scratch. Keeping the first id makes the records survive reboots."""
    env = os.environ.get(MACHINE_ID_ENV)
    if env:
        if not _SAFE.match(env):
            raise ValueError(f"{MACHINE_ID_ENV} must match {_SAFE.pattern}")
        return env
    path = machine_id_file()
    try:
        kept = path.read_text(encoding="utf-8").strip()
    except OSError:
        kept = ""
    if kept and _SAFE.match(kept):
        return kept
    mid = _hashed_machine_id()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(mid + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass  # read-only home: the hash still works for this boot
    return mid


class CalibrationMismatch(ValueError):
    """A calibration record does not belong to the font / client it is applied to."""


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class GlyphCalibration(_Model):
    gui_scale: int | None = Field(default=None, ge=1, le=16)  # Retina / 4K windows reach 7-12 on "Auto"  # None: use the frame / profile scale
    origin_x_px: int = 0  # game image offset inside the captured frame (window chrome)
    origin_y_px: int = 0
    content_size_px: tuple[int, int] | None = None  # game image (w, h) inside the frame; None: rest of the frame
    font_fingerprint: str | None = None  # BitmapFont.fingerprint the record was measured with


class BastionCalibration(_Model):
    """Entity-counter bastion test b - (M + C) (validation fact V09)."""

    entity_counter_threshold: int | None = None  # None: use the fact base
    partial_floor: int | None = None  # signals in [partial_floor, threshold) are "partial / re-test"
    true_positive_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    false_positive_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    validation_ref: str | None = None  # e.g. "V09"
    evidence_refs: tuple[str, ...] = ()


class PieCalibration(_Model):
    """Pie-chart spawner signal (validation fact V10)."""

    spawner_entry_substring: str = "mob_spawner"  # block-entity registry id fragment in the legend
    spawner_min_pct_of_parent: float | None = None  # None: presence alone (tie-breaker only)
    section: str = "blockEntities"  # profiler section whose legend is read
    validation_ref: str | None = None  # e.g. "V10"
    evidence_refs: tuple[str, ...] = ()


class BossBarCalibration(_Model):
    progress_rgb: tuple[int, int, int] | None = None  # filled part of the dragon bar
    background_rgb: tuple[int, int, int] | None = None  # empty part


SUBTITLE_FALLBACK_ALPHA = 0.8
"""``GameOptions.getTextBackgroundColor(0.8F)``: the subtitle box alpha while the text background
is "Chat only" (``backgroundForChatOnly``); "Everywhere" uses ``textBackgroundOpacity``."""


def layout_for_profile(profile: ClientSettingsProfile) -> OverlayLayout:
    """Overlay layout defaults for the profile's text-background options (1.16.1 ChatHud always
    uses ``textBackgroundOpacity``; SubtitlesHud uses it only with "Text Background: Everywhere").
    The action bar's box (Everywhere) is black under white text, which its near-white ink
    threshold already reads."""
    lay = OverlayLayout()
    a = float(profile.text_background_opacity)
    sub = SUBTITLE_FALLBACK_ALPHA if profile.background_for_chat_only else a
    return lay.model_copy(update={
        "chat": lay.chat.model_copy(update={"background_alpha": a}),
        "subtitles": lay.subtitles.model_copy(update={"box_alpha": sub}),
    })


class CalibrationRecord(_Model):
    schema_version: int = SCHEMA_VERSION
    machine_id: str
    calibration_key: str
    profile: dict[str, Any] = Field(default_factory=dict)  # ClientSettingsProfile dump, for humans
    created_at: float | None = None
    updated_at: float | None = None
    is_default: bool = False
    glyph: GlyphCalibration = Field(default_factory=GlyphCalibration)
    layout: OverlayLayout = Field(default_factory=OverlayLayout)
    limits: PlausibilityLimits = Field(default_factory=PlausibilityLimits)
    policy: ParserPolicy = Field(default_factory=ParserPolicy)
    bastion: BastionCalibration = Field(default_factory=BastionCalibration)
    pie: PieCalibration = Field(default_factory=PieCalibration)
    bossbar: BossBarCalibration = Field(default_factory=BossBarCalibration)
    notes: str = ""

    @field_validator("schema_version")
    @classmethod
    def _schema(cls, v: int) -> int:
        if v != SCHEMA_VERSION:
            raise ValueError(f"calibration schema {v} is not supported (expected {SCHEMA_VERSION})")
        return v

    @classmethod
    def default(cls, machine_id: str = "default", profile: ClientSettingsProfile | None = None) -> "CalibrationRecord":
        """Documented defaults (nothing measured)."""
        prof = profile or ClientSettingsProfile()
        return cls(machine_id=machine_id, calibration_key=prof.calibration_key(), profile=prof.model_dump(mode="json"), is_default=True, layout=layout_for_profile(prof))

    def evolve(self, **changes: Any) -> "CalibrationRecord":
        return self.model_copy(update=changes)


class ThresholdLookup(BaseModel):
    """A threshold and where it came from."""

    model_config = ConfigDict(frozen=True)

    value: Any
    source: str  # "calibration" | "calibration_unvalidated" | "fact" | "default"
    fact_id: str | None = None
    used_conservative: bool = False
    validated: bool = False


def bastion_threshold(record: CalibrationRecord, facts: FactBase | None) -> ThresholdLookup | None:
    """The V09 entity-counter threshold to use.

    * a calibrated threshold with ``validation_ref`` (a V09 run produced it): used as is;
    * an unvalidated calibrated threshold (hand-written): never lowers the fact base
      value, so ``max(calibrated, fact)``; without a fact base it is not used at all;
    * otherwise the fact base value (its conservative value until validated).
    """
    fid = "bastion.entity_counter_threshold"
    fact: ThresholdLookup | None = None
    if facts is not None and fid in facts:
        lk = facts.value(fid)
        fact = ThresholdLookup(value=int(facts.num(fid)), source="fact", fact_id=fid, used_conservative=lk.used_conservative, validated=lk.status.value == "validated")
    cal = record.bastion.entity_counter_threshold
    if cal is not None:
        if record.bastion.validation_ref is not None:
            return ThresholdLookup(value=int(cal), source="calibration", validated=True)
        if fact is not None and int(cal) > int(fact.value):
            return ThresholdLookup(value=int(cal), source="calibration_unvalidated", fact_id=fid, validated=False)
    return fact


def pie_spawner_policy(record: CalibrationRecord, facts: FactBase | None) -> ThresholdLookup:
    """How much to trust a spawner entry: calibrated min % (V10) or the fact's role."""
    if record.pie.spawner_min_pct_of_parent is not None:
        return ThresholdLookup(value=float(record.pie.spawner_min_pct_of_parent), source="calibration", validated=record.pie.validation_ref is not None)
    fid = "pie_chart.spawner_signal"
    if facts is None or fid not in facts:
        return ThresholdLookup(value="tie_breaker_only", source="default")
    lk = facts.value(fid)
    return ThresholdLookup(value=lk.value, source="fact", fact_id=fid, used_conservative=lk.used_conservative, validated=lk.status.value == "validated")


class CalibrationStore:
    """JSON records under ``root/<machine_id>/<calibration_key>.json``."""

    def __init__(self, root: Path | str, machine_id: str | None = None) -> None:
        self.root = Path(root).expanduser()
        self.machine_id = machine_id or default_machine_id()
        if not _SAFE.match(self.machine_id):
            raise ValueError(f"machine id {self.machine_id!r} must match {_SAFE.pattern}")

    @classmethod
    def from_settings(cls, settings: Settings, machine_id: str | None = None) -> "CalibrationStore":
        return cls(settings.paths.calibration_dir, machine_id)

    def path_for(self, profile: ClientSettingsProfile) -> Path:
        return self.root / self.machine_id / f"{profile.calibration_key()}.json"

    def exists(self, profile: ClientSettingsProfile) -> bool:
        return self.path_for(profile).is_file()

    def load(self, profile: ClientSettingsProfile) -> CalibrationRecord:
        """The stored record for this profile, or the default record when none exists."""
        path = self.path_for(profile)
        if not path.is_file():
            return CalibrationRecord.default(self.machine_id, profile)
        data = json.loads(path.read_text(encoding="utf-8"))
        rec = CalibrationRecord.model_validate(data)
        if rec.calibration_key != profile.calibration_key() or rec.machine_id != self.machine_id:
            raise ValueError(f"calibration file {path} does not belong to this machine / profile")
        return rec

    def save(self, record: CalibrationRecord) -> Path:
        """Atomically write ``record`` (stamping created/updated times); returns the path."""
        if record.machine_id != self.machine_id:
            raise ValueError("record belongs to another machine")
        if not _SAFE.match(record.calibration_key):
            raise ValueError("bad calibration key")
        now = time.time()
        rec = record.evolve(is_default=False, created_at=record.created_at or now, updated_at=now)
        path = self.root / self.machine_id / f"{rec.calibration_key}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".cal-", suffix=".json", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(rec.model_dump_json(indent=2))
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return path

    def update(self, profile: ClientSettingsProfile, **sections: Any) -> CalibrationRecord:
        """Load (or default), replace the given sections, save and return the new record."""
        rec = self.load(profile).evolve(**sections)
        rec = CalibrationRecord.model_validate(rec.model_dump())  # re-validate replaced sections
        self.save(rec)
        return self.load(profile)

    def keys(self) -> list[str]:
        """Calibration keys stored for this machine."""
        d = self.root / self.machine_id
        if not d.is_dir():
            return []
        return sorted(p.stem for p in d.glob("*.json"))
