"""Bitmap-font text perception (M03 perception_overlay).

    font.BitmapFont      glyph table from an AssetSource font page (jar / synthetic)
    ink.sample_grid      screen pixels -> font-resolution column codes (InkSpec per overlay)
    decode.LineDecoder   exact and approximate decoding of column codes into text
    reader.TextReader    read_line / read_segments (fixed layouts), read_lines(frame, region)
    render.draw_text     the renderer used for synthetic screens and calibration checks
    lexicon.LangLexicon  reverse maps over en_us.json (subtitle keys, death / spawn messages)

M04 (perception_hud_gui) uses ``TextReader`` with ``charset=DIGITS`` for stack counts and
``read_lines`` for labels.
"""

from .decode import Decoded, LineDecoder, segments
from .font import DIGITS, FONT_ROWS, PRINTABLE_ASCII, BitmapFont, Glyph, pack_columns, unpack_columns
from .ink import GridSample, InkMode, InkSpec, auto_gui_scale, reduce_channels, sample_grid, scaled_size
from .lexicon import LangLexicon, MessageMatch, MessageTemplate, compile_template, normalise
from .reader import LineRead, TextReader
from .render import argb_to_rgba, draw_text, fill, fill_argb, shadow_rgb

__all__ = [
    "BitmapFont",
    "DIGITS",
    "Decoded",
    "FONT_ROWS",
    "Glyph",
    "GridSample",
    "InkMode",
    "InkSpec",
    "LangLexicon",
    "LineDecoder",
    "LineRead",
    "MessageMatch",
    "MessageTemplate",
    "PRINTABLE_ASCII",
    "TextReader",
    "argb_to_rgba",
    "auto_gui_scale",
    "compile_template",
    "draw_text",
    "fill",
    "fill_argb",
    "normalise",
    "pack_columns",
    "reduce_channels",
    "sample_grid",
    "scaled_size",
    "segments",
    "shadow_rgb",
    "unpack_columns",
]
