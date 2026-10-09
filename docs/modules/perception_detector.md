# perception_detector (M05)

The learned-detector interface, classical CV that needs no trained weights, the thrown-eye tracker and hazards. It owns `rsg/perception/detector/`, `rsg/perception/vision/` and `tests/perception_detector/`, and depends only on `rsg.core`.

Test command: `.venv/bin/pytest tests/perception_detector -q` gives 258 passed and 55 skipped. 54 of the skipped tests build their scenes from the user's own 1.16.1 jar textures at test time and run only when `RSG__PATHS__CLIENT_JAR_PATH` is set (then: 312 passed, 1 skipped). The last one is the `untested_integration` inference test, which runs only when `RSG__MODELS__DETECTOR_WEIGHTS_PATH` is set. `.venv/bin/pytest tests/core -q` gives 117 passed.

## Public API (what dependents use)

| Need | Use |
|---|---|
| The three ObservationSources for a pixel body (M07) | `rsg.perception.detector.build_detector_sources(settings, facts, *, assets=None, calibration_colours=None, hints=None, publish=None, config=None, default_fov_deg=None) -> DetectorSources` with `.detections` (DETECTIONS), `.hazards` (HAZARDS), `.eye_track` (EYE_TRACK) and `.all()`. All three have provenance `PIXEL_DETECTOR`. |
| Doctor rows | `perception_detector_health(settings, shared=None) -> list[HealthReport]`: the learned detector, one row per colour cue, rows for missing player-eye-height and stare-tolerance facts, and a row when the learned detector was disabled at run time. |
| Camera geometry (M07 `aim_at_screen`, M10 aim, M21 label projection) | `rsg.perception.detector.camera.CameraModel(w, h, vfov_deg)`: `pixel_to_offsets`, `offsets_to_pixel`, `ray`, `project_point`, `project_segment`, `project_aabb`, `distance_from_vertical_extent`, `ground_distance`, `ground_point`, `pixel_angle_deg`. Also `AABB`. |
| Training labels (M21) | `rsg.perception.detector.labels.DetectorLabel`, `project_label(camera, eye, facing, aabb, ...)`, `to_yolo_line`, `write_labels` / `read_labels` (JSONL). The provenance must be PRIVILEGED, STATE_LOS or SIM. |
| Learned detector | `Detector` protocol, `OnnxDetector`, `TorchDetector` (both `@placeholder`, inference `@untested`), `build_detector(settings)`, `detector_health(settings)`, `load_class_map(paths)`, `ClassMap` / `ClassSpec` schema, `letterbox`, `decode_yolo_v8`, `decode_xyxy`, `DetectionPostprocessor`, `RawDetection`, `make_detection`. |
| Tracking | `IoUTracker(iou_threshold, max_age, min_hits)`, `.update(dets, frame_id, shift)`, `ego_shift_px(camera, prev_facing, cur_facing)`, `class_family(cls)`. |
| Entity sizes and related facts | `EntitySizeTable(facts)`: `.size/.height/.width/.eye_height(entity)`, `.player_eye_height(sneaking=None)`, `.standing_eye_height()`, `.sneak_eye_height()`, `.dragon_part(part)`, `.stare_tolerance()`, `.stare_range()`. |
| GUI exclusion | `rsg.perception.vision.gui_mask`: `gui_exclusion(bgr, gui_scale=None, cfg=None, *, debug_screen=None) -> GuiExclusion` (`.hud`, `.f3`, `.f3_fallback`, `.text`, `.toasts`, `.panels`, `.rects`, `.keep(shape)`, `.gui_screen`), `hud_rects`, `f3_line_rects`, `f3_column_rects`, `text_line_rects`, `toast_rects`, `panel_rects`, `auto_gui_scale(w, h)`, `GuiMaskConfig`. Applied automatically per frame by the sources (`DetectorSourceConfig.auto_gui_mask`, `.gui`). |
| F3+B state | `DetectionSource.hitboxes_on`: the body's hint when given, else whether the frame shows the F3+B line pattern (`HitboxScan.pattern_found`); None while the scene is not usable. |
| Classical cues (skills: M14, M15) | `rsg.perception.vision`: `HitboxExtractor`, `HitboxClassifier`, `hitbox_detections`, `perspective_fit`, `gaze_region`, `LavaFireDetector`, `LavaParticleDetector`, `VoidEdgeDetector`, `region_to_observation`, `plane_above_feet_for`, `EyeSpriteDetector`, `EyeThrowTracker`, `CrystalAnnotator`, `ColourMassBearing`, `BearingAccumulator` (for yaw sweeps: fuse `structure.*` detections and get the peak bearing), `ColourBook`, `PaletteModel`, `HsvRangeModel`, `SignatureModel`, `HazardSignature`, `PixelClass`, `CrosshairGeometry`. |
| Per-frame camera context | `rsg.perception.vision.hints.ViewHints` and `HintProvider = Callable[[Frame or None], ViewHints]`. `StaticHints(defaults)` merges defaults with the documented `Frame.meta` keys. |
| Test scenes | `rsg.perception.vision.synthetic` (procedural; no Mojang data), including `draw_crosshair` and `draw_axis_gizmo`. |

