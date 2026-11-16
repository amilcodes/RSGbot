"""ObservationSources for the detector channels: DETECTIONS, HAZARDS, EYE_TRACK.

All three carry provenance ``PIXEL_DETECTOR`` and honour ``CHANNEL_PAYLOAD``:

* :class:`DetectionSource` -> ``tuple[Detection, ...]``: F3+B hitboxes (entities, head
  regions, enderman gaze regions, crystals with pillar / cage tags, the dragon and its
  head hypothesis, flat dragon-breath clouds in the End), colour-mass bearings in the
  Nether, and the learned detector's classes when it is configured; one IoU tracker
  assigns ``track_id``s with ego-motion compensation from the facing hint. When the body
  does not know the F3+B state, :attr:`DetectionSource.hitboxes_on` reports what the
  pixels show (False without the F3+B line pattern).

Every frame's GUI (HUD, F3 line boxes, chat / subtitle text boxes, toasts, container
panels) is excluded by :mod:`..vision.gui_mask` from the GUI scale and the pixels, on top of
any ``perception.exclude_rects`` the body passes (``DetectorSourceConfig.auto_gui_mask``).
The F3 overlay is masked line box by line box (``perception.debug_screen`` only decides the
fallback when it is open but cannot be measured), never as half-frame columns.
* :class:`HazardSource` -> ``tuple[HazardObservation, ...]``: lava / fire / magma by colour
  (lower-bound distances), lava particles (no distance), void edges in the End
  (calibrated model only), and learned ``hazard.*`` classes. The payload is a
  :class:`~rsg.perception.vision.coverage.HazardScan`: the same tuple plus its
  :class:`~rsg.perception.vision.coverage.HazardCoverage`, the part of the view the reading
  verified (in frame, not under a GUI overlay, not a reported region) with the kinds checked
  there and the confidence that nothing of those kinds was missed inside it. The reading's
  own confidence stays the COMPLETENESS prior for the whole surroundings (classical only:
  ``classical_only_coverage``): nothing behind or beside the player, below the frame or under
  the hotbar was looked at, so a consumer that ignores the coverage never reads "no hazards"
  as "clear around the player".
* :class:`EyeTrackSource` -> ``EyeThrow``: the thrown-eye state machine.

Fail-closed behaviour (never a fabricated value):

* no frame -> UNAVAILABLE (these channels need pixels);
* a GUI covering the view (``scene_visible=False``) or an uninformative (blank) frame ->
  UNKNOWN;
* no learned detector -> classical CV only; the reading says so in ``detail`` and its
  confidence (completeness prior) is lower; the first NotConfigured is published once as
  ``NotConfiguredEncountered`` when a ``publish`` callback is given;
* a learned-detector failure at run time -> classical results with the error in ``detail``;
  a load failure (NotConfigured from the runtime) or ``max_learned_failures`` consecutive
  failures disable the detector for the session (published once, never retried per frame);
* no colour model for a cue -> that cue is skipped (and listed in :func:`perception_detector_health`);
  an uncalibrated lava / fire model lowers the hazard reading's completeness confidence;
* a FOV that only comes from a configured default -> every detection is tagged
  ``fov_assumed`` and the readings say so; with no FOV at all bearings are unknown.

The three sources share one :class:`SharedPerception` per body so the learned detector
and the per-frame context run once per frame.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping

from rsg.core.availability import Availability, HealthReport
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.events import Event, NotConfiguredEncountered
from rsg.core.knowledge import FactBase
from rsg.core.observation import (
    Detection,
    EyeThrow,
    Frame,
    HazardKind,
    HazardObservation,
    ObsChannel,
    Reading,
    ReadingStatus,
)
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension, Facing, Vec3

from ..vision.colour import (
    BASALT,
    BLACKSTONE,
    EYE_SPRITE,
    FIRE,
    IRON_BARS,
    LAVA,
    MAGMA,
    NETHER_BRICKS,
    OBSIDIAN,
    PURPLE_PARTICLES,
    VOID,
    WARPED,
    ColourBook,
)
from ..vision.coverage import CLASSICAL_KINDS, CoverageRegion, HazardCoverage, HazardScan
from ..vision.crystals import CrystalAnnotator
from ..vision.eye import EyeConfig, EyeSpriteDetector, EyeThrowTracker
from ..vision.frame_ops import CrosshairGeometry, FrameQuality, exclusion_mask, frame_quality
from ..vision.gui_mask import GuiExclusion, GuiMaskConfig, gui_exclusion
from ..vision.hazards import (
    HazardConfig,
    LavaFireDetector,
    HazardRegion,
    LavaParticleDetector,
    VoidEdgeDetector,
    plane_above_feet_for,
    region_to_observation,
)
from ..vision.hints import HintProvider, StaticHints, ViewHints
from ..vision.hitboxes import HitboxCandidate, HitboxClassifier, HitboxConfig, HitboxExtractor, hitbox_detections
from ..vision.structures import ColourMassBearing, StructureConfig
from .boxes import iou
from .camera import CameraModel
from .entity_sizes import EntitySizeTable
from .postprocess import DetectionPostprocessor
from .runtime import COMPONENT, Detector, build_detector, detector_health
from .tracker import IoUTracker, ego_shift_px

log = logging.getLogger(__name__)

PROVENANCE = Provenance.PIXEL_DETECTOR
FOV_ASSUMED_TAG = "fov_assumed"


def _living(*names: str) -> tuple[HitboxCandidate, ...]:
    return tuple(HitboxCandidate(n, living=True) for n in names)


DEFAULT_CANDIDATES: dict[Dimension, tuple[HitboxCandidate, ...]] = {
    Dimension.END: (*_living("enderman", "player"), HitboxCandidate("end_crystal", living=False)),
    Dimension.NETHER: _living(
        "blaze", "piglin", "zombified_piglin", "wither_skeleton", "skeleton", "enderman", "ghast", "hoglin", "strider", "magma_cube"
    ),
    Dimension.OVERWORLD: _living(
        "zombie", "skeleton", "creeper", "spider", "enderman", "witch", "drowned", "iron_golem", "villager", "pillager"
    ),
}
"""Entities the hitbox classifier may name per dimension (their sizes come from facts)."""


@dataclass(frozen=True)
class DetectorSourceConfig:
    classical_only_coverage: float = 0.5  # completeness prior of a classical-only detection list
    learned_coverage: float = 0.8  # completeness prior with the learned detector running
    void_unchecked_coverage: float = 0.4  # hazard completeness cap in the End while void edges are not checked
    # In-view coverage (HazardCoverage): the confidence that the colour cues missed no lava / fire / magma
    # INSIDE the verified part of the view with calibrated or jar palettes. Basis: jar-texture recall at
    # 2.5-20 blocks under three shades (tests/perception_detector/test_live_false_positives.py) and zero
    # false positives on the live 1.16.1 negatives (vision_check, 2026-10-06). Uncalibrated default models
    # scale it down (below any risk-policy floor), an assumed FOV (bearings may be scaled) too.
    classical_in_view_confidence: float = 0.85
    coverage_fov_assumed_mult: float = 0.9
    coverage_cell_px: int = 8  # mask resolution (frame pixels per cell); a cell counts only when all its pixels are usable
    coverage_border_frac: float = 0.02  # points this close to the frame border (x the shorter side) are not verified
    coverage_hole_pad_frac: float = 0.02  # reported regions are excluded with this padding (x the shorter side)
    coverage_max_distance: float = 16.0  # horizontal blocks; farther ground is not vouched for (small pools shrink)
    # first-person hands / held items (main hand bottom right, offhand bottom left) hide the ground behind
    # them; they are not GUI, so the detectors still run there, but nothing behind them is vouched for
    # (x0, y0, x1, y1 as fractions of the frame; live 2880x1744 frames: a held block spans x >= 0.72, y >= 0.70)
    coverage_hand_rects: tuple[tuple[float, float, float, float], ...] = ((0.62, 0.58, 1.0, 1.0), (0.0, 0.58, 0.38, 1.0))
    crosshair_half_len_per_gui: float = 8.0  # crosshair arm half-length per GUI scale unit (thin strokes only)
    crosshair_half_width_per_gui: float = 0.5  # arm half-thickness per GUI scale unit
    gizmo_radius_per_gui: float = 11.0  # F3 axis gizmo reach per GUI scale unit (coloured masks only)
    max_learned_failures: int = 3  # consecutive inference failures before the detector is disabled
    fov_assumed_confidence_mult: float = 0.5  # eye-track confidence when the FOV is a configured default
    default_gui_scale: int = 2
    auto_gui_mask: bool = True  # exclude the HUD, overlay text boxes, toasts and container panels found from the GUI scale + pixels
    gui: GuiMaskConfig = field(default_factory=GuiMaskConfig)
    max_detections: int = 64
    merge_iou: float = 0.5
    hitbox: HitboxConfig = field(default_factory=HitboxConfig)
    hazard: HazardConfig = field(default_factory=HazardConfig)
    eye: EyeConfig = field(default_factory=EyeConfig)
    structure: StructureConfig = field(default_factory=StructureConfig)
    candidates: Mapping[Dimension, tuple[HitboxCandidate, ...]] = field(default_factory=lambda: dict(DEFAULT_CANDIDATES))

    def candidates_for(self, dim: Dimension | None) -> tuple[HitboxCandidate, ...]:
        if dim is not None:
            return tuple(self.candidates.get(dim, ()))
        seen: dict[str, HitboxCandidate] = {}
        for cands in self.candidates.values():
            for c in cands:
                seen.setdefault(c.entity, c)
        return tuple(seen.values())


@dataclass(frozen=True)
class SceneContext:
    frame: Frame
    hints: ViewHints
    camera: CameraModel | None
    quality: FrameQuality
    keep: Any  # uint8 mask (255 = usable) or None: overlay rectangles removed
    crosshair: CrosshairGeometry  # thin crosshair / gizmo strokes (hitbox line work only)
    gui: GuiExclusion | None = None  # GUI regions found in the frame itself (HUD, text boxes, toasts, panels)

    @property
    def gui_screen(self) -> bool:
        """A container panel was found while the body did not say the scene is visible."""
        return self.gui is not None and self.gui.gui_screen and self.hints.scene_visible is not True

    @property
    def usable(self) -> bool:
        return self.quality.informative and self.hints.scene_visible is not False and not self.gui_screen

    @property
    def unusable_reason(self) -> str:
        if self.hints.scene_visible is False:
            return "a GUI screen covers the 3D view"
        if self.gui_screen:
            return "a GUI screen covers the 3D view (container panel in the frame)"
        return self.quality.reason or "uninformative frame"


class SharedPerception:
    """Per-body shared state: hints, colour book, facts, learned detector, per-frame cache."""

    def __init__(
        self,
        facts: FactBase,
        *,
        book: ColourBook | None = None,
        hints: HintProvider | None = None,
        detector: Detector | None = None,
        detector_unavailable: str | None = None,
        config: DetectorSourceConfig | None = None,
        publish: Callable[[Event], Any] | None = None,
    ) -> None:
        self.facts = facts
        self.sizes = EntitySizeTable(facts)
        self.book = book if book is not None else ColourBook.defaults()
        self.hints = hints or StaticHints()
        self.detector = detector
        self.detector_unavailable = detector_unavailable if detector is None else None
        if detector is None and self.detector_unavailable is None:
            self.detector_unavailable = "no learned detector configured"
        self.config = config or DetectorSourceConfig()
        self.publish = publish
        self.postprocess = DetectionPostprocessor(detector.class_map, self.sizes) if detector is not None else None
        self._ctx: SceneContext | None = None
        self._learned_frame: Frame | None = None
        self._learned: list[Detection] | None = None
        self._learned_error: str | None = None
        self._lock = asyncio.Lock()
        self._published = False
        self._failures = 0
        self._disabled: str | None = None

    # -- not-configured reporting ---------------------------------------------------------------------
    def report_not_configured(self) -> None:
        """Publish ``NotConfiguredEncountered`` once when the learned detector is absent or disabled."""
        if self._published or self.publish is None:
            return
        if self.detector is not None and self._disabled is None:
            return
        self._published = True
        what = self._disabled or self.detector_unavailable or "learned detector"
        try:
            self.publish(NotConfiguredEncountered(component=COMPONENT, what_to_set=what))
        except Exception:  # logging must never break perception
            log.exception("could not publish NotConfiguredEncountered")

    @property
    def learned_available(self) -> bool:
        """A learned detector is configured and has not been disabled by load / repeated failures."""
        return self.detector is not None and self._disabled is None

    # -- per-frame context -------------------------------------------------------------------------------
    def context(self, frame: Frame) -> SceneContext:
        c = self._ctx
        if c is not None and c.frame is frame:
            return c
        hints = self.hints(frame)
        w, h = frame.size
        camera = CameraModel(w, h, hints.fov_deg) if hints.fov_deg is not None else None
        quality = frame_quality(frame.pixels)
        cfg = self.config
        gui = gui_exclusion(frame.pixels, hints.gui_scale, cfg.gui, debug_screen=hints.debug_screen) if cfg.auto_gui_mask and quality.informative else None
        keep = exclusion_mask((h, w), [*hints.exclude_rects, *(gui.rects if gui is not None else ())])
        xh = CrosshairGeometry.for_frame(
            w,
            h,
            hints.gui_scale or (gui.gui_scale if gui is not None else cfg.default_gui_scale),
            half_len_per_gui=cfg.crosshair_half_len_per_gui,
            half_width_per_gui=cfg.crosshair_half_width_per_gui,
            gizmo_radius_per_gui=cfg.gizmo_radius_per_gui,
            gizmo=hints.debug_screen is not False,  # unknown: assume the gizmo may be drawn
        )
        c = SceneContext(frame=frame, hints=hints, camera=camera, quality=quality, keep=keep, crosshair=xh, gui=gui)
        self._ctx = c
        return c

    def eye_height(self, hints: ViewHints | None = None) -> float | None:
        """Conservative camera height above the feet: sneaking height unless known to be standing."""
        return self.sizes.player_eye_height(hints.sneaking if hints is not None else None)

    # -- learned detector -------------------------------------------------------------------------------
    async def learned(self, ctx: SceneContext) -> list[Detection] | None:
        """Learned detections for this frame (cached), or None when unavailable / failed / disabled."""
        if self.detector is None or self.postprocess is None or self._disabled is not None:
            return None
        async with self._lock:
            if self._learned_frame is ctx.frame:
                return self._learned
            self._learned_frame = ctx.frame
            try:
                raw = await asyncio.to_thread(self.detector.detect, ctx.frame)
                self._learned = self.postprocess(raw, ctx.frame.size, ctx.camera, ctx.hints.facing)
                self._learned_error = None
                self._failures = 0
            except NotConfigured as exc:  # load failure: never retried
                self._learned = None
                self._disable(f"learned detector disabled: {exc}")
            except Exception as exc:  # inference failure degrades to classical CV
                self._failures += 1
                if self._failures == 1:
                    log.exception("learned detector failed")
                else:
                    log.warning("learned detector failed again (%d): %r", self._failures, exc)
                self._learned, self._learned_error = None, repr(exc)
                if self._failures >= self.config.max_learned_failures:
                    self._disable(f"learned detector disabled after {self._failures} consecutive failures: {exc!r}")
            return self._learned

    def _disable(self, reason: str) -> None:
        self._disabled = reason
        self._learned_error = reason
        self._published = False  # report the disabled detector once
        self.report_not_configured()

    @property
    def learned_error(self) -> str | None:
        return self._learned_error

    def hazard_classes_include(self, kind: Any) -> bool:
        """The learned detector's class map has a hazard class of ``kind``."""
        if not self.learned_available or self.detector is None:
            return False
        return any(c.hazard == kind for c in self.detector.class_map.classes)


