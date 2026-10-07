"""Red flowers are not lava (live S1 2026-10-07, attempt 162022, 16:30).

A rose bush beside the player read as "lava 0.6 blocks away": its dark-orange texels (HSV 8, 248, 116)
pass the lava pixel class and the surface medians, so the colour cues reported a lava region at the
player's feet; the lava alarm, the ledge-guard reflex and every walk down the only slope stopped on it.
Poppies and tulips also made dripping-lava "specks". Red petals (pure red, brighter than any Nether
red) around a lava-coloured region or speck now mark it as a flower. Lava stays lava, also next to a
flower.

The jar tests render the real 1.16.1 textures (skipped without the user's client jar); the synthetic
ones run everywhere.
"""

from __future__ import annotations

import os

import cv2
import numpy as np
import pytest

from rsg.perception.vision.colour import ColourBook
from rsg.perception.vision.hazards import LavaFireDetector, LavaParticleDetector

GRASS = (60, 140, 90)  # BGR


def _bgr(h: int, s: int, v: int) -> tuple[int, int, int]:
    px = cv2.cvtColor(np.uint8([[[h, s, v]]]), cv2.COLOR_HSV2BGR)[0, 0]
    return int(px[0]), int(px[1]), int(px[2])


RED, DARK_RED, ORANGE_TEXEL = _bgr(1, 208, 237), _bgr(179, 206, 191), _bgr(8, 248, 116)
LAVA = [_bgr(10, 240, 209), _bgr(11, 237, 213), _bgr(12, 230, 217), _bgr(9, 244, 206)]


def flower_texture() -> np.ndarray:
    """A 16x16 red flower: dark-orange centre texels inside red petals, a green stem (made up, not the jar's)."""
    t = np.zeros((16, 16, 3), np.uint8)
    t[:] = GRASS
    t[8:16, 7:9] = (40, 120, 50)
    for y in range(1, 10):
        for x in range(3, 13):
            if (x - 7.5) ** 2 + (y - 5) ** 2 <= 20:
                t[y, x] = RED if (x + y) % 3 else DARK_RED
    t[4:7, 6:10] = ORANGE_TEXEL
    return t


def lava_texture(seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(LAVA), size=(16, 16))
    return np.array(LAVA, np.uint8)[idx]


def scene(tex: np.ndarray, scale: int, *, size: int = 900, at: tuple[int, int] = (300, 300)) -> np.ndarray:
    img = np.zeros((size, size, 3), np.uint8)
    img[:] = GRASS
    big = cv2.resize(tex, (16 * scale, 16 * scale), interpolation=cv2.INTER_NEAREST)
    y, x = at
    img[y : y + big.shape[0], x : x + big.shape[1]] = big
    return img


@pytest.mark.parametrize("scale", [6, 8, 12, 16, 24, 32])
def test_a_red_flower_is_not_a_lava_region(scale):
    det = LavaFireDetector(ColourBook.defaults())
    assert [r for r in det.regions(scene(flower_texture(), scale)) if r.kind.value == "lava"] == []


@pytest.mark.parametrize("scale", [2, 3, 4])
def test_a_red_flower_makes_no_dripping_lava_specks(scale):
    pd = LavaParticleDetector(ColourBook.defaults())
    assert pd.specks(scene(flower_texture(), scale)) == []


@pytest.mark.parametrize("scale", [6, 12, 24])
def test_lava_beside_a_red_flower_is_still_lava(scale):
    img = scene(lava_texture(), scale, at=(300, 300))
    fl = cv2.resize(flower_texture(), (16 * 4, 16 * 4), interpolation=cv2.INTER_NEAREST)
    img[300 + 16 * scale : 300 + 16 * scale + 64, 300 : 300 + 64] = fl  # a poppy at the pool's edge
    regs = [r for r in LavaFireDetector(ColourBook.defaults()).regions(img) if r.kind.value == "lava"]
    assert regs and max(r.area_px for r in regs) >= 0.5 * (16 * scale) ** 2


JAR = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")


@pytest.mark.skipif(not JAR, reason="needs RSG__PATHS__CLIENT_JAR_PATH (the user's 1.16.1 client jar)")
@pytest.mark.parametrize("parts", [("rose_bush_top", "rose_bush_bottom"), ("poppy",), ("red_tulip",)])
def test_the_real_red_flower_textures_are_not_lava(parts):
    """The 1.16.1 textures as the game draws them (a rose bush is its top half over its bottom half)."""
    from rsg.core.assets import JarAssetSource
    from rsg.perception.detector.sources import build_colour_book

    assets = JarAssetSource(JAR)
    rgba = np.concatenate([cv2.imdecode(np.frombuffer(assets._read(f"assets/minecraft/textures/block/{n}.png"), np.uint8), cv2.IMREAD_UNCHANGED)[:16] for n in parts], axis=0)
    book = build_colour_book(assets)
    det, pd = LavaFireDetector(book), LavaParticleDetector(book)
    h = rgba.shape[0]
    for scale in (3, 4, 6, 8, 12, 16, 24):
        for interp in (cv2.INTER_NEAREST, cv2.INTER_LINEAR):
            img = np.zeros((1000, 600, 3), np.uint8)
            img[:] = GRASS
            t = cv2.resize(rgba, (16 * scale, h * scale), interpolation=interp).astype(float)
            a = t[..., 3:4] / 255.0
            patch = img[20 : 20 + h * scale, 50 : 50 + 16 * scale].astype(float)
            img[20 : 20 + h * scale, 50 : 50 + 16 * scale] = (t[..., :3] * a + patch * (1 - a)).astype(np.uint8)
            assert [r for r in det.regions(img) if r.kind.value == "lava"] == [], (parts, scale, interp)
            assert pd.specks(img) == [], (parts, scale, interp)
