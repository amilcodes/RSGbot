# M04 perception_hud_gui: implementation notes

Owner paths: `rsg/perception/hud/`, `rsg/perception/gui/`, `tests/perception_hud_gui/`.

Tests: `.venv/bin/pytest tests/perception_hud_gui -q` (272 tests, about 25 s; the opt-in real-jar tests are skipped without `RSG__PATHS__CLIENT_JAR_PATH`). `test_block_icons.py` holds the 3-D block icon and count regressions of the 2026-10-06 live bring-up, plus opt-in jar tests that render every route item from the user's jar at test time. `test_live_regressions.py` holds the regressions from the live bring-ups. `test_fail_closed.py` holds the regressions from the review round (see "Review round 2" at the end). Everything is synthetic. `rsg.perception.hud.synth.SyntheticHudAssets` generates every sheet the readers use procedurally, at the vanilla sheet coordinates: `gui/icons`, `gui/widgets`, `gui/container/inventory`, `gui/recipe_book` and `gui/toasts`. It also generates item and block textures, item and block models, and status-effect icons. The language table (`SYNTHETIC_GUI_LANG`) is invented wording under real key names. No Mojang pixel or string is in the repository.

## Public API

| Need | Use |
|---|---|
| HUD + SCREEN sources for a PixelBody / HybridBody | `rsg.perception.hud:hud_gui_sources_from_settings(settings, *, facts=None, machine_id=None, calibration=None)` returns `[HudSource, ScreenSource]`. This is the entry point M08 asked for. It raises `NotConfigured` until `paths.client_jar_path` is set. |
| Sources over an existing context | `rsg.perception.hud.factory.build_hud_gui_sources(ctx)`. Build the context with `hud_gui_context_from_settings(settings, ...)`. |
| Shared state | `HudGuiContext(font, textures, lexicon=, calibration=, hud_gui=, library=, facts=, profile=)`. It wraps M03's `OverlayContext` for the font, the language table and the capture geometry. |
| HUD | `HudReader(ctx).read(frame) -> HudParse` (all evidence), then `.to_state() -> HudState`. `HudSource`: channel HUD, provenance `PIXEL_HUD`, source_id `perception.hud`. |
| Screens | `ScreenReader(ctx).read(frame) -> ScreenParse` (classification, container read, recipe book, widgets, `.buttons`), then `.to_state() -> ScreenState`. `ScreenSource`: channel SCREEN, provenance `PIXEL_GUI`, source_id `perception.gui.screen`. For a captured frame outside a body (live tools) use `ScreenClassifier(ctx).classify_frame(frame) -> (Classification, FrameGeometry)`, the same entry point `ScreenReader` uses; `ScreenClassifier.classify(geometry)` classifies at one given scale. Every classification carries `frame_buttons`: every button found (`FrameButton`: `rect` in frame pixels, `label`, `active`, `hovered`, `widget` when identified, `by_label`), inactive and unidentified ones included. |
| Widget ids for InputPolicy | `rsg.perception.gui.known_widgets(layout=None, recipe_items=())` is the **clickable allowlist** (container slots, `screen.neutral`, recipe book, `CLICKABLE_MENU_WIDGETS` = settings-walk navigation/Done + `pause_menu.back_to_game`, `death.respawn`, `title.singleplayer`, `options.fov`, and the ruleset-denied ids, which the policy refuses first). `readable_widgets(...)` is every id the module can name (option buttons included); readable never means clickable. `denied_known_widgets()` returns the readable ids the ruleset refuses. `recipe_widget(item)` returns `recipe_book.recipe.<bare item>`, the same prefix as `rsg.knowledge.goal_graph.RECIPE_BOOK_WIDGET_PREFIX`. |
| Settings verification (M07, before world load) | `settings_plan("title" or "pause_menu")` gives the click/read steps (navigation and Done buttons only). `SettingsChecker(ctx).read(frame) -> SettingsScreenRead`, then `.verify(reads, profile) -> SettingsVerification` with `.ok`, `.mismatches`, `.unread`, `.undeclared` and `.summary()`. `CheckStatus`: MATCH, MISMATCH, UNREAD, NOT_CHECKABLE, UNDECLARED (fails `.ok`). |
| Calibration | `HudGuiCalibrationStore(root, machine_id).load(profile)` / `.save(record)` / `.save_icons(profile, library)` / `.load_icons(...)`. `HudGuiCalibration(hud=HudLayout, gui=GuiLayout, block_projection=...)`. `capture_icon(library, pixels, x, y, scale, item, background, counts=..., native=True)` measures a template from a frame whose slot content is known from the practice mod (kept per GUI unit and, at the capture's GUI scale, per screen pixel; persisted in the `.icons.npz`). `fit_block_projection(library, [BlockSample(pixels, x, y, scale, item)], counts=...)` fits the block face factors (`BlockProjection.shade_top/left/right`) from slots of known block items and re-renders the library (`IconLibrary.reproject`). |
| Potion variants | `rsg.perception.gui.potion_variant_from_tooltip(lines, lexicon, facts, family="fire_resistance")` resolves 3:00 vs 8:00 from the tooltip's `potion.withDuration` line against `potion.<variant>.duration_ticks` facts; None when anything is missing. `ContainerReader` applies it to the hovered slot when it is readable. `hud.icons.POTION_FAMILIES`, `variant_family`, `glint_capable`. |
| Doctor | `rsg.perception.hud.factory.availability(settings) -> HealthReport`: NOT_CONFIGURED without a jar, UNAVAILABLE for a broken jar, UNTESTED otherwise. |
| Test / tool helpers | `hud.synth`: `SyntheticHudAssets`, `HudScene` (now with `glint={slot: phase}`), `render_hud`, `render_toast`, `glint_layer`, `render_f3_boxes`, `make_library`, `write_synthetic_jar`. `gui.synth`: `render_container`, `render_menu` (with `skip=`), `render_pause_menu`, `render_death`, `render_options` (`background="title"` draws the no-world variant with Realms Notifications), `render_list_screen`, `render_controls`, `render_loading`, `render_title_screen` (with `hovered=`), `render_select_world`, `render_create_world`, `draw_text_field`, `SYNTHETIC_WORLD_LANG` (invented world-screen wording to merge into the synthetic table), `render_chat_screen`, `render_credits`, `render_advancements`, `render_f3esc`. |

## How it works

* **Sampling.** HUD and GUI elements sit on integer GUI coordinates, so the readers sample the centre pixel of every `scale x scale` block. 3-D block icons are rasterised at screen resolution, so they are compared per screen pixel (`sprites.sample_native`) against an exact render at the frame's GUI scale; captured templates are area-averaged (and, at the capture's own scale, compared per pixel too).
* **Interval matching** (`hud.sprites.Interval`). A hypothesis is a per-pixel range of values, not a single colour.
  * An opaque texel is exact. An unknown scene behind a transparent texel is `[0, 255]`.
  * A layer of colour `c` and alpha `a` maps `[lo, hi]` to `[lo(1-a)+ca, hi(1-a)+ca]`.
  * A pixel agrees when it falls inside the range, widened by a tolerance. Only *constrained* pixels count: those whose range is narrower than half the scale.
  * One rule therefore covers four cases: opaque panels; the translucent hotbar (the world shows through its slots); sprites with transparent texels; and the white hover highlight, which is undone on the observation.
