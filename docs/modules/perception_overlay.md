# M03 perception_overlay: implementation notes

Owner paths: `rsg/perception/text/`, `rsg/perception/overlay/`, `rsg/perception/calibration/`, `tests/perception_overlay/`.

Tests: `.venv/bin/pytest tests/perception_overlay -q` (184 passed, 1 skipped real-jar test, 1 xfail documenting a core change request; about 9 s). `test_live_capture.py` holds the regressions from the live bring-ups on a Retina Mac (see "Live captures"). Everything is synthetic: `SyntheticAssetSource` supplies the font page, and `rsg.perception.overlay.synth.SYNTHETIC_LANG` supplies an invented language table (real key names, wording deliberately unlike the real en_us strings, e.g. the dragon is "Sky Wyrm"). `SYNTHETIC_LANG_ALT` is a second invented table; the recognition tests (death causes, dragon override, dragon HP, subtitle keys) run against both, so no hard-coded English literal can pass. No Mojang text or images are in the repository.

## Public API

| Need | Use |
|---|---|
| All six sources for a PixelBody / HybridBody | `rsg.perception.overlay.overlay_sources_from_settings(settings, facts=None, machine_id=None)`. It raises `NotConfigured` until `paths.client_jar_path` is set. |
| Sources over an existing context | `build_overlay_sources(OverlayContext, assets=None)` returns F3Source, PieSource, SubtitleSource, ChatSource, BossBarSource and DeathSource. |
| Shared state | `OverlayContext(font, calibration, lexicon=, facts=, profile=)` or `OverlayContext.from_assets(assets, calibration, facts=, profile=)`. |
| Text OCR (M04: counts, labels) | `rsg.perception.text.TextReader(BitmapFont.from_assets(assets))`. For a fixed layout use `read_line(frame, x_px, y_px, scale, ink=InkSpec(...), charset=DIGITS)`. For layout-free reading use `read_lines(frame, region) -> list[(text, confidence)]`. |
| Bastion test (V09) | `bastion_check(F3Readout, CalibrationRecord, FactBase) -> BastionCheck` (`threshold`, `threshold_source`, `validated`, `above_threshold`, `partial`, `partial_floor`, `retest_advised`). Also `F3Readout.bastion_signal()`. |
| Pie-ray test (V10) | `spawner_signal(PieChart, CalibrationRecord, FactBase) -> SpawnerSignal`. `tie_breaker_only` is False, and `meets_threshold` set, only with a V10-validated calibrated threshold. |
| Messages | `MessageRecogniser(LangLexicon).recognise(text) -> RecognisedMessage(key, args, death_cause)`. Death causes come from `classify_death(key, args, lexicon)`. |
| Dragon HP | `dragon_hp(BossBar, facts, lexicon)` returns `fraction * dragon.health`, and None unless the bar's name is the language table's dragon name (None without a table) and, when a colour was identified, the colour is `DRAGON_BAR_COLOUR`. |
| Subtitle keys | `SubtitleSource(ctx, sound_events=None)`; `SoundEventIndex.from_sounds_json(...)`, `sound_events_from_jar(path)` (the factory does this), `normalise_subtitle_key(key)` strips a leading `subtitles.`. |
| Calibration | `CalibrationStore(root, machine_id).load(profile)`, `.save(record)` and `.update(profile, **sections)`. The probe `probe_glyph_geometry(frame, font) -> GlyphCalibration` finds the GUI scale and capture origin from the F3 first line. |

`GameText.source` convention, as `rsg.worldmodel.chat` asks: a chat, action-bar or death line recognised by language key carries `"lang:<key>"`, for example `lang:block.minecraft.set_spawn` or `lang:death.attack.lava`. Other lines carry `"chat"` or `"actionbar"`.

## How the OCR works

