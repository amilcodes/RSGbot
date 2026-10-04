"""Vanilla GUI geometry and teacher cursor paths."""

import math

import pytest

from rsg.core.observation import ScreenType
from rsg.bodies.state.cursor import LAYOUTS, CursorPathModel, CursorState, GuiGeometry

G = GuiGeometry(1280, 720, 2)  # scaled 640 x 360


def test_scaled_size_rounds_up():
    assert (G.scaled_w, G.scaled_h) == (640, 360)
    assert (GuiGeometry(1281, 721, 2).scaled_w, GuiGeometry(1281, 721, 2).scaled_h) == (641, 361)


def test_inventory_slots():
    # container top-left: ((640-176)//2, (360-166)//2) = (232, 97)
    assert G.slot_center_px(ScreenType.INVENTORY, 36) == ((232 + 8 + 8) * 2, (97 + 142 + 8) * 2)
    assert G.slot_center_px(ScreenType.INVENTORY, 0) == ((232 + 154 + 8) * 2, (97 + 28 + 8) * 2)
    assert G.slot_center_px(ScreenType.INVENTORY, 45) == ((232 + 77 + 8) * 2, (97 + 62 + 8) * 2)
    assert G.slot_center_px(ScreenType.INVENTORY, 46) is None
    assert G.slot_center_px(ScreenType.IN_GAME, 0) is None
    assert len(LAYOUTS[ScreenType.INVENTORY].slots) == 46


def test_recipe_book_shifts_the_inventory():
    closed = G.slot_center_px(ScreenType.INVENTORY, 36)
    opened = G.slot_center_px(ScreenType.INVENTORY, 36, recipe_book_open=True)
    assert opened[0] - closed[0] == (177 + (640 - 176 - 200) // 2 - (640 - 176) // 2) * 2
    narrow = GuiGeometry(640, 480, 2)  # scaled width 320 < 379: no shift
    assert narrow.slot_center_px(ScreenType.INVENTORY, 36, True) == narrow.slot_center_px(ScreenType.INVENTORY, 36)


@pytest.mark.parametrize(("screen", "n_slots", "bg_h"), [(ScreenType.CHEST_SMALL, 63, 168), (ScreenType.CHEST_LARGE, 90, 222),
                                                         (ScreenType.CRAFTING_TABLE, 46, 166), (ScreenType.FURNACE, 39, 166)])
def test_container_layouts(screen, n_slots, bg_h):
    lay = LAYOUTS[screen]
    assert len(lay.slots) == n_slots and lay.bg_h == bg_h
    assert sorted(lay.slots) == list(range(n_slots))
    xs = {G.slot_center_px(screen, i) for i in range(n_slots)}
    assert len(xs) == n_slots  # no two slots share a centre


def test_chest_player_rows_follow_the_container_rows():
    small, large = LAYOUTS[ScreenType.CHEST_SMALL], LAYOUTS[ScreenType.CHEST_LARGE]
    assert small.slots[27] == (8, 85) and small.slots[54] == (8, 143)
    assert large.slots[54] == (8, 139) and large.slots[81] == (8, 197)


def test_widgets():
    pause = G.widgets(ScreenType.PAUSE_MENU)
    assert pause["pause_menu.back_to_game"].model_dump() == {"x": (320 - 102) * 2, "y": (90 + 8) * 2, "w": 408, "h": 40}
    assert pause["pause_menu.save_and_quit"].y > pause["pause_menu.options"].y
    death = G.widgets(ScreenType.DEATH)
    assert death["death.respawn"].model_dump() == {"x": 220 * 2, "y": 162 * 2, "w": 400, "h": 40}
    inv = G.widgets(ScreenType.INVENTORY)
    assert inv["inventory.recipe_book_toggle"].model_dump() == {"x": (232 + 104) * 2, "y": (180 - 22) * 2, "w": 40, "h": 36}
    assert G.widgets(ScreenType.CHEST_SMALL) == {}


def test_cursor_paths_are_smooth_bounded_and_deterministic():
    m = CursorPathModel()
    a = m.path((640.0, 360.0), (100.0, 600.0), 32.0, seed=3)
    assert a == m.path((640.0, 360.0), (100.0, 600.0), 32.0, seed=3)
    assert (a[0].x, a[0].y) == (640.0, 360.0) and (a[-1].x, a[-1].y) == pytest.approx((100.0, 600.0))
    assert [p.tick for p in a] == list(range(len(a)))
    steps = [math.dist((p.x, p.y), (q.x, q.y)) for p, q in zip(a, a[1:])]
    assert steps[0] < max(steps) and steps[-1] < max(steps)  # accelerates, then decelerates
    assert m.ticks_for(0.0, 32.0) == m.min_ticks
    assert m.ticks_for(1e9, 1.0) == m.max_ticks
    assert m.ticks_for(600.0, 32.0) > m.ticks_for(60.0, 32.0)


def test_cursor_state_starts_at_the_centre_of_a_new_screen():
    cs = CursorState(G)
    cs.on_screen(ScreenType.INVENTORY)
    assert cs.position == (640.0, 360.0)
    path = cs.plan((100.0, 100.0), 32.0)
    assert (path[0].x, path[0].y) == (640.0, 360.0) and cs.position == (100.0, 100.0)
    cs.on_screen(ScreenType.IN_GAME)
    assert cs.position is None
