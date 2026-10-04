"""Fixtures for the perception_overlay tests.

Everything is synthetic: the font page comes from SyntheticAssetSource and the language
table (rsg.perception.overlay.synth.SYNTHETIC_LANG) is INVENTED wording under real key
names, so the tests prove that recognition goes through whatever table the jar provides
rather than recalled strings.
"""

import pytest

from rsg.core.assets import SyntheticAssetSource
from rsg.core.knowledge import FactBase
from rsg.perception.calibration import CalibrationRecord
from rsg.perception.overlay import OverlayContext
from rsg.perception.overlay.synth import SYNTHETIC_LANG
from rsg.perception.text import BitmapFont, LangLexicon, TextReader

SYNTH_LANG = SYNTHETIC_LANG


@pytest.fixture(scope="session")
def assets() -> SyntheticAssetSource:
    return SyntheticAssetSource(seed=7, lang=SYNTH_LANG)


@pytest.fixture(scope="session")
def font(assets: SyntheticAssetSource) -> BitmapFont:
    return BitmapFont.from_assets(assets)


@pytest.fixture(scope="session")
def reader(font: BitmapFont) -> TextReader:
    return TextReader(font)


@pytest.fixture(scope="session")
def lexicon() -> LangLexicon:
    return LangLexicon(SYNTH_LANG)


@pytest.fixture(scope="session")
def facts() -> FactBase:
    return FactBase.load_core()


@pytest.fixture
def ctx(font: BitmapFont, lexicon: LangLexicon, facts: FactBase) -> OverlayContext:
    return OverlayContext(font, CalibrationRecord.default(), lexicon=lexicon, facts=facts)