* **Font.** The glyph table is built from the jar's `font/ascii.png` and the core's advance computation. A line is a row of uint8 *column codes*: bit r is font row r. A glyph is its column codes over its full advance.
* **Ink.** Text sits at integer GUI coordinates, so every font pixel is an exact `scale x scale` block. `sample_grid` reduces the channels (min or max), thresholds them (fixed, or Otsu with clamps) and majority-votes each block.
* **Decoding.**
  * Exact decoding is a DP over glyph advances that matches bytes. It enumerates every segmentation, so an ambiguous line has confidence 0.5. It is the normal path, taking tens of microseconds per line.
  * Approximate decoding is a vectorised Hamming-cost DP. Its confidence is at most 0.9, and that confidence falls steeply with mismatched pixels.
  * Numbers are only ever taken from exact, unambiguous lines (`ParserPolicy.numeric_requires_exact`).
* **F3 background boxes.** Text is 0xE0E0E0 on a translucent grey box.
  * The ink threshold (190, min channel) sits above the brightest possible box pixel (box ceiling 156, plus a margin of 12).
  * The unit row above each line's text holds only box pixels. Columns where that row is brighter than the box ceiling are outside every box, so their "ink" is scenery and is discarded.
  * When scenery touches a box, the reader takes the longest exact prefix (left column) or the suffix anchored at the right edge (right column), and accepts it only if the leftover ink lies in columns that could be outside a box.
* **Anchors.**
  * Left lines must start exactly at `left_x`.
  * Right lines must end exactly at `scaledWidth - right_margin`.
  * A line's end is verified only when its 1-unit padding column's top row looks like box and either the next column's top row cannot be box (brighter than the box ceiling, or darker than the box floor `a * min(0x50) - margin`, about 33), or `F3Reader.box_edge_fits` proves the edge statistically, or (read through a menu's dim only) the `DimEndProof` holds; see "Live captures". Otherwise the line is `end_verified=False`, including when an occluder covers the box edge as well as the text.
  * Fields at the end of a left line need that proof or a corroborating line: Block (z) and Chunk (cz) are kept unverified only when a verified line agrees with them (XYZ, which is self-verifying through its enforced decimals, or the other of Block / Chunk if that one is verified); Biome is kept unverified only when no biome id in the language table extends the text read (a cut-off `desert_hills` reads as the valid `desert`); the SC line drops its trailing `misc` count.

## F3 parser guarantees ("UNKNOWN, never a wrong number")

* XYZ must have the format's decimals (3 / 5 / 3 by default, in `F3Layout.xyz_decimals`). A missing trailing digit is a truncated read.
* Block, Chunk and XYZ are cross-checked in exact decimal arithmetic, allowing for the printed rounding. When all three are present, the odd one out is dropped. When only a disagreeing pair is present (XYZ missing or refused and Block disagrees with Chunk, or XYZ disagrees with Block and there is no agreeing verified Chunk), both lines are dropped: one pair cannot say which line is wrong.
* Facing must agree with its cardinal (allowing for the printed rounding) and with its "Towards" axis text.
* The E line needs its `, B:` continuation. The C line needs `D: n,`. The SC line needs the exact `MCAWWM` or `MCAWM` group sequence.
* Ids must be in the `minecraft` namespace. When a language table is present, biome and targeted-block ids must have a language key.
* Plausibility limits are loose OCR sanity bounds (`PlausibilityLimits`), not game rules.
* An F3 screen that reports a game version other than 1.16.1 is refused as a whole.
* Stress runs after the review fixes: 2 x 320 random screens (GUI scales 2 and 3; noise, bright, gradient and dark scenes; about 30 lines each) gave 0 misreads. Scale 2 lost nothing. At scale 3 on 1280x720, long XYZ and "Targeted Block" lines collide (the overlap the real client also has), so XYZ and the targeted block read UNKNOWN in 5-8 % of screens, and in about 2 % the Block line is then dropped too because its end cannot be verified over a mid-grey scene and nothing else corroborates it.

## Measured throughput

