"""Vanilla 1.16.1 GUI geometry and human-like cursor paths for teacher recordings.

Mineflayer clicks container slots by id with no cursor (like AltoClef's ``clickSlot``). A pixel
student, however, must move a real cursor, so the teacher's window clicks are *rendered* as cursor
paths: the slot's screen position comes from the vanilla screen layouts below (scaled GUI pixels
times the GUI scale), the movement time from Fitts' law, and the trajectory from a minimum-jerk
profile with a small deterministic curvature. The bridge delays the click by the path's duration
so the world timing matches what a human cursor would take.

Layouts are the vanilla screen-handler slot positions (background size and the top-left of each
16x16 slot, in GUI pixels relative to the container's top-left). They are part of the client's
UI, not game facts; they are validated against real frames in the validation world (untested
against a live client here).
"""

import math
import random
from dataclasses import dataclass, field

from rsg.core.observation import ScreenRect, ScreenType

SLOT_PX = 16  # item area of one slot, GUI pixels
RECIPE_BOOK_SHIFT = 177
RECIPE_BOOK_NARROW_BELOW = 379  # scaled widths below this show only the book ("narrow" mode)


@dataclass(frozen=True)
class ContainerLayout:
    """Background size and slot top-left positions (GUI pixels) of one container screen."""

    screen: ScreenType
    bg_w: int
    bg_h: int
    slots: dict[int, tuple[int, int]]
    has_recipe_book: bool = False
    recipe_toggle: tuple[int, int, int, int] | None = None  # (dx from container x, dy from screen centre y, w, h)


def _grid(first_id: int, x0: int, y0: int, cols: int, rows: int) -> dict[int, tuple[int, int]]:
    return {first_id + r * cols + c: (x0 + c * 18, y0 + r * 18) for r in range(rows) for c in range(cols)}


def _player_rows(first_id: int, main_y: int, hotbar_y: int) -> dict[int, tuple[int, int]]:
    out = _grid(first_id, 8, main_y, 9, 3)
    out.update(_grid(first_id + 27, 8, hotbar_y, 9, 1))
    return out


def _inventory_layout() -> ContainerLayout:
    slots: dict[int, tuple[int, int]] = {0: (154, 28)}
    slots.update(_grid(1, 98, 18, 2, 2))
    slots.update({5 + i: (8, 8 + i * 18) for i in range(4)})
    slots.update(_player_rows(9, 84, 142))
    slots[45] = (77, 62)
    return ContainerLayout(ScreenType.INVENTORY, 176, 166, slots, True, (104, -22, 20, 18))


def _chest_layout(rows: int, screen: ScreenType) -> ContainerLayout:
    shift = (rows - 4) * 18
    slots = _grid(0, 8, 18, 9, rows)
    slots.update(_player_rows(rows * 9, 103 + shift, 161 + shift))
    return ContainerLayout(screen, 176, 114 + rows * 18, slots)


def _crafting_layout() -> ContainerLayout:
    slots: dict[int, tuple[int, int]] = {0: (124, 35)}
    slots.update(_grid(1, 30, 17, 3, 3))
    slots.update(_player_rows(10, 84, 142))
    return ContainerLayout(ScreenType.CRAFTING_TABLE, 176, 166, slots, True, (5, -49, 20, 18))


def _furnace_layout() -> ContainerLayout:
    slots: dict[int, tuple[int, int]] = {0: (56, 17), 1: (56, 53), 2: (116, 35)}
    slots.update(_player_rows(3, 84, 142))
    return ContainerLayout(ScreenType.FURNACE, 176, 166, slots, True, (20, -49, 20, 18))


LAYOUTS: dict[ScreenType, ContainerLayout] = {
    ScreenType.INVENTORY: _inventory_layout(),
    ScreenType.CHEST_SMALL: _chest_layout(3, ScreenType.CHEST_SMALL),
    ScreenType.CHEST_LARGE: _chest_layout(6, ScreenType.CHEST_LARGE),
    ScreenType.CRAFTING_TABLE: _crafting_layout(),
    ScreenType.FURNACE: _furnace_layout(),
}

# Menu widgets: (dx from screen centre x, y as (num, den, offset) -> h*num/den + offset, w, h) in GUI pixels.
_MENU_WIDGETS: dict[ScreenType, dict[str, tuple[int, tuple[int, int, int], int, int]]] = {
    ScreenType.PAUSE_MENU: {
        "pause_menu.back_to_game": (-102, (1, 4, 8), 204, 20),
        "pause_menu.advancements": (-102, (1, 4, 32), 98, 20),
        "pause_menu.statistics": (4, (1, 4, 32), 98, 20),
        "pause_menu.give_feedback": (-102, (1, 4, 56), 98, 20),
        "pause_menu.report_bugs": (4, (1, 4, 56), 98, 20),
        "pause_menu.options": (-102, (1, 4, 80), 98, 20),
        "pause_menu.open_to_lan": (4, (1, 4, 80), 98, 20),
        "pause_menu.save_and_quit": (-102, (1, 4, 104), 204, 20),
    },
    ScreenType.DEATH: {
        "death.respawn": (-100, (1, 4, 72), 200, 20),
        "death.title_screen": (-100, (1, 4, 96), 200, 20),
    },
}

