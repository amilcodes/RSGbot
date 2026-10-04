"""Fixtures for the perception_detector tests.

Entity sizes are game numbers, so the code reads them from a FactBase. The core facts
carry only a couple of heights; the rest are imported by the knowledge module (M01) from
PrismarineJS minecraft-data. These fixtures stand in for that import with M01's REAL shape:
one dict fact per entity, ``entity.<name>`` = ``{width, height}`` (``EntityValue``).

Eye heights, the player's sneaking eye height, the enderman stare tolerance and the dragon
part sizes are not in minecraft-data; they stand in for the core facts requested in
docs/modules/perception_detector.md (``entity.<name>.eye_height``,
``entity.player.sneak_eye_height``, ``enderman.stare_tolerance``, ``dragon.part_sizes``).
"""

from typing import Any

import pytest

from rsg.core.knowledge import Fact, FactBase
from rsg.core.units import Dimension
from rsg.perception.detector.camera import CameraModel
from rsg.perception.vision.colour import (
    EYE_SPRITE,
    FIRE,
    LAVA,
    PURPLE_PARTICLES,
    HsvRangeModel,
    PaletteModel,
    ColourBook,
)

MCDATA = "https://github.com/PrismarineJS/minecraft-data/blob/master/data/pc/1.16.1/entities.json"

WIKI = "https://minecraft.wiki/w/Player"

ENTITY_SIZES: dict[str, dict[str, float]] = {
    # name: width / height (M01 dict fact) and eye_height (requested core fact)
    "enderman": {"width": 0.6, "height": 2.9, "eye_height": 2.55},
    "zombie": {"width": 0.6, "height": 1.95, "eye_height": 1.74},
    "skeleton": {"width": 0.6, "height": 1.99, "eye_height": 1.74},
    "blaze": {"width": 0.6, "height": 1.8, "eye_height": 1.53},
    "piglin": {"width": 0.6, "height": 1.95, "eye_height": 1.74},
    "end_crystal": {"width": 2.0, "height": 2.0},
    "player": {"width": 0.6, "height": 1.8, "eye_height": 1.62},
}

# Synthetic palettes (not Mojang colours) used to paint and to recognise test scenes.
LAVA_RGB = [(230, 110, 20), (250, 170, 40), (200, 70, 10)]
FIRE_RGB = [(250, 200, 60), (240, 150, 30)]
EYE_RGB = [(40, 160, 120), (70, 200, 150), (30, 120, 90)]
PARTICLE_RGB = [(180, 60, 220), (150, 40, 190), (200, 90, 240)]
BLACKSTONE_RGB = [(45, 38, 52), (60, 52, 66)]
BRICK_RGB = [(70, 30, 36), (90, 40, 46)]
OBSIDIAN_RGB = [(20, 12, 34), (34, 22, 52)]
VOID_RGB = [(8, 8, 10)]


def _fact(fid: str, value: Any) -> Fact:
    return Fact(id=fid, title=fid, value=value, version="1.16.1", source_url=MCDATA, status="cited")


SNEAK_EYE_H = 1.27
STARE_K = 0.025


def make_facts(
    extra: dict[str, Any] | None = None,
    *,
    with_player_eye: bool = True,
    with_sneak_eye: bool = True,
    with_stare: bool = True,
) -> FactBase:
    core = FactBase.load_core()
    facts = {i: core.get(i) for i in core.ids()}
    skip = set()
    if not with_player_eye:
        skip.add("entity.player.eye_height")
    if not with_sneak_eye:
        skip.add("entity.player.sneak_eye_height")
    if not with_stare:
        skip.add("enderman.stare_tolerance")

    def add(fid: str, v: Any) -> None:
        facts[fid] = _fact(fid, v)  # a fixture value replaces a core one with the same id

    for name, dims in ENTITY_SIZES.items():
        add(f"entity.{name}", {"width": dims.get("width"), "height": dims.get("height")})
        if "eye_height" in dims:
            add(f"entity.{name}.eye_height", dims["eye_height"])
    add("entity.player.sneak_eye_height", SNEAK_EYE_H)
    add("enderman.stare_tolerance", STARE_K)
    for fid, v in (extra or {}).items():
        add(fid, v)
    for fid in skip:
        facts.pop(fid, None)
    return FactBase(facts.values())


@pytest.fixture
def facts() -> FactBase:
    return make_facts({"dragon.part_sizes": {"head": [1.0, 1.0], "neck": [3.0, 3.0], "body": [5.0, 3.0], "tail": [2.0, 2.0]}})


@pytest.fixture
def cam70() -> CameraModel:
    return CameraModel(1280, 720, 70.0)


@pytest.fixture
def cam30() -> CameraModel:
    return CameraModel(1280, 720, 30.0)


@pytest.fixture
def book() -> ColourBook:
    """Calibrated-style palettes for the synthetic colours plus the default particle range."""
    return ColourBook(
        {
            LAVA: PaletteModel(LAVA, tuple(LAVA_RGB), scale_lo=0.8, scale_hi=1.2, tol=22),  # type: ignore[arg-type]
            FIRE: PaletteModel(FIRE, tuple(FIRE_RGB), scale_lo=0.8, scale_hi=1.2, tol=22),  # type: ignore[arg-type]
            EYE_SPRITE: PaletteModel(EYE_SPRITE, tuple(EYE_RGB), tol=22),  # type: ignore[arg-type]
            PURPLE_PARTICLES: HsvRangeModel(PURPLE_PARTICLES, h=(125, 160), s=(80, 255), v=(80, 255)),
        },
        source="test",
    )


@pytest.fixture
def dims() -> type[Dimension]:
    return Dimension


@pytest.fixture
def palettes() -> dict[str, list[tuple[int, int, int]]]:
    return {
        "lava": LAVA_RGB,
        "fire": FIRE_RGB,
        "eye": EYE_RGB,
        "particles": PARTICLE_RGB,
        "blackstone": BLACKSTONE_RGB,
        "bricks": BRICK_RGB,
        "obsidian": OBSIDIAN_RGB,
        "void": VOID_RGB,
    }


@pytest.fixture
def facts_factory():  # type: ignore[no-untyped-def]
    return make_facts
