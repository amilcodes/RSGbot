"""Regressions from the first live bring-up (1.16.1 windowed on a Retina Mac), reproduced synthetically.

Each test reproduces one reason real captures read nothing although the synthetic suite
passed: the window title bar above the game image, a Retina "Auto" GUI scale (7 for a
2992 x 1800 game image) far above the declared profile scale, a GUI-scale change while
running, colour-managed captures (F3 grey 0xE0 captured as 0xDD), the menu dim over F3 and
chat, bold / coloured chat formatting, and F3 lines reaching into the chat area. No live
frame or Mojang asset is used: font and wording are synthetic.
"""

import numpy as np
import pytest

from rsg.core.observation import Frame, ReadingStatus
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Cardinal, Vec3
from rsg.perception.calibration import CalibrationRecord, GlyphCalibration, detect_title_bar, dim_pixels, dim_present, undim
from rsg.perception.calibration.layout import F3Layout, OverlayLayout
from rsg.perception.calibration.probe import probe_glyph_geometry
from rsg.perception.overlay import BossBarSource, ChatSource, F3Source, GeometryState, OverlayContext
from rsg.perception.overlay.synth import (
    F3Scene,
    render_boss_bar,
    render_chat,
    render_chat_runs,
    render_f3,
    render_menu_buttons,
    render_title_bar,
    scene,
)
from rsg.perception.text import BitmapFont, LangLexicon

STAMP = Stamp(tick=1, wall=0.0)
CAPTURED_GREY = OverlayLayout(f3=F3Layout(text_rgb=(221, 221, 221)))  # 0xE0E0E0 after display colour management
YELLOW, WHITE = (255, 255, 85), (255, 255, 255)

SC = F3Scene(
    Vec3(-245.370, 69.9375, 47.732),
    yaw=0.8,
    pitch=13.5,
    entities_rendered=40,
    entities_loaded=170,
    mob_counts=(70, 120, 15, 5, 0, 0),
    light=(15, 15, 5),
    local_difficulty=(1.5, 0.0),
    fps=111,
    targeted_block=(BlockPos(-246, 69, 54), "minecraft:stone"),
    targeted_fluid=(BlockPos(-246, 69, 54), "minecraft:empty"),
)


def _window_capture(font: BitmapFont, scale: int, *, content=(2992, 1800), bar: int = 56, layout: OverlayLayout = CAPTURED_GREY, seed: int = 3) -> np.ndarray:
    w, h = content
    px = scene(w, h + bar, seed=seed, kind="gradient")
    render_title_bar(px, bar)
    render_f3(px, font, scale, SC.left_lines(), SC.right_lines(), layout=layout, origin_px=(0, bar))
    return px


def _assert_sc(r) -> None:
    assert r.xyz == Vec3(-245.37, 69.9375, 47.732)
    assert r.block == BlockPos(-246, 69, 47) and r.chunk_relative == (10, 5, 15) and r.chunk == (-16, 4, 2)
    assert r.facing is not None and (r.facing.yaw, r.facing.pitch) == (0.8, 13.5) and r.facing_cardinal is Cardinal.SOUTH
    assert (r.entities_rendered, r.entities_loaded, r.fps, r.render_distance) == (40, 170, 111, 12)
    assert r.mob_counts["monster"] == 70 and r.mob_counts["creature"] == 120
    assert r.targeted_block == BlockPos(-246, 69, 54) and r.targeted_block_id == "minecraft:stone"
    assert r.targeted_fluid_id == "minecraft:empty" and r.biome == "minecraft:plains"


# -- window chrome, Retina scale, declared vs measured scale ---------------------------------------------------


def test_title_bar_detection() -> None:
    for bar in (56, 28):
        px = scene(1600, 900, seed=1, kind="noise")
        render_title_bar(px, bar)
        assert detect_title_bar(px) == bar
        assert detect_title_bar(px[bar:]) == 0  # content-only frames (the shell crops the bar)
    fog = np.full((900, 1600, 3), 200, np.uint8)  # an overcast sky is row-uniform grey but has no separator
    fog[:, :, :] += np.arange(900, dtype=np.uint8)[:, None, None] // 30
    assert detect_title_bar(fog) == 0


