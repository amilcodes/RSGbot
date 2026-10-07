"""rsg.perception.vision (M05): classical scene CV that needs no trained weights.

    hints       ViewHints / HintProvider: FOV, facing, position, dimension, sneaking per frame
    frame_ops   blank-frame test, exclusion masks, scaling, crosshair / gizmo geometry
    colour      PaletteModel (jar palettes / calibration), HsvRangeModel, SignatureModel + HazardSignature
                (lava / fire / magma texture signatures), ColourBook
    gui_mask    GUI exclusion from the GUI scale and the pixels: HUD, overlay text boxes, toasts, panels
    hitboxes    F3+B wireframe extraction, truncation, perspective classification (entities, heads,
                enderman gaze regions, dragon head check, breath clouds)
    hazards     lava / fire / magma regions (lower-bound distances), lava particles, void edges -> HazardObservation
    coverage    HazardCoverage (the verified part of the view: in frame, unobstructed, not a hazard region) + HazardScan payload
    eye         thrown-eye sprite detector and EyeThrow state machine
    crystals    End crystal pillar / cage annotation
    structures  colour-mass bearings (bastion gated on basalt, fortress, warped forest, basalt deltas) + BearingAccumulator
    synthetic   procedural test scenes (no Mojang assets)
"""

from .colour import ColourBook, HazardSignature, HsvRangeModel, PaletteModel, PixelClass, SignatureModel
from .coverage import CLASSICAL_KINDS, CoverageRegion, HazardCoverage, HazardScan, coverage_of
from .crystals import CrystalAnnotator
from .eye import EyeCandidate, EyeConfig, EyeSpriteDetector, EyeThrowTracker
from .frame_ops import CrosshairGeometry, FrameQuality, frame_quality
from .gui_mask import GuiExclusion, GuiMaskConfig, auto_gui_scale, gui_exclusion
from .hazards import (
    HazardConfig,
    HazardRegion,
    LavaFireDetector,
    LavaParticleDetector,
    VoidEdgeDetector,
    plane_above_feet_for,
    region_to_observation,
)
from .hints import HintProvider, StaticHints, ViewHints, hints_from_frame
from .hitboxes import (
    HitboxBox,
    HitboxCandidate,
    HitboxClassifier,
    HitboxConfig,
    HitboxExtractor,
    HitboxScan,
    PerspectiveFit,
    gaze_region,
    hitbox_detections,
    perspective_fit,
)
from .structures import BearingAccumulator, BearingPeak, ColourMassBearing

__all__ = [
    "BearingAccumulator",
    "CLASSICAL_KINDS",
    "CoverageRegion",
    "BearingPeak",
    "ColourBook",
    "ColourMassBearing",
    "CrosshairGeometry",
    "CrystalAnnotator",
    "EyeCandidate",
    "EyeConfig",
    "EyeSpriteDetector",
    "EyeThrowTracker",
    "FrameQuality",
    "GuiExclusion",
    "GuiMaskConfig",
    "HazardSignature",
    "HazardConfig",
    "HazardCoverage",
    "HazardScan",
    "HazardRegion",
    "HintProvider",
    "HitboxBox",
    "HitboxCandidate",
    "HitboxClassifier",
    "HitboxConfig",
    "HitboxExtractor",
    "HitboxScan",
    "HsvRangeModel",
    "LavaFireDetector",
    "LavaParticleDetector",
    "PaletteModel",
    "PerspectiveFit",
    "PixelClass",
    "SignatureModel",
    "StaticHints",
    "ViewHints",
    "VoidEdgeDetector",
    "auto_gui_scale",
    "coverage_of",
    "frame_quality",
    "gaze_region",
    "gui_exclusion",
    "hints_from_frame",
    "hitbox_detections",
    "perspective_fit",
    "plane_above_feet_for",
    "region_to_observation",
]
