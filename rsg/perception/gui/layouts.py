"""Screen geometry of the 1.16.1 client: container slot grids, recipe book, menu buttons.

All numbers are *screen layout* (GUI units), our reading of the 1.16.1 screen classes
(``PlayerScreenHandler`` / ``InventoryScreen``, ``CraftingScreenHandler``,
``AbstractFurnaceScreenHandler``, ``GenericContainerScreenHandler``, ``RecipeBookWidget``,
``GameMenuScreen``, ``DeathScreen``, ``OptionsScreen``, ``VideoOptionsScreen``,
``ControlsOptionsScreen``, ``MouseOptionsScreen``, ``SoundOptionsScreen``,
``TitleScreen``, ``AdvancementsScreen``, ``ChatScreen``). They are calibratable through
:class:`~rsg.perception.hud.calibration.HudGuiCalibration` and must be confirmed against
a real client (practice mod) before the readers are trusted at run time.

Container slot ids are the 1.16.1 **menu slot ids** the world model expects
(``rsg.worldmodel.SCREEN_PLAYER_SLOTS``):

* inventory: 0 result, 1-4 crafting grid, 5-8 armour (head..feet), 9-35 main, 36-44 hotbar, 45 offhand;
* small chest: 0-26 chest, 27-53 main, 54-62 hotbar; large chest: 0-53, 54-80, 81-89;
* crafting table: 0 result, 1-9 grid, 10-36 main, 37-45 hotbar;
* furnace: 0 input, 1 fuel, 2 output, 3-29 main, 30-38 hotbar.

Widget ids are namespaced (``pause_menu.save_and_quit``, ``death.respawn``,
``options.fov``, ``inventory.recipe_book_toggle``, ``recipe_book.recipe.<item>`` ...).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.observation import ScreenType

from ..hud.layout import RECIPE_BOOK, SpriteRef


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SlotGeom(_Model):
    id: int
    x: int  # item top-left relative to the container's top-left
    y: int
    big: bool = False  # 26 x 26 result frame instead of the 18 x 18 slot frame
    empty_sprite: str | None = None
    """Texture path (``item/empty_armor_slot_helmet``) the client draws in this slot while it is
    empty (``Slot.getBackgroundSprite``: armour and offhand slots); None for a plain slot."""


class ContainerLayout(_Model):
    screen: ScreenType
    bg_w: int
    bg_h: int
    slots: tuple[SlotGeom, ...]
    title_key: str
    title_x: int | None = 8  # None: centred over the background
    title_y: int = 6
    inventory_label: bool = True  # "Inventory" at (8, bg_h - 94)
    recipe_toggle: tuple[int, int, int, int] | None = None  # (dx from container x, dy from screen centre y, w, h)
    effects_shift: bool = False  # active effects push the inventory right
    signature: tuple[int, ...] = ()  # slot ids that only this layout has (classification)

    def slot(self, slot_id: int) -> SlotGeom | None:
        for s in self.slots:
            if s.id == slot_id:
                return s
        return None


def _grid(first: int, x0: int, y0: int, cols: int, rows: int) -> list[SlotGeom]:
    return [SlotGeom(id=first + r * cols + c, x=x0 + c * 18, y=y0 + r * 18) for r in range(rows) for c in range(cols)]


def _player(first: int, main_y: int, hotbar_y: int) -> list[SlotGeom]:
    return _grid(first, 8, main_y, 9, 3) + _grid(first + 27, 8, hotbar_y, 9, 1)


ARMOR_EMPTY_SPRITES: tuple[str, ...] = (
    "item/empty_armor_slot_helmet",
    "item/empty_armor_slot_chestplate",
    "item/empty_armor_slot_leggings",
    "item/empty_armor_slot_boots",
)
"""Silhouettes of the empty armour slots 5-8 (head..feet), ``PlayerScreenHandler.EMPTY_ARMOR_SLOT_TEXTURES``."""
OFFHAND_EMPTY_SPRITE = "item/empty_armor_slot_shield"
"""Silhouette of the empty offhand slot 45 (``PlayerScreenHandler.EMPTY_OFFHAND_ARMOR_SLOT``)."""


def inventory_layout() -> ContainerLayout:
    slots = [SlotGeom(id=0, x=154, y=28)] + _grid(1, 98, 18, 2, 2)
    slots += [SlotGeom(id=5 + i, x=8, y=8 + i * 18, empty_sprite=ARMOR_EMPTY_SPRITES[i]) for i in range(4)]
    slots += _player(9, 84, 142) + [SlotGeom(id=45, x=77, y=62, empty_sprite=OFFHAND_EMPTY_SPRITE)]
    return ContainerLayout(
        screen=ScreenType.INVENTORY, bg_w=176, bg_h=166, slots=tuple(slots), title_key="container.crafting", title_x=97,
        inventory_label=False, recipe_toggle=(104, -22, 20, 18), effects_shift=True, signature=(1, 2, 3, 4, 5, 6, 7, 8, 45),
    )


def crafting_layout() -> ContainerLayout:
    slots = [SlotGeom(id=0, x=124, y=35, big=True)] + _grid(1, 30, 17, 3, 3) + _player(10, 84, 142)
    return ContainerLayout(
        screen=ScreenType.CRAFTING_TABLE, bg_w=176, bg_h=166, slots=tuple(slots), title_key="container.crafting", title_x=29,
        recipe_toggle=(5, -49, 20, 18), signature=(0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    )


def furnace_layout() -> ContainerLayout:
    slots = [SlotGeom(id=0, x=56, y=17), SlotGeom(id=1, x=56, y=53), SlotGeom(id=2, x=116, y=35, big=True)] + _player(3, 84, 142)
    return ContainerLayout(
        screen=ScreenType.FURNACE, bg_w=176, bg_h=166, slots=tuple(slots), title_key="container.furnace", title_x=None,
        recipe_toggle=(20, -49, 20, 18), signature=(0, 1, 2),
    )


def chest_layout(rows: int) -> ContainerLayout:
    shift = (rows - 4) * 18
    slots = _grid(0, 8, 18, 9, rows) + _player(rows * 9, 103 + shift, 161 + shift)
    screen = ScreenType.CHEST_SMALL if rows == 3 else ScreenType.CHEST_LARGE
    key = "container.chest" if rows == 3 else "container.chestDouble"
    return ContainerLayout(screen=screen, bg_w=176, bg_h=114 + rows * 18, slots=tuple(slots), title_key=key, signature=tuple(range(rows * 9)))


def default_containers() -> tuple[ContainerLayout, ...]:
    return (inventory_layout(), crafting_layout(), furnace_layout(), chest_layout(3), chest_layout(6))


class PanelStyle(_Model):
    """Colours of the vanilla container backgrounds (flat panel with bevels, 18 x 18 slots)."""

    panel: tuple[int, int, int] = (198, 198, 198)
    light: tuple[int, int, int] = (255, 255, 255)
    shadow: tuple[int, int, int] = (85, 85, 85)
    border: tuple[int, int, int] = (0, 0, 0)
    slot_bg: tuple[int, int, int] = (139, 139, 139)
    slot_dark: tuple[int, int, int] = (55, 55, 55)  # top and left edge of a slot frame
    slot_light: tuple[int, int, int] = (255, 255, 255)  # bottom and right edge
    title_rgb: tuple[int, int, int] = (64, 64, 64)  # 0x404040, no shadow
    tolerance: int = 22


class RecipeBookLayout(_Model):
    width: int = 147
    height: int = 166
    left_offset: int = 86  # book x = (sw - width) / 2 - left_offset (wide mode)
    container_shift: int = 177  # container x = shift + (sw - bg_w - 200) / 2 when the book is open
    narrow_below: int = 379  # scaled widths below this show the book only
    results_x: int = 11
    results_y: int = 31
    pitch: int = 25
    cols: int = 5
    rows: int = 4
    button: int = 25
    icon_inset: int = 4
    next_page: tuple[int, int, int, int] = (93, 137, 12, 17)
    prev_page: tuple[int, int, int, int] = (38, 137, 12, 17)
    page_text: tuple[int, int] = (73, 141)  # centre x, top y
    tabs: tuple[int, int, int, int, int] = (-30, 3, 35, 27, 27)  # dx, dy, w, h, pitch
    max_tabs: int = 6
    filter_toggle: tuple[int, int, int, int] = (110, 12, 26, 16)
    search: tuple[int, int, int, int] = (25, 14, 80, 14)
    panel: SpriteRef = SpriteRef(sheet=RECIPE_BOOK, u=1, v=1, w=147, h=166)
    frame_craftable: SpriteRef = SpriteRef(sheet=RECIPE_BOOK, u=29, v=206, w=25, h=25)
    frame_uncraftable: SpriteRef = SpriteRef(sheet=RECIPE_BOOK, u=54, v=206, w=25, h=25)
    frame_craftable_multi: SpriteRef = SpriteRef(sheet=RECIPE_BOOK, u=29, v=231, w=25, h=25)
    frame_uncraftable_multi: SpriteRef = SpriteRef(sheet=RECIPE_BOOK, u=54, v=231, w=25, h=25)
    next_sprite: SpriteRef = SpriteRef(sheet=RECIPE_BOOK, u=1, v=208, w=12, h=17)
    prev_sprite: SpriteRef = SpriteRef(sheet=RECIPE_BOOK, u=1, v=226, w=12, h=17)


class MenuButton(_Model):
    """A fixed-position button: x = sw/2 + dx; y = sh * num / den + off (or sh - from_bottom)."""

    widget: str
    label_key: str | None  # language key of the label, or of the option name for "Name: value" labels
    dx: int
    num: int = 0
    den: int = 1
    off: int = 0
    from_bottom: int | None = None
    w: int = 200
    h: int = 20
    value_label: bool = False  # label is "<name>: <value>"


class MenuLayout(_Model):
    menu: str  # pause_menu, pause_f3esc, death, options, video_settings, controls, mouse_settings, sound, title, select_world, create_world
    screen: ScreenType
    title_key: str | None
    title_y: int | None
    buttons: tuple[MenuButton, ...] = ()
    list_widget: bool = False  # options listed in a scrolling ButtonListWidget, found by label


def _b(widget: str, key: str | None, dx: int, num: int, den: int, off: int, w: int = 200, *, value: bool = False) -> MenuButton:
    return MenuButton(widget=widget, label_key=key, dx=dx, num=num, den=den, off=off, w=w, value_label=value)


def default_menus() -> tuple[MenuLayout, ...]:
    return (
        MenuLayout(menu="pause_menu", screen=ScreenType.PAUSE_MENU, title_key="menu.game", title_y=40, buttons=(
            _b("pause_menu.back_to_game", "menu.returnToGame", -102, 1, 4, 8, 204),
            _b("pause_menu.advancements", "gui.advancements", -102, 1, 4, 32, 98),
            _b("pause_menu.statistics", "gui.stats", 4, 1, 4, 32, 98),
            _b("pause_menu.give_feedback", "menu.sendFeedback", -102, 1, 4, 56, 98),
            _b("pause_menu.report_bugs", "menu.reportBugs", 4, 1, 4, 56, 98),
            _b("pause_menu.options", "menu.options", -102, 1, 4, 80, 98),
            _b("pause_menu.open_to_lan", "menu.shareToLan", 4, 1, 4, 80, 98),
            _b("pause_menu.save_and_quit", "menu.returnToMenu", -102, 1, 4, 104, 204),
        )),
        MenuLayout(menu="pause_f3esc", screen=ScreenType.PAUSE_F3ESC, title_key="menu.paused", title_y=10),
        MenuLayout(menu="death", screen=ScreenType.DEATH, title_key="deathScreen.title", title_y=None, buttons=(
            _b("death.respawn", "deathScreen.respawn", -100, 1, 4, 72),
            _b("death.title_screen", "deathScreen.titleScreen", -100, 1, 4, 96),
        )),
        MenuLayout(menu="options", screen=ScreenType.OPTIONS, title_key="options.title", title_y=15, buttons=(
            _b("options.fov", "options.fov", -155, 1, 6, -12, 150, value=True),
            _b("options.difficulty", "options.difficulty", 5, 1, 6, -12, 130, value=True),
            MenuButton(widget="options.difficulty_lock", label_key=None, dx=135, num=1, den=6, off=-12, w=20),
            # no world loaded (opened from the title screen): OptionsScreen puts this toggle where
            # Difficulty and its lock are; it is 150 wide, so it never position-matches Difficulty
            _b("options.realms_notifications", "options.realmsNotifications", 5, 1, 6, -12, 150, value=True),
            _b("options.skin_customisation", "options.skinCustomisation", -155, 1, 6, 42, 150),
            _b("options.sounds", "options.sounds", 5, 1, 6, 42, 150),
            _b("options.video", "options.video", -155, 1, 6, 66, 150),
            _b("options.controls", "options.controls", 5, 1, 6, 66, 150),
            _b("options.language", "options.language", -155, 1, 6, 90, 150),
            _b("options.chat", "options.chat.title", 5, 1, 6, 90, 150),
            _b("options.resource_packs", "options.resourcepack", -155, 1, 6, 114, 150),
            _b("options.accessibility", "options.accessibility.title", 5, 1, 6, 114, 150),
            _b("options.done", "gui.done", -100, 1, 6, 168),
        )),
        MenuLayout(menu="video_settings", screen=ScreenType.VIDEO_SETTINGS, title_key="options.videoTitle", title_y=5, list_widget=True, buttons=(
            MenuButton(widget="video_settings.done", label_key="gui.done", dx=-100, from_bottom=27, w=200),
        )),
        MenuLayout(menu="controls", screen=ScreenType.UNKNOWN, title_key="controls.title", title_y=8, buttons=(
            _b("controls.mouse_settings", "options.mouse_settings", -155, 0, 1, 18, 150),
            _b("controls.auto_jump", "options.autoJump", 5, 0, 1, 18, 150, value=True),
            MenuButton(widget="controls.reset_keys", label_key="controls.resetAll", dx=-155, from_bottom=29, w=150),
            MenuButton(widget="controls.done", label_key="gui.done", dx=5, from_bottom=29, w=150),
        )),
        MenuLayout(menu="mouse_settings", screen=ScreenType.UNKNOWN, title_key="options.mouse_settings.title", title_y=5, list_widget=True, buttons=(
            MenuButton(widget="mouse_settings.done", label_key="gui.done", dx=-100, from_bottom=27, w=200),
        )),
        MenuLayout(menu="sound", screen=ScreenType.UNKNOWN, title_key="options.sounds.title", title_y=15, list_widget=True, buttons=(
            _b("sound.done", "gui.done", -100, 1, 6, 168),
        )),
        # AccessibilityOptionsScreen (1.16.1 yarn): no scrolling list; ten 150-wide option buttons in
        # two columns at (sw/2 - 155 + 160 * col, sh/6 + 24 * row) (Narrator, Subtitles, Text Background
        # Opacity, Text Background, Chat Opacity, Line Spacing, Chat Delay, Auto-Jump, Sneak, Sprint),
        # found by label (LIST_OPTION_WIDGETS), and a 200-wide Done at sh/6 + 144; title at y = 20.
        # Read from the screen class, not yet seen live
        MenuLayout(menu="accessibility", screen=ScreenType.UNKNOWN, title_key="options.accessibility.title", title_y=20, list_widget=True, buttons=(
            _b("accessibility.done", "gui.done", -100, 1, 6, 144),
        )),
        MenuLayout(menu="title", screen=ScreenType.TITLE, title_key=None, title_y=None, buttons=(
            _b("title.singleplayer", "menu.singleplayer", -100, 1, 4, 48),
            _b("title.multiplayer", "menu.multiplayer", -100, 1, 4, 72),
            _b("title.realms", "menu.online", -100, 1, 4, 96),
            _b("title.options", "menu.options", -100, 1, 4, 132, 98),
            _b("title.quit", "menu.quit", 2, 1, 4, 132, 98),
            MenuButton(widget="title.language", label_key=None, dx=-124, num=1, den=4, off=132, w=20),
            MenuButton(widget="title.accessibility", label_key=None, dx=104, num=1, den=4, off=132, w=20),
        )),
        # SelectWorldScreen (Singleplayer): no ScreenType of its own, so it classifies as UNKNOWN
        # with this finer menu id; confirmed on the live client (1708 x 960 at GUI scale 3)
        MenuLayout(menu="select_world", screen=ScreenType.UNKNOWN, title_key="selectWorld.title", title_y=8, buttons=(
            MenuButton(widget="select_world.play_selected", label_key="selectWorld.select", dx=-154, from_bottom=52, w=150),
            MenuButton(widget="select_world.create", label_key="selectWorld.create", dx=4, from_bottom=52, w=150),
            MenuButton(widget="select_world.edit", label_key="selectWorld.edit", dx=-154, from_bottom=28, w=72),
            MenuButton(widget="select_world.delete", label_key="selectWorld.delete", dx=-76, from_bottom=28, w=72),
            MenuButton(widget="select_world.recreate", label_key="selectWorld.recreate", dx=4, from_bottom=28, w=72),
            MenuButton(widget="select_world.cancel", label_key="gui.cancel", dx=82, from_bottom=28, w=72),
        )),
        # CreateWorldScreen (main page); UNKNOWN with this menu id. Buttons are identified by label
        # first; the positions are the 1.16.1 layout as read from the screen class (not yet seen live)
        MenuLayout(menu="create_world", screen=ScreenType.UNKNOWN, title_key="selectWorld.create", title_y=20, buttons=(
            MenuButton(widget="create_world.game_mode", label_key="selectWorld.gameMode", dx=-155, num=0, den=1, off=100, w=150, value_label=True),
            MenuButton(widget="create_world.difficulty", label_key="options.difficulty", dx=5, num=0, den=1, off=100, w=150, value_label=True),
            MenuButton(widget="create_world.allow_cheats", label_key="selectWorld.allowCommands", dx=-155, num=0, den=1, off=151, w=150, value_label=True),
            MenuButton(widget="create_world.data_packs", label_key="selectWorld.dataPacks", dx=5, num=0, den=1, off=151, w=150),
            MenuButton(widget="create_world.game_rules", label_key="selectWorld.gameRules", dx=-155, num=0, den=1, off=185, w=150),
            MenuButton(widget="create_world.more_options", label_key="selectWorld.moreWorldOptions", dx=5, num=0, den=1, off=185, w=150),
            MenuButton(widget="create_world.create", label_key="selectWorld.create", dx=-155, from_bottom=28, w=150),
            MenuButton(widget="create_world.cancel", label_key="gui.cancel", dx=5, from_bottom=28, w=150),
        )),
    )


LIST_OPTION_WIDGETS: dict[str, dict[str, str]] = {
    "video_settings": {
        "options.renderDistance": "video_settings.render_distance",
        "options.guiScale": "video_settings.gui_scale",
        "options.gamma": "video_settings.brightness",
        "options.entityDistanceScaling": "video_settings.entity_distance",
        "options.fullscreen": "video_settings.fullscreen",
        "options.attackIndicator": "video_settings.attack_indicator",
        "options.graphics": "video_settings.graphics",
        "options.framerateLimit": "video_settings.max_framerate",
        "options.vsync": "video_settings.vsync",
        "options.viewBobbing": "video_settings.view_bobbing",
        "options.ao": "video_settings.smooth_lighting",
        "options.renderClouds": "video_settings.clouds",
        "options.particles": "video_settings.particles",
        "options.mipmapLevels": "video_settings.mipmap_levels",
        "options.entityShadows": "video_settings.entity_shadows",
        # Distortion Effects / FOV Effects do not exist in 1.16.1 (added in 1.16.2; no lang keys in the
        # 1.16.1 jar): never found there, kept so a later client's labels stay nameable
        "options.screenEffectScale": "video_settings.distortion_effects",
        "options.fovEffectScale": "video_settings.fov_effects",
        "options.biomeBlendRadius": "video_settings.biome_blend",
        "options.fullscreen.resolution": "video_settings.fullscreen_resolution",
    },
    "mouse_settings": {
        "options.sensitivity": "mouse_settings.sensitivity",
        "options.invertMouse": "mouse_settings.invert_mouse",
        "options.rawMouseInput": "mouse_settings.raw_input",
        "options.discrete_mouse_scroll": "mouse_settings.discrete_scrolling",
        "options.mouseWheelSensitivity": "mouse_settings.wheel_sensitivity",
        "options.touchscreen": "mouse_settings.touchscreen",
    },
    "sound": {
        "options.showSubtitles": "sound.subtitles",
        "soundCategory.master": "sound.master_volume",
    },
    "accessibility": {
        "options.accessibility.text_background_opacity": "accessibility.text_background_opacity",
        "options.accessibility.text_background": "accessibility.text_background",
        "options.chat.opacity": "accessibility.chat_opacity",
        "options.chat.line_spacing": "accessibility.chat_line_spacing",
        "options.showSubtitles": "accessibility.subtitles",
        "options.autoJump": "accessibility.auto_jump",
    },
}
"""Option name keys -> widget ids for options found by label in list-style screens."""


class ButtonStyle(_Model):
    black_max: int = 10  # a button outline pixel (max channel)
    hover_min: int = 245  # an outline pixel of the hovered button strip (min channel; white in 1.16.1)
    min_width: int = 20
    height: int = 20
    label_dy: int = 6  # label top = button y + (20 - 8) / 2
    active_ink: int = 200  # white label (min channel)
    inactive_ink: int = 130  # 0xA0A0A0 label of a disabled button


class GuiLayout(_Model):
    containers: tuple[ContainerLayout, ...] = Field(default_factory=default_containers)
    style: PanelStyle = Field(default_factory=PanelStyle)
    recipe_book: RecipeBookLayout = Field(default_factory=RecipeBookLayout)
    menus: tuple[MenuLayout, ...] = Field(default_factory=default_menus)
    buttons: ButtonStyle = Field(default_factory=ButtonStyle)
    effects_shift: int = 160  # inventory x = shift + (sw - bg_w - 200) / 2 with active effects
    background_gradient: tuple[int, int] = (0xC0101010, 0xD0101010)  # in-game menu darkening (top, bottom)
    chat_box_alpha: float = 0x7F / 255.0
    advancements_window: tuple[int, int] = (252, 140)
    loading_tile: int = 32  # dirt background tile period (GUI units)
    loading_dark_max: float = 0.30  # brightness ceiling of the darkened dirt background
    death_tint_top: int = 0x60500000
    death_tint_bottom: int = 0xA0803030
    highlight_alpha: float = 0x80 / 255.0
    tooltip_bg: tuple[int, int, int] = (0x10, 0x00, 0x10)
    tooltip_alpha: float = 0xF0 / 255.0

    def container(self, screen: ScreenType) -> ContainerLayout | None:
        for c in self.containers:
            if c.screen is screen:
                return c
        return None

    def menu(self, menu: str) -> MenuLayout | None:
        for m in self.menus:
            if m.menu == menu:
                return m
        return None

    # -- geometry -----------------------------------------------------------------------------------------------
    def container_origins(self, layout: ContainerLayout, sw: int, sh: int) -> dict[str, tuple[int, int]]:
        """Candidate container top-lefts: centred, shifted by effects (inventory), shifted by the recipe book."""
        y = (sh - layout.bg_h) // 2
        out = {"centred": ((sw - layout.bg_w) // 2, y)}
        if layout.effects_shift:
            out["effects"] = (self.effects_shift + (sw - layout.bg_w - 200) // 2, y)
        if layout.recipe_toggle is not None and sw >= self.recipe_book.narrow_below:
            out["recipe_book"] = (self.recipe_book.container_shift + (sw - layout.bg_w - 200) // 2, y)
        return out

    def recipe_book_origin(self, sw: int, sh: int) -> tuple[int, int]:
        rb = self.recipe_book
        left = 0 if sw < rb.narrow_below else rb.left_offset
        return (sw - rb.width) // 2 - left, (sh - rb.height) // 2

    @staticmethod
    def button_rect(b: MenuButton, sw: int, sh: int) -> tuple[int, int, int, int]:
        y = (sh - b.from_bottom) if b.from_bottom is not None else (sh * b.num // b.den + b.off)
        return sw // 2 + b.dx, y, b.w, b.h