@pytest.mark.parametrize("scale", [7, 5])
def test_retina_window_capture_reads_f3(ctx: OverlayContext, font: BitmapFont, scale: int) -> None:
    """Before: origin 0 (title bar counted as game) and the profile's scale 2 -> nothing read."""
    px = _window_capture(font, scale)
    frame = Frame(1, px, 0.0)  # no declared scale: the default profile says 2
    geo = ctx.geometry_for(frame)
    assert (geo.x, geo.y, geo.w, geo.h, geo.scale, geo.source) == (0, 56, 2992, 1800, scale, "probe")
    rd = F3Source(ctx).read_frame(frame, STAMP)
    assert rd.status is ReadingStatus.OK
    _assert_sc(rd.value)


def test_measured_scale_beats_declared_scale(ctx: OverlayContext, font: BitmapFont) -> None:
    """The shell stamps frames with the profile's GUI scale; the running client may use "Auto"."""
    frame = Frame(1, _window_capture(font, 7), 0.0, gui_scale=2)
    assert ctx.scale_for(frame) == 7
    _assert_sc(F3Source(ctx).read_frame(frame, STAMP).value)


def test_gui_scale_change_mid_session(ctx: OverlayContext, font: BitmapFont) -> None:
    src = F3Source(ctx)
    _assert_sc(src.read_frame(Frame(1, _window_capture(font, 7), 0.0), STAMP).value)
    # the player switches GUI scale 7 -> 5: the cached geometry no longer reads, the source re-probes
    _assert_sc(src.read_frame(Frame(2, _window_capture(font, 5), 0.0), STAMP).value)
    assert ctx.scale_for(Frame(3, _window_capture(font, 5), 0.0)) == 5


def test_probe_handles_chrome_and_large_scales(font: BitmapFont) -> None:
    g = probe_glyph_geometry(_window_capture(font, 7), font)
    assert g is not None and (g.gui_scale, g.origin_x_px, g.origin_y_px) == (7, 0, 56)
    # content-only capture: no chrome
    g2 = probe_glyph_geometry(_window_capture(font, 7)[56:], font)
    assert g2 is not None and (g2.gui_scale, g2.origin_y_px) == (7, 0)
    assert GlyphCalibration(gui_scale=12).gui_scale == 12  # 5K / 4K windows reach scales above 8


def test_calibration_pin_still_wins(font: BitmapFont, lexicon: LangLexicon) -> None:
    rec = CalibrationRecord.default().evolve(glyph=GlyphCalibration(gui_scale=7, origin_y_px=56))
    c = OverlayContext(font, rec, lexicon=lexicon)
    geo = c.geometry_for(Frame(1, _window_capture(font, 7), 0.0, gui_scale=2))
    assert (geo.y, geo.scale, geo.source) == (56, 7, "calibration")


# -- the menu dim -------------------------------------------------------------------------------------------------


def test_undim_inverts_the_menu_gradient() -> None:
    px = scene(1280, 720, seed=5, kind="noise")
    d = dim_pixels(px)
    assert dim_present(d) and not dim_present(px)
    err = np.abs(undim(d).astype(int) - px.astype(int))
    assert err.max() <= 3  # 8-bit rounding of a ~4.5x gain


def _menu_frame(font: BitmapFont, scale: int = 2) -> np.ndarray:
    px = scene(1280, 720, seed=8, kind="gradient")
    render_f3(px, font, scale, SC.left_lines(), SC.right_lines(), layout=CAPTURED_GREY)
    render_chat_runs(px, font, scale, [("[Note]:", YELLOW, True), (" Focus pausing: off", WHITE, False)])
    px = dim_pixels(px)
    # buttons in the middle cover the XYZ line's tail and the targeted-fluid line's start
    render_menu_buttons(px, scale, [(160, 96, 200, 20), (160, 120, 98, 20), (262, 120, 98, 20)])
    return px


def test_f3_and_chat_read_through_the_menu_dim(ctx: OverlayContext, font: BitmapFont) -> None:
    """Before: the Esc menu's gradient darkens F3 (0xE0 -> ~0x42) under the ink threshold:
    nothing read, and chat (also dimmed) was empty."""
    frame = Frame(1, _menu_frame(font), 0.0, gui_scale=2)
    src = F3Source(ctx)
    res = src.parse_frame(frame)
    assert res.visible and res.dimmed and res.game_version == "1.16.1"
    r = res.readout
    assert r.xyz is None  # covered by a button: UNKNOWN, never a wrong number
    assert (r.entities_rendered, r.entities_loaded, r.fps) == (40, 170, 111)
    rd = src.read_frame(frame, STAMP)
    assert rd.known and "menu dim" in (rd.detail or "")
    chat = ChatSource(ctx).read_frame(frame, STAMP)
    assert chat.status is ReadingStatus.OK and [c.text.text for c in chat.value] == ["[Note]: Focus pausing: off"]


