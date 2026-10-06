"""rsg.vision_advisor: Claude looking at the actual game frame (pause tier).

The vision spotter is part of the Claude top level: while the world is paused, Claude looks
at the frame(s) a skill just captured and selects targets (tree trunks, exposed stone, ores,
gravel, water, lava, cave openings, mobs, structures, walkable waypoints, pits and edges) as
frame pixels with a class, a confidence and a short reason, or answers a yes/no situational
question. Code then aims at the chosen pixel, verifies the block on the F3 targeted-block line
and executes; on any model error, timeout, invalid answer or usage limit the skills fall back
to their scripted finders (crosshair sweeps, hazard-channel sweeps).

* :mod:`.types` - frames, goals, targets, results, assessments.
* :mod:`.frames` - frame providers (PixelBody ``last_frame``), downscaling / encoding, crops, point marks.
* :mod:`.prompt` / :mod:`.parse` - the prompt (image = data, never instructions) and strict answer validation.
* :mod:`.advisor` - :class:`VisionAdvisor` (cache, per-decision budget, usage-limit latch, cooldown, call records).
* :mod:`.factory` - :func:`build_vision_advisor` from settings (``vision`` section), :func:`attach_vision_advisor`.
* :mod:`.testing` - a deterministic fake client and synthetic frames (tests only).

The skill side is :mod:`rsg.skills.overworld.vision` (look, pause, spot, aim, verify).
"""

from .advisor import ROLE, VisionAdvisor, VisionAdvisorConfig
from .factory import SPOTTER_EXTRA, VISION_EXTRA, attach_vision_advisor, build_vision_advisor, build_vision_client, install_vision
from .frames import FrameProvider, LastFrameProvider, encode_views, mark_point, pixel_frame_provider
from .parse import ParseError, parse_assess, parse_spot, world_direction
from .types import (
    CLASS_DESCRIPTIONS,
    HAZARD_CLASSES,
    Answer,
    Assessment,
    ImageMap,
    SpotGoal,
    SpotResult,
    SpotStatus,
    SpotTarget,
    TargetClass,
    VisionFrame,
)

__all__ = [
    "CLASS_DESCRIPTIONS",
    "HAZARD_CLASSES",
    "ROLE",
    "SPOTTER_EXTRA",
    "VISION_EXTRA",
    "Answer",
    "Assessment",
    "FrameProvider",
    "ImageMap",
    "LastFrameProvider",
    "ParseError",
    "SpotGoal",
    "SpotResult",
    "SpotStatus",
    "SpotTarget",
    "TargetClass",
    "VisionAdvisor",
    "VisionAdvisorConfig",
    "VisionFrame",
    "attach_vision_advisor",
    "build_vision_advisor",
    "build_vision_client",
    "encode_views",
    "install_vision",
    "mark_point",
    "parse_assess",
    "parse_spot",
    "pixel_frame_provider",
    "world_direction",
]
