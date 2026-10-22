"""PixelView: what the body last saw, frame hints for the detectors, overlay rectangles."""

import numpy as np

from rsg.core.observation import F3Readout, Frame, ObsChannel, Observation, Reading, ScreenRect, ScreenState, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.testing import ManualWall
from rsg.core.units import Dimension, Facing, Vec3
from rsg.bodies.pixel.view import PixelView, overlay_exclusion_rects
from rsg.perception.gui.screen import CURSOR_META_KEY
from rsg.perception.vision.hints import META_EXCLUDE, META_FACING, META_FOV, META_SCENE_VISIBLE, META_SNEAKING, hints_from_frame

STAMP = Stamp(tick=1, wall=0.0)


def obs(f3: F3Readout | None = None, screen: ScreenState | None = None, f3_detail: str | None = None, screen_detail: str | None = None) -> Observation:
    readings = {}
    readings[ObsChannel.F3] = (
        Reading.ok(f3, provenance=Provenance.PIXEL_OVERLAY, stamp=STAMP, source="f3")
        if f3 is not None
        else Reading.unknown(provenance=Provenance.PIXEL_OVERLAY, stamp=STAMP, source="f3", detail=f3_detail)
    )
    if screen is not None:
        readings[ObsChannel.SCREEN] = Reading(value=screen, status="ok", confidence=1.0, provenance=Provenance.PIXEL_GUI, stamp=STAMP, source="screen", detail=screen_detail)
    return Observation(frame_id=1, stamp=STAMP, body_kind="pixel", readings=readings)


def frame(wall: float = 5.0) -> Frame:
    """A frame captured at ``wall`` (the views below run on a ManualWall starting at 5.0)."""
    return Frame(frame_id=1, pixels=np.zeros((720, 1280, 3), np.uint8), wall=wall, gui_scale=2)


def test_update_tracks_facing_position_screen_and_staleness():
    wall = ManualWall(5.0)
    v = PixelView(fov_deg=70.0, wall=wall)
    v.update(obs(F3Readout(xyz=Vec3(1, 64, 2), facing=Facing(10.0, 5.0), dimension=Dimension.NETHER), ScreenState(screen=ScreenType.IN_GAME)), frame())
    assert v.facing == Facing(10.0, 5.0) and v.position == Vec3(1, 64, 2) and v.dimension is Dimension.NETHER
    assert v.f3_visible is True and v.frame_size == (1280, 720)
    assert v.fresh_facing(0.25) == Facing(10.0, 5.0)
    wall.advance(1.0)
    assert v.fresh_facing(0.25) is None and v.facing is not None  # stale, but remembered
    assert v.fresh_screen(0.25) is None
    v.update(obs(None, f3_detail="F3 overlay not visible"))
    assert v.f3_visible is False


def test_menu_ids_from_the_reading_detail_and_cursor_centring():
    v = PixelView(fov_deg=70.0)
    v.update_frame(frame())
    v.update(obs(screen=ScreenState(screen=ScreenType.IN_GAME)))
    assert v.cursor_px is None
    v.update(obs(screen=ScreenState(screen=ScreenType.INVENTORY)))
    assert v.cursor_px == (640.0, 360.0)  # opening a screen centres the released cursor
    v.update(obs(screen=ScreenState(screen=ScreenType.UNKNOWN), screen_detail="menu=controls"))
    assert v.screen_menu == "controls"
    v.update(obs(screen=ScreenState(screen=ScreenType.OPTIONS)))
    assert v.screen_menu == "options"


def test_frame_meta_feeds_the_detector_hints():
    v = PixelView(fov_deg=30.0, gui_scale=2, sneaking=lambda: True)
    v.update(obs(F3Readout(facing=Facing(-45.0, 12.0)), ScreenState(screen=ScreenType.IN_GAME)), frame())
    meta = v.frame_meta()
    assert meta[META_FOV] == 30.0 and meta[META_FACING] == Facing(-45.0, 12.0)
    assert meta[META_SNEAKING] is True and meta[META_SCENE_VISIBLE] is True
    assert CURSOR_META_KEY not in meta  # in game the cursor is captured
    hints = hints_from_frame(Frame(frame_id=2, pixels=np.zeros((4, 4, 3), np.uint8), wall=0.0, meta=meta))
    assert hints.fov_deg == 30.0 and not hints.fov_assumed and hints.facing == Facing(-45.0, 12.0) and hints.sneaking
    # F3 read open: the detectors measure its line boxes themselves; the hint is the HUD strip only
    assert hints.debug_screen is True
    assert list(hints.exclude_rects) == overlay_exclusion_rects((1280, 720), 2, f3_visible=False) == meta[META_EXCLUDE]