On a 1280x720 frame on this machine (Apple silicon, Python 3.14), median per channel:

| Channel | Scale 2 | Scale 3 |
|---|---|---|
| F3 | 4-6 ms | 4-5 ms |
| Subtitles | about 2.5 ms | about 2.5 ms |
| Pie chart | 0.4 ms | 0.4 ms |
| Chat | 0.2-0.4 ms | 0.2-0.4 ms |
| Boss bar | 0.2 ms | 0.2 ms |
| Death screen | 0.1 ms | 0.1 ms |

The test asserts a generous bound of 60 ms per channel against the 15 ms target.

## Deviations and decisions

* **Layout constants are calibratable data, not facts.** Every HUD geometry number lives in `rsg/perception/calibration/layout.py` and can be overridden per machine and profile in the calibration record:
  * F3 line grid, box colour and margins;
  * chat offsets and background alpha;
  * the subtitle box and its fade range;
  * boss-bar geometry and fill divisor;
  * the death-screen title scale and positions;
  * the pie-chart framebuffer layout.

  They are our reading of the 1.16.1 HUD drawing code. Gameplay numbers (dragon health, the V09 threshold, the V10 policy) come from `FactBase`.
* **Subtitles.**
  * `SubtitleDirection.NONE` means no arrow: the sound is ahead, or exactly behind.
  * Age comes from the text grey level, which fades linearly from 255 to 75 over 3 s.
  * `Subtitle.key` follows the core contract: the normalised **sound event** (`entity.creeper.primed`), the form `rsg.arbiter.coded.CREEPER_PRIMED_SUBTITLE` and the state body (M08) use. The text is reverse-mapped to its `subtitles.<stem>` key through the language table, then through the jar's `sounds.json` (`SoundEventIndex`, built by the factory) to the sound event(s) using that subtitle. One event gives that event. Several events (`subtitles.block.generic.break` is shared by many break sounds; `subtitles.entity.player.hurt` by several hurt events) give `key=None`, because the pixels cannot tell which one played. `SubtitleSource.candidates(text)` lists them all. Without `sounds.json` the key is the stem, which equals the event for every unshared subtitle.
  * `rsg/core/data/alarms.yaml` writes the prefixed lang-key form (`subtitles.entity.creeper.primed`), and SimBody emits that form too, while the core comment, the arbiter and M08 use the event form. `WorldView.subtitle_seen` compares verbatim, so the alarm-table keys match SimBody but not the pixel or state bodies. See core change request 4. `test_pixel_subtitle_keys_match_safety_consumers` proves the arbiter check fires on a pixel read and that every alarm subtitle key matches after `normalise_subtitle_key`; an xfail test records the verbatim mismatch.
  * Statuses: no box line gives OK `()`; a blank or uniform frame gives UNKNOWN; box lines that all fail to decode give UNKNOWN (never "no subtitles"); some decodable gives the decodable entries at LOW_CONFIDENCE (confidence below the OK floor) with a detail, because an unreadable entry could be any sound; `ClientSettingsProfile.subtitles == False` gives UNAVAILABLE.
  * Known limitation: the box's left edge is found from its darkness, which a dark scene (cave, night) shares. The span can then run left into chat or F3 text on the same rows, and that entry reads as unreadable (UNKNOWN / LOW_CONFIDENCE, never a wrong key).
* **Chat.**
  * Only bit-exact lines are reported.
  * A slot counts as a line only where the chat background is present. The unit row above the text proves it.
  * Player chat (`chat.type.text`) is `ChatKind.CHAT`. Everything else in the chat area is `SYSTEM`. The action bar is `ACTIONBAR`.
  * Under the death screen's red tint, chat is read with a lower ink floor (`DeathScreenLayout.chat_ink_floor`).
  * A blank or uniform frame (all black, one colour; `ParserPolicy.uniform_frame_max_range`) gives UNKNOWN, not an empty chat.