* **Item icons** (`hud.icons`). The item model in the jar decides the template.
  * Flat icons (`item/generated`, `item/handheld`) composite their layers exactly. Potions tint `layer0` with the potion colour.
  * Block models (`hud.blocks`) are rendered exactly as `ItemRenderer.renderGuiItemModel` draws them: the model's elements and face textures from the jar (default UVs, explicit `uv` / `rotation`), its `display.gui` transform (`block/block`: rotation `[30, 225, 0]` as `Rx Ry Rz`, scale 0.625), the GUI `scale(1, -1, 1)` flip, orthographic projection, nearest texel sampling (atlas filter off), pixel-centre rasterisation, depth test. Visible faces: `up`, `east` (screen left), `north` (screen right; a furnace's front is on the right). Face colour = texel x GUI light factor x 0.99 (the full-light lightmap entry). The light factor is the client's fixed-function lighting (`setupGui3DDiffuseLighting`: lights `(0.2, 1, -0.7)` and `(-0.2, 1, 0.7)` under `Ry(62) Rx(185.5) diag(1,-1,1) Ry(-22.5) Rx(135)`, ambient 0.4, diffuse 0.6): top 0.928, left 0.696, right 0.400. Measured on the live client (oak planks, GUI scale 3, 2026-10-06): 0.912 / 0.687 / 0.397 against the predicted 0.919 / 0.689 / 0.396, mean absolute pixel error 0.5. Matching is per screen pixel (`MatchTolerances.item_block_native` = 20, `accept_block_native` = 0.92) with no confidence cap. Without native pixels (a caller with only 16 x 16 samples) the 16 x 16 area average of the render at `BlockProjection.supersample` is used with the old loose tolerance and the 0.85 cap (`IconMatch.approximate`).
  * Leaders within `margin` of the top score are ranked by their tight fit; two leaders that share most pixels (stone vs wooden pickaxe: same handle) are separated on the pixels where their colours differ (the glint interval is dropped when the leader fits its plain colours). A tightly fitting template that is not flat (less than 80 % of its pixels within `tight_residual` of its median) is decisive even when every pixel is also consistent with a translucent empty slot (coal over the dark hotbar).
  * `builtin/entity` items (beds, shields, chests) are recognised only from captured templates.
  * Decision rule (`IconMatcher.match`):
    1. Score every template as an interval drawn over the slot background.
    2. Refine the top five candidates by how tightly they fit their *own* opaque pixels.
    3. Accept an item only when (a) it clears the acceptance score, (b) it is separated from the runner-up, and (c) its own pixels contradict "empty", or it fits pixel-tight with real texture. Condition (c) is what separates a dark item from a dark scene seen through the translucent hotbar.
    4. Report empty only when the background explains the slot.
    5. Everything else is UNKNOWN.