def test_f3_columns_go_to_the_freeze_test_not_to_the_detectors():
    """Live 2026-10-09: the half-frame F3 columns in ``perception.exclude_rects`` left 4 % of the
    view verified and masked the crosshair. They stay for the freeze test (animated text) and
    for the detectors only while the F3 state is unknown."""
    v = PixelView(fov_deg=110.0, gui_scale=3)
    v.update_frame(Frame(frame_id=1, pixels=np.zeros((960, 1708, 3), np.uint8), wall=0.0, gui_scale=3))
    columns = overlay_exclusion_rects((1708, 960), 3, f3_visible=True)
    hud_only = overlay_exclusion_rects((1708, 960), 3, f3_visible=False)
    assert v.f3_visible is None and v.frame_meta()[META_EXCLUDE] == columns  # unknown: masked conservatively
    for state in (True, False):
        v.f3_visible = state
        assert v.frame_meta()[META_EXCLUDE] == hud_only
        assert v.exclusion_rects() == (columns if state else hud_only)  # the freeze test keeps the columns


def test_overlay_rects_cover_the_f3_columns_and_the_hud():
    rects = overlay_exclusion_rects((1280, 720), 2, f3_visible=True, f3_lines=(20, 10))
    left, right, hud = rects
    assert left == (0, 0, 640, (2 + 20 * 9 + 1) * 2)
    assert right[0] == 640 and right[3] == (2 + 10 * 9 + 1) * 2
    x, y, w, h = hud
    assert y + h == 720 and x < 640 < x + w  # centred strip at the bottom
    assert len(overlay_exclusion_rects((1280, 720), 2, f3_visible=False)) == 1
    assert overlay_exclusion_rects((1280, 720), 2, f3_visible=None, hud=False)  # unknown F3: masked conservatively


def test_scene_visibility_by_screen():
    v = PixelView(fov_deg=70.0)
    assert v.scene_visible() is None
    v.set_screen(ScreenState(screen=ScreenType.PAUSE_F3ESC))
    assert v.scene_visible() is True
    v.set_screen(ScreenState(screen=ScreenType.CHEST_SMALL, widgets={"slot.0": ScreenRect(x=1, y=1, w=2, h=2)}))
    assert v.scene_visible() is False


def test_a_turn_invalidates_facings_captured_before_it_rendered():
    wall = ManualWall(5.0)
    v = PixelView(fov_deg=70.0, wall=wall, turn_latency_s=0.05)
    v.update(obs(F3Readout(facing=Facing(10.0, 5.0))), frame(5.0))
    assert v.fresh_facing(1.0) == Facing(10.0, 5.0) and v.frame_meta()[META_FACING] == Facing(10.0, 5.0)
    wall.advance(0.01)
    v.mark_turned()
    assert v.fresh_facing(1.0) is None and META_FACING not in v.frame_meta()
    v.update(obs(F3Readout(facing=Facing(30.0, 5.0))), frame(5.03))  # captured before the turn could render
    assert v.fresh_facing(1.0) is None
    v.update(obs(F3Readout(facing=Facing(31.5, 5.0))), frame(5.07))
    assert v.fresh_facing(1.0) == Facing(31.5, 5.0) and v.frame_meta()[META_FACING] == Facing(31.5, 5.0)