STATE_BODY_WIDGETS: frozenset[str] = frozenset({"death.respawn", "inventory.recipe_book_toggle"})
"""Widgets the bridge can act on (everything else is refused by the bridge)."""


@dataclass(frozen=True)
class GuiGeometry:
    """Window size (pixels) and GUI scale of the client whose screens the teacher renders."""

    width: int
    height: int
    gui_scale: int

    @property
    def scaled_w(self) -> int:
        return math.ceil(self.width / self.gui_scale)

    @property
    def scaled_h(self) -> int:
        return math.ceil(self.height / self.gui_scale)

    def container_origin(self, layout: ContainerLayout, recipe_book_open: bool = False) -> tuple[int, int]:
        """Top-left of the container background in GUI pixels (vanilla RecipeBookWidget.findLeftEdge)."""
        if layout.has_recipe_book and recipe_book_open and self.scaled_w >= RECIPE_BOOK_NARROW_BELOW:
            x = RECIPE_BOOK_SHIFT + (self.scaled_w - layout.bg_w - 200) // 2
        else:
            x = (self.scaled_w - layout.bg_w) // 2
        return x, (self.scaled_h - layout.bg_h) // 2

    def slot_center_px(self, screen: ScreenType, slot_id: int, recipe_book_open: bool = False) -> tuple[float, float] | None:
        """Window-pixel centre of a container slot, or None when the screen/slot has no layout."""
        layout = LAYOUTS.get(screen)
        if layout is None or slot_id not in layout.slots:
            return None
        ox, oy = self.container_origin(layout, recipe_book_open)
        sx, sy = layout.slots[slot_id]
        return ((ox + sx + SLOT_PX / 2) * self.gui_scale, (oy + sy + SLOT_PX / 2) * self.gui_scale)

    def widgets(self, screen: ScreenType, recipe_book_open: bool = False) -> dict[str, ScreenRect]:
        """Namespaced widget rectangles (window pixels) of a screen."""
        out: dict[str, ScreenRect] = {}
        s = self.gui_scale
        for wid, (dx, (num, den, off), w, h) in _MENU_WIDGETS.get(screen, {}).items():
            x = self.scaled_w // 2 + dx
            y = self.scaled_h * num // den + off
            out[wid] = ScreenRect(x=x * s, y=y * s, w=w * s, h=h * s)
        layout = LAYOUTS.get(screen)
        if layout is not None and layout.recipe_toggle is not None:
            ox, _ = self.container_origin(layout, recipe_book_open)
            dx, dy, w, h = layout.recipe_toggle
            out["inventory.recipe_book_toggle"] = ScreenRect(x=(ox + dx) * s, y=(self.scaled_h // 2 + dy) * s, w=w * s, h=h * s)
        return out

    def center_px(self) -> tuple[float, float]:
        return self.width / 2.0, self.height / 2.0


@dataclass(frozen=True)
class CursorPoint:
    tick: int
    x: float
    y: float


@dataclass(frozen=True)
class CursorPathModel:
    """Fitts' law timing plus a minimum-jerk trajectory (harness parameters, not game facts)."""

    fitts_a_s: float = 0.10
    fitts_b_s: float = 0.12
    min_ticks: int = 2
    max_ticks: int = 40
    curvature: float = 0.08  # peak sideways deviation as a fraction of the distance
    tick_s: float = 0.05

    def ticks_for(self, distance_px: float, target_px: float) -> int:
        target = max(1.0, target_px)
        t = self.fitts_a_s + self.fitts_b_s * math.log2(distance_px / target + 1.0)
        return max(self.min_ticks, min(self.max_ticks, math.ceil(t / self.tick_s)))

    def path(self, start: tuple[float, float], end: tuple[float, float], target_px: float, seed: int = 0) -> list[CursorPoint]:
        """One point per tick from ``start`` (tick 0) to ``end`` (last tick), deterministic in ``seed``."""
        dx, dy = end[0] - start[0], end[1] - start[1]
        dist = math.hypot(dx, dy)
        n = self.ticks_for(dist, target_px)
        rnd = random.Random(seed)
        bend = (rnd.random() * 2.0 - 1.0) * self.curvature * dist
        nx, ny = (-dy / dist, dx / dist) if dist > 0 else (0.0, 0.0)
        pts: list[CursorPoint] = []
        for k in range(n + 1):
            tau = k / n
            s = 10 * tau**3 - 15 * tau**4 + 6 * tau**5  # minimum-jerk position profile
            side = bend * math.sin(math.pi * s)
            pts.append(CursorPoint(k, start[0] + dx * s + nx * side, start[1] + dy * s + ny * side))
        return pts


@dataclass
class CursorState:
    """Where the teacher's cursor is; screens open with the cursor at the window centre."""

    geometry: GuiGeometry
    model: CursorPathModel = field(default_factory=CursorPathModel)
    position: tuple[float, float] | None = None
    screen: ScreenType | None = None
    seed: int = 0

    def on_screen(self, screen: ScreenType) -> None:
        if screen != self.screen:
            self.screen = screen
            self.position = self.geometry.center_px() if screen is not ScreenType.IN_GAME else None

    def plan(self, target: tuple[float, float], target_px: float) -> list[CursorPoint]:
        start = self.position if self.position is not None else self.geometry.center_px()
        self.seed += 1
        pts = self.model.path(start, target, target_px, seed=self.seed)
        self.position = target
        return pts
