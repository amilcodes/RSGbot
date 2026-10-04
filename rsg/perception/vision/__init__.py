"""rsg.perception.vision (M05): classical scene CV that needs no trained weights.

    hints       ViewHints / HintProvider: FOV, facing, position, dimension, sneaking per frame
    frame_ops   blank-frame test, exclusion masks, scaling, crosshair / gizmo geometry
    colour      PaletteModel (jar palettes / calibration), HsvRangeModel (defaults), ColourBook
    hitboxes    F3+B wireframe extraction, truncation, perspective classification (entities, heads,
                enderman gaze regions, dragon head check, breath clouds)
    hazards     lava / fire / magma regions (lower-bound distances), lava particles, void edges -> HazardObservation
    eye         thrown-eye sprite detector and EyeThrow state machine
    crystals    End crystal pillar / cage annotation
    structures  colour-mass bearings (bastion gated on basalt, fortress, warped forest, basalt deltas) + BearingAccumulator
    synthetic   procedural test scenes (no Mojang assets)
"""

from .colour import ColourBook, HsvRangeModel, PaletteModel
from .crystals import CrystalAnnotator
from .eye import EyeCandidate, EyeConfig, EyeSpriteDetector, EyeThrowTracker
from .frame_ops import CrosshairGeometry, FrameQuality, frame_quality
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
    "HazardConfig",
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
    "StaticHints",
    "ViewHints",
    "VoidEdgeDetector",
    "frame_quality",
    "gaze_region",
    "hints_from_frame",
    "hitbox_detections",
    "perspective_fit",
    "plane_above_feet_for",
    "region_to_observation",
]