def _reading(value: Any, stamp: Stamp, source: str, confidence: float, detail: str | None) -> Reading[Any]:
    return Reading(
        value=value,
        status=ReadingStatus.OK if confidence >= 0.5 else ReadingStatus.LOW_CONFIDENCE,
        confidence=max(0.0, min(1.0, confidence)),
        provenance=PROVENANCE,
        stamp=stamp,
        source=source,
        detail=detail,
    )


def merge_detections(dets: list[Detection], merge_iou: float) -> list[Detection]:
    """Cross-source de-duplication: same class and IoU >= merge_iou keeps the more confident one."""
    out: list[Detection] = []
    for d in sorted(dets, key=lambda x: -x.confidence):
        dup = None
        if d.bbox_px is not None:
            for j, k in enumerate(out):
                if k.cls == d.cls and k.bbox_px is not None and iou(tuple(map(float, k.bbox_px)), tuple(map(float, d.bbox_px))) >= merge_iou:  # type: ignore[arg-type]
                    dup = j
                    break
        if dup is None:
            out.append(d)
        else:
            k = out[dup]
            tags = tuple(dict.fromkeys((*k.tags, *d.tags)))
            if tags != k.tags:
                out[dup] = k.model_copy(update={"tags": tags})
    return out


class DetectionSource:
    channel = ObsChannel.DETECTIONS
    provenance = PROVENANCE
    source_id = "perception.detector.detections"

    def __init__(self, shared: SharedPerception) -> None:
        self.shared = shared
        cfg = shared.config
        self.extractor = HitboxExtractor(cfg.hitbox)
        self.classifier = HitboxClassifier(shared.sizes, cfg.hitbox)
        self.crystals = CrystalAnnotator(shared.book)
        self.structures = ColourMassBearing(shared.book, cfg.structure)
        self.tracker = IoUTracker()
        self._prev_facing: Facing | None = None
        self.hitboxes_on: bool | None = None  # F3+B state of the last frame: the body's hint, else seen in the pixels

    async def read(self, frame: Frame | None, stamp: Stamp) -> Reading[tuple[Detection, ...]]:
        if frame is None:
            return Reading.unavailable(provenance=PROVENANCE, stamp=stamp, source=self.source_id, detail="detections need frames")
        sh = self.shared
        sh.report_not_configured()
        ctx = sh.context(frame)
        if not ctx.usable:
            self.hitboxes_on = None
            return Reading.unknown(provenance=PROVENANCE, stamp=stamp, source=self.source_id, detail=ctx.unusable_reason)
        hints = ctx.hints
        dets: list[Detection] = []
        notes: list[str] = []
        if hints.hitboxes_on is not False:
            scan = self.extractor.extract(
                frame.pixels, ctx.keep, hints.gui_scale or (ctx.gui.gui_scale if ctx.gui is not None else None), crosshair=ctx.crosshair, hitboxes_on=hints.hitboxes_on
            )
            # F3+B state seen in the pixels: True with the line pattern, False without (when the body does not know)
            self.hitboxes_on = True if hints.hitboxes_on else scan.pattern_found
            if not scan.pattern_found and hints.hitboxes_on is None:
                notes.append("hitboxes not seen (no F3+B line pattern): hitboxes_on=False")
            flat_cls = "hazard.dragon_breath" if hints.dimension is Dimension.END else None
            hd = hitbox_detections(
                scan,
                self.classifier,
                sh.config.candidates_for(hints.dimension),
                ctx.camera,
                hints.facing,
                flat_cls=flat_cls,
                eye_height=sh.eye_height(hints),
                frame_size=frame.size,
            )
            dets.extend(self.crystals.annotate(d, frame.pixels) for d in hd.entities)
            dets.extend(hd.heads)
            dets.extend(hd.gaze)
            dets.extend(hd.dragon)
            dets.extend(hd.flat)
        else:
            self.hitboxes_on = False
            notes.append("hitboxes off")
        if hints.dimension is Dimension.NETHER:
            dets.extend(self.structures.detect(frame.pixels, ctx.camera, hints.facing, ctx.keep))
        learned = await sh.learned(ctx)
        if learned is not None:
            dets.extend(d for d in learned if not d.cls.startswith("hazard.") or d.cls == "hazard.dragon_breath")
            coverage = sh.config.learned_coverage
        else:
            coverage = sh.config.classical_only_coverage
            notes.append(f"classical CV only ({sh.learned_error or sh.detector_unavailable})")
        if ctx.camera is None:
            notes.append("FOV unknown: no bearings")
        elif hints.fov_assumed:
            notes.append("FOV assumed from configuration (no per-frame FOV hint)")
            dets = [d.model_copy(update={"tags": (*d.tags, FOV_ASSUMED_TAG)}) if FOV_ASSUMED_TAG not in d.tags else d for d in dets]
        dets = merge_detections(dets, sh.config.merge_iou)[: sh.config.max_detections]
        shift = ego_shift_px(ctx.camera, self._prev_facing, hints.facing) if ctx.camera is not None else (0.0, 0.0)
        self._prev_facing = hints.facing
        dets = self.tracker.update(dets, frame.frame_id, shift)
        return _reading(tuple(dets), stamp, self.source_id, coverage, "; ".join(notes) or None)


