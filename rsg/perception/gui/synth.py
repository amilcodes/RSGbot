"""Synthetic GUI screens drawn with the layouts the readers parse (tests, calibration self-checks).

Every renderer draws onto a BGR frame in place, following
:mod:`rsg.perception.gui.layouts` and the procedural sheets of
:class:`rsg.perception.hud.synth.SyntheticHudAssets`. Labels come from the language
table passed in (the invented :data:`~rsg.perception.hud.synth.SYNTHETIC_GUI_LANG` in
tests), so recognition is proven to go through the table and not through recalled
strings. No Mojang content is involved.
"""

from __future__ import annotations

from typing import Iterable, Mapping, Sequence

import numpy as np

from rsg.core.observation import ScreenType

from ..hud.icons import IconLibrary
from ..hud.synth import Stack, SyntheticHudAssets, normalise_stack, blit, draw_item, draw_stack_overlay, icon_for, sprite
from ..text.font import BitmapFont
from ..text.ink import scaled_size
from ..text.render import argb_to_rgba, draw_text, fill
from .layouts import GuiLayout, PanelStyle

GUI = GuiLayout()

SYNTHETIC_WORLD_LANG: dict[str, str] = {
    # INVENTED wording under the real 1.16.1 keys of the world list and create-world screens
    # (merge into the synthetic GUI table: ``{**lang, **SYNTHETIC_WORLD_LANG}``)
    "selectWorld.title": "Pick a World",
    "selectWorld.select": "Enter Chosen World",
    "selectWorld.create": "Make New World",
    "selectWorld.edit": "Modify",
    "selectWorld.delete": "Erase",
    "selectWorld.recreate": "Rebuild",
    "gui.cancel": "Back Out",
    "selectWorld.gameMode": "Play Style",
    "selectWorld.gameMode.survival": "Endure",
    "selectWorld.allowCommands": "Permit Commands:",
    "selectWorld.dataPacks": "Bundles",
    "selectWorld.gameRules": "World Laws",
    "selectWorld.moreWorldOptions": "Extra Settings...",
}


def gradient(pixels: np.ndarray, scale: int, top_argb: int, bottom_argb: int) -> None:
    """``fillGradient`` over the whole screen (in-game menu darkening, death tint)."""
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    r0, g0, b0, a0 = argb_to_rgba(top_argb)
    r1, g1, b1, a1 = argb_to_rgba(bottom_argb)
    for yy in range(sh):
        t = yy / max(1, sh - 1)
        rgb = (int(r0 + (r1 - r0) * t), int(g0 + (g1 - g0) * t), int(b0 + (b1 - b0) * t))
        fill(pixels, 0, yy, sw, yy + 1, rgb, a0 + (a1 - a0) * t, scale=scale)


def darken_world(pixels: np.ndarray, scale: int, gui: GuiLayout = GUI) -> None:
    gradient(pixels, scale, *gui.background_gradient)


