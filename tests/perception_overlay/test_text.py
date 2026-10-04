"""Bitmap font, ink sampling, decoding and the layout-free TextReader."""

import numpy as np
import pytest

from rsg.core.assets import SPACE_ADVANCE, SyntheticAssetSource
from rsg.core.observation import Frame, ScreenRect
from rsg.perception.overlay.synth import add_noise, scene
from rsg.perception.text import (
    DIGITS,
    FONT_ROWS,
    PRINTABLE_ASCII,
    BitmapFont,
    InkMode,
    InkSpec,
    LineDecoder,
    TextReader,
    auto_gui_scale,
    draw_text,
    pack_columns,
    sample_grid,
    scaled_size,
    segments,
    shadow_rgb,
    unpack_columns,
)

WHITE = InkSpec(mode=InkMode.MIN, threshold=200)


def _random_text(rng: np.random.Generator, n: int, alphabet: str = PRINTABLE_ASCII + " ") -> str:
    s = "".join(rng.choice(list(alphabet), size=n))
    return " ".join(s.split())  # no leading / trailing / double spaces


def test_font_tables(font: BitmapFont, assets: SyntheticAssetSource) -> None:
    assert set(font.chars()) == set(PRINTABLE_ASCII)
    assert font.space_advance == SPACE_ADVANCE
    adv = assets.glyph_advances()
    for ch in "AZaz09!~":
        g = font.glyph(ch)
        assert g is not None and g.advance == adv[ord(ch)]
        assert len(g.columns) == g.advance and g.columns[-1] == 0  # trailing spacing column is blank
        assert g.ink_width == g.advance - 1
    assert font.text_width("ab c") == adv[ord("a")] + adv[ord("b")] + SPACE_ADVANCE + adv[ord("c")]
    assert font.text_bitmap("Hi").shape == (FONT_ROWS, font.text_width("Hi"))
    assert len(font.fingerprint) == 16
    with pytest.raises(KeyError):
        font.text_width("é")


def test_pack_unpack_roundtrip() -> None:
    rng = np.random.default_rng(1)
    bits = rng.integers(0, 2, size=(8, 37)).astype(bool)
    assert np.array_equal(unpack_columns(pack_columns(bits)), bits)
    assert np.array_equal(unpack_columns(pack_columns(bits[:5]))[:5], bits[:5])


def test_exact_decode_of_column_codes(font: BitmapFont) -> None:
    dec = LineDecoder(font)
    rng = np.random.default_rng(2)
    for _ in range(50):
        text = _random_text(rng, int(rng.integers(1, 40)))
        codes = np.frombuffer(font.column_codes(text), dtype=np.uint8)
        found = dec.exact(np.concatenate([np.zeros(3, np.uint8), codes, np.zeros(5, np.uint8)]))
        assert found and found[0][0] == text, (text, found)


def test_charset_restriction_and_digits(font: BitmapFont) -> None:
    dec = LineDecoder(font, DIGITS)
    codes = np.frombuffer(font.column_codes("6407"), dtype=np.uint8)
    assert dec.decode(codes).text == "6407"
    letters = np.frombuffer(font.column_codes("ab"), dtype=np.uint8)
    out = dec.decode(letters, approximate=False)
    assert out.text is None and not out.exact


def test_approximate_decode_reports_cost(font: BitmapFont) -> None:
    dec = LineDecoder(font)
    codes = np.frombuffer(font.column_codes("Hello World"), dtype=np.uint8).copy()
    codes[3] ^= 0b101  # flip two pixels
    out = dec.decode(codes)
    assert not out.exact and out.cost >= 1 and out.text is not None
    assert out.confidence < 0.9
    strict = dec.decode(codes, approximate=False)
    assert strict.text is None


def test_free_gaps_collapse_padding(font: BitmapFont) -> None:
    dec = LineDecoder(font)
    codes = np.concatenate(
        [np.frombuffer(font.column_codes("<"), np.uint8), np.zeros(9, np.uint8), np.frombuffer(font.column_codes("Magma blips"), np.uint8)]
    )
    assert dec.decode(codes, free_gaps=True).text == "< Magma blips"
    assert dec.decode(codes, approximate=False).text is None  # 9 + 1 blank columns is not a whole number of spaces


def test_segments_split_on_wide_gaps() -> None:
    codes = np.array([0, 1, 1, 0, 0, 1] + [0] * 20 + [3, 0, 3], dtype=np.uint8)
    assert segments(codes, 13) == [(1, 6), (26, 29)]
    assert segments(np.zeros(5, np.uint8), 3) == []