LAVA_SOURCE_SURFACE = 8.0 / 9.0  # a lava source block's surface height above its cell floor
LAVA_CELL_MARGIN = 1.0  # blocks around a verified lava cell taken as the same surface


def lava_surface_plane(r: HazardRegion, hints: ViewHints, camera: CameraModel | None, eye_height: float | None, default: float) -> float:
    """The plane (blocks above the feet) a lava region's distance is measured to.

    Default: the conservative raised plane (lava may flow across the floor at the feet's level). When
    a lava cell read exactly on the F3 targeted-fluid line (``hints.lava_cells``) projects inside the
    region, the region is that cell's surface: its source surface height is used, and only when it is
    LOWER than the default (a pool below the floor), so a reading never moves nearer. Several matching
    cells: the highest surface (the most conservative). Live S2 2026-10-07: a pool one block down,
    7.5 blocks ahead, read 1.5-1.6 blocks with the raised plane and the sneaking eye, so the lava alarm
    and every walk toward it (motor.lava_ahead) fired."""
    feet, facing = hints.position, hints.facing
    if r.kind is not HazardKind.LAVA or not hints.lava_cells or feet is None or facing is None or camera is None or eye_height is None or r.touches_bottom:
        return default
    eye = Vec3(feet.x, feet.y + eye_height, feet.z)
    x0, y0, x1, y1 = r.bbox
    best: float | None = None
    for cx, cy, cz in hints.lava_cells:
        surface = float(cy) + LAVA_SOURCE_SURFACE
        # the cell's surface square widened by LAVA_CELL_MARGIN (its same-level neighbours): the
        # verified cell itself is often just outside the visible part of the region (clipped by the
        # F3 / HUD exclusion masks or the frame edge)
        m = LAVA_CELL_MARGIN
        pts = [camera.project_point(eye, facing, Vec3(x, surface, z)) for x in (cx - m, cx + 1 + m) for z in (cz - m, cz + 1 + m)]
        if any(p is None for p in pts):
            continue
        us, vs = [p[0] for p in pts if p], [p[1] for p in pts if p]
        if min(us) > x1 or max(us) < x0 or min(vs) > y1 or max(vs) < y0:
            continue
        plane = surface - float(feet.y)
        best = plane if best is None else max(best, plane)
    return default if best is None else min(default, best)