* **Death.** Both answers need positive evidence.
  * `DeathSource` is UNAVAILABLE without a language table, because the title cannot be recognised.
  * `dead=True` when the title is read and is the table's `deathScreen.title` or `.hardcore`.
  * `dead=False` only when `death_tint` proves the red gradient absent. On rows the screen draws no widget on (`DeathScreenLayout.tint_rows_top/bottom`) every pixel under the gradient lies in `[a*C, a*C + (1-a)*255]` per channel, with C and a interpolated from `overlay_top_argb` / `overlay_bottom_argb`. Fewer than 90 % of samples within bounds proves absence; at least 98 % means the tint may be there. In addition, the newest exact chat line must not be a death message.
  * UNKNOWN otherwise: a blank or uniform frame, a tinted frame whose title is unreadable or not in the table (another client language, occlusion, a wrong `title_y`), an ambiguous tint test, or a death message newest in chat without the screen (about 10 s after a respawn, until chat fades or another line arrives).
  * Real-world caveat (untested until enabled): scenes that are themselves dark red everywhere on the sampled rows (some Nether views with the HUD hidden) can make the tint test ambiguous, so DEATH reads UNKNOWN there rather than alive.
  * Cause classification is ordered key-prefix rules. The dragon override applies only to mob-like causes, and only when the dragon's language name is the *killer* argument. Lava, void and fall deaths keep their category even when the dragon knocked the player into them, because that category decides item recovery.
* **Boss bar.**
  * With reference colours, from calibration or from the jar's `gui/bars.png` via `bar_reference_colours`, every column is classified and the colour is named.
  * Without them, a two-segment luminance fit finds the edge. A uniform bar is then UNKNOWN, because a full bar and an empty bar are indistinguishable.
  * The fraction is `(filled + 0.5) / 183` between the ends, 0.0 when empty and 1.0 when full.
* **Overlaps the real client also has.**
  * At GUI scale 3 on 1280x720, long F3 left lines can run into the right column, and both read UNKNOWN. They can also cover the boss-bar name.
  * The pie chart can cover the subtitle box.
  * Recommendation for the profile: GUI scale 2 at 720p, or close F3 during the dragon fight.

## Live captures (Retina Mac bring-ups)

Two live bring-ups on a 1.16.1 client (2992 x 1856 window captures with a 56 px title bar, GUI scale "Auto" = 7, later 5) found what the synthetic suite had not exercised. Every fix has a synthetic regression in `tests/perception_overlay/test_live_capture.py`; no live frame is in the repository.

### Capture geometry: `OverlayContext.geometry_for`