def test_dim_free_frame_is_not_undimmed(ctx: OverlayContext, font: BitmapFont) -> None:
    px = scene(1280, 720, seed=8, kind="gradient")
    render_f3(px, font, 2, SC.left_lines(), SC.right_lines())
    assert not ctx.is_dimmed(Frame(1, px, 0.0, gui_scale=2))
    assert not F3Source(ctx).parse_frame(Frame(1, px, 0.0, gui_scale=2)).dimmed


# -- chat formatting and F3 in the chat area --------------------------------------------------------------------


def test_bold_coloured_chat_prefix(ctx: OverlayContext, font: BitmapFont) -> None:
    """Before: MIN-channel ink dropped the yellow prefix (MIN 0x55) and bold glyphs did not decode."""
    px = scene(1280, 720, seed=2, kind="noise")
    render_chat(px, font, 2, ["Earlier plain line"])
    render_chat_runs(px, font, 2, [("[Note]:", YELLOW, True), (" Focus pausing: off", WHITE, False)], m=0)
    # render_chat drew the plain line in slot 0; move it up a slot by redrawing in order
    px = scene(1280, 720, seed=2, kind="noise")
    render_chat_runs(px, font, 2, [("Earlier plain line", WHITE, False)], m=1)
    render_chat_runs(px, font, 2, [("[Note]:", YELLOW, True), (" Focus pausing: off", WHITE, False)], m=0)
    rd = ChatSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.OK and rd.detail is None
    assert [c.text.text for c in rd.value] == ["Earlier plain line", "[Note]: Focus pausing: off"]


def test_bold_glyphs_stay_out_of_the_f3_decoder(ctx: OverlayContext, font: BitmapFont) -> None:
    assert ctx.reader.decoder(None).glyphs == font.glyphs()  # F3 numbers are never decoded with bold variants
    assert len(ctx.reader.decoder(None, bold=True).glyphs) == 2 * len(font.glyphs())


@pytest.mark.parametrize("height", [712, 714, 720])  # F3 band offset 0, 1 and 4 units from the chat slots
def test_f3_lines_in_the_chat_area_are_not_chat(ctx: OverlayContext, font: BitmapFont, height: int) -> None:
    """Before: with F3 reaching the chat slots (GUI scale 7 on Retina) every slot was an
    "unreadable chat line" and the channel dropped to LOW_CONFIDENCE."""
    left = SC.left_lines() + [""] + [f"Filler line number {i} text" for i in range(20)]
    px = scene(1280, height, seed=4, kind="gradient")
    render_f3(px, font, 2, left, SC.right_lines(), layout=CAPTURED_GREY)
    rd = ChatSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert rd.status is ReadingStatus.OK and rd.value == () and rd.detail is None
    # a real chat line drawn over the F3 lines is still read, and only it
    render_chat(px, font, 2, ["Somebody said hello"])
    rd = ChatSource(ctx).read_frame(Frame(2, px, 0.0, gui_scale=2), STAMP)
    assert [c.text.text for c in rd.value] == ["Somebody said hello"] and rd.detail is None


def test_dark_scene_with_scenery_away_from_line_start_is_not_chat(ctx: OverlayContext, font: BitmapFont) -> None:
    px = scene(1280, 720, seed=6, kind="dark")
    render_chat(px, font, 2, ["Only line"])
    px[(360 - 48 - 9 - 1) * 2 + 2 : (360 - 48 - 1) * 2, 300:500] = 200  # bright scenery in the empty slot above
    rd = ChatSource(ctx).read_frame(Frame(1, px, 0.0, gui_scale=2), STAMP)
    assert [c.text.text for c in rd.value] == ["Only line"] and rd.detail is None


def test_menu_dim_reading_can_be_switched_off(font: BitmapFont, lexicon: LangLexicon) -> None:
    rec = CalibrationRecord.default()
    rec = rec.evolve(policy=rec.policy.model_copy(update={"read_through_menu_dim": False}))
    c = OverlayContext(font, rec, lexicon=lexicon)
    frame = Frame(1, _menu_frame(font), 0.0, gui_scale=2)
    assert not F3Source(c).parse_frame(frame).visible and not c.is_dimmed(frame)


