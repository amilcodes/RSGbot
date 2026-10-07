"""Per-machine HUD / GUI calibration (layout overrides and captured item icons).

The overlay calibration record (:class:`rsg.perception.calibration.CalibrationRecord`,
M03) already holds the capture geometry (GUI scale, origin offsets inside the captured
frame). This module adds what HUD and GUI perception calibrate on top of it:

* :class:`~rsg.perception.hud.layout.HudLayout` and
  :class:`~rsg.perception.gui.layouts.GuiLayout` overrides (any default geometry
  that a real client draws differently);
* the 3-D block icon projection (:class:`~rsg.perception.hud.icons.BlockProjection`): the
  render is derived from the jar's block models and the client's GUI lighting; per-machine
  face factors are fitted from slots of known block items by :func:`fit_block_projection`;
* captured item icon templates (beds, shields, chests and anything else whose template
  cannot be derived), measured from frames of known inventories (the practice mod reports
  the true slot contents) by :func:`capture_icon`, kept per GUI unit and, at the capture's
  GUI scale, per screen pixel.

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

from dataclasses import dataclass
from typing import Iterable

import numpy as np

from rsg.core.items import ItemId

from ..calibration.store import default_machine_id
from ..gui.layouts import GuiLayout
from .counts import CountReader
from .blocks import BlockModel, ShadingFit, fit_block_shading
from .icons import ICON, BlockProjection, IconLibrary, ItemTemplate, upsample, upsample_interval
from .layout import HudLayout
from .sprites import Interval, sample_area, sample_native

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
        gui = GuiLayout()
        if not prof.background_for_chat_only:
            # ChatScreen's input box: options.getTextBackgroundColor(Integer.MIN_VALUE) is 0x80 black
            # with "Text Background: Chat", (int)(textBackgroundOpacity * 255) black with "Everywhere"
            gui = gui.model_copy(update={"chat_box_alpha": int(prof.text_background_opacity * 255.0) / 255.0})
        return cls(machine_id=machine_id, calibration_key=prof.calibration_key(), gui=gui)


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
    native: bool = True,
) -> ItemTemplate | None:
    """Measure an item's icon from a frame whose slot content is known (practice-mod ground truth).

    The template is the area-averaged slot; its item pixels are those that do not agree with the
    slot ``background`` (count digits masked out when a ``counts`` reader is given). With
    ``native`` (default) the slot's screen pixels are kept as well, so at this GUI scale the
    capture is compared pixel by pixel. Returns None when too few item pixels are visible.

    Best practice for the live operator: capture a single item (no count digits) in a slot with an
    opaque background (an inventory screen slot), e.g. after ``/give @p minecraft:white_bed 1``.
    3-D block items need no capture (their render is derived from the jar); use
    :func:`fit_block_projection` when their shading differs on a machine.
    """
    rgb = sample_area(pixels, x, y, ICON, ICON, scale)
    if np.isnan(rgb).any():
        return None
    item_mask = ~background.agree(rgb, tolerance)
    cmask = counts.read(pixels, x, y, scale).mask if counts is not None else np.zeros((ICON, ICON), bool)
    item_mask &= ~cmask
    if int(item_mask.sum()) < 10:
        return None
    nat_rgb = nat_mask = None
    if native and scale >= 1:
        nat_rgb = sample_native(pixels, x, y, ICON, ICON, scale)
        if nat_rgb is not None:
            nat_mask = ~upsample_interval(background, scale).agree(nat_rgb, tolerance) & ~upsample(cmask, scale)
    return library.capture(item, rgb, item_mask, variant=variant, source=source, native_rgb=nat_rgb, native_mask=nat_mask, scale=scale if nat_rgb is not None else 0)


@dataclass(frozen=True)
class BlockSample:
    """One slot showing a known 3-D block item (practice-mod ground truth)."""

    pixels: np.ndarray  # BGR game image
    x: int  # item top-left, GUI units
    y: int
    scale: int
    item: ItemId


def fit_block_projection(
    library: IconLibrary,
    samples: Iterable[BlockSample],
    *,
    counts: CountReader | None = None,
    base: BlockProjection | None = None,
    apply: bool = True,
) -> tuple[BlockProjection, ShadingFit]:
    """Measure the block icon face factors on this machine from slots of known block items.

    The fit (:func:`rsg.perception.hud.blocks.fit_block_shading`) uses each sample's native pixels
    where the exact render predicts the block (count digits masked when ``counts`` is given) and
    returns ``base`` with the measured ``shade_top`` / ``shade_left`` / ``shade_right``. Store it
    in :attr:`HudGuiCalibration.block_projection`; with ``apply`` the library's block templates are
    re-rendered at once (:meth:`IconLibrary.reproject`). Samples of items without a block template
    are ignored; scales may differ between samples but must be consistent per sample.
    """
    proj = base or BlockProjection()
    by_scale: dict[int, list[tuple[BlockModel, np.ndarray, np.ndarray | None]]] = {}
    for smp in samples:
        t = library.get(smp.item)
        if t is None or t.block is None:
            continue
        obs = sample_native(smp.pixels, smp.x, smp.y, ICON, ICON, smp.scale)
        if obs is None:
            continue
        mask = None
        if counts is not None:
            mask = ~upsample(counts.read(smp.pixels, smp.x, smp.y, smp.scale).mask, smp.scale)
        by_scale.setdefault(smp.scale, []).append((t.block, obs, mask))
    if not by_scale:
        return proj, ShadingFit(None, None, None, {}, float("nan"))
    # one fit per scale, pooled by pixel count (the factors do not depend on the scale)
    fits = [(s, fit_block_shading(v, proj, s)) for s, v in by_scale.items()]
    agg: dict[str, float | None] = {}
    pix: dict[str, int] = {}
    for role in ("top", "left", "right"):
        num = sum((getattr(f, role) or 0.0) * f.pixels.get(role, 0) for _, f in fits if getattr(f, role) is not None)
        den = sum(f.pixels.get(role, 0) for _, f in fits if getattr(f, role) is not None)
        agg[role] = num / den if den else None
        pix[role] = int(sum(f.pixels.get(role, 0) for _, f in fits))
    resid = float(np.nanmean([f.residual for _, f in fits]))
    fit = ShadingFit(agg["top"], agg["left"], agg["right"], pix, resid)
    upd = {k: v for k, v in (("shade_top", fit.top), ("shade_left", fit.left), ("shade_right", fit.right)) if v is not None}
    new = proj.model_copy(update=upd)
    if apply and upd:
        library.reproject(new)
    return new, fit