_LAVA_PLANE_LOG: dict[str, float] = {"last": 0.0}


def _log_lava_plane(hints: ViewHints, eye_h: float | None, default: float, plane: float, r: HazardRegion) -> None:
    """Diagnostic (live S2 2026-10-07), at most one line every 5 wall seconds: whether the verified
    lava cells reached this read and which plane a lava region got."""
    import time as _time

    now = _time.monotonic()
    if now - _LAVA_PLANE_LOG["last"] < 5.0:
        return
    _LAVA_PLANE_LOG["last"] = now
    log.info(
        "lava plane: cells=%d first=%s feet=%s facing=%s eye=%s plane %.2f -> %.2f bbox=%s nearest=%s",
        len(hints.lava_cells), hints.lava_cells[:1], hints.position, hints.facing, eye_h, default, plane,
        tuple(round(b) for b in r.bbox), tuple(round(c) for c in r.nearest_px),
    )


class HazardSource:
    channel = ObsChannel.HAZARDS
    provenance = PROVENANCE
    source_id = "perception.detector.hazards"

    def __init__(self, shared: SharedPerception) -> None:
        self.shared = shared
        self.lava = LavaFireDetector(shared.book, shared.config.hazard)
        self.particles = LavaParticleDetector(shared.book, shared.config.hazard)
        self.void = VoidEdgeDetector(shared.book, shared.config.hazard)

    def _lava_model_scale(self) -> float:
        """Confidence scale of the least calibrated lava / fire model (1.0 when all are calibrated)."""
        scales = [m.confidence_scale if not m.calibrated else 1.0 for m in (self.shared.book.get(LAVA), self.shared.book.get(FIRE)) if m is not None]
        return min(scales) if scales else 1.0

    def _classical_kinds(self) -> frozenset[HazardKind]:
        """Kinds the colour cues check (each needs its colour model)."""
        book = self.shared.book
        have = {LAVA: HazardKind.LAVA, FIRE: HazardKind.FIRE, MAGMA: HazardKind.MAGMA}
        return frozenset(k for name, k in have.items() if book.get(name) is not None and k in CLASSICAL_KINDS)

    @staticmethod
    def _region(r: HazardRegion, plane: float, *, located: bool = True) -> CoverageRegion:
        return CoverageRegion(
            kind=r.kind, nearest_px=r.nearest_px, bbox=r.bbox, plane_above_feet=plane, touches_bottom=r.touches_bottom, located=located, confidence=r.confidence
        )

    async def read(self, frame: Frame | None, stamp: Stamp) -> Reading[tuple[HazardObservation, ...]]:
        if frame is None:
            return Reading.unavailable(provenance=PROVENANCE, stamp=stamp, source=self.source_id, detail="hazards need frames")
        sh = self.shared
        if not self.lava.available and sh.detector is None:
            return Reading.unavailable(provenance=PROVENANCE, stamp=stamp, source=self.source_id, detail="no lava/fire colour model and no learned detector")
        ctx = sh.context(frame)
        if not ctx.usable:
            return Reading.unknown(provenance=PROVENANCE, stamp=stamp, source=self.source_id, detail=ctx.unusable_reason)
        hints = ctx.hints
        cfg = sh.config
        eye_h = sh.eye_height(hints)
        eye_pos = hints.eye_position(eye_h)
        out: list[HazardObservation] = []
        regions: list[CoverageRegion] = []
        notes: list[str] = []
        coverage = cfg.classical_only_coverage
        kinds: set[HazardKind] = set()
        in_view = cfg.classical_in_view_confidence
        if self.lava.available:
            kinds |= self._classical_kinds()
            for r in self.lava.regions(frame.pixels, ctx.keep):
                default_plane = plane_above_feet_for(r.kind, cfg.hazard.raised_plane_blocks)
                plane = lava_surface_plane(r, hints, ctx.camera, eye_h, default_plane)
                if r.kind is HazardKind.LAVA:
                    _log_lava_plane(hints, eye_h, default_plane, plane, r)
                regions.append(self._region(r, plane))
                out.append(
                    region_to_observation(
                        r, ctx.camera, hints.facing, eye_height=eye_h, eye_position=eye_pos,
                        plane_above_feet=plane,
                        edge_confidence_mult=cfg.hazard.edge_confidence_mult,
                    )
                )
            for r in self.particles.specks(frame.pixels, ctx.keep):
                regions.append(self._region(r, 0.0, located=False))
                out.append(region_to_observation(r, ctx.camera, hints.facing, eye_height=eye_h, eye_position=None, distance_known=False))
            scale = self._lava_model_scale()
            if scale < 1.0:
                coverage *= scale
                in_view *= scale
                notes.append("uncalibrated lava/fire colour model")
        void_checked = False
        if hints.dimension in (Dimension.END, None):
            if self.void.available and ctx.camera is not None and hints.facing is not None:
                void_checked = True
                for r in self.void.regions(frame.pixels, ctx.camera, hints.facing, ctx.keep):
                    regions.append(self._region(r, 0.0))
                    out.append(
                        region_to_observation(
                            r, ctx.camera, hints.facing, eye_height=eye_h, eye_position=eye_pos, plane_above_feet=0.0,
                            edge_confidence_mult=cfg.hazard.edge_confidence_mult,
                        )
                    )
        if void_checked:
            kinds.add(HazardKind.VOID)
        learned = await sh.learned(ctx)
        if learned is not None and sh.detector is not None:
            coverage = cfg.learned_coverage
            h_frame = frame.size[1]
            kinds |= {c.hazard for c in sh.detector.class_map.classes if c.hazard is not None}
            for d in learned:
                spec = sh.detector.class_map.by_cls(d.cls)
                if spec is None or spec.hazard is None:
                    continue
                dist = None
                bottom = d.bbox_px is not None and d.bbox_px[3] >= h_frame - 1
                plane = plane_above_feet_for(spec.hazard, cfg.hazard.raised_plane_blocks)
                if bottom:
                    dist = 0.0  # continues below the frame, towards the player
                elif ctx.camera is not None and eye_h is not None and d.bbox_px is not None and d.center_px is not None:
                    drop = eye_h - plane
                    if drop > 0:
                        dist = ctx.camera.ground_distance(d.center_px[0], float(d.bbox_px[3]), hints.facing, drop)
                if d.bbox_px is not None:
                    x0, y0, x1, y1 = (float(v) for v in d.bbox_px)
                    u = float(d.center_px[0]) if d.center_px is not None else (x0 + x1) / 2.0
                    regions.append(CoverageRegion(kind=spec.hazard, nearest_px=(u, y1), bbox=(x0, y0, x1, y1), plane_above_feet=plane, touches_bottom=bottom, confidence=d.confidence))
                out.append(
                    HazardObservation(kind=spec.hazard, yaw_offset_deg=d.yaw_offset_deg, distance_est=dist, confidence=d.confidence)
                )
            if sh.hazard_classes_include(HazardKind.VOID):
                void_checked = True
        elif sh.detector is not None and sh.learned_error:
            notes.append(f"learned detector failed: {sh.learned_error}; drops not checked")
        else:
            notes.append("drops need the learned detector")
        if hints.dimension is Dimension.END and not void_checked:
            notes.append("void edges not checked (needs a calibrated void model and the camera facing, or a learned void class)")
            coverage = min(coverage, cfg.void_unchecked_coverage)
        if eye_h is None:
            notes.append("player eye height unknown (facts / sneaking state): no ground distances")
        if ctx.gui is not None and ctx.gui.f3_fallback:
            notes.append("F3 open but its lines not found at any GUI scale: both F3 column bands unverified")
        if ctx.camera is None:
            notes.append("FOV unknown: no bearings")
        elif hints.fov_assumed:
            notes.append("FOV assumed from configuration (no per-frame FOV hint)")
            in_view *= cfg.coverage_fov_assumed_mult
        cov = self._coverage(ctx, frozenset(kinds), in_view, regions)
        notes.append(f"view only: {cov.detail}")
        out.sort(key=lambda o: (o.distance_est is None, o.distance_est if o.distance_est is not None else 0.0, -o.confidence))
        return _reading(HazardScan(out, cov), stamp, self.source_id, coverage, "; ".join(notes) or None)

    def _coverage(self, ctx: SceneContext, kinds: frozenset[HazardKind], confidence: float, regions: list[CoverageRegion]) -> HazardCoverage:
        """The verified part of this frame's view: usable pixels minus the reported regions."""
        cfg = self.shared.config
        if ctx.camera is None:
            return HazardCoverage.nothing("FOV unknown: no point of the view can be placed", kinds)
        cam = ctx.camera
        short = min(cam.width, cam.height)
        cov = HazardCoverage.from_keep(
            cam,
            ctx.keep,
            kinds=kinds,
            confidence=confidence,
            holes=[r.bbox for r in regions] + [(x0 * cam.width, y0 * cam.height, x1 * cam.width, y1 * cam.height) for x0, y0, x1, y1 in cfg.coverage_hand_rects],
            hole_pad_px=cfg.coverage_hole_pad_frac * short,
            cell_px=cfg.coverage_cell_px,
            border_frac=cfg.coverage_border_frac,
            max_distance=cfg.coverage_max_distance,
            regions=regions,
            facing_hint=ctx.hints.facing,
        )
        checked = ", ".join(sorted(k.value for k in kinds)) or "nothing"
        detail = f"{100.0 * cov.fraction_verified():.0f}% of the frame verified for {checked}; behind / beside the player, below the frame and behind the hands are unknown"
        return replace(cov, detail=detail)