* **Stack counts** (`hud.counts.CountReader`). Each candidate is verified right to left against the exact white-ink and shadow-grey pattern of the font's own digit glyphs. Where the hover highlight covers the item area, the shadow is lighter.
  * A count is reported only on a full pattern match. Two equal-length readings mean ambiguity, which gives UNKNOWN, unless one reading's ink covers every other's (the jar font's "3" is a stroke subset of its "8", "13" of "18": every count with an 8 used to read UNKNOWN with the real font).
  * White ink with a shadow-grey neighbour left of the string is a suspected damaged leading digit, unless the recognised icon predicts every one of those pixels (arrow fletching, string over the dark hotbar). `CountRead.candidate` / `residue` carry the evidence; `SlotReader` confirms it.
  * Counts are reported independently of the icon: `SlotAnalysis.count_value`, `HudParse.hotbar_counts()` (every slot), `HudParse.unrecognised_counts()` and, in `HudSource`'s detail, `counts on unrecognised icons: slot 0 x32` (`HudState.hotbar` cannot carry a count on an UNKNOWN slot; core change request below).
  * "Count 1" is accepted only when the icon also explains the count area. Damaged digits therefore never become 1.
* **Slots** (`hud.slots.SlotReader`). Reading order: count, durability bar (black strip plus a coloured prefix; the hue gives the remaining fraction), icon with count and bar masked, hover hypotheses.
  * A fast path handles plain backgrounds, which covers most container slots.
  * Results are cached by slot appearance, so steady screens cost one hash per slot.
* **Hearts** (`hud.bars`). Every legal sprite stack per slot is a composite hypothesis: container (normal or blink), optional previous-health blink overlay, optional full or half top, in the normal, poison or wither variant, plus absorption.
  * Each slot searches the client's vertical offsets: regeneration wave −2, low-health shake +1, hunger jitter ±1.
  * Rows are found from the client's row-spacing rule and validated against the fill order. Absorption takes the highest indices, and the first heart drawn is half when absorption is odd.
  * The first row must be complete: a gap means occlusion, not missing health.
  * Upper rows must show heart tops, because a dark scene can imitate a bare container.
  * Hunger, armour, air and mount hearts use the same machinery.
* **Indicators** (`hud.indicators`).
  * Hotbar: the frame must fit, including both ends, since the slot pattern repeats every pitch. The selection is the frame position that fits best by a margin.
  * Offhand: the frame is drawn only for a non-empty offhand, so an absent frame next to a verified hotbar reads EMPTY.
  * Experience level: a green number, centred groups only, font rows 0-6. Row 7 lies on the bar, whose fill may share the colour.
  * Status effects: boxes and icons with fade-alpha estimation, robust to F3 boxes and text drawn over them.
  * Attack indicator: the client's inverting blend is modelled, with the progress strip drawn over the background strip. The scene is estimated from the rows around the strip.
  * Status effects need the area to be visible: a toast (found from the `gui/toasts` frame borders at any slide position, rows 0 and 1) makes `effects` unknown, and so does a texture source without toast sprites.
  * Fire, lava and underwater overlays: colour statistics (sky-like blue excluded, both view halves required, lava-surface guard for fire). The flags are published only when `OverlayThresholds.validated` is set by a practice-mod calibration; otherwise they are None and only the fractions are recorded.
  * Armour row: read through the newest chat line's translucent background (each stack blended with black at the opacity measured across the chat band's bottom edge); slots whose fill a scene could imitate make the row unknown.
* **Screens** (`gui.classifier`). Evidence is checked in a fixed order, strongest first:
  1. death title (M03 reader);
  2. menu titles, read centred above the F3 text grey;
  3. container panels: every layout at every origin (centred, effects-shifted, recipe-book-shifted), scored on slot frames, signature slots and panel colour;
  4. menus by their labelled buttons: the menu whose buttons are identified by label the most (at least two, no tie): the title screen (no title text), the world list, create world, a death screen whose title is unreadable;
  5. menu geometry, when there is no language table;
  6. the advancements window;
  7. the chat input box (a half-black edge ratio);
  8. the tiled dirt background (loading);
  9. the credits colour lines;
  10. a verified hotbar (in game);
  11. UNKNOWN.