# -- line ends over mid-tone scenes ------------------------------------------------------------------------------


def _wall(level: int, seed: int = 9) -> np.ndarray:
    """A mid-tone textured wall (a house wall / path): never brighter or darker than any box pixel can be."""
    rng = np.random.default_rng(seed)
    return np.clip(level + rng.integers(-6, 7, size=(720, 1280, 3)), 0, 255).astype(np.uint8)


@pytest.mark.parametrize("level", [120, 150, 40])
def test_line_end_proven_over_a_mid_tone_scene(ctx: OverlayContext, font: BitmapFont, level: int) -> None:
    """Before: over a wall the box edge test (brighter / darker than any box pixel) never
    fired, so the SC line lost its trailing count and long biome ids were refused live."""
    px = _wall(level)
    render_f3(px, font, 2, SC.left_lines(), SC.right_lines(), layout=CAPTURED_GREY)
    src = F3Source(ctx)
    r = src.parse_frame(Frame(1, px, 0.0, gui_scale=2)).readout
    assert r.mob_counts is not None and r.mob_counts.get("misc") == 0
    sc_band = 20
    assert src.last_lines.left_end_verified[sc_band]


def test_occluder_continuing_the_box_is_not_a_proven_end(ctx: OverlayContext, font: BitmapFont) -> None:
    """An opaque occluder right after a glyph edge, coloured like the box (or like the wall),
    must not count as the box's end: the trailing field stays unverified."""
    for colour in ((80, 80, 80), (99, 99, 99), (120, 120, 120)):
        px = _wall(120)
        render_f3(px, font, 2, SC.left_lines(), SC.right_lines(), layout=CAPTURED_GREY)
        text = SC.left_lines()[20]  # "SC: ..., M: 0" -> hide the last two glyphs ", M: 0" tail
        x = 2 + font.text_width(text[:-2])
        y = 2 + 9 * 20
        px[(y - 1) * 2 : (y + 8) * 2, x * 2 : (x + 30) * 2] = colour
        src = F3Source(ctx)
        r = src.parse_frame(Frame(1, px, 0.0, gui_scale=2)).readout
        assert not src.last_lines.left_end_verified[20]
        assert r.mob_counts is None or "misc" not in r.mob_counts



# -- geometry re-validated every frame (second live bring-up) ---------------------------------------------------


def _seq_capture(font: BitmapFont, scale: int, seed: int) -> np.ndarray:
    return _window_capture(font, scale, seed=seed)


@pytest.mark.parametrize("order", [(7, 5, 5, 7, 7), (5, 7, 7, 5, 5)])
def test_cached_geometry_is_revalidated_every_frame(ctx: OverlayContext, font: BitmapFont, order: tuple[int, ...]) -> None:
    """Live: one process measured scale 7 on the first frame and kept it for the scale-5 frames
    that followed (F3 "not visible" on 20 of 50 frames); another kept 5 on scale-7 frames. The
    cached geometry is now checked on each frame (F3 first line at the cached scale) and the other
    scales are scanned when it fails, in either direction, without waiting for a probe throttle."""
    src = F3Source(ctx)
    for fid, scale in enumerate(order, start=1):
        frame = Frame(fid, _seq_capture(font, scale, seed=fid), 0.0, gui_scale=2)
        geo = ctx.geometry_for(frame)
        assert (geo.y, geo.scale) == (56, scale), (fid, geo)
        rd = src.read_frame(frame, STAMP)
        assert rd.status is ReadingStatus.OK, (fid, rd.detail)
        _assert_sc(rd.value)


def test_scale_change_seen_inside_the_menu_dim(ctx: OverlayContext, font: BitmapFont) -> None:
    """Scale 7 measured in game, then the Esc menu at scale 5: the F3 first line verifies through the dim."""
    ctx.geometry_for(Frame(1, _window_capture(font, 7), 0.0))
    px = _window_capture(font, 5, seed=4)
    px[56:] = dim_pixels(px[56:])
    frame = Frame(2, px, 0.0)
    assert ctx.geometry_for(frame).scale == 5
    res = F3Source(ctx).parse_frame(frame)
    assert res.visible and res.dimmed