* **What it returns.** `FrameGeometry(x, y, w, h, scale, source)` (`rsg.perception.overlay.geometry`): the game image inside the captured frame and its GUI scale. `source` is `calibration` (pinned by a record), `probe` (measured on the F3 first line), `hotbar` (scale verified from the HUD hotbar), `gui` (scale verified from a menu's title or labelled buttons), `screen` (adopted by the screen classifier's probe) or `fallback` (nothing verified yet).
* **Precedence.** A calibration record that pins `glyph.gui_scale` wins. Otherwise the geometry cached for this frame size is **re-validated on every frame**:
  * `f3`: the first F3 line (`Minecraft <version>`) decodes bit-exactly at the cached origin and scale (`F3FirstLine.at`, the probe's own test; about a millisecond), plain or on the undimmed top rows when a menu dims the frame;
  * `hotbar`: registered by the HUD context (`HudGuiContext`), the hotbar sprite verifies at the cached scale, plain or through the dim (only the hotbar rows are undimmed).
  * `gui`: registered by the HUD / GUI context after `hotbar`, a menu's language-keyed title at its title row or at least two buttons whose labels decode exactly to language values verify the scale (title screen, world list, death screen, Game Menu, F3+Esc label). Runs only when F3 and the hotbar do not verify.
* **When nothing verifies.** The other candidate scales (auto .. 1) are scanned at the cached origin; exactly one scale accepted by a validator is adopted, none or several keep the cache. A full `probe_glyph_geometry` (title-bar detection, origin search, dim) also runs. Both run on the first unverified frame and then every `GeometryState.SCAN_INTERVAL` (10) / `PROBE_RETRY_FRAMES` (40) unverified frames of that size, so a frame that shows neither F3, the hotbar nor a menu (F1, loading) keeps the cached geometry cheaply. A changed *declared* scale (`frame.gui_scale` / profile differing from the one in force when the measurement was made) beats the old measurement on such frames.
* **No measurement yet.** The full probe; else the fallback (calibrated origin or detected title bar; scale from `frame.gui_scale`, the profile, or the "Auto" rule over the game image, not the captured frame), verified by the validators and then scanned.
* **One decision per frame, shared.** `GeometryState` holds the cache, the validators and the current frame's decision (keyed by buffer identity plus a pixel sample). `overlay_sources_from_settings` and `hud_gui_sources_from_settings` called with the same `Settings` object share one state (`shared_geometry_state(settings, machine_id)`), so the first reader of a frame decides and F3, chat, subtitles, boss bar, HUD and screen readers all use that geometry. Before, the overlay context kept scale 7 (or 5) from its first F3 probe while the HUD had verified the other scale from the hotbar; on the live frames 19 of 49 F3 reads were "not visible" in one process.
* **API.** `geometry_for(frame)`, `scale_for(frame)`, `game_pixels(frame)`, `probe(frame)` (measure now), `reprobe(frame)` (only when this frame was not verified and not yet probed), `adopt_scale(frame, scale, source)`, `forget_geometry()`, `declared_scale(frame, w, h)`; constructor argument `geometry=GeometryState`.

### The menu dim policy

* Every 1.16.1 menu over a world draws `fillGradient(0xC0101010 -> 0xD0101010)` over HUD, F3 and chat (`PauseDimLayout`). `dim_present` tests the left and right fifths of the image for consistency with it; `undim` inverts it exactly up to 8-bit rounding.
* `ParserPolicy.read_through_menu_dim` (default True) lets F3, chat, subtitles and the boss bar retry on the undimmed image when the plain read fails and the dim is present. The plain read always comes first, because a dark scene can pass the dim test. An F3 read through the dim is flagged (`F3Parse.dimmed`, detail "read through the menu dim").
* **Boss bar under the dim.** The dimmed image is dark enough to match a bar's empty (background) texture anywhere, which produced "boss bar visible but its name is unreadable" on every Esc-menu frame. A partial plain read under the dim is now discarded and only the undimmed image counts (detail suffix "(read through the menu dim)"); a nameless bar with no progress is never reported as a bar (indistinguishable from a dark strip). A complete plain read still wins.
* **Line ends under the dim (`DimEndProof`).** Under a menu the screen's widgets (buttons, title, tooltips, toasts) are drawn after the dim and are the occluders of F3 lines (the game menu's buttons cut XYZ and Chunk at scale 7). They are opaque and not consistent with the gradient (`dim_consistent`). Two rules:
  * any end proof (strict, statistical) of a left line read through the dim needs its padding column and one glyph advance beyond it to be widget-free in the captured frame; an undimmed button looks like "outside every box" and would otherwise prove a cut line's end;
  * a widget-free, ink-free glyph advance after the box also proves the end on its own when the scene beyond the box has the box's blended colour (no visible edge), provided the band lies above the chat area and the window left of the centred boss bar / title (HUD elements drawn over F3 before the dim). This keeps the fully visible Block line on the live menu frames, where XYZ and Chunk were cut and the Block line was dropped as uncorroborated.
  * Residual risk: an opaque HUD element drawn before the dim in the upper-left quarter (the scoreboard sidebar of a very long objective) is not excluded by position. RSG runs show none.

### Chat: MAX channel and bold