@pytest.mark.parametrize("scale", [1, 2, 3, 4])
def test_read_line_roundtrip_all_scales(font: BitmapFont, reader: TextReader, scale: int) -> None:
    rng = np.random.default_rng(scale)
    for k in range(10):
        px = scene(640, 200, seed=k, kind="noise", level=150)
        text = _random_text(rng, 25)
        draw_text(px, font, text, 3, 4, scale=scale, rgb=(255, 255, 255), shadow=True)
        line = reader.read_line(px, 3 * scale, 4 * scale, scale, n_cols=font.text_width(text) + 4, ink=WHITE)
        assert line.text == text and line.exact and line.confidence == 1.0


def test_shadow_colour_and_ink_colour(font: BitmapFont, reader: TextReader) -> None:
    assert shadow_rgb((255, 255, 255)) == (63, 63, 63)
    px = np.zeros((40, 300, 3), np.uint8)
    draw_text(px, font, "Colour 42", 2, 2, scale=2, rgb=(200, 120, 70), shadow=True)
    line = reader.read_line(px, 4, 4, 2, ink=InkSpec(mode=InkMode.MAX, threshold=None, otsu_floor=60))
    assert line.text == "Colour 42" and line.rgb == (200, 120, 70) and line.level == 200


def test_sample_grid_clips_out_of_frame(font: BitmapFont) -> None:
    px = np.zeros((20, 30, 3), np.uint8)
    s = sample_grid(px, -10, -10, 50, 2, WHITE)
    assert s.codes.shape == (50,) and not s.codes.any()
    s2 = sample_grid(px, 100, 100, 4, 2, WHITE)
    assert not s2.codes.any()


def test_majority_vote_survives_capture_noise(font: BitmapFont, reader: TextReader) -> None:
    px = scene(800, 100, seed=3, kind="dark")
    draw_text(px, font, "Noise: -12.345 / 67.89", 2, 2, scale=3, rgb=(224, 224, 224))
    noisy = add_noise(px, 12.0, seed=4)
    line = reader.read_line(noisy, 6, 6, 3, ink=InkSpec(mode=InkMode.MIN, threshold=150))
    assert line.text == "Noise: -12.345 / 67.89" and line.exact


def test_read_lines_finds_lines_in_region(font: BitmapFont, reader: TextReader) -> None:
    px = scene(1280, 720, seed=5, kind="dark")
    texts = ["First line of text", "second: 1234", "THIRD (x) [y]"]
    for i, t in enumerate(texts):
        draw_text(px, font, t, 40, 30 + 12 * i, scale=2, rgb=(255, 255, 255), shadow=True)
    draw_text(px, font, "elsewhere", 400, 300, scale=2, rgb=(255, 255, 255), shadow=True)
    got = reader.read_lines(Frame(1, px, 0.0, gui_scale=2), ScreenRect(x=60, y=40, w=500, h=120))
    assert [t for t, _ in got] == texts and all(c == 1.0 for _, c in got)
    # scale searched when unknown; whole frame when no region
    all_lines = [t for t, _ in reader.read_lines(px)]
    assert all_lines == texts + ["elsewhere"]
    assert reader.read_lines(px, (0, 600, 100, 100)) == []


def test_read_lines_two_columns_on_one_band(font: BitmapFont, reader: TextReader) -> None:
    px = np.zeros((60, 900, 3), np.uint8)
    draw_text(px, font, "left side", 2, 2, scale=2, rgb=(255, 255, 255))
    draw_text(px, font, "right side", 300, 2, scale=2, rgb=(255, 255, 255))
    assert [t for t, _ in reader.read_lines(px, scale=2)] == ["left side", "right side"]


def test_scaled_size_and_auto_gui_scale() -> None:
    assert scaled_size(1280, 720, 2) == (640, 360)
    assert scaled_size(1280, 720, 3) == (427, 240)
    assert auto_gui_scale(1280, 720) == 3
    assert auto_gui_scale(1920, 1080) == 4
    assert auto_gui_scale(854, 480) == 2
    assert auto_gui_scale(1920, 1080, limit=2) == 2


def test_other_synthetic_fonts_also_roundtrip() -> None:
    for seed in (0, 11, 99):
        f = BitmapFont.from_assets(SyntheticAssetSource(seed=seed))
        r = TextReader(f)
        px = np.zeros((40, 700, 3), np.uint8)
        text = "XYZ: -1.500 / 64.00000 / 7.250"
        draw_text(px, f, text, 2, 2, scale=2, rgb=(224, 224, 224))
        assert r.read_line(px, 4, 4, 2, ink=InkSpec(threshold=190)).text == text