class EyeTrackSource:
    channel = ObsChannel.EYE_TRACK
    provenance = PROVENANCE
    source_id = "perception.detector.eye_track"

    def __init__(self, shared: SharedPerception) -> None:
        self.shared = shared
        self.sprites = EyeSpriteDetector(shared.book, shared.config.eye)
        self.tracker = EyeThrowTracker(shared.config.eye)

    async def read(self, frame: Frame | None, stamp: Stamp) -> Reading[EyeThrow]:
        if frame is None:
            return Reading.unavailable(provenance=PROVENANCE, stamp=stamp, source=self.source_id, detail="eye tracking needs frames")
        if not self.sprites.available:
            return Reading.unavailable(provenance=PROVENANCE, stamp=stamp, source=self.source_id, detail="no eye_sprite colour model")
        ctx = self.shared.context(frame)
        if not ctx.usable:
            return Reading.unknown(provenance=PROVENANCE, stamp=stamp, source=self.source_id, detail=ctx.unusable_reason)
        cand = self.sprites.detect(frame.pixels, ctx.keep)
        hints = ctx.hints
        thr = self.tracker.update(
            cand, stamp, camera=ctx.camera, facing=hints.facing, position=hints.position, frame_height=frame.size[1]
        )
        if thr is None:
            return Reading.unknown(provenance=PROVENANCE, stamp=stamp, source=self.source_id, detail="no thrown eye in view")
        conf = cand.confidence if cand is not None else 0.5
        detail = None
        if ctx.camera is not None and hints.fov_assumed:
            conf *= self.shared.config.fov_assumed_confidence_mult
            detail = "FOV assumed from configuration (no per-frame FOV hint): bearings and alignment may be scaled"
        elif ctx.camera is None:
            detail = "FOV unknown: no bearings or alignment"
        return _reading(thr, stamp, self.source_id, conf, detail)


