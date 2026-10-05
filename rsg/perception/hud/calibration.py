"""Per-machine HUD / GUI calibration (layout overrides and captured item icons).

The overlay calibration record (:class:`rsg.perception.calibration.CalibrationRecord`,
M03) already holds the capture geometry (GUI scale, origin offsets inside the captured
frame). This module adds what HUD and GUI perception calibrate on top of it:

* :class:`~rsg.perception.hud.layout.HudLayout` and
  :class:`~rsg.perception.gui.layouts.GuiLayout` overrides (any default geometry
  that a real client draws differently);
* the 3-D block icon projection (:class:`~rsg.perception.hud.icons.BlockProjection`);
* captured item icon templates (beds, shields, chests and any block whose derived
  template does not match), measured from frames of known inventories (the practice
  mod reports the true slot contents).

Records live next to the overlay records, in a subdirectory so the overlay store's
key listing is unaffected::

    <calibration_dir>/<machine_id>/hud_gui/<calibration_key>.json
    <calibration_dir>/<machine_id>/hud_gui/<calibration_key>.icons.npz

A missing record is not an error: :meth:`HudGuiCalibrationStore.load` returns the
documented defaults (``is_default=True``).
"""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.config import ClientSettingsProfile, Settings

import numpy as np

from rsg.core.items import ItemId

from ..calibration.store import default_machine_id
from ..gui.layouts import GuiLayout
from .counts import CountReader
from .icons import ICON, BlockProjection, IconLibrary, ItemTemplate
from .layout import HudLayout
from .sprites import Interval, sample_area

SCHEMA_VERSION = 1
SUBDIR = "hud_gui"


class HudGuiCalibration(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = SCHEMA_VERSION
    machine_id: str = "default"
    calibration_key: str = ""
    is_default: bool = True
    updated_at: float | None = None
    hud: HudLayout = Field(default_factory=HudLayout)
    gui: GuiLayout = Field(default_factory=GuiLayout)
    block_projection: BlockProjection = Field(default_factory=BlockProjection)
    validated_refs: tuple[str, ...] = ()  # practice-mod / validation evidence ids that confirmed the layout
    notes: str = ""

    @property
    def layout_validated(self) -> bool:
        """True when the layout is a saved record confirmed by practice-mod validation evidence."""
        return not self.is_default and bool(self.validated_refs)

    @classmethod
    def default(cls, machine_id: str = "default", profile: ClientSettingsProfile | None = None) -> "HudGuiCalibration":
        prof = profile or ClientSettingsProfile()
        return cls(machine_id=machine_id, calibration_key=prof.calibration_key())


class HudGuiCalibrationStore:
    """JSON records (and captured icon templates) under ``root/<machine_id>/hud_gui/``."""

    def __init__(self, root: Path | str, machine_id: str | None = None) -> None:
        self.root = Path(root).expanduser()
        self.machine_id = machine_id or default_machine_id()

    @classmethod
    def from_settings(cls, settings: Settings, machine_id: str | None = None) -> "HudGuiCalibrationStore":
        return cls(settings.paths.calibration_dir, machine_id)

    def dir(self) -> Path:
        return self.root / self.machine_id / SUBDIR

    def path_for(self, profile: ClientSettingsProfile) -> Path:
        return self.dir() / f"{profile.calibration_key()}.json"

    def icons_path(self, profile: ClientSettingsProfile) -> Path:
        return self.dir() / f"{profile.calibration_key()}.icons.npz"

    def load(self, profile: ClientSettingsProfile) -> HudGuiCalibration:
        p = self.path_for(profile)
        if not p.is_file():
            return HudGuiCalibration.default(self.machine_id, profile)
        rec = HudGuiCalibration.model_validate_json(p.read_text(encoding="utf-8"))
        if rec.calibration_key != profile.calibration_key() or rec.machine_id != self.machine_id:
            raise ValueError(f"calibration file {p} does not belong to this machine / profile")
        return rec

    def save(self, record: HudGuiCalibration) -> Path:
        if record.machine_id != self.machine_id:
            raise ValueError("record belongs to another machine")
        rec = record.model_copy(update={"is_default": False, "updated_at": time.time()})
        p = self.dir() / f"{rec.calibration_key}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".hudgui-", suffix=".json", dir=p.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(rec.model_dump_json(indent=2))
            os.replace(tmp, p)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return p

    def save_icons(self, profile: ClientSettingsProfile, library: IconLibrary) -> Path:
        return library.save_captured(self.icons_path(profile))

    def load_icons(self, profile: ClientSettingsProfile, library: IconLibrary) -> int:
        return library.load_captured(self.icons_path(profile))


def capture_icon(
    library: IconLibrary,
    pixels: np.ndarray,
    x: int,
    y: int,
    scale: int,
    item: ItemId,
    background: Interval,
    *,
    counts: CountReader | None = None,
    variant: str | None = None,
    tolerance: float = 24.0,
    source: str = "capture",
) -> ItemTemplate | None:
    """Measure an item's icon from a frame whose slot content is known (practice-mod ground truth).

    The template is the area-averaged slot; its item pixels are those that do not agree with the
    slot ``background`` (count digits masked out when a ``counts`` reader is given). Returns None
    when too few item pixels are visible to make a template.
    """
    rgb = sample_area(pixels, x, y, ICON, ICON, scale)
    if np.isnan(rgb).any():
        return None
    item_mask = ~background.agree(rgb, tolerance)
    if counts is not None:
        item_mask &= ~counts.read(pixels, x, y, scale).mask
    if int(item_mask.sum()) < 10:
        return None
    return library.capture(item, rgb, item_mask, variant=variant, source=source)