* Chat ink is reduced with the MAX channel (`ChatLayout.ink_mode = "max"`): formatted chat is coloured (the "[Debug]:" prefix is bold yellow, MIN channel 0x55), and inside the 50 % black background no scene pixel exceeds about 128 in any channel. The Otsu floor is raised to the background ceiling for MAX. The death screen's red tint keeps MIN.
* **Bold decoding.** `BitmapFont.bold_glyphs()` builds bold variants (the client draws a bold glyph twice, one GUI unit apart, and advances one unit further). `TextReader.decoder(charset, bold=True)` mixes regular and bold glyphs on one line; chat retries with it when the plain decode fails. F3 numbers never use the bold decoder.
* F3 lines that reach the chat slots (GUI scale 7) are recognised as F3, not as unreadable chat (`ChatReader._f3_in_slot`).

### `F3Reader.box_edge_fits`

* The strict end test needs the column after the box to be brighter or darker than any box pixel, which a mid-tone scene (a wall, a path) never is. `box_edge_fits` compares the whole line-height column pair: the padding column must equal the box blended over the scene seen in the next column (`in = a * box + (1 - a) * out` per channel, within `F3Layout.edge_fit_tolerance` = 6 levels) and differ from it by at least `edge_min_step` = 12 levels (and by the fit error plus that step). An occluder that hides trailing text and continues the box this way would need the scene's own colour and to start exactly at a glyph edge.
* It cannot help when the scene has the box's blended colour (grey about 80): the step is then near 0. Outside a menu such a line stays unverified unless corroborated.

### New layout and calibration fields

| Field | Default | Meaning |
|---|---|---|
| `F3Layout.edge_fit_tolerance` | 6.0 | levels: statistical end proof, padding column vs "box over the next column's scene" |
| `F3Layout.edge_min_step` | 12.0 | levels: the padding column must differ this much from the scene beyond it |
| `ChatLayout.ink_mode` | `"max"` | channel reduction for chat ink |
| `PauseDimLayout.top_argb` / `bottom_argb` | `0xC0101010` / `0xD0101010` | the menu gradient |
| `PauseDimLayout.margin` | 3.0 | levels of slack in the dim tests |
| `PauseDimLayout.present_min` | 0.995 | fraction of samples consistent with the dim (also the widget-free test) |
| `OverlayLayout.pause_dim` | `PauseDimLayout()` | |
| `ParserPolicy.read_through_menu_dim` | True | retry overlay reads on the undimmed image |
| `GlyphCalibration.gui_scale` | up to 16 | Retina / 4K "Auto" scales reach 7-12 |

### Live numbers (49 frames, plains village / house / Esc menu, scales 7 and 5)

| | before | after |
|---|---|---|
| F3 visible, one process, frames in capture order | 30 / 49 | 49 / 49 |
| same, reverse order | not run | 49 / 49 |
| overlay and HUD scale agree | 3 / 49 | 49 / 49 |
| Block read on the two Esc-menu frames | 0 / 2 | 2 / 2 (no XYZ: cut by the buttons) |
| boss bar detail on the Esc-menu frames | "visible but its name is unreadable" | "no boss bar visible (read through the menu dim)" |

Every field read in one process now equals a fresh single-frame read of the same frame. F3 median time per frame fell from about 37 ms to 15 ms (no failed reads followed by re-probes).

## Untested until enabled

* `JarAssetSource` with a real 1.16.1 jar: the font page, `en_us.json`, `sounds.json` and `gui/bars.png` strip layout. The fake-jar integration test uses a synthetic zip.
* The death-screen tint bounds and sampled rows on real frames (HUD under the gradient, Nether scenes).
* Every layout default against a real client, especially these uncertain ones:
  * the profiler pie chart drawn at framebuffer scale 1, with background alpha 200;
  * the action-bar offset of 72;
  * the death-screen title y = 30 at double scale;
  * the subtitle fade from 255 to 75 over 3 s;
  * F3 Y printed with 5 decimals.

  Verify them with `probe_glyph_geometry`, `probe_f3_against` and the practice mod, then store corrections in the calibration record.