### API changes in the review round

* `build_detector_sources` no longer assumes `client.fov_normal`. Without a hint provider the FOV is `None` (bearings unknown) unless the body sets `perception.fov_deg` per frame, or the caller passes `default_fov_deg`; a defaulted FOV tags every detection `fov_assumed`.
* `EntitySizeTable.player_eye_height(sneaking=None)` returns the SMALLER (sneaking) eye height when the sneaking state is unknown, and `None` when that fact is missing. `player_eye_height(sneaking=False)` is the old standing value.
* `SceneContext.keep_lines` is replaced by `SceneContext.crosshair` (a `CrosshairGeometry`). `DetectorSourceConfig.center_exclusion_per_gui` is replaced by `crosshair_half_len_per_gui`, `crosshair_half_width_per_gui` and `gizmo_radius_per_gui`.
* `HitboxExtractor.extract(..., crosshair=None)`; `HitboxBox.cut` / `.truncated`; `HitboxClassifier.classify(..., camera=None, facing=None)` and `HitboxClass.distance`; `hitbox_detections(..., frame_size=None)` and `HitboxDetections.gaze`; `dragon_part_detections(..., cfg=None)`.
* `region_to_observation(..., plane_above_feet=None, distance_known=True, edge_confidence_mult=0.85)`; `HazardRegion.touches_bottom`.
* `ViewHints.sneaking`, `.debug_screen`, `.fov_assumed`.

### API changes after the live bring-up (2026-10)

* `HitboxExtractor.extract(..., hitboxes_on=None)`; `HitboxScan.rejected`, `.pattern_found`; `HitboxBox.pattern`; `HitboxConfig.key_other_max`, `.max_line_px`, `.min_straight`, `.min_segment_px`, `.require_pattern`, `.blue_min_px` (and stricter `white_min` 232, `grey_tol` 24, `key_min` 200, `key_margin` 150); `line_masks`, `stroke_limit`, `straight_fraction`.
* `DetectionSource.hitboxes_on`; `SceneContext.gui`, `.gui_screen`; `DetectorSourceConfig.auto_gui_mask`, `.gui`.
* Lava / fire / magma: `ColourBook.from_assets` gives `SignatureModel`s (a `HazardSignature` measured from lava_still, fire_0 + fire_1, magma); `ColourBook.defaults()` lava / fire are `SignatureModel`s from the recorded texture statistics (`HazardSignature.default`). `signature_for(name, model)` derives a signature from a palette / HSV model. `HazardConfig`: colour work now SUBSAMPLES (`scale`), new `surface_ring_small_px`, `fallback_contrast_s`, `crack_base_ring`, `particle_h`, `particle_min_s`, `particle_min_v`, `particle_min_px`, `particle_surface_frac`, `particle_flame_radius`.
* `HazardRegion.touches_bottom` is also set when the region continues under an excluded overlay that reaches the frame bottom (the HUD).
* `synthetic`: `draw_entity_hitbox` always draws the blue look line (`look_line=False` to omit it), `draw_box_hitbox`, `draw_look_line`, `procedural_texture`, `texture_frame`, `fill_world_quad_texture`, `draw_texture_rect`, `draw_text_line`, `draw_f3_columns`, `draw_hud`, `draw_toast`, `draw_container_panel`.

### Detection classes emitted