* **Widgets** (`gui.widgets`). Buttons are found by their outline: black, or white for the button under the mouse (the 1.16.1 hovered strip, `widgets.png` v = 86; `ButtonRead.hovered`). A white frame with a black inside is a text field (the world list's search box), not a button. Abutting buttons (Difficulty and its lock) are split.
  * Labels are read centred. White means active and `0xA0A0A0` means inactive.
  * Buttons are identified by language key, including `Name: value` option labels through `options.generic_value`, `percent_value` and `percent_add_value`. Failing that, they are identified by the fixed position on the screen.
  * A dangerous button whose label is unreadable is still *named*, so `InputPolicy` can refuse it.

## Guarantees ("unknown, never a wrong value")

Measured with the scripts behind the tests:

* **HUD.** 480 random HUD frames: 60 scenes x scales 2 and 3 x noise, gradient, dark and bright backgrounds, covering 4,320 hotbar slots, hearts, hunger, armour, air, XP, selection, effects and attack.
  * 0 wrong values.
  * Unknowns: the attack indicator on mid-grey or per-pixel-noise scenes (no evidence there), and the XP level on per-pixel-noise scenes.
* **Containers.** 1,200 container frames (5 layouts x 2 scales x 3 backgrounds, about 45 % of slots filled, some with the recipe book open), 68,160 slot reads: 0 misclassified screens, 0 wrong slots, 0 unknown slots.
* **No false screens.** 640 frames of bare scenes and HUD-only scenes: no false screen classification (UNKNOWN and IN_GAME respectively).

## Measured throughput

Apple silicon, Python 3.14, 1280x720, median:

| Reader | Scale 2 | Scale 3 |
|---|---|---|
| HUD, busy | 7 ms | 7 ms |
| Screen: in game | 9 ms | 6 ms |
| Screen: pause menu | 3-4 ms | 2-3 ms |
| Screen: large chest, steady frame | 8 ms | 7 ms |
| Screen: inventory + recipe book, steady | 11 ms | 8 ms |

A large chest seen for the first time costs about 60 ms, because every distinct slot appearance is matched once. The tests assert generous bounds: 60 ms for the HUD and 100 ms for screens.

## Deviations and decisions

* **Screens without a `ScreenType`.** Controls, Mouse Settings, Music & Sounds, the world list (`select_world`) and Create New World (`create_world`) have no `ScreenType`.
  * They read as `ScreenType.UNKNOWN`. `ScreenState.title` carries `GameText(source="lang:controls.title")`, and the ScreenSource reading's `detail` is `menu=<id>`.
  * The finer menu id is `ScreenParse.menu`.
  * See core change request 2.
* **Widget rectangles are in frame pixels**, including the calibrated capture origin, so the actuator can click them directly. Besides menu buttons, container screens publish:
  * `slot.<menu slot id>` for every slot;
  * `screen.neutral`, a blank panel spot for parking the cursor before a clean read;
  * `inventory.recipe_book_toggle`, under the same id on the inventory, crafting table and furnace;
  * the recipe-book controls (`recipe_book.recipe.<item>`, `next_page` and `prev_page` when drawn, `tab.<i>`, `filter_craftable`, `search`).
* **Inactive buttons are not published** (`ScreenState.widgets` lists clickable things). This covers the death screen's first second and Open to LAN when unavailable. They stay in `ScreenParse.identified` with `button.active=False`.
* **Cursor stack.** The pixel body must record the mouse position as `Frame.meta["cursor_px"] = (x, y)` in frame pixels (`rsg.perception.gui.CURSOR_META_KEY`).
  * Without it, `ScreenState.cursor` is None (unread), and hover is resolved per slot by trying both hypotheses.
  * Evidence for an empty cursor: the static panel shows through; or the hovered slot reads cleanly with its highlight; or a tooltip is shown (the client shows tooltips only with an empty cursor).
  * Slots under a held stack or a tooltip are UNKNOWN. Tooltip lines are kept as `GameText(source="tooltip")`, which is data and never instructions.
* **Effects.** On the HUD the effects carry no duration or amplifier, because the HUD does not show them. The inventory screen does show them: when effects shift the inventory, `ContainerRead.effects` holds `EffectReading(effect, remaining_s from "m:ss", amplifier)`. `ScreenState` has no field for these (see change request 3).
* **`HudState.air`.**
  * Full bubbles when the bar is drawn. A popping bubble counts as not full (`HudParse.air.flags["popping"]`).
  * A hidden bubble row means either full air out of water or exactly 0 air while drowning (the 1.16.1 client draws nothing at 0). It reads 0 or 10 **only** with validated overlay thresholds: 0 when the validated underwater test says so; 10 when the view is *clearly dry* (almost no water blue in either half and not murky: mostly dark or nearly uniform views, such as swamp olive fog or deep water, never count as dry). Otherwise None.
* **`HudState.armor`.** 0 is a positive claim (the client hides the row at 0): it needs a fully read health bar (so the heart-row count is verified) and a *clear* chat band (no darkening across the newest chat line's bottom edge, measured on the free columns left of the status rows). Under a chat line, over a scene too dark or noisy to measure, or with a scene that could imitate the icon fill, the value is None. A drawn row is read through the chat background.
* **`HudState.effects`.** `()` ("none active") only when the effect area is verified unobstructed (no toast); None under a toast.
* **`HudState.on_fire` / `in_lava_overlay` / `underwater`.** None until the overlay thresholds are validated.
* **`HudState.mounted`.** True when a living mount's hearts replace the food row, or when the `mount.onboard` action-bar message is visible. Otherwise it is None, never False: a boat changes nothing on the HUD.
* **`HudState.attack_cooldown` is None while F3 is open.** The client replaces the crosshair and the indicator with the debug axes, and the runner profile keeps F3 open, so this field is usually None in runs. 1.0 means a verified crosshair with no indicator, i.e. charged.
* **Potions and glint.** Potions with effects (and enchanted gear) are drawn with the additive enchantment glint; glint-capable templates match an interval `[colour, colour + MatchTolerances.glint_rgb_max]` per opaque texel, which also covers the unglinted rendering. The icon shows the liquid colour, not the duration: a fire-resistance read names the family representative `variant="fire_resistance"` with `IconMatch.family = ("fire_resistance", "long_fire_resistance")` and confidence capped at `AMBIGUOUS_VARIANT_CONFIDENCE` = 0.5 (below M06's 0.6 slot floor), so it never asserts a duration. Water / awkward / mundane / thick read `variant="water"` under the same cap. The tooltip resolves the variant (`potion_variant_from_tooltip`) once the M01 duration facts exist; the hovered slot is often partly under its own tooltip and then reads UNKNOWN, so M06/M07 may also apply the function to a tooltip plus a slot read from an earlier frame.
* **Durability** is read as a remaining fraction (`SlotAnalysis.durability.remaining`). `ItemStack.damage` stays None until max-durability facts exist (request to M01, below).
* **Label semantics** (`settings_check.LabelSemantics`) map words to values: FOV "Normal" means 70, and Sensitivity N% means value N/200. These are UI conventions of the 1.16.1 option code, kept as calibratable data rather than facts.
* **Translucent hotbar caveat.** A *dark, unrecognised* item seen through the translucent hotbar is indistinguishable from an empty slot over a dark scene. When a slot's background is translucent and its pixels hug the background's lower bound (a dark scene), an EMPTY read is capped at `MatchTolerances.empty_dark_confidence` = 0.5, below M06's floor; over brighter scenes empties keep about 0.79 (`IconMatch.background_width`). The default vocabulary now includes the dark route blocks (blackstone, gilded blackstone, basalt, polished basalt, soul soil, nether bricks, magma block, nether gold / quartz ore, coal ore, end stone). Residual risk, documented: a *mid-tone* unknown item whose colours fall inside the translucent interval still reads EMPTY at about 0.79. Inventory-screen reads, on opaque slots, are the authoritative full reads.
* **Stack counts.** After a string verifies, the columns a further (tens) digit would occupy must be free of white-with-shadow ink, and a one-digit count needs that cell to be explained by the icon (at most one mismatching pixel); otherwise the slot is UNKNOWN. An erasure that paints the tens digit with the exact slot colour where the icon is transparent is pixel-identical to a genuine one-digit stack and cannot be detected from one frame. `CountReader.max_count` comes from the fact `item.max_stack_size` when present (fallback 64, `FALLBACK_MAX_STACK`).
* **Uncalibrated layouts.** Until the HUD / GUI record is saved with `validated_refs` (`HudGuiCalibration.layout_validated`), `HudSource` and `ScreenSource` cap every reading at LOW_CONFIDENCE and append `"uncalibrated layout: ..."` to `Reading.detail` (for menus the detail is `menu=<id>; uncalibrated layout: ...`; split on `;`).
* **Caches** (`SlotReader`, `RecipeBookReader`) are keyed by `IconLibrary.version`, which every `add` / `capture` / `load_captured` increments.
* **Settings verification and 1.16.1 screen contents.** From the title screen Options shows Realms Notifications (`options.realms_notifications`, 150 wide) where Difficulty and its lock are, so difficulty is NOT_CHECKABLE there (verify with `settings_plan("pause_menu")` after load, or on the Create World screen). Mouse Settings lists Raw Input only where GLFW supports raw motion (not macOS): a fully read list (sensitivity, invert, wheel sensitivity, discrete scrolling, touchscreen) without it makes `raw_input` NOT_CHECKABLE. Brightness shows its maximum label for every gamma >= 1.0, so gamma 5.0 MATCHes "Bright" (observed `">=1.0"`). GUI scale Auto MATCHes a profile with `gui_scale=0` and otherwise resolves for the observed game image size. An undeclared `render_distance` is UNDECLARED, which fails `.ok`.
* **Capture geometry is shared with the overlay.** `HudGuiContext.geometry(frame)` is the frame's shared decision from `OverlayContext.geometry_for` (see docs/modules/perception_overlay.md, "Capture geometry"). The HUD context registers the `hotbar` validator on that `GeometryState`: on frames without F3 the cached scale is checked against the hotbar sprite (plain, or through a menu's dim with only the hotbar rows undimmed), and the other scales are scanned when it fails. `hud_gui_sources_from_settings` and `overlay_sources_from_settings` called with the same `Settings` share one state (or pass `geometry=`), so HUD, screen, F3 and chat readers never disagree about the GUI scale. The HUD's and screen classifier's own throttled scale probes (`scale_probe_due`, `HudReader._detect_scale`, `ScreenClassifier._detect_scale`) remain as a second line; what they find goes into the shared state (`note_detected_scale`, which now updates the shared decision instead of a private per-context override). `HudParse.notes["gui_scale"]` says when the measured scale differs from the declared one (frame / profile / "Auto").
* **Menus verify the GUI scale** (live bring-up 2026-10-06: the title screen at GUI scale 3 in a 1708 x 960 window, where "Auto" is 4, read UNKNOWN; so did the world list and, read cold, the death screen). The HUD / GUI context registers a third validator, `gui`, on the shared `GeometryState` after `f3` and `hotbar`: a menu's language-keyed title at its title row, or at least two 20-unit buttons whose labels decode exactly to language values (`HudGuiContext.menu_evidence`). Both are exact at one scale only. It runs only when F3 and the hotbar do not verify, and the scan of the other scales uses it too, so a title screen, world list or death screen read cold gets its real scale for every reader of the frame (`FrameGeometry.source == "gui"`). `ScreenClassifier.classify_frame` keeps the throttled per-reader probe (hotbar, menu evidence, death title) as a second line, and `ScreenReader` goes through it, so `ops/vision.classify` (classifier at the shared geometry) and `ScreenSource` can no longer disagree. Button reads are memoised per frame and scale (`HudGuiContext.find_buttons`), so the validator and the classifier pay once. Loading screens verify nothing (no cue is scale-specific); the dirt-tile test tries every candidate scale instead.
* **World screens are readable, not clickable.** `select_world.*` and `create_world.*` ids are in `readable_widgets()` only; `known_widgets()` (the clickable allowlist) does not list them, so on menu screens the input policy refuses them as unknown (Delete and Re-Create destroy or replace a world). A restart flow that must click Play Selected World / Create New World needs them added to `CLICKABLE_MENU_WIDGETS` deliberately. The world-list layout was confirmed on the live client (1708 x 960, scale 3); the create-world positions are the 1.16.1 screen class as we read it (labels are matched first, the positions are only the fallback) and are unconfirmed live. In 1.16.1 the "Allow Cheats:" key text already ends in a colon, so `Name: value` labels are also matched against `name + ":"`.
* **The menu dim.** Under any menu over a world the HUD rows are read through the inverted gradient (`HudReader._through_dim`); effects, crosshair and the screen overlays are then unknown and the detail says "menu_dim". The policy switch is the overlay's `ParserPolicy.read_through_menu_dim`.
* **Heart rows** follow the vanilla max-health 20. A first row with a gap reads UNKNOWN; it is never read as lower max health. Health-boost effects are off the route.
* **Calibration records** live in `<calibration_dir>/<machine>/hud_gui/<key>.json` (plus `.icons.npz`, written without pickle). The subdirectory keeps the overlay store's key listing clean.

## Untested until enabled

* Every layout default against a real 1.16.1 client: hotbar, hearts, hunger, air rows, XP, effects, crosshair, container panels and slot frames, recipe book, menu buttons and titles. Confirm each with the practice mod and store corrections in `HudGuiCalibration`. The uncertain ones:
  * the selection sprite height (22 vs 24);
  * the air row offset;
  * whether the vanilla heart-container interior is opaque;
  * the inventory result-slot frame size;
  * the create-world button positions (the world list, title screen at scales 3 and 4, death screen, Game Menu and F3+Esc label were confirmed on the live client 2026-10-06; `screen_check.py` in the live scratchpad reads every captured frame);
  * the video-settings list row pitch, and scrolling at larger GUI scales (options outside the visible rows read UNREAD);
  * the mouse-settings and sound screen layouts;
  * the tooltip colours.
* The real sprite sheets, item models and effect icons from the jar. `test_real_jar_sheets_and_hud_round_trip` runs when `RSG__PATHS__CLIENT_JAR_PATH` is set.
* 3-D block icons. Validated live for `cube_all` blocks (cobblestone, oak planks: 24 / 24 hotbar samples with counts, GUI scale 3). Not yet seen live: `cube_column` (logs), `orientable` (furnace front on the right) and the crafting table; they use the same renderer and the jar's own models. Entity-rendered items (beds, shield, chest) have no derivable template: capture them per machine and GUI scale with `capture_icon` (a single item in an inventory slot) + `HudGuiCalibrationStore.save_icons`. Until then they read UNKNOWN (never guessed); their counts are still reported.
* `read_overlays`: the fire, lava and underwater thresholds, the sky exclusion and the murky-view rule (`@untested`; published only after `OverlayThresholds.validated`).
* Toast detection: the `gui/toasts.png` frame positions (v = 0, 32, 64, 96) and the slide geometry; recipe and advancement toasts on a real client.
* The chat-band measurement under the armour row (bottom edge of the newest chat line at `sh - 40`, chat width 320) and the chat background opacity range, on real frames with fading lines.
* The enchantment-glint bound `glint_rgb_max = (72, 24, 168)` (an upper estimate of the additive glint); confirm with glinted potions and enchanted gear, or capture potion templates per machine.
* 1.16.1 option-screen behaviour encoded in the checks: the Realms Notifications button position and label, Raw Input absent on macOS, and the Brightness label for gamma > 1.0 ("Bright").
* `AttackIndicatorReader`: the inverting-blend model on real frames (`@untested`).
* Loading, credits and advancements detection on real frames. The dirt-tile period and the credits colours are structural guesses.
* Retina / HiDPI capture geometry, which is inherited from M03's calibration record.

## Core change requests

1. **Wider asset access** (`rsg/core/assets.py`).
   * *Why:* `AssetSource` has no access to `textures/mob_effect`, explicit block textures or item models.
   * *Workaround:* M04 opens the jar itself (`hud.textures.JarTextureSource`), after `JarAssetSource` has verified the version.
   * *Proposal:* add `texture(path: str) -> np.ndarray | None` (path under `assets/minecraft/textures`, without `.png`) and `model(name: str) -> dict | None` (under `assets/minecraft/models`) to the protocol and to `JarAssetSource`. `SyntheticAssetSource` would return None.
2. **Menu ids on `ScreenState`** (`rsg/core/observation.py`).
   * *Why:* controls, mouse settings and sound are UNKNOWN today.
   * *Proposal:* either add `ScreenType.CONTROLS = "controls"`, `MOUSE_SETTINGS = "mouse_settings"`, `SOUND_SETTINGS = "sound_settings"`, or add `ScreenState.menu: str | None = None` (preferred, non-breaking). M04 would fill it from `ScreenParse.menu`. Today it travels in `title.source` and `Reading.detail`.
3. **Inventory-screen effects** (`rsg/core/observation.py`).
   * *Proposal:* `ScreenState.effects: tuple[EffectReading, ...] | None = None`. The inventory screen is the only place durations and levels are drawn, and M06 could fold them into `HudState`-equivalent knowledge.
4. **Cursor position convention** (`rsg/core/observation.py`, `Frame` docstring).
   * *Proposal:* document `Frame.meta["cursor_px"]` (frame pixels), which pixel bodies set after every mouse move. M04 reads it under the name `CURSOR_META_KEY`.
5. **Deny settings-mutating widgets in the ruleset** (`rsg/core/input_policy.py`).
   * *Why:* `title.language` opens the Language screen (bypassing the denied `options.language`), `video_settings.fullscreen` does what the denied F11 chord does, `controls.reset_keys` resets the bindings the body depends on, and `title.realms` reaches an online service.
   * *Workaround:* `known_widgets()` (the clickable allowlist) leaves them out, so on menu screens the policy refuses them as unknown (`gui.widgets.SETTINGS_MUTATING_WIDGETS_NOT_DENIED`). That depends on bodies passing `known_widgets()`.
   * *Proposal:* add `"title.language", "title.realms", "video_settings.fullscreen", "controls.reset_keys"` to `RULESET_DENIED_WIDGETS`.
6. **`item.max_stack_size` fact** (`rsg/core/data/facts_core.yaml`, owned by M01/core): `value: 64`, unit items, 1.16.1. `CountReader` reads it via `max_stack_from_facts`; until then the documented fallback 64 is used.
7. **Count on an UNKNOWN slot** (`rsg/core/items.py`, `SlotReading`).
   * *Why:* a slot whose icon is not recognised but whose stack count is verified ("32 of something") is useful (enough blocks to pillar, enough pearls), but `SlotReading` forbids a stack on UNKNOWN.
   * *Workaround:* `HudParse.hotbar_counts()` / `unrecognised_counts()` and the `HudSource` detail note `counts on unrecognised icons: slot 0 x32`.
   * *Proposal:* `SlotReading.count: int | None = None`, allowed on UNKNOWN (and equal to `stack.count` on STACK).

## Requests to other modules

* **M07 body_pixel.**
  * Set `Frame.meta["cursor_px"]`.
  * Before world load, run `settings_plan("title")` with `click_widget` and `SettingsChecker.read` on each read step, then refuse to start unless `SettingsVerification.ok`. Log `.summary()`.
  * Use `ScreenState.widgets["slot.<id>"]` to aim `gui_click`, and park the cursor on `screen.neutral` before full inventory reads.
  * Pass `known_widgets(recipe_items=library.items())` to `ComposedBody(known_widgets=...)`. It is now the clickable allowlist; option buttons are readable only.
  * Run `settings_plan("title")` before world load (difficulty is NOT_CHECKABLE there) and `settings_plan("pause_menu")` once after load, while paused, to check difficulty.
  * Expect HUD / SCREEN readings at LOW_CONFIDENCE until the practice mod validates the layout.
* **M08 body_state.** The entry point `rsg.perception.hud:hud_gui_sources_from_settings` exists, with the signature you named, and is tested through `load_factory`.
* **M06 worldmodel.** `ScreenState.slots` uses the 1.16.1 menu slot ids. This is tested against `SCREEN_PLAYER_SLOTS`. `cursor=None` means unread. Hotbar empties seen through the translucent hotbar carry confidence of about 0.8 over bright scenes and 0.5 over dark scenes (below your 0.6 floor: keep the prior). Potion reads from icons are capped at 0.5 and name the family representative (`fire_resistance` for both durations, `water` for the effect-free bottles). `HudState.air`, `armor`, `effects` and the overlay flags are None more often than before (see Deviations): treat None as unread.
* **M01 knowledge.** Optional facts:
  * `item.<name>.max_durability` for the route tools, so `ItemStack.damage` can be filled from the durability bar;
  * the potion durations `potion.fire_resistance.duration_ticks` (3600) and `potion.long_fire_resistance.duration_ticks` (9600), so `potion_variant_from_tooltip` can map the tooltip duration to a variant (it fails closed without them);
  * `item.max_stack_size` (64), see core change request 6.
* **M20 validation / practice mod.**
  * Produce frames with ground truth for every screen and HUD state, so the layout defaults can be confirmed and corrected.
  * Capture block and special icons per machine and GUI scale with `capture_icon` + `HudGuiCalibrationStore.save_icons`.

## Review round 2 (fail-closed fixes)

| Finding | Resolution |
|---|---|
| critical: air / overlays from the unvalidated colour heuristic | `OverlayThresholds.validated` gates `on_fire`, `in_lava_overlay`, `underwater` (None until validated); a hidden bubble row gives `air` 0/10 only from validated, clearly decided overlays. Sky blue excluded, both halves required, lava-surface guard for fire, murky views never "dry". Tests: sky, sky over ground, lava lake, swamp olive, near black. |
| major: hidden air row gives 10 | Same fix; swamp-olive and near-black frames expect `air != 10` even with validated thresholds. |
| major: armour 0 under a chat line | Armour 0 needs a verified heart-row count and a clear chat band; the row is read through chat (darkened stacks at the measured opacity); fill-imitating scenes give None. Tests at 50 / 30 / 12 % and over four scene kinds. |
| major: damaged tens digit read as the units digit | Residue scan left of the string, plus the tens cell must be explained by the icon. Tests with 1 x 3 patches and erasures over the icon. Rejected part: an erasure to the exact slot colour over transparent icon pixels is pixel-identical to a real one-digit stack. |
| major: toasts hide the effect boxes | `ToastDetector` (sliding toasts, rows 0-1); `effects=None` under a toast or without toast sprites. |
| major: title-screen Options has no Difficulty | `options.realms_notifications` button; difficulty NOT_CHECKABLE when it is shown; `render_options(background="title")` test. |
| major: glint makes potions unrecognisable; potion variant certainty | Glint interval on glint-capable templates; family cap 0.5; `potion_variant_from_tooltip` implemented (fails closed without M01 facts). |
| major: known_widgets let settings-mutating ids through | `known_widgets()` is the clickable allowlist, `readable_widgets()` the nameable set; test that every non-clickable menu id is refused; core change request 5. |
| major: raw input / difficulty make `.ok` impossible | Raw Input NOT_CHECKABLE when the fully read mouse list lacks it; difficulty as above. |
| major: gamma 5.0 shows "Bright" | Max label means ">= 1.0": MATCH for gamma >= 1.0. |
| minor: GUI scale Auto | `gui_scale=0` expects Auto; Auto resolves for the observed game size. |
| minor: caches ignore library changes | `IconLibrary.version` in both cache keys. |
| minor: max_count literal | From `item.max_stack_size` via FactBase, documented fallback. |
| minor: dark non-vocabulary items as EMPTY | Dark-scene cap 0.5 on translucent empties and dark route blocks in the vocabulary. |
| minor: OK readings with uncalibrated layouts | LOW_CONFIDENCE cap and detail until `layout_validated`. |
| minor: undeclared render distance | UNDECLARED status fails `.ok`. |
| minor: missing potion_variant_from_tooltip | Implemented in `gui/containers.py`. |

Stress (scripts, not test files): 400 container frames (4 backgrounds x 5 layouts x 2 scales, 22,720 slot reads): 0 wrong screens, 0 wrong or unknown slots. 240 random HUD frames: 0 wrong values. 300 armour frames with and without chat lines (random opacity, random message text): 0 wrong armour values.