* Real-font glyph ambiguities. The decoder reports them as alternatives at confidence 0.5. None occur in the synthetic fonts we tested.
* Retina / HiDPI captures beyond the two bring-ups: other title-bar heights, full-screen, external displays.
* Throughput on real captured frames.

## Calibration safety rules

* `OverlayContext` raises `CalibrationMismatch` (a `ValueError`) when the record's `glyph.font_fingerprint` is set and differs from the current font's fingerprint, for example after a jar swap or a resource pack that changes `ascii.png`. Re-run `probe_glyph_geometry` and save a new record.
* Bastion (V09): a calibrated `entity_counter_threshold` is used as is only with `bastion.validation_ref` set. A hand-written, unvalidated value never lowers the fact base value: `bastion_threshold` returns `max(calibrated, fact)` (source `calibration_unvalidated` when the calibrated one is higher, else the fact), and nothing at all when there is no fact base. `BastionCheck.validated` says which.
* Bastion partial band: `BastionCheck.partial` / `retest_advised` mark signals in `[partial_floor, threshold)`, the research's "partial or false, re-test after moving 3-4 chunks". The floor comes from `calibration.bastion.partial_floor`, else from the fact `bastion.entity_counter_partial_floor` once it exists (core change request 5). Until then a fresh machine gets no partial band.
* Pie (V10): only a calibrated threshold with `pie.validation_ref` makes the signal decisive.

## Enabling

1. **Client jar.** Set `paths.client_jar_path` (env `RSG__PATHS__CLIENT_JAR_PATH`) to your own 1.16.1 client jar, e.g. `~/.minecraft/versions/1.16.1/1.16.1.jar`; see docs/ENABLING.md. `overlay_sources_from_settings` raises `NotConfigured` until it is set and `AssetVersionMismatch` for another version. The font page, `en_us.json`, `sounds.json` and `gui/bars.png` are read from it at run time and never copied.
2. **Without a jar** (only possible by building an `OverlayContext` by hand without a lexicon): DeathSource is UNAVAILABLE; subtitles and chat still read text but carry no keys (`Subtitle.key=None`, chat source `"chat"` / `"actionbar"`); F3 ids are not checked against the table and unverified Biome lines are refused; `dragon_hp` returns None. Without `sounds.json` subtitle keys fall back to the stem.
3. **Calibration directory and machine id.** Records live at `<paths.calibration_dir>/<machine id>/<calibration key>.json` (env `RSG__PATHS__CALIBRATION_DIR`; machine id from `$RSG_MACHINE_ID`, else a hash of host and MAC). A missing record means documented defaults.
4. **Probe and save.** In the client, with the profile's settings, open F3 and capture one frame, then:

   ```python
   from rsg.core.config import Settings
   from rsg.core.assets import JarAssetSource
   from rsg.perception.text import BitmapFont
   from rsg.perception.calibration import CalibrationStore
   from rsg.perception.calibration.probe import probe_glyph_geometry, probe_f3_against

   settings = Settings.load()
   font = BitmapFont.from_assets(JarAssetSource(settings.paths.client_jar_path))
   glyph = probe_glyph_geometry(frame, font)          # GUI scale, capture origin, font fingerprint
   store = CalibrationStore.from_settings(settings)
   store.update(settings.client, glyph=glyph)
   ```

   Then compare a parsed readout with the practice mod's ground truth: `probe_f3_against(readout, expected)` returns the fields that differ. Store layout corrections the same way (`store.update(profile, layout=...)`).