@dataclass
class DetectorSources:
    shared: SharedPerception
    detections: DetectionSource
    hazards: HazardSource
    eye_track: EyeTrackSource

    def all(self) -> tuple[DetectionSource, HazardSource, EyeTrackSource]:
        return self.detections, self.hazards, self.eye_track


JAR_PALETTE_UNUSED: tuple[str, ...] = (BLACKSTONE, BASALT, NETHER_BRICKS, WARPED)
"""Structure materials whose k-means jar palettes match ordinary Nether terrain: live 2026-11-16 (i2, 120 frames of
netherrack tunnels, a crimson forest and the wastes) the jar palettes put structure.fortress, biome.warped_forest and
biome.basalt_deltas on every frame at the 0.85 cap, a mass spanning the whole view (shaded netherrack is a nether-brick
shade, shadows are basalt and blackstone). They stay out unless a machine calibration supplies them; warped keeps its
saturated-teal default."""


def build_colour_book(assets: Any | None = None, calibration: Mapping[str, Mapping[str, Any]] | None = None) -> ColourBook:
    """Defaults, overridden by jar palettes (not for :data:`JAR_PALETTE_UNUSED`), overridden by machine calibration."""
    book = ColourBook.defaults()
    if assets is not None:
        jar = ColourBook.from_assets(assets)
        jar = ColourBook({n: m for n, m in jar.models.items() if n not in JAR_PALETTE_UNUSED}, source=jar.source)
        book = book.merged(jar)
    if calibration:
        book = book.merged(ColourBook.from_mapping(calibration))
    return book