def test_a_slow_client_waits_frames_not_the_fixed_settle():
    """Cloud machine 2026-10-22 (software renderer, ~18 fps): reads 80 ms after each calibration turn showed the
    frame from before it. A slow client waits 2.5 of its frames; a fast one keeps the configured settle."""
    wall = ManualWall(5.0)
    period = {"s": 1 / 18}
    v = PixelView(fov_deg=70.0, wall=wall, turn_latency_s=0.08, input_latency_s=0.08, frame_period_s=lambda: period["s"])
    v.mark_turned()
    assert abs(v.render_ready_at() - (5.0 + 2.5 / 18)) < 1e-9
    v.update(obs(F3Readout(facing=Facing(30.0, 5.0))), frame(5.1))  # after the settle, before 2.5 frames
    assert v.fresh_facing(1.0) is None
    v.update(obs(F3Readout(facing=Facing(31.5, 5.0))), frame(5.15))
    assert v.fresh_facing(1.0) == Facing(31.5, 5.0)
    period["s"] = 1 / 60
    assert abs(v.render_ready_at() - 5.08) < 1e-9


def test_lava_cells_from_the_f3_fluid_line_reach_the_hints_only_while_still():
    from rsg.core.units import BlockPos
    from rsg.perception.vision.hints import META_LAVA_CELLS

    moving = {"on": False}
    v = PixelView(fov_deg=110.0, moving=lambda: moving["on"])
    lava = F3Readout(xyz=Vec3(-77.5, 69, -5.5), facing=Facing(180.0, 10.0), dimension=Dimension.OVERWORLD, targeted_fluid=BlockPos(-78, 68, -13), targeted_fluid_id="minecraft:lava")
    empty = F3Readout(xyz=Vec3(-77.5, 69, -5.5), facing=Facing(180.0, 20.0), dimension=Dimension.OVERWORLD, targeted_fluid=BlockPos(-78, 68, -9), targeted_fluid_id="minecraft:empty")
    v.update(obs(lava), frame())
    v.update(obs(empty), frame())
    assert hints_from_frame(Frame(frame_id=2, pixels=np.zeros((4, 4, 3), np.uint8), wall=0.0, meta=v.frame_meta())).lava_cells == ((-78, 68, -13),)
    moving["on"] = True
    assert META_LAVA_CELLS not in v.frame_meta()
    moving["on"] = False
    v.update(obs(F3Readout(facing=Facing(0.0, 0.0), dimension=Dimension.NETHER)), frame())
    assert META_LAVA_CELLS not in v.frame_meta()  # cells are per dimension


def test_hotbar_slots_the_fast_read_could_not_match_come_from_the_full_read():
    """Cloud machine 2026-10-22, GUI scale 2: block items' icons are drawn at full resolution, the GUI-resolution fast
    read lost them (UNKNOWN), and shelter refused "no cobblestone in the hotbar" at 3 HP with 64 in slot 2."""
    from rsg.bodies.pixel.body import hotbar_from_full
    from rsg.core.items import ItemStack, SlotReading, SlotState
    from rsg.core.observation import HudState, Observation, Reading, ReadingStatus
    from rsg.core.provenance import Provenance
    from rsg.core.stamp import Stamp

    unk = SlotReading(state=SlotState.UNKNOWN, confidence=0.0)
    pick = SlotReading(state=SlotState.STACK, stack=ItemStack(item="minecraft:wooden_pickaxe", count=1), confidence=0.9)
    cobble = SlotReading(state=SlotState.STACK, stack=ItemStack(item="minecraft:cobblestone", count=64), confidence=1.0)
    other = SlotReading(state=SlotState.STACK, stack=ItemStack(item="minecraft:stick", count=1), confidence=1.0)

    def reading(hotbar):
        return Reading(value=HudState(health=3.0, hotbar=tuple(hotbar)), status=ReadingStatus.OK, confidence=1.0, provenance=Provenance.PIXEL_HUD, stamp=Stamp(), source="t")

    fast = reading([unk, pick] + [unk] * 7)
    slow = Observation(frame_id=1, stamp=Stamp(), body_kind="pixel", readings={ObsChannel.HUD: reading([cobble, other] + [unk] * 7)})
    out = hotbar_from_full(fast, slow)
    assert out is not None and out.value.hotbar[0] is cobble  # filled
    assert out.value.hotbar[1] is pick  # the fast read's own reading wins where it has one
    assert hotbar_from_full(reading([pick] * 9), slow) is None  # nothing unknown: unchanged