* **Hitbox evidence.** Only the F3+B pattern counts: pure-white strokes no thicker than the client's line width (1 px on macOS), long and straight, with the red eye-height line or blue look-line pixels on the box. A box cut by the frame, an overlay or the gizmo may have lost those lines; it is kept only when the body says F3+B is on or another box in the same frame shows the pattern. Without any pattern the frame reports no boxes and `DetectionSource.hitboxes_on = False` (detail "hitboxes not seen").
* **Entities.** The hitbox route emits `entity.minecraft.<name>` when a classification is unique, otherwise `hitbox.entity` with the tag `ambiguous`. A box cut by the frame edge or an overlay exclusion is `hitbox.entity` with the tag `truncated` and `distance_est=None` (bearing only). The learned route emits the class map's `cls`.
* **Head regions.** `hitbox.head.<name>` (or `hitbox.head`) is the region above the red eye-height line. Not emitted for a box cut at the top.
* **Enderman gaze regions.** `hitbox.gaze_cone.enderman`, one per living enderman box, tag `gaze_cone`. `center_px` is the enderman's eye; the bbox encloses the cone in which a crosshair provokes it (1.16.1 stare test `look . to_eye > 1 - k/d`, half-angle `acos(1 - k/d)`, `k` = fact `enderman.stare_tolerance`, `d` = eye-to-eye distance). At range the cone covers the torso, so skills must keep the crosshair outside this bbox, not just outside the head. Unclassified living boxes when endermen are possible, and cut boxes, get a conservative region with `possible_enderman` and `gaze_cone_unknown_distance` (cone at `gaze_min_distance_blocks` plus the widened box). Without the tolerance fact the region is the widened box, tag `gaze_cone_unknown_tolerance`. Beyond the `enderman.provoke_look` range no region is emitted.
* **Dragon.** The main white box gives `entity.minecraft.ender_dragon`. Each green part gives `hitbox.dragon.part` (tag `truncated` when cut). `hitbox.dragon.head` is emitted only when exactly one whole square-ish part has a neck-sized part attached to it (implied distances from `dragon.part_sizes` consistent, 3D centres attached, one-to-one pairing); tags `head_hypothesis` and `neck_checked`, confidence 0.55.
* **Crystals.** `entity.minecraft.end_crystal`, with exactly one of `on_pillar` / `pillar_unknown` / (neither: checked, not on a pillar) and one of `caged` / `cage_unknown` / (neither: checked, not caged). Unknown means no colour model, a box too small to resolve bars (`cage_min_box_px`), or the strip / ring out of frame.
* **Dragon breath.** `hazard.dragon_breath` comes from flat area-effect-cloud hitboxes in the End, with a ground distance to the cloud's lowest visible edge. A cloud cut by the bottom or a side of the frame (for example while standing in it) reports `distance_est=0.0` with tags `truncated` and `truncated_near`; a bottom/side-cut, non-living, wider-than-tall box wholly below the horizon is treated as such a cloud. Feeds `alarm.dragon_breath` (1 block).
* **Colour-mass bearings.** `structure.bastion`, `structure.fortress`, `biome.warped_forest` and `biome.basalt_deltas` (an AVOID cue) are produced in the Nether only, with the tag `colour_mass` and no distance. The bastion cue is suppressed when basalt mass is at least half the blackstone mass, and carries `basalt_unchecked` (half confidence) without a basalt model.
* **Common tags.** `hitbox_visible`, `living`, `learned`, `truncated`, `pitch_assumed_level` (camera pitch unknown, so the bearing assumes a level camera) and `fov_assumed` (the FOV came from a configured default, not a per-frame hint).

### Hazard observations

