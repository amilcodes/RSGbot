"""Overlay geometry of the 1.16.1 client, as calibratable defaults.

Every number in this file is *screen layout* (where and how the client draws a HUD
element), not game mechanics: gameplay numbers come from ``FactBase``. The defaults
are our reading of the 1.16.1 client's HUD drawing code (DebugHud, ChatHud,
InGameHud, SubtitlesHud, BossBarHud, DeathScreen and the profiler pie chart) and are
re-measured per machine and settings by the calibration store; a stored
:class:`OverlayLayout` overrides any of them. Units are GUI-scaled pixels unless a
field says otherwise ("font columns" are GUI units along a text line).

Uncertain defaults (verify with the practice mod / calibration probe; see
docs/modules/perception_overlay.md): the profiler pie chart drawing at framebuffer
scale 1, its background alpha, and the action-bar offset.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class F3Layout(_Model):
    """Debug screen (F3): left and right columns of text lines with translucent boxes."""

    left_x: int = 2  # x of the left column's text
    top_y: int = 2  # y of line 0's text (box starts one unit above)
    line_pitch: int = 9  # font height
    right_margin: int = 2  # right lines end ``right_margin`` units before the scaled width
    text_rgb: tuple[int, int, int] = (224, 224, 224)  # 0xE0E0E0, drawn without shadow
    box_argb: int = 0x90505050  # translucent grey box behind each non-empty line
    ink_threshold: int = 190  # min-channel level: above the brightest possible box pixel, below the text
    box_margin: int = 12  # added to the computed box ceiling (capture noise)
    segment_gap: int = 13  # blank font columns that separate the left and right columns on one band
    max_lines: int = 48
    stop_after_blank_bands: int = 2  # stop scanning after this many consecutive empty bands
    anchor_tolerance: int = 3  # font columns of slack when attributing a segment to the left / right column
    edge_fit_tolerance: float = 6.0  # levels: box padding column vs "box over the next column's scene" (statistical end proof)
    edge_min_step: float = 12.0  # levels: the box padding column must differ this much from the scene beyond it
    xyz_decimals: tuple[int, int, int] = (3, 5, 3)  # "XYZ: %.3f / %.5f / %.3f"; a shorter field is a truncated read
    facing_decimals: int = 1  # "(%.1f / %.1f)"


class ChatLayout(_Model):
    """Chat (unfocused): newest line at the bottom, lines fade after ~10 s."""

    x: int = 2
    bottom: int = 48  # newest line's text top = scaled_height - bottom
    line_pitch: int = 9
    max_lines: int = 10  # visible lines while the chat is closed
    width: int = 320  # default chat width option
    ink_mode: str = "max"  # channel reduction for chat ink ("max": coloured / formatted text too)
    ink_floor: int = 135  # Otsu floor: above the 50 % black background and the shadow (raised to the background ceiling for "max")
    background_alpha: float = 0.5  # "text background opacity" option (black)
    background_margin: int = 12
    start_probe: int = 8  # columns at the line start that must show the background


class ActionBarLayout(_Model):
    """Action-bar ("overlay") message: centred, white with shadow, no background."""

    bottom: int = 72  # text top = scaled_height - bottom
    ink_threshold: int = 235  # very high: no background box, so only near-white pixels count
    half_width: int = 200  # columns either side of the centre to search


class SubtitleLayout(_Model):
    """Subtitle box at the bottom right; one entry per line, oldest at the bottom."""

    bottom: int = 30  # centre y of entry 0 = scaled_height - bottom
    line_pitch: int = 10
    half_height: int = 4  # text top = centre - half_height
    right_margin: int = 2  # box centre x = scaled_width - half_box_width - right_margin
    box_alpha: float = 0.8  # black at 80 %
    dark_max: int = 64  # max-channel level that still counts as box (20 % of white + margin)
    ink_floor: int = 52  # Otsu clamp: above the brightest box pixel ...
    ink_ceiling: int = 75  # ... and at most the dimmest (oldest) subtitle grey
    fade_from: int = 255  # grey level of a new subtitle
    fade_to: int = 75  # grey level when it expires
    display_s: float = 3.0  # lifetime of an entry
    max_lines: int = 16
    min_box_width: int = 8


class BossBarLayout(_Model):
    """Boss bars at the top centre (the dragon's is pink, "progress" style)."""

    bar_top: int = 12
    name_top: int = 3  # name text top (centred, white with shadow)
    bar_width: int = 182
    bar_height: int = 5
    pitch: int = 19  # vertical distance between stacked bars
    fill_divisor: int = 183  # filled width = int(fraction * fill_divisor), clipped to bar_width
    name_ink_threshold: int = 200
    min_contrast: float = 12.0  # luminance step that separates filled from empty


class DeathScreenLayout(_Model):
    """Death screen: red gradient, title at double scale, message and score below."""

    title_y: int = 30  # in title-scale units
    title_scale: int = 2
    message_y: int = 85
    score_y: int = 100
    ink_threshold: int = 200  # min-channel: above the red gradient over a white scene, below white
    overlay_top_argb: int = 0x60500000
    overlay_bottom_argb: int = 0xA0803030
    chat_ink_floor: int = 100  # chat text seen through the red tint (white -> about 125 on G/B)
    # tint test (positive evidence for "no death screen"): rows the death screen draws no
    # widget on, in GUI units from the top / bottom edge; every pixel there is the scene
    # under the gradient, so each channel lies in [a*C, a*C + (1-a)*255] (+- margin)
    tint_rows_top: tuple[int, ...] = (1, 10, 20)
    tint_rows_bottom: tuple[int, ...] = (1, 10, 20, 30, 40, 60)
    tint_margin: int = 8
    tint_column_stride: int = 3  # GUI units between sampled columns
    tint_present_min: float = 0.98  # fraction of samples within bounds: the tint is (or may be) there
    tint_absent_below: float = 0.9  # under this fraction the tint is certainly absent


class PieLayout(_Model):
    """Shift+F3 profiler chart, drawn at framebuffer resolution (``font_scale`` pixels per font pixel)."""

    font_scale: int = 1
    centre_right: int = 170  # centre x = framebuffer width - centre_right
    centre_bottom: int = 320  # centre y = framebuffer height - centre_bottom
    radius: int = 160
    header_dy: int = -96  # header text top relative to the centre
    entries_dy: int = 100  # entry 0 text top relative to the centre
    entry_pitch: int = 8
    label_dx: int = -160  # labels start at centre + label_dx
    parent_pct_right: int = 110  # parent % right-aligned to centre + this
    total_pct_right: int = 160  # total % right-aligned to centre + this
    background_argb: int = 0xC8000000
    ink_floor: int = 60  # max-channel Otsu clamp: above the shadow and the darkened background ...
    ink_ceiling: int = 68  # ... and at most the dimmest entry colour (every channel >= 0x44)
    max_entries: int = 32


class PauseDimLayout(_Model):
    """Gradient every menu screen draws over the world, HUD, F3 and chat (Screen.renderBackground)."""

    top_argb: int = 0xC0101010
    bottom_argb: int = 0xD0101010
    margin: float = 3.0  # levels of slack in the dim-present test (8-bit rounding, colour management)
    present_min: float = 0.995  # fraction of sampled pixels that must be consistent with the dim


class OverlayLayout(_Model):
    f3: F3Layout = Field(default_factory=F3Layout)
    chat: ChatLayout = Field(default_factory=ChatLayout)
    actionbar: ActionBarLayout = Field(default_factory=ActionBarLayout)
    subtitles: SubtitleLayout = Field(default_factory=SubtitleLayout)
    bossbar: BossBarLayout = Field(default_factory=BossBarLayout)
    death: DeathScreenLayout = Field(default_factory=DeathScreenLayout)
    pie: PieLayout = Field(default_factory=PieLayout)
    pause_dim: PauseDimLayout = Field(default_factory=PauseDimLayout)


class PlausibilityLimits(_Model):
    """OCR sanity bounds for F3 values. A value outside them is treated as a misread
    (UNKNOWN), never clamped. They are deliberately loose: they are not game rules and
    no decision uses them except "is this text believable"."""

    coord_abs_max: float = 3.0e7
    y_min: float = -4096.0
    y_max: float = 4096.0
    light_max: int = 15
    render_distance_min: int = 2
    render_distance_max: int = 64
    fps_max: int = 10_000
    day_max: int = 10_000_000
    local_difficulty_max: float = 100.0
    entities_max: int = 1_000_000


class ParserPolicy(_Model):
    """When text may become a number."""

    numeric_requires_exact: bool = True  # numbers only from bit-exact, unambiguous lines
    min_line_confidence: float = 0.99  # used when numeric_requires_exact is False
    low_confidence_below: float = 0.8  # reading status LOW_CONFIDENCE under this
    uniform_frame_max_range: int = 8  # a frame whose sampled pixels span less than this is blank / black: UNKNOWN, not "nothing shown"
    uniform_frame_stride: int = 7  # pixel stride of that sample
    read_through_menu_dim: bool = True  # retry F3 / chat / subtitles / boss bar on the undimmed image when a menu dims the HUD