def test_one_geometry_decision_per_frame_is_shared(font: BitmapFont, lexicon: LangLexicon) -> None:
    """Two contexts on one GeometryState (the overlay sources' and the HUD's) decide once per frame."""
    st = GeometryState()
    a = OverlayContext(font, lexicon=lexicon, geometry=st)
    b = OverlayContext(font, lexicon=lexicon, geometry=st)
    calls: list[int] = []
    st.register("count", lambda view, geo: calls.append(geo.scale) or False)  # runs after "f3"
    f7 = Frame(1, _window_capture(font, 7), 0.0)
    assert a.geometry_for(f7).scale == 7 and b.geometry_for(f7).scale == 7
    n = len(calls)
    f5 = Frame(2, _window_capture(font, 5, seed=5), 0.0)
    assert b.geometry_for(f5).scale == 5  # b decides (the cached 7 fails, the scan finds 5) ...
    assert a.geometry_for(f5).scale == 5  # ... a reuses the decision: no second validation
    assert a.geometry_for(f5) is b.geometry_for(f5)
    assert len(calls) > n and calls.count(7) >= 1


def test_frame_without_f3_keeps_the_cached_geometry_and_throttles_probes(ctx: OverlayContext, font: BitmapFont, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx.geometry_for(Frame(1, _window_capture(font, 7), 0.0))
    probes: list[int] = []
    real = ctx.probe
    monkeypatch.setattr(ctx, "probe", lambda frame: probes.append(1) or real(frame))
    for fid in range(2, 2 + 2 * GeometryState.PROBE_RETRY_FRAMES):
        px = scene(2992, 1856, seed=fid % 3, kind="gradient")
        render_title_bar(px, 56)
        geo = ctx.geometry_for(Frame(fid, px, 0.0))
        assert (geo.y, geo.scale) == (56, 7)  # nothing contradicts it: no fallback to the declared scale
    assert len(probes) == 2  # the first unverified frame, then once per PROBE_RETRY_FRAMES


# -- the boss bar and the Block line under the menu dim -----------------------------------------------------------


def test_menu_dim_is_not_a_nameless_boss_bar(ctx: OverlayContext, font: BitmapFont) -> None:
    """Live: under the Esc menu the dimmed (dark grey) scene matched an empty bar texture and the
    channel said "boss bar visible but its name is unreadable"."""
    from rsg.perception.overlay import bar_reference_colours  # noqa: F401  (references as the factory builds them)

    refs = {"white": ((230.0, 230.0, 230.0), (56.0, 56.0, 56.0))}
    px = np.full((720, 1280, 3), 205, np.uint8)  # a light wall: dimmed it is ~56 grey everywhere
    frame = Frame(1, dim_pixels(px), 0.0, gui_scale=2)
    rd = BossBarSource(ctx, refs).read_frame(frame, STAMP)
    assert rd.status is ReadingStatus.UNKNOWN and rd.detail == "no boss bar visible (read through the menu dim)"
    # a real bar under the dim is still read through it
    px2 = scene(1280, 720, seed=3, kind="noise")
    render_boss_bar(px2, font, 2, "Sky Wyrm", 0.5, progress_rgb=(230, 230, 230), background_rgb=(56, 56, 56))
    rd2 = BossBarSource(ctx, refs).read_frame(Frame(2, dim_pixels(px2), 0.0, gui_scale=2), STAMP)
    assert rd2.value is not None and rd2.value.name == "Sky Wyrm" and "menu dim" in (rd2.detail or "")


def _menu_over_box_coloured_wall(font: BitmapFont, buttons: list[tuple[int, int, int, int]]) -> np.ndarray:
    px = _wall(80)  # the box blended over a grey-80 wall is grey 80: no visible box edge anywhere
    render_f3(px, font, 2, SC.left_lines(), SC.right_lines(), layout=CAPTURED_GREY)
    px = dim_pixels(px)
    render_menu_buttons(px, 2, buttons)
    return px


def test_menu_frame_block_line_kept_when_its_own_end_is_proven(ctx: OverlayContext, font: BitmapFont) -> None:
    """Live: behind the Esc menu (scale 7) the buttons cut XYZ and Chunk, and the fully visible
    Block line was dropped because nothing proved its end over a box-coloured scene. Under the dim
    the screen's widgets are the occluders and they are not dim-consistent: an ink-free,
    widget-free glyph advance after the box proves the end."""
    px = _menu_over_box_coloured_wall(font, [(124, 96, 200, 20), (124, 118, 200, 20)])
    src = F3Source(ctx)
    res = src.parse_frame(Frame(1, px, 0.0, gui_scale=2))
    assert res.dimmed and res.readout.xyz is None and res.readout.chunk is None  # cut by the buttons
    assert res.readout.block == BlockPos(-246, 69, 47)
    assert src.last_lines.left_end_verified[11]
    # the same frame without the dim proof (plain frames): unverified and dropped, as before
    assert not src.f3_reader.read(ctx.undimmed_pixels(Frame(1, px, 0.0, gui_scale=2)), 2).left_end_verified[11]


def test_widget_cutting_a_line_is_no_end_proof(ctx: OverlayContext, font: BitmapFont) -> None:
    """A button whose left edge falls inside the blank advance after "Block: -246 69" hides the
    rest of the line: the undimmed button looks like "outside every box" right after a box column,
    which must not prove the end under the dim (the widget is not dim-consistent)."""
    text = SC.left_lines()[11]
    for cut, x in (("Block: -246 69", 1), ("Block: -246 69 4", 0)):
        xb = 2 + font.text_width(cut) + x
        for wall in (80, 150):
            px = _wall(wall)
            render_f3(px, font, 2, SC.left_lines(), SC.right_lines(), layout=CAPTURED_GREY)
            px = dim_pixels(px)
            render_menu_buttons(px, 2, [(xb, 2 + 9 * 11 - 1, 24, 9)])  # small: the dim test samples the side fifths
            src = F3Source(ctx)
            res = src.parse_frame(Frame(1, px, 0.0, gui_scale=2))
            assert res.dimmed
            line = src.last_lines.left[11]
            assert line is not None and text.startswith(line.text) and line.text != text
            assert not src.last_lines.left_end_verified[11], (cut, wall)
            assert res.readout.block in (None, BlockPos(-246, 69, 47))  # never a truncated z


def test_the_targeted_entity_lines_read_back(ctx: OverlayContext, font: BitmapFont) -> None:
    """1.16.1 F3 prints "Targeted Entity" and the entity id while the crosshair is on one within reach (DebugHud
    bytecode, 2026-10-20): the fight swings only then."""
    from rsg.motor.sense import targeted_entity_from_lines

    import dataclasses

    sc = dataclasses.replace(SC, extra_right=("", "Targeted Entity", "minecraft:cow"))
    px = scene(1280, 720, seed=5, kind="gradient")
    render_f3(px, font, 2, sc.left_lines(), sc.right_lines(), layout=CAPTURED_GREY)
    rd = F3Source(ctx).read_frame(Frame(1, px, 0.0), STAMP)
    assert rd.status is ReadingStatus.OK
    assert targeted_entity_from_lines(rd.value.raw_lines) == "minecraft:cow", rd.value.raw_lines[-6:]
    assert targeted_entity_from_lines(("Targeted Block: 1, 2, 3", "minecraft:stone")) is None


def test_the_profiler_chart_state_reads_back_from_the_f3_help_line(ctx: OverlayContext, font: BitmapFont) -> None:
    """F3's "Debug: Pie [shift]: visible / hidden" says whether the profiler chart is open; open, it hides the
    "Targeted Entity" line at GUI scale 2 (live 2026-10-22: every fight held its swings back for hours)."""
    from types import SimpleNamespace

    from rsg.motor.sense import Snapshot, profiler_chart_from_lines

    for state, want in (("visible", True), ("hidden", False)):
        px = scene(1280, 720, seed=7, kind="gradient")
        left = SC.left_lines() + ["", f"Debug: Pie [shift]: {state} FPS + TPS [alt]: hidden", "For help: press F3 + Q"]
        render_f3(px, font, 2, left, SC.right_lines(), layout=CAPTURED_GREY)
        rd = F3Source(ctx).read_frame(Frame(1, px, 0.0), STAMP)
        assert profiler_chart_from_lines(rd.value.raw_lines) is want, rd.value.raw_lines[-4:]
        assert Snapshot.profiler_chart.fget(SimpleNamespace(f3=rd.value)) is want
    assert profiler_chart_from_lines(("XYZ: 1 / 2 / 3",)) is None
