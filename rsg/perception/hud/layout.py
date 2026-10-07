"""HUD geometry and sprite coordinates of the 1.16.1 client, as calibratable defaults.

Every number here is *screen layout*: where the client draws a HUD element and which
region of which GUI sprite sheet it uses. None of them is a gameplay fact (health
points, food values and similar come from ``FactBase`` or are read off the screen).
The defaults are our reading of the 1.16.1 client's ``InGameHud`` drawing code
(hotbar, status bars, experience bar, status-effect overlay, crosshair and attack
indicator) and of the vanilla sheet layouts (``gui/icons.png``, ``gui/widgets.png``,
``gui/container/inventory.png``). A per-machine :class:`HudGuiCalibration` record
(see :mod:`rsg.perception.hud.calibration`) can override any of them.

Units are GUI-scaled pixels ("GUI units"); ``sw`` / ``sh`` are the scaled window width
and height (``ceil(pixels / gui_scale)``).

Uncertain defaults, to be confirmed against a real client with the practice mod (see
docs/modules/perception_hud_gui.md): the hotbar selection sprite height (22 vs 24),
the air row offset, and which colour the heart-container interior has.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ICONS = "icons"
WIDGETS = "widgets"
INVENTORY = "container/inventory"
RECIPE_BOOK = "recipe_book"


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SpriteRef(_Model):
    """A rectangle of a GUI sprite sheet (``textures/gui/<sheet>.png``), in texels."""

    sheet: str
    u: int
    v: int
    w: int
    h: int


def _icon(u: int, v: int, w: int = 9, h: int = 9) -> SpriteRef:
    return SpriteRef(sheet=ICONS, u=u, v=v, w=w, h=h)


class HeartSprites(_Model):
    """Heart sprites on ``icons.png`` (row 0). Variants add 36 (poison) or 72 (wither) to ``u``."""

    container: SpriteRef = _icon(16, 0)
    container_blink: SpriteRef = _icon(25, 0)
    full: SpriteRef = _icon(52, 0)
    half: SpriteRef = _icon(61, 0)
    blink_full: SpriteRef = _icon(70, 0)
    blink_half: SpriteRef = _icon(79, 0)
    poison_offset: int = 36
    wither_offset: int = 72
    absorption_full: SpriteRef = _icon(160, 0)
    absorption_half: SpriteRef = _icon(169, 0)


class StatusSprites(_Model):
    """Armour, air, hunger and mount-heart sprites on ``icons.png``."""

    armor_empty: SpriteRef = _icon(16, 9)
    armor_half: SpriteRef = _icon(25, 9)
    armor_full: SpriteRef = _icon(34, 9)
    mount_container: SpriteRef = _icon(52, 9)
    mount_full: SpriteRef = _icon(88, 9)
    mount_half: SpriteRef = _icon(97, 9)
    air_full: SpriteRef = _icon(16, 18)
    air_popping: SpriteRef = _icon(25, 18)
    food_background: SpriteRef = _icon(16, 27)
    food_background_hunger: SpriteRef = _icon(133, 27)
    food_full: SpriteRef = _icon(52, 27)
    food_half: SpriteRef = _icon(61, 27)
    food_full_hunger: SpriteRef = _icon(88, 27)
    food_half_hunger: SpriteRef = _icon(97, 27)
    xp_background: SpriteRef = _icon(0, 64, 182, 5)
    xp_progress: SpriteRef = _icon(0, 69, 182, 5)
    crosshair: SpriteRef = _icon(0, 0, 15, 15)
    attack_background: SpriteRef = _icon(36, 94, 16, 4)
    attack_progress: SpriteRef = _icon(52, 94, 16, 4)
    attack_full: SpriteRef = _icon(68, 94, 16, 16)


class HotbarLayout(_Model):
    """``InGameHud.renderHotbar``: hotbar, selection frame, offhand slot, item positions."""

    sprite: SpriteRef = SpriteRef(sheet=WIDGETS, u=0, v=0, w=182, h=22)
    selection: SpriteRef = SpriteRef(sheet=WIDGETS, u=0, v=22, w=24, h=22)
    offhand_left: SpriteRef = SpriteRef(sheet=WIDGETS, u=24, v=22, w=29, h=24)
    offhand_right: SpriteRef = SpriteRef(sheet=WIDGETS, u=53, v=22, w=29, h=24)
    half_width: int = 91  # hotbar left = sw/2 - half_width
    bottom: int = 22  # hotbar top = sh - bottom
    slot_pitch: int = 20
    item_dx: int = 3  # item x = hotbar left + item_dx + n * slot_pitch
    item_bottom: int = 19  # item y = sh - item_bottom
    selection_dx: int = -1  # selection x = hotbar left + selection_dx + n * slot_pitch
    selection_bottom: int = 23  # selection y = sh - selection_bottom
    offhand_bottom: int = 23  # offhand frame y = sh - offhand_bottom
    offhand_left_dx: int = -29  # left frame x = hotbar left + offhand_left_dx
    offhand_left_item_dx: int = -26
    offhand_right_dx: int = 182  # right frame x = hotbar left + offhand_right_dx
    offhand_right_item_dx: int = 192
    offhand_side: Literal["left", "right"] = "left"  # main hand right (default) -> offhand drawn left
    slots: int = 9


class StatusBarLayout(_Model):
    """``InGameHud.renderStatusBars``: hearts, armour, hunger and air rows."""

    hearts_bottom: int = 39  # health row 0 top = sh - hearts_bottom ("o")
    half_width: int = 91  # hearts start at sw/2 - half_width, hunger ends at sw/2 + half_width
    icon_pitch: int = 8
    icon_size: int = 9
    icons_per_row: int = 10
    row_spacing_base: int = 10  # r = max(base - (rows - 2), min)
    row_spacing_min: int = 3
    max_heart_rows: int = 4
    armor_above: int = 10  # armour y = o - (rows - 1) * r - armor_above
    air_above: int = 10  # air y = o - air_above (no living mount)
    heart_dy: tuple[int, ...] = (0, -2, 1, -1)  # regeneration wave (-2), low-health shake (+1), jitter
    food_dy: tuple[int, ...] = (0, -1, 1)  # zero-saturation jitter


class XpLayout(_Model):
    """``InGameHud.renderExperienceBar``: bar at sh - 29, level text centred at sh - 35."""

    bar_bottom: int = 29
    bar_half_width: int = 91
    level_bottom: int = 35
    level_rgb: tuple[int, int, int] = (0x80, 0xFF, 0x20)
    level_tolerance: int = 40


class EffectLayout(_Model):
    """``InGameHud.renderStatusEffectOverlay``: 24x24 boxes at the top right, 25 apart."""

    box: SpriteRef = SpriteRef(sheet=INVENTORY, u=141, v=166, w=24, h=24)
    box_ambient: SpriteRef = SpriteRef(sheet=INVENTORY, u=165, v=166, w=24, h=24)
    pitch: int = 25
    beneficial_top: int = 1
    harmful_top: int = 27
    icon_inset: int = 3
    icon_size: int = 18
    max_per_row: int = 12
    # F3 right-column boxes are drawn over the effect icons when the debug screen is open
    f3_box_rgb: tuple[int, int, int] = (0x50, 0x50, 0x50)
    f3_box_alpha: float = 0x90 / 255.0
    f3_text_rgb: tuple[int, int, int] = (0xE0, 0xE0, 0xE0)
    fade_steps: tuple[float, ...] = (1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2)


class ToastLayout(_Model):
    """``ToastManager``: 160 x 32 toasts stacked from the top right, sliding in horizontally.

    Toasts (advancements, recipe unlocks, tutorial hints) are drawn over everything,
    including the status-effect boxes, so the effect reader must not read "no effects"
    while one is on screen.
    """

    sheet: str = "toasts"
    width: int = 160
    height: int = 32
    frames_v: tuple[int, ...] = (0, 32, 64, 96)  # advancement, recipe, system, tutorial backgrounds
    border: int = 4  # columns of the left border used to find a sliding toast
    slots_checked: int = 2  # toast rows that can cover the effect rows (y 0..64)


class CrosshairLayout(_Model):
    """Crosshair (15x15, centred) and the attack indicator below it (inverting blend)."""

    size: int = 15
    indicator_dx: int = -8  # x = sw/2 + dx
    indicator_dy: int = 9  # y = sh/2 - 7 + 16
    indicator_width: int = 16
    indicator_height: int = 4
    progress_divisor: int = 17  # drawn width = int(progress * 17)
    inversion_tolerance: float = 48.0  # median |out + scene - 255| for a verified inverted crosshair


class OverlayThresholds(_Model):
    """Colour statistics for the fire / lava / underwater screen overlays (heuristic, untested on a real client).

    ``validated`` gates publication: until a practice-mod validation run has confirmed the
    thresholds on real frames (and recorded the evidence in
    :attr:`~rsg.perception.hud.calibration.HudGuiCalibration.validated_refs`), the readers
    report ``on_fire`` / ``in_lava_overlay`` / ``underwater`` as unknown and never derive
    ``air`` from them. Clear sky, lava lakes and biome-tinted water defeat the raw colour
    statistics, so an unvalidated heuristic must not produce safety-relevant values.
    """

    validated: bool = False
    fire_fraction_on: float = 0.18  # bright flame pixels in the lower corners
    fire_fraction_off: float = 0.03
    lava_fraction_on: float = 0.85  # near-uniform orange fog over the scene
    lava_fraction_off: float = 0.35
    water_fraction_on: float = 0.70  # blue-dominant scene
    water_fraction_off: float = 0.25
    sky_value_min: int = 170  # HSV value of sky-like pixels (bright, moderately saturated blue)
    sky_saturation_max: int = 200
    murky_value_max: int = 64  # HSV value below which a pixel is "dark"
    murky_fraction: float = 0.6  # this fraction of dark pixels makes the view murky (no dry verdict)
    murky_value_std: float = 12.0  # or a nearly uniform view (fog)


class MatchTolerances(_Model):
    """Pixel tolerances for sprite and icon matching (per channel, 0-255)."""

    sprite: int = 28  # HUD sprites drawn 1:1 at integer scale
    item_flat: int = 30  # flat item icons (texel aligned)
    item_block: int = 56  # 3-D block icons compared per GUI unit (area templates; only without native pixels)
    item_block_native: int = 20  # 3-D block icons compared per screen pixel against the exact render
    background: int = 24  # slot / panel background
    accept_flat: float = 0.94  # fraction of agreeing pixels to accept a flat icon
    accept_block: float = 0.80
    accept_block_native: float = 0.92
    accept_empty: float = 0.97
    margin: float = 0.04  # best must beat the runner-up by this fraction
    min_opaque_pixels: int = 6  # item pixels left after masking the count (fewer: unknown)
    tight_residual: float = 10.0  # a flat icon fitting this tightly beats a merely consistent background
    sprite_accept: float = 0.9
    glint_rgb_max: tuple[int, int, int] = (72, 24, 168)  # upper bound of the additive enchantment glint (untested)
    empty_dark_margin: int = 24  # translucent slot pixels this close to the background's lower bound are "dark scene"
    empty_dark_fraction: float = 0.5  # ... and this fraction of them caps an EMPTY reading's confidence
    empty_dark_confidence: float = 0.5  # below the world model's slot floor: a dark unknown item could hide there


class HudLayout(_Model):
    hotbar: HotbarLayout = Field(default_factory=HotbarLayout)
    status: StatusBarLayout = Field(default_factory=StatusBarLayout)
    hearts: HeartSprites = Field(default_factory=HeartSprites)
    sprites: StatusSprites = Field(default_factory=StatusSprites)
    xp: XpLayout = Field(default_factory=XpLayout)
    effects: EffectLayout = Field(default_factory=EffectLayout)
    crosshair: CrosshairLayout = Field(default_factory=CrosshairLayout)
    toasts: ToastLayout = Field(default_factory=ToastLayout)
    overlays: OverlayThresholds = Field(default_factory=OverlayThresholds)
    tolerances: MatchTolerances = Field(default_factory=MatchTolerances)

    # -- derived geometry (GUI units) ------------------------------------------------------------------------
    def hotbar_left(self, sw: int) -> int:
        return sw // 2 - self.hotbar.half_width

    def hotbar_top(self, sh: int) -> int:
        return sh - self.hotbar.bottom

    def hotbar_item(self, sw: int, sh: int, slot: int) -> tuple[int, int]:
        hb = self.hotbar
        return self.hotbar_left(sw) + hb.item_dx + slot * hb.slot_pitch, sh - hb.item_bottom

    def selection_origin(self, sw: int, sh: int, slot: int) -> tuple[int, int]:
        hb = self.hotbar
        return self.hotbar_left(sw) + hb.selection_dx + slot * hb.slot_pitch, sh - hb.selection_bottom

    def offhand_frame(self, sw: int, sh: int) -> tuple[SpriteRef, int, int]:
        hb = self.hotbar
        left = self.hotbar_left(sw)
        if hb.offhand_side == "left":
            return hb.offhand_left, left + hb.offhand_left_dx, sh - hb.offhand_bottom
        return hb.offhand_right, left + hb.offhand_right_dx, sh - hb.offhand_bottom

    def offhand_item(self, sw: int, sh: int) -> tuple[int, int]:
        hb = self.hotbar
        dx = hb.offhand_left_item_dx if hb.offhand_side == "left" else hb.offhand_right_item_dx
        return self.hotbar_left(sw) + dx, sh - hb.item_bottom

    def health_origin(self, sw: int, sh: int) -> tuple[int, int]:
        """(m, o): left x of the heart rows and the y of row 0."""
        st = self.status
        return sw // 2 - st.half_width, sh - st.hearts_bottom

    def row_spacing(self, rows: int) -> int:
        st = self.status
        return max(st.row_spacing_base - (rows - 2), st.row_spacing_min)

    def heart_pos(self, sw: int, sh: int, index: int, rows: int) -> tuple[int, int]:
        st = self.status
        m, o = self.health_origin(sw, sh)
        row = index // st.icons_per_row
        return m + (index % st.icons_per_row) * st.icon_pitch, o - row * self.row_spacing(rows)

    def armor_pos(self, sw: int, sh: int, index: int, rows: int) -> tuple[int, int]:
        st = self.status
        m, o = self.health_origin(sw, sh)
        return m + index * st.icon_pitch, o - (rows - 1) * self.row_spacing(rows) - st.armor_above

    def food_pos(self, sw: int, sh: int, index: int) -> tuple[int, int]:
        st = self.status
        n = sw // 2 + st.half_width
        _, o = self.health_origin(sw, sh)
        return n - index * st.icon_pitch - st.icon_size, o

    def air_pos(self, sw: int, sh: int, index: int) -> tuple[int, int]:
        st = self.status
        n = sw // 2 + st.half_width
        _, o = self.health_origin(sw, sh)
        return n - index * st.icon_pitch - st.icon_size, o - st.air_above

    def xp_bar_origin(self, sw: int, sh: int) -> tuple[int, int]:
        return sw // 2 - self.xp.bar_half_width, sh - self.xp.bar_bottom

    def effect_box(self, sw: int, k: int, harmful: bool) -> tuple[int, int]:
        """Top-left of the k-th (0-based) effect box of a row, counted from the right."""
        ef = self.effects
        return sw - ef.pitch * (k + 1), ef.harmful_top if harmful else ef.beneficial_top

    def crosshair_origin(self, sw: int, sh: int) -> tuple[int, int]:
        c = self.crosshair.size
        return (sw - c) // 2, (sh - c) // 2

    def indicator_origin(self, sw: int, sh: int) -> tuple[int, int]:
        cr = self.crosshair
        return sw // 2 + cr.indicator_dx, sh // 2 + cr.indicator_dy