* Lava, fire, magma regions: nearest point, bearing, and a LOWER-BOUND distance to a plane `HazardConfig.raised_plane_blocks` (1 block) above the feet, using the conservative eye height (sneaking height unless the body says it is standing). A region touching the frame bottom, or continuing under the HUD strip to the frame bottom, reports 0.0 with confidence x0.85.
* Recognition (`HazardSignature`, measured from the jar textures; recorded defaults without the jar):
  * **Lava**: texels H 6.5-19.5, S 177-251, V 111-240 (face shading 0.55-1.03 of lava_still's V 202-233), and over the surface around the region a median hue of 8-12.5 and median saturation >= 222. Rejects orange terracotta (S 196), red sandstone / red sand (S 210), shroomlight (S 199, V 254), orange wool / concrete (hue 13, concrete S 255), pumpkins and hay (hue 16-24), oak planks and doors (hue 18, S 130), and the scene seen through F3 boxes (desaturated).
  * **Fire**: deep-orange flame texels (H 9.5-23.5, S >= 193, V 150-238: the fire models are unshaded) with median S >= 236 and hue 12.5-18, plus the white-hot core (white pixels >= 3 % of the region). Torches render brighter (V 252) and yellower, pumpkins / honeycomb / jack o'lanterns have no white core.
  * **Magma**: the dark-red base (H 178-2, S 129-185, V 32-118) finely mixed with the bright cracks (31-75 % / 7.5-75 %); netherrack alone has no cracks. Lava regions are claimed first, so lava in a netherrack floor stays LAVA; a thin lava-coloured streak in magma-base pixels is a crack.
* Lava particles (`LavaParticleDetector`): specks in the dripping-lava colour (hue 3-10.5, S >= 200, V >= 150, at least 2 x 2 px) away from lava surfaces, kind LAVA, `distance_est=None`, confidence at most `0.35 x` the model's scale. Lava EMBER particles share the torch flame particle's texels, so specks with white / yellow flame or petal pixels around them are dropped (torches, lanterns, fire tips, dandelions), as are texels of an orange surface. Consumers should treat specks as "hidden lava may be near" cues.
* Void edges: feet-plane distance (an edge below the feet reads nearer), 0.0 when touching the frame bottom.
* Learned `hazard.*` classes through `ClassSpec.hazard`, with the same planes and the frame-bottom rule.

### `Frame.meta` keys the pixel body should set (M07)

`perception.fov_deg` (every frame: the body switches between `fov_normal` and `fov_alignment`), `perception.facing` (from the latest F3 reading), `perception.position` (F3 XYZ), `perception.dimension`, `perception.hitboxes_on`, `perception.scene_visible` (False while any GUI screen is open), `perception.exclude_rects` (the pixel body sends the HUD strip, plus both F3 columns only while the F3 state is unknown: the F3 line boxes are measured per frame, see GUI exclusion), `perception.sneaking` (the body holds the sneak key), `perception.debug_screen` (the F3 screen is shown, so the axis gizmo replaces the crosshair; True with no F3 line measurable excludes both F3 bands). A custom `HintProvider` can replace them. Without hints the sources still work, failing closed: no FOV means no bearings, no facing means relative bearings and unknown ground distances, unknown sneaking means the smaller eye height. The GUI is excluded even without `exclude_rects` (see GUI exclusion below); `Frame.gui_scale` should be the real GUI scale (without it the "Auto" rule is used for the HUD geometry).

## GUI exclusion

`SharedPerception.context` adds `gui_exclusion(frame, gui_scale, debug_screen=hints.debug_screen)` to the body's `exclude_rects` on every informative frame:

* **HUD** (fixed vanilla geometry): hotbar, both off-hand slots, XP bar and the status rows, `[sw/2 - 121, sw/2 + 121] x [sh - 53, sh]` GUI px.
* **F3 line boxes** (`f3_line_rects`, pixels at the fixed DebugHud layout): line `i` of either column is drawn at `y = 2 + 9 i` GUI px on its own translucent box (`0x90505050`: every non-glyph pixel is at most ~156 per channel whatever the scene). A line is found from its box padding column (`x = 1`, or `sw - 2`: box-dark in all nine rows) and the glyph columns from the text origin (end), across gaps of at most 12 columns; a glyph column must hold a box-dark cell (so snow, sky or quartz beside a line never extends it) and the glyphs at the anchored end must fill whole `gs x gs` pixel blocks (a wrong GUI scale finds nothing). Only the boxes (plus one GUI px) are excluded: the scene between the line ends, below the columns and the whole centre stays usable. With `debug_screen=True` and no line at the hinted scale, the other scales are tried; with none at any, both F3 column bands are excluded (`f3_column_rects`, `.f3_fallback`, and the hazard reading says so). Live 2026-10-09 (1708 x 960, GUI 3): the body's half-frame F3 columns left 4.4 % of the frame verified and never the crosshair cell (0/95 frames); the line boxes leave 28.9 % and the crosshair cell 95/95, every F3 line the body's F3 reader decodes masked (4438/4439 fully, the last 98.9 %), no lava / fire / magma region from the text, its boxes or the gizmo (127 frames), real lava still found (`live/checks/f3_mask/`).
* **Overlay text** (pixels): GUI cells (one centre sample per GUI pixel) in the text colours (F3 grey #E0E0E0, white, the saturated formatting colours) grouped into rows 5-9 GUI px tall, merged per line and grown to the translucent box behind them. White rows must look like text (separate glyphs at most 7 cells wide) and carry the #3F3F3F drop shadow, or (subtitles) sit at the right edge in a dark box, so white hitbox lines are never mistaken for text. Rows at the screen centre (crosshair, gizmo) are ignored. F3 rows at the left edge start at x = 0, rows at the right edge reach it, white rows at the left edge are chat and span the chat width.
* **Toasts** (pixels): a uniform one-GUI-px outline (left column and top row) of a 160 x 32 frame in a top-right slot, also while sliding in.
* **Container panels** (pixels): a #C6C6C6 area at least 120 x 60 GUI px. Unless the body says the scene is visible, a panel makes the readings UNKNOWN ("a GUI screen covers the 3D view").

## Live validation (2026-10, user's Mac, 49 frames)

Frames: 2992 x 1800 content (Retina) at GUI scale 7 and 5, plains village, a house interior, the Game Menu; no lava, fire, magma or portal, F3+B off. Check script (outside the repo): `scratchpad/live/vision_check.py`, run in two modes: `raw` (no exclusion rects, no scene-visible hint, F3+B unknown) and `body` (the body's F3 / HUD rects, scene visibility from the screen classifier).

| | before | after |
|---|---|---|
| raw: hazard regions / specks / detections | 588 (capped at 12 per frame) / 293 / 3039 | 0 / 0 / 0 |
| body: hazard regions / specks / detections | 564 / 146 / 248 | 0 / 0 / 0 |

`DetectionSource.hitboxes_on` is False on every in-game frame. Median vision time per frame at 2992 x 1800 is about 130 ms for both channels (hitbox line masks at full resolution dominate).

## Fail-closed behaviour

* **No frame.** The reading is UNAVAILABLE.
* **Blank or uninformative frame, or a GUI covering the view.** The reading is UNKNOWN. This is the acceptance test "classical detectors give UNKNOWN on blank frames".
* **Learned detector unconfigured.** `OnnxDetector` and `TorchDetector` raise `NotConfigured`, naming the config key, or naming `onnxruntime` / `torch` when the package is missing, or `class map invalid: ...` when the class map is unreadable, malformed or for another version (so body construction never crashes on it). The sources degrade to classical CV only: the detail says so, the reading's completeness confidence is lower, and `NotConfiguredEncountered` is published once.
* **Learned detector failure at run time.** The sources return classical results with the error in the detail (HazardSource adds "drops not checked"). A weights load failure (`NotConfigured` from `_load`) disables the detector at once; `max_learned_failures` (3) consecutive inference errors disable it too. A disabled detector is never retried per frame, is published once and shows as UNAVAILABLE in the doctor rows.
* **No colour model for a cue.** The cue is skipped, and the health report shows it as NOT_CONFIGURED. HazardSource is UNAVAILABLE when there is no lava/fire model and no learned detector. EyeTrackSource is UNAVAILABLE without an eye-sprite model. An uncalibrated lava/fire model multiplies the hazard reading's completeness by its confidence scale, so an empty list is LOW_CONFIDENCE, never a confident "no lava".
* **Missing size facts.** The box is reported as `hitbox.entity` with `distance_est=None`. Missing player eye-height facts make hazard ground distances unknown, and the reading detail says so.
* **Cut boxes.** Never named, never given a distance (see Detection classes).
* **FOV.** No FOV: no bearings ("FOV unknown" detail). A configured default FOV: tag `fov_assumed`, detail note, and the eye-track reading's confidence is halved.
* **Void edges.** Checked only with a calibrated `void` model (and the facing) or a learned VOID hazard class. Without either, End hazard readings are capped at `void_unchecked_coverage` (LOW_CONFIDENCE) after the learned branch, and the detail says so.
* **Drops.** There is no classical detector for drops. They come only from the learned `hazard.*` classes, mapped through `ClassSpec.hazard`.

## Design notes

* **Bearing math.** The client's FOV option is the vertical FOV. The focal length is `f = (H/2)/tan(vfov/2)`. Rays go through the exact camera basis (forward, right `(-cos yaw, 0, -sin yaw)`, up), so offsets are exact for any pitch. Tests round-trip world points against `rsg.core.units.facing_to` to 1e-6 degrees at FOV 70 and 30. When the facing is unknown, a level camera is assumed and the detection is tagged.
* **Crosshair.** Only the thin strokes are masked (`CrosshairGeometry`): the plus (one GUI pixel thick, about 15 GUI pixels across, padded) for every line mask, and the F3 axis-gizmo disc for the red/green/blue masks while the debug screen is or may be shown. White lines that cross a bar are re-joined; the sides are read before masking and only short runs are bridged, one-to-one, so the two parallel edges of a narrow box around the crosshair are not filled into a block. An enderman centred on the crosshair is one named detection with a correct distance at 12-45 blocks (tested through DetectionSource). The arms are not treated as truncation: they are thinner than a box edge plus its dilation, and bridging restores crossing lines. With the gizmo, a box overlapping the disc whose red eye line is not visible is reported cut ("gizmo") because its living state is unknown.
* **Truncation.** A box is cut on a side when its bbox is within `line_px + dilate_iter + 1` pixels of the frame border there, or when its outline (grown by that margin) touches an excluded overlay pixel near that side; contact elsewhere is "interior".
* **Classification.** For each candidate, `perspective_fit` places the fact-sized AABB on the box's bearing, solves the range so the projected height matches the observed outline height (fixed-point iteration), and takes the projected aspect (and eye-line ratio) through the real `CameraModel`. With the facing known the world-axis orientation is exact; otherwise the camera yaw is sampled over 0-45 degrees. The band is widened by `aspect_tol` plus a per-side pixel error. The fit also gives the distance. Tests cover pitch -36 to 60 degrees at 6-15 blocks. The orthographic `aspect_range` remains only for the no-camera case.
* **Distances.**
  * From height: for a vertical segment, `tan(dep_bottom) - tan(dep_top) = H / D` exactly; hitbox distances use the perspective fit (within 12% on synthetic frames at 6-50 blocks).
  * Ground plane: `(eye_height - plane) / tan(depression)`. For lava/fire/magma the plane is one block above the feet, so lava up to a block above the feet is never reported too far. It is not a bound for lava on a higher ledge, which can still read too far. Void edges use the feet plane, which errs nearer only for edges at or below the feet. The eye height is the sneaking one unless the body reports standing (1.62/1.27 would otherwise overstate every distance by about 28%).
  * Regions cut by the frame bottom report 0.0.
* **Eye tracker.**
  * With the camera model and facing known, "near", "still" and "fell" are evaluated in WORLD angles, so turning the camera during flight or hover (the alignment procedure) neither ends nor restarts a throw. A miss while the eye's last world direction is outside the current view counts as out of view, not vanished (UNKNOWN after `out_of_view_frames`). Without the facing the tests fall back to pixels.
  * The behaviour (rising or sinking) is the sign of the least-squares elevation slope over the second half of the flight.
  * Time comes from game ticks when known. A frame whose tick is unchanged (paused world) never advances the state machine.
  * `aligned_facing` is the absolute ray to the hovering sprite, at the sample nearest the crosshair. `alignment_error_deg` adds in quadrature: centroid uncertainty, FOV calibration error times the offset, F3 facing quantisation (`facing_quantum_deg` = 0.1, `q/sqrt(12)` per axis) and the facing change since the previous frame (a possibly lagging hint).
* **Colour models.**
  * Lava, fire and magma use `HazardSignature`s measured from the jar's own (animated) textures, not palettes (see Hazard observations).
  * Other palettes are k-means centres of the jar's own textures (`ColourBook.from_assets`), with lighting invariance via a clamped brightness scale. The bastion palette uses bastion-only textures (polished / cracked / chiseled / gilded blackstone and polished blackstone bricks); natural blackstone is excluded. A `basalt` palette (basalt side/top) gates the bastion cue. Blackstone and basalt are close in colour; when the basalt model also matches blackstone the bastion cue is suppressed, which is the safe direction.
  * Palette masks use a 32x32x32 lookup table; signature masks use OpenCV HSV on the subsampled frame.
  * The uncalibrated defaults exist only for hue-distinctive cues: lava and fire (signatures from the recorded texture statistics), warped, eye sprite and purple particles (HSV boxes). They carry a `confidence_scale` below 1 and report DEGRADED in the health rows.
* **Tracker.** Matching runs within a class family (`hitbox.entity` with any `entity.minecraft.*`, `hitbox.head` with any `hitbox.head.*`); a generic class matches a specific one, two different specific classes never match, and a track keeps the most specific class.
* **Throughput.** On a 1280x720 synthetic frame the medians are about 10 ms for detections, 5 ms for hazards (with the particle pass) and 2 ms for the eye track. The test bound is a generous 60 ms.
* **Shared state.** The three sources share a `SharedPerception`. It builds the per-frame context (hints, camera, quality, masks, crosshair geometry) once, and runs the learned detector once per frame in a worker thread.

## Review round: issues and resolutions

All critical, major and minor findings were fixed; none were rejected. Where the fix differs from the suggestion:

* **Crosshair square (critical).** Fixed with thin strokes plus bridging. Components touching the crosshair arms are not marked truncated (the suggestion allowed "correct class or truncated"). The arms are thin and bridged, and marking every box through the screen centre as cut would discard the entity being aimed at. The gizmo case is marked cut when it may hide the eye line.
* **Classical truncation.** `HitboxBox.cut`; cut boxes give `hitbox.entity` + `truncated`, no distance. Tests cover top, bottom, both sides, an exclusion rect, and exclude rects through `Frame.meta`.
* **Eye ego-motion.** World-angle tracking plus the out-of-view rule.
* **Lava plane.** Raised plane (one block, a geometric margin in `HazardConfig`), documented as a lower bound only up to that height.
* **Perspective aspect band.** `perspective_fit`.
* **Class map errors and retry storm.** `load_class_map` raises NotConfigured; `_load` wraps weight errors as NotConfigured; SharedPerception disables after a load failure or 3 consecutive errors.
* **FOV default.** Both parts: default None (fail closed) and opt-in `default_fov_deg` with the `fov_assumed` tag.
* **Crystal unknowns.** `pillar_unknown` / `cage_unknown`, including small boxes and out-of-frame strips.
* **Hazard coverage.** Uncalibrated lava/fire models scale coverage; the void cap applies after the learned branch unless the class map has a VOID class.
* **Tracker families.** Implemented.
* **`min_dragon_parts`.** Used.
* **M01 schema.** `entity.<name>` dict facts are read first; the test fixtures use that shape.
* **Sneak eye height.** `ViewHints.sneaking`, `perception.sneaking`, conservative default; docs corrected.
* **Cut flat clouds and bottom-touching regions.** 0.0 distances. Side cuts are included for clouds, because a cloud continuing past a side edge can reach the player too.
* **Gaze cone.** `hitbox.gaze_cone.enderman`.
* **Lava particles.** `LavaParticleDetector`. The optional `hazard.lava_drip` "under a ceiling" detection was not added: it needs block geometry the classical path cannot see.
* **Bastion vs basalt delta.** Implemented as above.
* **Eye drop test and quantisation.** World angles and the error budget.
* **HazardSource learned error.** Reported.
* **Core change request.** Completed below.
* **Dragon head perspective.** Neck check with part-size facts, 3D attachment, one-to-one pairing.

## Open items and validation needed (practice mod / M20)

1. Several rendering details are unverified on a live 1.16.1 client: the F3+B line colours, the stroke width (`HitboxConfig.line_px`), whether the eye-height box and look line are drawn as assumed, the crosshair size and exact pixel position (`crosshair_*_per_gui`), and the axis-gizmo reach and colours (`gizmo_radius_per_gui`). Validate on the practice mod with known entities and calibrate.
2. The completeness priors `classical_only_coverage = 0.5` and `learned_coverage = 0.8` are placeholders. M19 should replace them with measured recall.
3. Sprinting and speed effects change the effective FOV. Bearings assume the hinted FOV, and the throw and alignment procedures stand still.
4. Nether fog limits colour-mass bearings to near and mid range. The cue is a bearing to investigate, never proof that a structure exists.
5. In 1.16.1 the dragon head box sits at the front of the neck box (as recalled), so their outlines usually merge on screen and no classical head is named; the learned `hitbox.dragon.head` class covers that case. The part geometry must be validated (V06 area).
6. A classical crystal detector without hitboxes is not implemented. The learned detector covers that case.
7. The lava raised plane makes distances pessimistic (lava 6 blocks away at feet level reads about 2.3 blocks standing, about 1 block when the sneaking state is unknown). M07 should report the sneaking state so that the standing height can be used when it is safe.
8. Lava-particle specks: only drips are detectable; embers look exactly like torch flame particles and are dropped with them. Calibrate on practice-mod lava lakes.
9. Live true positives are still unverified: the signatures come from the jar textures under the vanilla face shading, and the tests texture-map those textures, but no real lava, fire, magma or F3+B frame has been captured yet. Capture lava (still and flowing, top and side faces, day and night, Nether fog), fire, magma, and F3+B on endermen / crystals / the dragon on the practice mod and run `vision_check.py` on them.
10. Far grazing lava (a 3 x 3 pool beyond about 40 blocks is 1-3 px tall) and Nether-fogged lava (hue pulled below 8, saturation down) are not detected; mipmapped far lava is uniform (H 11, S 233) and still passes when big enough.
11. Lava inside a magma field is reported as MAGMA (one region); lava in a netherrack floor stays LAVA. Orange wool / concrete next to lava merge into the lava region (its nearest point may then be the block's).
12. The GUI mask assumes the vanilla layout at the frame's GUI scale. A wrong `Frame.gui_scale` misplaces the HUD strip (the Auto rule is used only when it is missing); the text detector needs the content area cropped at the GUI pixel grid (the shell's crop is).
13. A cut box with no visible red / blue line is dropped unless F3+B is known to be on; the body should pass `perception.hitboxes_on` after pressing F3+B (the End skills do), or rely on another whole box in the frame.

## Requests to other modules

* **M01 knowledge.** The `entity.<name>` = `{width, height}` dict facts are what this module reads (no change needed). Please add an optional `eye_height` key to `EntityValue` where a cited source exists (minecraft-data has none), for at least enderman, player, blaze, piglin, zombie, skeleton. Candidates per dimension are in `DEFAULT_CANDIDATES` in `rsg/perception/detector/sources.py`.
* **M07 body_pixel.** Wire `HintProvider` from the latest F3 reading, the FOV the body set itself (every frame), ScreenSource (`scene_visible`), whether the sneak key is held (`sneaking`), whether the F3 screen is shown (`debug_screen`), and the M03/M04 overlay rectangles. Pass `calibration_colours` from the calibration store, using the `ColourBook.from_mapping` format: `{name: {kind: palette|hsv, ...}}`, including a `basalt` model.
* **M21 training.** `rsg/training/label_projection.py` reads the sneaking eye height as `entity.player.eye_height_sneaking`. This module reads `entity.player.sneak_eye_height` (proposed below) and accepts that alias; please switch to the core id once it lands.
* **M14 / M15 skills.** Keep the crosshair outside `hitbox.gaze_cone.enderman` boxes, treat `truncated` boxes and `*_unknown` crystal tags as unknown, and treat `hazard.dragon_breath` with `truncated_near` as adjacent.

## Core change request

**What.** Add four facts to `rsg/core/data/facts_core.yaml`.

```yaml
  - id: entity.player.eye_height
    title: Player standing eye height above the feet (camera height)
    value: 1.62
    unit: blocks
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Player
    status: cited
    safety_relevant: true
    notes: Ground-plane distances to lava, void edges and dragon breath use it; minecraft-data has no eye heights.
  - id: entity.player.sneak_eye_height
    title: Player eye height above the feet while sneaking (camera height)
    value: 1.27
    unit: blocks
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Sneaking
    status: cited
    safety_relevant: true
    notes: The playbook sneaks near every lava edge and drop; hazard distances use the smaller eye height unless the body reports standing.
  - id: enderman.stare_tolerance
    title: Enderman stare test tolerance k (provoked when look . to_eye > 1 - k / distance)
    value: 0.025
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Enderman
    status: untested
    conservative_value: 0.05
    safety_relevant: true
    test_ref: tests/perception_detector/test_hitbox_geometry.py::test_gaze_cone_follows_the_stare_rule
    notes: Recalled from EndermanEntity.isPlayerStaring; the cone half-angle is acos(1 - k/d). A larger k gives a larger, safer cone. Validate by staring at an enderman at 10 and 40 blocks on the practice mod.
  - id: dragon.part_sizes
    title: Ender dragon sub-hitbox sizes as [width, height]
    value: {head: [1.0, 1.0], neck: [3.0, 3.0], body: [5.0, 3.0], tail: [2.0, 2.0], wing: [4.0, 2.0]}
    unit: blocks
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Ender_Dragon
    status: untested
    conservative_value: {head: [1.0, 1.0], neck: [3.0, 3.0], body: [5.0, 3.0], tail: [2.0, 2.0], wing: [4.0, 2.0]}
    safety_relevant: true
    test_ref: V06
    notes: Recalled values; gates the dragon-head distance used for bed placement. A smaller head size is conservative (nearer distance estimate). Confirm on the practice mod with F3+B.
```

**Why.** The player's eye heights drive every hazard ground distance (`alarm.lava_in_view` uses `distance_est`), and minecraft-data has no eye heights, so the M01 import cannot supply them. The stare tolerance sizes the enderman gaze region. The part sizes give the dragon-head check and distance. Until these facts exist the module reports those distances as unknown (`None`) and the gaze regions as conservative boxes. It never uses a literal in their place. The tests supply the facts through fixtures.

**Workaround in place.** `EntitySizeTable` looks the facts up by id and returns `None` when they are missing. The health report flags each missing fact.
