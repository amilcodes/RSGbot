"""Fixtures for the perception_hud_gui tests.

Everything is synthetic: :class:`~rsg.perception.hud.synth.SyntheticHudAssets` generates
the GUI sheets, item textures, item models and effect icons procedurally at the vanilla
sheet coordinates, the font comes from the core's synthetic font page, and the language
table is INVENTED wording under real key names, so recognition provably goes through
whatever table the jar provides.
"""

from __future__ import annotations

from typing import Callable

import numpy as np
import pytest

from rsg.core.knowledge import FactBase
from rsg.core.observation import Frame
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.icons import IconLibrary
from rsg.perception.hud.synth import SyntheticHudAssets, make_library
from rsg.perception.overlay.synth import scene
from rsg.perception.text import BitmapFont, LangLexicon


@pytest.fixture(scope="session")
def assets() -> SyntheticHudAssets:
    return SyntheticHudAssets(seed=11)


@pytest.fixture(scope="session")
def library(assets: SyntheticHudAssets) -> IconLibrary:
    return make_library(assets)


@pytest.fixture(scope="session")
def font(assets: SyntheticHudAssets) -> BitmapFont:
    return assets.font()


@pytest.fixture(scope="session")
def lang(assets: SyntheticHudAssets) -> dict[str, str]:
    return assets.lang()


@pytest.fixture(scope="session")
def lexicon(lang: dict[str, str]) -> LangLexicon:
    return LangLexicon(lang)


@pytest.fixture(scope="session")
def facts() -> FactBase:
    return FactBase.load_core()


@pytest.fixture(scope="session")
def ctx(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon, library: IconLibrary) -> HudGuiContext:
    return HudGuiContext(font, assets, lexicon=lexicon, library=library)


@pytest.fixture(scope="session")
def ctx_nolex(font: BitmapFont, assets: SyntheticHudAssets, library: IconLibrary) -> HudGuiContext:
    return HudGuiContext(font, assets, lexicon=None, library=library)


@pytest.fixture
def make_frame() -> Callable[..., Frame]:
    """``make_frame(draw, scale=2, kind="gradient", seed=0, meta=None)`` -> a Frame drawn by ``draw(px, scale)``."""

    def _make(draw: Callable[[np.ndarray, int], object], scale: int = 2, *, kind: str = "gradient", seed: int = 0, meta: dict | None = None, size: tuple[int, int] = (1280, 720)) -> Frame:
        px = scene(size[0], size[1], seed=seed, kind=kind)
        draw(px, scale)
        return Frame(frame_id=1, pixels=px, wall=0.0, gui_scale=scale, meta=meta or {})

    return _make