def dirt_background(pixels: np.ndarray, scale: int, *, seed: int = 0, tile: int = 32) -> None:
    """The options background: a 16 x 16 texture stretched to ``tile`` GUI units, tinted to a quarter."""
    rng = np.random.default_rng(seed)
    tex = rng.integers(60, 200, size=(16, 16, 3)).astype(np.float32) * np.array([0.55, 0.75, 1.0], np.float32)  # BGR, brownish
    tex = (tex * 0.25).astype(np.uint8)
    k = tile // 16 * scale
    tile_px = np.kron(tex, np.ones((k, k, 1), np.uint8))
    h, w = pixels.shape[:2]
    reps_y, reps_x = -(-h // tile_px.shape[0]), -(-w // tile_px.shape[1])
    pixels[...] = np.tile(tile_px, (reps_y, reps_x, 1))[:h, :w]


def draw_panel(pixels: np.ndarray, x: int, y: int, w: int, h: int, scale: int, style: PanelStyle = GUI.style) -> None:
    fill(pixels, x + 1, y, x + w - 1, y + 1, style.border, scale=scale)
    fill(pixels, x + 1, y + h - 1, x + w - 1, y + h, style.border, scale=scale)
    fill(pixels, x, y + 1, x + 1, y + h - 1, style.border, scale=scale)
    fill(pixels, x + w - 1, y + 1, x + w, y + h - 1, style.border, scale=scale)
    fill(pixels, x + 1, y + 1, x + w - 1, y + h - 1, style.panel, scale=scale)
    fill(pixels, x + 1, y + 1, x + w - 2, y + 2, style.light, scale=scale)
    fill(pixels, x + 1, y + 1, x + 2, y + h - 2, style.light, scale=scale)
    fill(pixels, x + 2, y + h - 2, x + w - 1, y + h - 1, style.shadow, scale=scale)
    fill(pixels, x + w - 2, y + 2, x + w - 1, y + h - 1, style.shadow, scale=scale)


def draw_slot_frame(pixels: np.ndarray, x: int, y: int, scale: int, style: PanelStyle = GUI.style, *, big: bool = False) -> None:
    """Slot at item top-left (x, y): frame 18 x 18 (or 26 x 26 for result slots)."""
    n, off = (26, 5) if big else (18, 1)
    fx, fy = x - off, y - off
    fill(pixels, fx, fy, fx + n, fy + n, style.slot_bg, scale=scale)
    fill(pixels, fx, fy, fx + n - 1, fy + 1, style.slot_dark, scale=scale)
    fill(pixels, fx, fy, fx + 1, fy + n - 1, style.slot_dark, scale=scale)
    fill(pixels, fx + 1, fy + n - 1, fx + n, fy + n, style.slot_light, scale=scale)
    fill(pixels, fx + n - 1, fy + 1, fx + n, fy + n, style.slot_light, scale=scale)


def draw_button(pixels: np.ndarray, assets: SyntheticHudAssets, font: BitmapFont, x: int, y: int, w: int, label: str | None, scale: int, *, active: bool = True, hovered: bool = False) -> None:
    v = 46 if not active else (86 if hovered else 66)
    sheet = assets.texture("gui/widgets")
    assert sheet is not None
    left = sheet[v : v + 20, 0 : w // 2].astype(np.float32)
    right = sheet[v : v + 20, 200 - (w - w // 2) : 200].astype(np.float32)
    blit(pixels, left, x, y, scale)
    blit(pixels, right, x + w // 2, y, scale)
    if label:
        tw = font.text_width(label)
        draw_text(pixels, font, label, x + w // 2 - tw // 2, y + 6, scale=scale, rgb=(255, 255, 255) if active else (0xA0, 0xA0, 0xA0), shadow=True)


def centred_title(pixels: np.ndarray, font: BitmapFont, text: str, y: int, scale: int, *, rgb: tuple[int, int, int] = (255, 255, 255)) -> None:
    h, w = pixels.shape[:2]
    sw, _ = scaled_size(w, h, scale)
    draw_text(pixels, font, text, sw // 2 - font.text_width(text) // 2, y, scale=scale, rgb=rgb, shadow=True)


def option_label(lang: Mapping[str, str], name_key: str, value: str, kind: str = "generic") -> str:
    """``Name: value`` as the client formats option buttons (generic / percent / percent_add)."""
    name = lang[name_key]
    tmpl_key = {"generic": "options.generic_value", "percent": "options.percent_value", "percent_add": "options.percent_add_value"}[kind]
    tmpl = lang.get(tmpl_key)
    if tmpl is None:  # the 1.16.1 table has no value templates: the client appends ": " and the value
        return f"{name}: {value}" + ("%" if kind != "generic" else "")
    return tmpl.replace("%%", "\x00").replace("%s", name, 1).replace("%s", value, 1).replace("\x00", "%")


# -- menus ------------------------------------------------------------------------------------------------------------


def render_menu(
    pixels: np.ndarray,
    assets: SyntheticHudAssets,
    font: BitmapFont,
    lang: Mapping[str, str],
    menu_id: str,
    scale: int,
    *,
    gui: GuiLayout = GUI,
    labels: Mapping[str, str] | None = None,
    inactive: Iterable[str] = (),
    background: str = "world",
    list_options: Sequence[tuple[str, str]] = (),
    hovered: str | None = None,
    skip: Iterable[str] = (),
) -> None:
    """Draw a menu: background, title, fixed buttons (labels from ``lang`` or ``labels``), list rows.

    ``skip`` leaves out layout buttons the client does not add in this context (Difficulty
    without a world, Realms Notifications with one)."""
    menu = gui.menu(menu_id)
    assert menu is not None, menu_id
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    if background == "world":
        darken_world(pixels, scale, gui)
    elif background == "dirt":
        dirt_background(pixels, scale)
    if menu.title_key is not None and menu.title_y is not None:
        centred_title(pixels, font, lang[menu.title_key], menu.title_y, scale)
    labels = dict(labels or {})
    off = set(inactive)
    skipped = set(skip)
    for b in menu.buttons:
        if b.widget in skipped:
            continue
        x, y, bw, _ = gui.button_rect(b, sw, sh)
        label = labels.get(b.widget)
        if label is None and b.label_key is not None and not b.value_label:
            label = lang.get(b.label_key)
        draw_button(pixels, assets, font, x, y, bw, label, scale, active=b.widget not in off, hovered=b.widget == hovered)
    for i, (label, _) in enumerate(list_options):
        col = i % 2
        row = i // 2
        x = sw // 2 - 155 + 160 * col
        y = 32 + 4 + 25 * row
        draw_button(pixels, assets, font, x, y, 150, label, scale)


def render_pause_menu(pixels: np.ndarray, assets: SyntheticHudAssets, font: BitmapFont, lang: Mapping[str, str], scale: int, **kw: object) -> None:
    render_menu(pixels, assets, font, lang, "pause_menu", scale, **kw)  # type: ignore[arg-type]


def render_f3esc(pixels: np.ndarray, font: BitmapFont, lang: Mapping[str, str], scale: int, gui: GuiLayout = GUI) -> None:
    menu = gui.menu("pause_f3esc")
    assert menu is not None and menu.title_key and menu.title_y is not None
    centred_title(pixels, font, lang[menu.title_key], menu.title_y, scale)


def render_death(pixels: np.ndarray, assets: SyntheticHudAssets, font: BitmapFont, lang: Mapping[str, str], scale: int, message: str | None, *, buttons_active: bool = True, hovered: str | None = None, gui: GuiLayout = GUI) -> None:
    from ..overlay.synth import render_death_screen

    render_death_screen(pixels, font, scale, lang["deathScreen.title"], message)
    render_menu(pixels, assets, font, lang, "death", scale, gui=gui, background="none", inactive=() if buttons_active else ("death.respawn", "death.title_screen"), hovered=hovered)


def render_title_screen(pixels: np.ndarray, assets: SyntheticHudAssets, font: BitmapFont, lang: Mapping[str, str], scale: int, gui: GuiLayout = GUI, *, hovered: str | None = None) -> None:
    render_menu(pixels, assets, font, lang, "title", scale, gui=gui, background="none", hovered=hovered)


def draw_text_field(pixels: np.ndarray, x: int, y: int, w: int, h: int, scale: int, *, focused: bool = True) -> None:
    """A ``TextFieldWidget``: a one-unit frame (white when focused, 0xA0A0A0 otherwise), black inside."""
    edge = (255, 255, 255) if focused else (0xA0, 0xA0, 0xA0)
    fill(pixels, x - 1, y - 1, x + w + 1, y + h + 1, edge, scale=scale)
    fill(pixels, x, y, x + w, y + h, (0, 0, 0), scale=scale)


def render_select_world(pixels: np.ndarray, assets: SyntheticHudAssets, font: BitmapFont, lang: Mapping[str, str], scale: int, *, selected: bool = False, hovered: str | None = None, gui: GuiLayout = GUI) -> None:
    """The world list (``SelectWorldScreen``): dirt background, title, a focused search field, one
    world entry, and the six buttons (four of them inactive until a world is selected)."""
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    dirt_background(pixels, scale)
    fill(pixels, 0, 32, sw, sh - 64, (20, 16, 12), scale=scale)  # the darker list area
    draw_text_field(pixels, sw // 2 - 100, 22, 200, 20, scale)
    draw_text(pixels, font, "World 1", sw // 2 - 76, 36, scale=scale, rgb=(255, 255, 255), shadow=True)
    off = () if selected else ("select_world.play_selected", "select_world.edit", "select_world.delete", "select_world.recreate")
    render_menu(pixels, assets, font, lang, "select_world", scale, gui=gui, background="none", inactive=off, hovered=hovered)


def render_create_world(pixels: np.ndarray, assets: SyntheticHudAssets, font: BitmapFont, lang: Mapping[str, str], scale: int, *, cheats: bool = False, gui: GuiLayout = GUI) -> None:
    """``CreateWorldScreen`` (main page): title, the world-name field and the option buttons
    (``"Game Mode: Survival"``; ``"Allow Cheats: OFF"`` is the key's own text, which ends in a
    colon, plus the value)."""
    h, w = pixels.shape[:2]
    sw, _ = scaled_size(w, h, scale)
    dirt_background(pixels, scale)
    labels = {
        "create_world.game_mode": option_label(lang, "selectWorld.gameMode", lang["selectWorld.gameMode.survival"]),
        "create_world.difficulty": option_label(lang, "options.difficulty", lang["options.difficulty.normal"]),
        "create_world.allow_cheats": f"{lang['selectWorld.allowCommands']} {lang['options.on' if cheats else 'options.off']}",
    }
    draw_text_field(pixels, sw // 2 - 100, 60, 200, 20, scale, focused=True)
    render_menu(pixels, assets, font, lang, "create_world", scale, gui=gui, background="none", labels=labels)


def render_options(pixels: np.ndarray, assets: SyntheticHudAssets, font: BitmapFont, lang: Mapping[str, str], scale: int, *, fov: str, difficulty_key: str = "options.difficulty.easy", background: str = "world", realms_on: bool = True) -> None:
    """The options screen. ``background="world"``: opened in game (Difficulty + lock);
    ``"title"``: opened from the title screen with no world (Realms Notifications instead)."""
    labels = {"options.fov": option_label(lang, "options.fov", fov)}
    if background == "title":
        labels["options.realms_notifications"] = option_label(lang, "options.realmsNotifications", lang["options.on" if realms_on else "options.off"])
        skip: tuple[str, ...] = ("options.difficulty", "options.difficulty_lock")
        bg = "dirt"
    else:
        labels["options.difficulty"] = option_label(lang, "options.difficulty", lang[difficulty_key])
        skip = ("options.realms_notifications",)
        bg = background
    render_menu(pixels, assets, font, lang, "options", scale, labels=labels, background=bg, skip=skip)


def render_list_screen(pixels: np.ndarray, assets: SyntheticHudAssets, font: BitmapFont, lang: Mapping[str, str], menu_id: str, scale: int, options: Sequence[tuple[str, str, str]], *, background: str = "dirt", extra_labels: Mapping[str, str] | None = None) -> None:
    """Video / mouse / sound screens: ``options`` = (name key, value text, kind) rows in pairs."""
    rows = [(option_label(lang, k, v, kind), k) for k, v, kind in options]
    render_menu(pixels, assets, font, lang, menu_id, scale, background=background, list_options=rows, labels=extra_labels)


def render_controls(pixels: np.ndarray, assets: SyntheticHudAssets, font: BitmapFont, lang: Mapping[str, str], scale: int, *, auto_jump: bool) -> None:
    labels = {"controls.auto_jump": option_label(lang, "options.autoJump", lang["options.on" if auto_jump else "options.off"])}
    render_menu(pixels, assets, font, lang, "controls", scale, labels=labels, background="dirt")


def render_loading(pixels: np.ndarray, font: BitmapFont, scale: int, text: str | None = None, *, seed: int = 0) -> None:
    dirt_background(pixels, scale, seed=seed)
    if text:
        h, w = pixels.shape[:2]
        _, sh = scaled_size(w, h, scale)
        centred_title(pixels, font, text, sh // 2 - 50, scale)


def render_chat_screen(pixels: np.ndarray, scale: int, gui: GuiLayout = GUI) -> None:
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    fill(pixels, 2, sh - 14, sw - 2, sh - 2, (0, 0, 0), gui.chat_box_alpha, scale=scale)


def render_credits(pixels: np.ndarray, font: BitmapFont, scale: int, lines: Sequence[str], *, seed: int = 0) -> None:
    dirt_background(pixels, scale, seed=seed)
    h, w = pixels.shape[:2]
    sw, _ = scaled_size(w, h, scale)
    colours = [(0, 170, 170), (0, 170, 0)]
    for i, text in enumerate(lines):
        draw_text(pixels, font, text, sw // 2 - 128, 40 + 12 * i, scale=scale, rgb=colours[i % 2])


def render_advancements(pixels: np.ndarray, font: BitmapFont, lang: Mapping[str, str], scale: int, gui: GuiLayout = GUI) -> None:
    darken_world(pixels, scale, gui)
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    ww, wh = gui.advancements_window
    x, y = (sw - ww) // 2, (sh - wh) // 2
    draw_panel(pixels, x, y, ww, wh, scale)
    fill(pixels, x + 9, y + 18, x + ww - 9, y + wh - 9, (40, 30, 20), scale=scale)
    draw_text(pixels, font, lang["gui.advancements"], x + 8, y + 6, scale=scale, rgb=gui.style.title_rgb)


# -- containers ---------------------------------------------------------------------------------------------------


def render_container(
    pixels: np.ndarray,
    assets: SyntheticHudAssets,
    library: IconLibrary,
    font: BitmapFont,
    lang: Mapping[str, str],
    screen: ScreenType,
    scale: int,
    contents: Mapping[int, Stack] | None = None,
    *,
    gui: GuiLayout = GUI,
    recipes: Sequence[tuple[str, bool, bool]] | None = None,
    page: tuple[int, int] | None = None,
    effects: Sequence[tuple[str, str]] | None = None,
    hovered: int | None = None,
    cursor: tuple[Stack, tuple[int, int]] | None = None,
    tooltip: Sequence[str] | None = None,
    durability: Mapping[int, float] | None = None,
    empty_sprites: bool = True,
) -> tuple[int, int]:
    """Draw a container screen; returns the container's top-left (GUI units).

    ``recipes`` (item, craftable, multiple) opens the recipe book; ``effects`` (effect key,
    duration text) shifts the inventory as active effects do; ``cursor`` is (stack or None,
    mouse position in GUI units). Empty armour / offhand slots show their silhouette sprite
    (``SlotGeom.empty_sprite``) as the client draws it, unless ``empty_sprites`` is False.
    """
    layout = gui.container(screen)
    assert layout is not None
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    darken_world(pixels, scale, gui)
    origins = gui.container_origins(layout, sw, sh)
    if recipes is not None:
        ox, oy = origins["recipe_book"]
    elif effects:
        ox, oy = origins["effects"]
    else:
        ox, oy = origins["centred"]
    style = gui.style
    draw_panel(pixels, ox, oy, layout.bg_w, layout.bg_h, scale, style)
    if screen is ScreenType.INVENTORY:
        fill(pixels, ox + 26, oy + 8, ox + 77, oy + 78, (0, 0, 0), scale=scale)  # player model area
    for sl in layout.slots:
        draw_slot_frame(pixels, ox + sl.x, oy + sl.y, scale, style, big=sl.big)
        if empty_sprites and sl.empty_sprite is not None and normalise_stack((contents or {}).get(sl.id)) is None:
            tex = assets.texture(sl.empty_sprite)
            if tex is not None:
                blit(pixels, tex, ox + sl.x, oy + sl.y, scale)
    title = lang.get(layout.title_key)
    if title:
        tx = ox + (layout.title_x if layout.title_x is not None else (layout.bg_w - font.text_width(title)) // 2)
        draw_text(pixels, font, title, tx, oy + layout.title_y, scale=scale, rgb=style.title_rgb)
    if layout.inventory_label and lang.get("container.inventory"):
        draw_text(pixels, font, lang["container.inventory"], ox + 8, oy + layout.bg_h - 94, scale=scale, rgb=style.title_rgb)
    if layout.recipe_toggle is not None:
        dx, dy, tw, th = layout.recipe_toggle
        fill(pixels, ox + dx, sh // 2 + dy, ox + dx + tw, sh // 2 + dy + th, (90, 140, 60), scale=scale)
    durability = durability or {}
    for slot_id, stack in (contents or {}).items():
        s = normalise_stack(stack)
        sl = layout.slot(slot_id)
        if s is None or sl is None:
            continue
        x, y = ox + sl.x, oy + sl.y
        draw_item(pixels, icon_for(library, s[0], s[2]), x, y, scale)
        draw_stack_overlay(pixels, font, x, y, scale, s[1], durability.get(slot_id))
    if hovered is not None:
        sl = layout.slot(hovered)
        if sl is not None:
            fill(pixels, ox + sl.x, oy + sl.y, ox + sl.x + 16, oy + sl.y + 16, (255, 255, 255), gui.highlight_alpha, scale=scale)
    if recipes is not None:
        _render_recipe_book(pixels, assets, library, font, scale, recipes, page, gui)
    if effects:
        for i, (key, dur) in enumerate(effects):
            ex, ey = ox - 124, oy + i * 33
            draw_panel(pixels, ex, ey, 120, 32, scale, style)
            draw_text(pixels, font, lang[key], ex + 28, ey + 6, scale=scale, rgb=(255, 255, 255), shadow=True)
            draw_text(pixels, font, dur, ex + 28, ey + 16, scale=scale, rgb=(0x7F, 0x7F, 0x7F), shadow=True)
    if cursor is not None:
        stack, (mx, my) = cursor
        s = normalise_stack(stack)
        if s is not None:
            draw_item(pixels, icon_for(library, s[0], s[2]), mx - 8, my - 8, scale)
            draw_stack_overlay(pixels, font, mx - 8, my - 8, scale, s[1])
        if tooltip:
            tw = max(font.text_width(t) for t in tooltip)
            th = 8 + (len(tooltip) - 1) * 10 + (2 if len(tooltip) > 1 else 0)
            k, l = mx + 12, my - 12
            fill(pixels, k - 3, l - 4, k + tw + 3, l + th + 3, (0x10, 0x00, 0x10), 0xF0 / 255.0, scale=scale)
            for i, t in enumerate(tooltip):
                draw_text(pixels, font, t, k, l + (i * 10 + (2 if i else 0)), scale=scale, rgb=(255, 255, 255), shadow=True)
    return ox, oy


def _render_recipe_book(pixels: np.ndarray, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, scale: int, recipes: Sequence[tuple[str, bool, bool]], page: tuple[int, int] | None, gui: GuiLayout) -> None:
    rb = gui.recipe_book
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    bx, by = gui.recipe_book_origin(sw, sh)
    blit(pixels, sprite(assets, rb.panel), bx, by, scale)
    for k, (item, craftable, multiple) in enumerate(recipes[: rb.cols * rb.rows]):
        x = bx + rb.results_x + rb.pitch * (k % rb.cols)
        y = by + rb.results_y + rb.pitch * (k // rb.cols)
        ref = {(True, False): rb.frame_craftable, (False, False): rb.frame_uncraftable, (True, True): rb.frame_craftable_multi, (False, True): rb.frame_uncraftable_multi}[(craftable, multiple)]
        blit(pixels, sprite(assets, ref), x, y, scale)
        it = item if ":" in item else f"minecraft:{item}"
        if multiple:
            draw_item(pixels, icon_for(library, it), x + rb.icon_inset, y + rb.icon_inset, scale)
            draw_item(pixels, icon_for(library, it), x + rb.icon_inset - 1, y + rb.icon_inset - 1, scale)
        else:
            draw_item(pixels, icon_for(library, it), x + rb.icon_inset, y + rb.icon_inset, scale)
    if page is not None:
        text = f"{page[0]}/{page[1]}"
        cx, ty = rb.page_text
        draw_text(pixels, font, text, bx + cx - font.text_width(text) // 2, by + ty, scale=scale, rgb=(255, 255, 255))
        if page[0] < page[1]:
            dx, dy, _, _ = rb.next_page
            blit(pixels, sprite(assets, rb.next_sprite), bx + dx, by + dy, scale)
        if page[0] > 1:
            dx, dy, _, _ = rb.prev_page
            blit(pixels, sprite(assets, rb.prev_sprite), bx + dx, by + dy, scale)


__all__ = [
    "darken_world",
    "dirt_background",
    "draw_button",
    "draw_panel",
    "draw_slot_frame",
    "gradient",
    "option_label",
    "render_advancements",
    "render_chat_screen",
    "render_container",
    "render_controls",
    "render_credits",
    "render_death",
    "render_f3esc",
    "render_list_screen",
    "render_loading",
    "render_menu",
    "render_options",
    "render_pause_menu",
    "render_title_screen",
]