def build_detector_sources(
    settings: Settings,
    facts: FactBase,
    *,
    assets: Any | None = None,
    calibration_colours: Mapping[str, Mapping[str, Any]] | None = None,
    hints: HintProvider | None = None,
    publish: Callable[[Event], Any] | None = None,
    config: DetectorSourceConfig | None = None,
    default_fov_deg: float | None = None,
) -> DetectorSources:
    """The three detector-channel sources for a pixel body (M07 wires the hint provider).

    Without ``hints`` the per-frame ``Frame.meta`` keys are read; the FOV then defaults to
    ``default_fov_deg`` (None: bearings unknown until the body sets ``perception.fov_deg``).
    A defaulted FOV is flagged: detections carry the tag ``fov_assumed``.
    """
    detector: Detector | None = None
    reason: str | None = None
    try:
        detector = build_detector(settings)
    except NotConfigured as exc:
        reason = str(exc)
    provider = hints or StaticHints(
        ViewHints(
            fov_deg=float(default_fov_deg) if default_fov_deg is not None else None,
            fov_assumed=default_fov_deg is not None,
            gui_scale=settings.client.gui_scale,
        )
    )
    shared = SharedPerception(
        facts,
        book=build_colour_book(assets, calibration_colours),
        hints=provider,
        detector=detector,
        detector_unavailable=reason,
        config=config,
        publish=publish,
    )
    return DetectorSources(shared, DetectionSource(shared), HazardSource(shared), EyeTrackSource(shared))