5. **V09 / V10 thresholds (M20).** The validation scenarios write `bastion=BastionCalibration(entity_counter_threshold=..., partial_floor=..., validation_ref="V09", evidence_refs=(...))` and `pie=PieCalibration(spawner_min_pct_of_parent=..., validation_ref="V10", evidence_refs=(...))` through `CalibrationStore.update`. Without `validation_ref` neither threshold is trusted (see above).
6. **Real-jar test.** `RSG__PATHS__CLIENT_JAR_PATH=/path/to/1.16.1.jar .venv/bin/pytest tests/perception_overlay -q -m untested_integration` runs `test_real_jar_font_and_language_table`.

## Core change requests

1. **Optional `ChatLine.key: str | None`** (non-breaking, default None).
   * *Why.* Recognised lines currently carry their language key through the `GameText.source = "lang:<key>"` string convention, which the world model already parses. A typed field would be cleaner.
   * *Proposal.* Add `key: str | None = None` to `ChatLine` in `rsg/core/observation.py`, and keep the source convention for compatibility.
2. **Optional `Subtitle.candidates: tuple[str, ...] = ()`.**
   * *Why.* Ambiguous subtitles (one text or one subtitle key, several sound events) give `key=None`, and consumers must call `SubtitleSource.candidates()`. A typed field would carry every possible sound event in the observation.
3. **F3 format facts for validation** (optional).
   * *Proposal.* Add `f3.xyz_decimals` (value `[3, 5, 3]`) and `f3.facing_decimals` (value `1`) to `facts_core.yaml` with `test_ref` set to a validation scenario. M20 could then confirm the formats the parser enforces.
   * *Current state.* The values live in `F3Layout`, where calibration can correct them.

4. **One canonical `Subtitle.key` form** (needed for the pause-tier alarms on pixel and state bodies).
   * *Why.* `rsg/core/observation.py` documents `Subtitle.key` as the normalised sound event (`entity.creeper.primed`), and `rsg.arbiter.coded` and M08 use that form. `rsg/core/data/alarms.yaml` (`alarm.creeper_hiss`, `alarm.blaze_shoots`, `alarm.ghast_shoots`, `alarm.enderman_provoked`) writes `subtitles.entity.creeper.primed`, and SimBody emits that form. `WorldView.subtitle_seen` compares verbatim, so those alarms can fire on SimBody but never on the pixel or state body.
   * *Proposal.* In `rsg/core/worldview.py`:

     ```python
     def _norm_sub(k: str) -> str:
         return k[len("subtitles."):] if k.startswith("subtitles.") else k

     def subtitle_seen(self, key_or_text: str, within_s: float | None = None) -> bool | None:
         subs = self.subtitles.value_or_none()
         if subs is None:
             return None
         want = _norm_sub(key_or_text)
         for s in subs:
             if (s.key is not None and _norm_sub(s.key) == want) or s.text == key_or_text:
                 if within_s is None or s.age_s is None or s.age_s <= within_s:
                     return True
         return False
     ```

     and either rewrite the alarm keys to the event form or keep them (both then match). Optionally make SimBody emit the event form too. The module's xfail test `test_alarm_table_form_matches_verbatim` turns into a pass when this lands.
   * *Also.* Consider returning None from `subtitle_seen` for a LOW_CONFIDENCE reading when the key is absent: a partial subtitle read (some entries unreadable) proves presence of the keys it has, not absence of others.
5. **Fact `bastion.entity_counter_partial_floor`.**
   * *Why.* The research (and the V09 conservative branch in `validation_facts.yaml`) says signals of about 10-25 are "partial or false, re-test after moving 3-4 chunks", but no fact carries the 10, and game numbers must come from FactBase.
   * *Proposal.* In `facts_core.yaml`: `id: bastion.entity_counter_partial_floor`, `value: 10`, `status: untested`, `test_ref: V09`, `conservative_value: 10`, notes as for `bastion.entity_counter_threshold`. `bastion_check` already reads it when present (`PARTIAL_FLOOR_FACT`).

No core change is required for this module to work. All of the above are worked around locally.