def perception_detector_health(settings: Settings, shared: SharedPerception | None = None) -> list[HealthReport]:
    """Health of the learned detector plus each classical cue (for ``rsg doctor``)."""
    reports = [detector_health(settings)]
    if shared is None:
        return reports
    for name in (LAVA, FIRE, EYE_SPRITE, PURPLE_PARTICLES, BLACKSTONE, BASALT, NETHER_BRICKS, WARPED, OBSIDIAN, IRON_BARS, VOID):
        m = shared.book.get(name)
        if m is None:
            reports.append(
                HealthReport(
                    component=f"perception.vision.{name}",
                    availability=Availability.NOT_CONFIGURED,
                    detail="no colour model (needs paths.client_jar_path palettes or machine calibration)",
                    enable_hint="set paths.client_jar_path; run calibration",
                )
            )
        else:
            reports.append(
                HealthReport(
                    component=f"perception.vision.{name}",
                    availability=Availability.AVAILABLE if m.calibrated else Availability.DEGRADED,
                    detail="calibrated/jar palette" if m.calibrated else "uncalibrated default",
                )
            )
    missing = [
        fid
        for fid, v in (
            ("entity.player.eye_height", shared.sizes.standing_eye_height()),
            ("entity.player.sneak_eye_height", shared.sizes.sneak_eye_height()),
        )
        if v is None
    ]
    if missing:
        reports.append(
            HealthReport(
                component="perception.vision.ground_distance",
                availability=Availability.DEGRADED,
                detail=f"facts {', '.join(missing)} missing: hazard distances unknown unless the sneaking state is known and its height exists",
                enable_hint="core facts (see the Core change request in docs/modules/perception_detector.md)",
            )
        )
    if shared.sizes.stare_tolerance() is None:
        reports.append(
            HealthReport(
                component="perception.vision.gaze_cone",
                availability=Availability.DEGRADED,
                detail="fact enderman.stare_tolerance missing: enderman gaze regions are conservative boxes",
                enable_hint="core facts (see the Core change request in docs/modules/perception_detector.md)",
            )
        )
    if shared._disabled is not None:
        reports.append(
            HealthReport(component=COMPONENT + ".runtime", availability=Availability.UNAVAILABLE, detail=shared._disabled, enable_hint="check the detector weights file and runtime")
        )
    return reports


__all__ = [
    "DEFAULT_CANDIDATES",
    "DetectionSource",
    "DetectorSourceConfig",
    "DetectorSources",
    "EyeTrackSource",
    "HazardSource",
    "SceneContext",
    "SharedPerception",
    "build_colour_book",
    "build_detector_sources",
    "merge_detections",
    "perception_detector_health",
]
