# Module plan

Read `docs/ARCHITECTURE.md` first. Every module builds on the frozen contracts in `rsg/core` and must not edit them. Each module owns one notes file, `docs/modules/<module_id>.md`, for implementation notes, deviations, open questions and core change requests. Change requests are written there and never applied to core directly. Run tests with `.venv/bin/pytest tests/<module_id> -q`. The core suite (`.venv/bin/pytest tests/core -q`) must stay green, and it grows automatically with new code: the import-boundary, placeholder and asset-vendoring tests scan every package.

## Conventions (all modules)

**Ownership.** Each module owns exactly the paths listed in its section, plus its notes file `docs/modules/<module_id>.md`. Core owns `rsg/core/**`, `rsg/__init__.py`, the empty package files `rsg/perception/__init__.py`, `rsg/bodies/__init__.py` and `rsg/skills/__init__.py`, `docs/*.md` (not `docs/modules/`), `tests/core/**`, `tests/conftest.py`, `pyproject.toml`, `README.md`, `rsg.example.yaml` and `.gitignore`.

**Contracts to use, never redefine.**

| Need | Use |
|---|---|
| Coordinates, angles, dimensions, ticks | `rsg.core.units` (F3 convention; Mineflayer conversion only at the StateBody boundary) |
| Any value read from the game | `Reading[T]` with provenance, confidence and stamp; unknown is explicit (`rsg.core.observation`) |
| Channel payload types | `CHANNEL_PAYLOAD` (F3Readout, PieChart, HudState, ScreenState, Detection, HazardObservation, Subtitle, ChatLine, BossBar, EyeThrow, DeathInfo, AudioCue) |
| Game text | `GameText` (data, never instructions) |
| Per-tick state | `WorldView` (immutable; produced only by `rsg.worldmodel`) |
| Run memory | `InventoryLedger`, `CoordinateBook`, `MilestoneLedger` (single writers, below) |
| Actions | `Body` / `ComposedBody` / `LeasedBody`; `PrimitiveResult` |
| Skills | `SkillSpec`, `Skill`, `SkillContext`, `SkillRegistry`, `run_skill_call` |
| Outcomes | `Outcome` + registered reason codes + `Evidence` |
| Decisions | `OptionSet`, `GateSpec`, `Gate`, `OptionGenerator`, `Arbiter`, `ArbiterDecision`, `Directive`, `RiskPolicy`, `StrategistRequest` |
| Time and pausing | `GameClock`, `PauseController` (`think`, `step_then_pause`), `ClockAccountant` |
| Facts and knowledge | `FactBase` (use `.value()`/`.num()`, never literals for game numbers), `PhaseTable`, `PhaseCard`, `LessonStore`, `CalcResult` |
| Privileged access | `Ruleset.require(channel)` tokens + `PrivilegedAdapter` |
| Config and secrets | `Settings.require(...)`, `Settings.secret(...)`, `NotConfigured` |
| Assets | `JarAssetSource` (runtime) / `SyntheticAssetSource` (tests) |
| Logging | `EventBus.publish(<typed event>)`; never print |
| Test doubles | `rsg.core.testing` (ManualTickSource, RecordingActuator, ScriptedSource, build_test_harness, make_view, ok) |

**Fail closed.** A missing dependency raises `NotConfigured` (or returns an explicit UNAVAILABLE status). Placeholder classes carry `@placeholder(component, enable)` and never return fabricated data. `tests/core/test_placeholder_lint.py` enforces this across the package. Heavy ML imports (torch, onnxruntime) go inside functions, and such code is marked `@untested(...)`.

**Names are contracts.**

* Skills: `<namespace>.<name>`. Namespaces: `motor`, `reflex` (M10), `survival` (M12), `overworld`, `portal` (M13), `nether` (M14), `endgame` (M15).
* Reason codes: register at import time with `register_reason_codes(<namespace>, {...})`.
* Predicates: `supervisor.*` (M16), `gates.*` (M11), and others under the module namespace.
* Events: modules may add `rsg.core.events.Event` subclasses with a namespaced `kind` (for example `nether.bastion_classified`); duplicate kinds raise at import.
* Extras: new perception outputs go in `Observation.extras` / `WorldView.extras` under a namespaced key (for example `perception.fov_detected`), never as new core fields.
* Required names from core data, which each owning module must register and test:
  * Fallback skills (`phases.yaml`, owned by the namespace's module): `overworld.staircase_down`, `survival.sleep_or_seal_in`, `nether.search_step_out`, `survival.break_line_of_sight`, `survival.seal_and_eat`, `endgame.remeasure_stronghold`, `endgame.stronghold_backtrack`, `endgame.end_bridge_west`, `endgame.end_staircase_west`, `endgame.respawn_and_reenter`, `survival.death_recovery`.
  * Invariant actions (`invariants.yaml`): `survival.bank_or_retrieve`, `endgame.fill_frames_but_one`, `survival.bank_objectives`, `survival.set_respawn`, `survival.place_spare_kit`, `survival.eat`, `survival.reinforce_shelter`.
  * Gate exceptions (`gates.yaml`): `endgame.perch_bed`, `endgame.caged_crystal`, `nether.enderman_cell_hunt`, `overworld.enderman_cell_hunt`.
  * Reflexes (`alarms.yaml`, M10): `reflex.retreat_and_eat`, `reflex.creeper_evade`, `reflex.break_line_of_sight`, `reflex.lava_ledge_guard`, `reflex.extinguish`, `reflex.water_bucket_save`, `reflex.breath_avoidance`, `reflex.enderman_water_or_roof`.
  * Route ids (supervisor sub-routes, `phases.yaml`): `overworld.structureless`, `portal.cave_lava`, `pearls.barter`, `pearls.next_source`, `pearls.warped_forest_endermen`, `pearls.overworld_endermen`. The supervisor maps each route id to the candidate skills listed on the phase card.

**Gate tag vocabulary.** Skills must declare these in `SkillSpec.gate_tags` whenever the skill can do the thing named:

| Tag | Meaning |
|---|---|
| `uses_bed` | places, clicks or sleeps in a bed |
| `melee_crystal` | attacks an End crystal in melee |
| `attack_dragon` | damages the dragon |
| `hide`, `enter_fountain`, `shelter` | breaks line of sight to the dragon |
| `jump_near_dragon`, `jump_attack` | jumps within 20 blocks of the dragon |
| `stand_on_pillar`, `climb_pillar` | stands or builds at height in the End |
| `pearl_throw` | throws an ender pearl |
| `leave_pillar_ring` | paths outside the pillar ring |
| `look_horizon_move` | moves with the camera above the horizon in the End |
| `look_at_enderman` | holds the crosshair on an enderman |
| `wear_pumpkin` | equips a carved pumpkin |
| `sword` | crafts, equips or uses a sword |
| `deflect_fireball` | hits a ghast fireball back |
| `approach_piglins`, `barter`, `enter_bastion`, `loot_bastion`, `enter_treasure_room` | bastion and piglin interactions |
| `open_chest`, `break_chest`, `break_gold_block`, `mine_nether_gold` | container and gold disturbance |
| `attack_piglin`, `melee_wither_skeleton`, `fight_blaze_open`, `attack_golem` | combat targets |
| `melee`, `combat` | any fighting |
| `dig_down_1x1`, `break_block_underfoot`, `break_block_overhead` | digging |
| `unsneaked_move_near_edge`, `sprint` | movement near edges |
| `lava_adjacent`, `cross_open_lava_unwalled`, `tunnel_1x2_plain` | lava work and Nether travel |
| `boat_drop` | descends by boat fall |
| `place_flammable_near_lava`, `place_lava_frame_cell` | portal casting |
| `shelter_1x1` | 1x1 or 1x2 seal-in |
| `store_irreplaceables` | puts pearls, rods, eyes, powder or fire-resistance potions into a container |

**Single writers.**

| Store | Writer | Others |
|---|---|---|
| WorldView, InventoryLedger, CoordinateBook | `rsg.worldmodel.WorldModel` | skills `propose_*` only |
| MilestoneLedger, phase, stage epoch, accepted directive, risk policy in force | `rsg.supervisor` | read via WorldView |
| GameClock pause state | `PauseController` (owned by the runner, driven by the supervisor) | read only |
| Facts | offline importer (M01, REVIEWER role) and validation overlays (M20, VALIDATOR role) | read only at run time |
| Lessons | run loop: candidates only (M18); offline reviewer: confirm, promote, expire (M01) | retrieved by M18 |

**Latency and sync.** Anything that touches the body is `async`. Perception sources take about 10-15 ms per channel per frame. Arbiter decisions stay under 250 ms. The strategist takes 3-5 s and never blocks. The supervisor ticks at 1 Hz and its alarms run at frame rate. Pure computation (calculators, parsers, gate predicates) is sync.

**Tests.** Tests live in `tests/<module_id>/`. Use pytest with `asyncio_mode=auto` and `--import-mode=importlib` (set in `pyproject.toml`), so test basenames may repeat across directories; shared helpers belong in the module's package, not in importable test modules. No network. No Mojang assets: generate synthetic atlases and icons with `SyntheticAssetSource`. External-dependency tests carry `@pytest.mark.untested_integration` and skip unless the relevant env var is set. Prefer SimBody scenarios (M09) and `rsg.core.testing` doubles.

**Research.** Each module reads the two reports (`reports/Minecraft RSG AI agent design.md`, `reports/Minecraft safe completion strategies.md`) plus the research notes named in its section, under `research_notes/`. Numbers come from facts and calculators. Wiki prose is never copied (see `docs/LICENSING.md`).

---

## M01 knowledge: facts, goal graph, phase cards, lesson review

* **Owns:** `rsg/knowledge/`, `data/facts/`, `data/cards/`, `data/lessons/`, `tests/knowledge/`.
* **Depends on:** core only.
* **Forbidden imports:** supervisor, strategist, bodies, skills. `rsg.knowledge.importers` and `rsg.knowledge.promote` are offline-only, and the ruleset import guard refuses them.
* **Deliverables:**
  * `facts.py`: `load_fact_base(settings) -> FactBase`, which combines the core facts, `data/facts/*.yaml` and the overlays in `paths.validation_results_dir`, plus a lint entry point.
  * `importers/` (offline, REVIEWER role, `Channel.FACT_WRITE` token):
    * `minecraft_data.py`: PrismarineJS minecraft-data 1.16.1 (MIT). Items, blocks (hardness, blast resistance), foods (food points and saturation), entity sizes.
    * `mcmeta.py`: misode mcmeta `1.16.1-data`. Loot tables, recipes, tags.
    * `jar.py`: the user's jar data pack via `JarAssetSource`.
    * All three write lint-clean `data/facts/*.yaml` (version 1.16.1, source URL, status `cited`/`calculated`). They raise NotConfigured when the paths are unset, and tests use tiny synthetic fixtures.
  * `goal_graph.py`: a prerequisite and recipe graph for route items (iron pickaxe, bucket, flint and steel, shield, stone axe, boat, bed (wool + planks), gold boots, crafting table, furnace, blaze powder, eye of ender, bow, arrows, food).
    * `plan(targets, have) -> Plan` returns raw materials, craft and smelt steps, and the recipe-book entries to click.
    * `missing_for_exit_gate(phase_spec, inventory_snapshot) -> list[ExitGateItem]` resolves `tag:beds` and `tag:boats`.
    * Must reproduce `kit.iron_ingots == 8`.
  * `foods.py`: food points (hunger + saturation) per item, and `food_points(inventory)` for the overworld exit gate (`food_points_min: 245`).
  * `cards.py` + `data/cards/<phase>.yaml`: nine `PhaseCard`s in our own words from the safe-completion playbook. Each is at most `PHASE_CARD_MAX_TOKENS`, its `deadline_ids` exist in `phases.yaml`, it lists `allowed_skills` and the route-id to skills mapping, and it has zero `lint_text_against_rejected_claims` hits.
  * `retrieval.py`: picks at most 3 focused modules (the phase card, lessons through `LessonStore.retrieve`, and fact snippets by id) for the strategist.
  * `promote.py` (offline CLI functions): list run-loop candidates; `confirm`, `promote` (two confirmations or a scripted test) and `expire` single-loss lessons through `LessonStore` with REVIEWER tokens. It never runs inside a run.
* **Acceptance tests:**
  * All cards load, stay within budget and are lint-clean.
  * The goal graph reproduces 8 iron for the kit and a bed from 3 wool + 3 planks.
  * Food points use imported values.
  * Importer fixtures produce lint-clean facts.
  * Promotion needs two confirmations.
  * Importers refuse to run without a FACT_WRITE token.
* **Research:** the safe report (all of it), `knowledge_heavy_harness_evidence.md` sections 4-8, `overworld_and_nether_entry.md`, `nether_bastion_fortress_pearls.md`, `stronghold_and_dragon_fight.md`, `survival_mechanics_and_safety_rules.md`.

## M02 calculators: barter, kills, eyes, explosions, falls, triangulation, structures, strongholds, loot

* **Owns:** `rsg/calculators/`, `tests/calculators/`.
* **Depends on:** core only.
* **Rule:** pure functions `fn(facts: FactBase, **kwargs) -> CalcResult` that list the `fact_ids_used`. Monte Carlo runs take a seeded RNG and record the seed. Nothing is hard-coded that a fact provides.
* **Deliverables and the report figures their unit tests must reproduce** (Monte Carlo tolerance about ±3% absolute on probabilities and ±5% on quantiles unless noted):
  * `barter.py`:
    * Ingots for 12 pearls at the median, 90% and 95%: 44 / 97 / 116. For 14 pearls: 52 / 107 / 128.
    * P(12 pearls) by gold blocks: 16 → 98%, 12 → 93%, 4 → 40%. P(14 pearls): 16 → 97%, 12 → 90%.
    * Fire resistance within 45 ingots 89%, within 64 ingots 95.5% (closed form).
    * About 75 string per 100 ingots.
    * 10 obsidian takes a median of 102 ingots.
    * Barter minutes per 100 ingots: 2 with 5 piglins, 10 with 1.
  * `kills.py`:
    * Endermen: 24 expected kills for 12 pearls; 32 kills give 94.5% for 12; 36 kills give 93% for 14.
    * Blazes: 14 expected kills for 7 rods; 20 kills give 94%.
  * `eyes.py`: Binomial(12, 0.1) missing frames, so 28% of portals need all 12. With 14 eyes the agent is safe after 4 throws 99.2% of the time and after 6 throws 96.5%. With 16 eyes, 99.7% after 8 throws. Also `eyes_needed(throws, confidence)`.
  * `explosion.py`: the formula plus the Easy rule `min(D, D/2+1)`, with exposure.
    * Bed: 36.5 / 26.7 / 18.3 at 0 / 2 / 4 blocks; 1 fully blocked.
    * Creeper: 22.5 / 17.5 at 0 / 1 blocks.
  * `fall.py`: `floor(d-3)` (cited), with `ceil(d-3)` as the planning bound; 23.5 blocks is lethal.
  * `triangulation.py`:
    * `two_ray(p1, yaw1, p2, yaw2)` uses the report formula and snaps to `(16i+8, 16j+8)`.
    * `range_error(aim_error_deg, baseline, distance)` gives about 420 at 1 km for a 17.5-block sidestep and about 25 for a 300-block baseline at 0.3°.
    * `BayesianSolver`: clean-room from the concepts in Ninjabrain's PDF. The prior uses first-ring strongholds (3 at 120°, ring band from the fact) and chunk snapping. The likelihood is a von Mises or normal angle error with an honest sigma. Output is the posterior over chunk centres with top-k probabilities. Also `suggest_next_throw(...)` for a roughly 300-block baseline across the bearing. Do not copy GPL code.
  * `structures.py`: Monte Carlo of 1.16.1 Nether placement (432-block regions, 23-chunk placement range, fortress 2/5, an assumed 16% basalt-delta bastion failure).
    * P(no fortress in the inner 4) = 0.13 (exact 0.6^4).
    * Nearest bastion: median about 275, P(<400) about 0.84.
    * Nearest fortress: median about 305, P(<400) about 0.75.
    * Best origin-to-bastion-to-fortress path: median about 635, p90 about 830 (±10%).
    * The ++ quadrant search order.
  * `strongholds.py`: Monte Carlo of the first ring. From the origin, median about 1,670 and p90 about 2,090 (±8%; the notes give a median of 1,595 from exactly the origin, so document the gap). From a blind portal at Nether radius 220, median about 1,080 and p90 about 1,770. Educated travel leaves a median of about 320.
  * `loot.py`: a chest simulation engine over 1.16.1 loot-table JSON (`GameDataSource`). 7+ iron: village weaponsmith plus golem 31%, shipwreck treasure 61%, buried treasure 74%, both 97%. Ruined portal: lighter 73%, gold armour piece 61%. Engine tests use synthetic tables, and real-table tests are `untested_integration` (they need the jar).
  * `dragon.py`: perch probability `1/(3+c)`; with 0 crystals, P(perch within 6 path ends) = 90%; perches needed (axe-only 4, with beds 2) from facts.
  * `tools.py`: a JSON-schema tool description for every calculator plus `call_tool(name, args) -> CalcResult`. The strategist exposes these, so numbers never come from recall.
* **Research:** the safe report (Pearls, Fortress, Exit and stronghold, The End, killer table), `nether_bastion_fortress_pearls.md` sections 2, 4, 5 and 7, `stronghold_and_dragon_fight.md` sections 1, 2, 3, 7 and 8, `survival_mechanics_and_safety_rules.md` section 4, `overworld_and_nether_entry.md` section 3.

## M03 perception_overlay: font OCR, F3, pie chart, subtitles, chat, boss bar, death text, calibration

* **Owns:** `rsg/perception/text/`, `rsg/perception/overlay/`, `rsg/perception/calibration/`, `tests/perception_overlay/`.
* **Depends on:** core only.
* **Forbidden imports:** bodies, worldmodel, skills, supervisor, strategist.
* **Deliverables:**
  * `text/`:
    * A bitmap-font renderer and matcher over an `AssetSource` (jar at run time, synthetic in tests): render at a GUI scale with shadow, match per line, handle the 1.16.1 F3 background boxes, and give per-line confidence.
    * `TextReader.read_lines(frame, region) -> list[(text, confidence)]`.
  * `overlay/f3.py`: parses the left and right F3 columns into `F3Readout`. Fields: XYZ (3 decimals), Block, the Chunk line (in-chunk x y z plus chunk coordinates), Facing (cardinal and yaw/pitch, 1 decimal), dimension id, `E: a/b`, the spawn-cap line (SC, M, C, A, W, misc), render distance from the `C:` line, light, biome, local difficulty and day, targeted block and fluid (position and id), fps.
    * Cross-checks: Block = floor(XYZ), and the Chunk line agrees with Block.
    * Implausible text gives UNKNOWN, never a wrong number.
  * `overlay/pie.py`: the Shift+F3 profiler legend gives `PieChart` (path, entries, percentages, digit indices).
  * `overlay/subtitles.py`: subtitle box lines with direction arrows give `Subtitle(text, key, direction, age)`. Keys come from a reverse map of the jar's `en_us.json`, never from recalled strings.
  * `overlay/chat.py`: chat, system and action-bar lines give `ChatLine(GameText)`.
    * Recognises the respawn message by lang key (`block.minecraft.set_spawn`) and the death messages (`death.*` keys).
    * Death cause classification: lava, void, fall, fire, explosion, mob, drowning, dragon, magic.
  * `overlay/bossbar.py`: boss bar name and fraction (dragon HP).
  * `overlay/death.py`: the death screen title plus the chat message give `DeathInfo` (channel DEATH).
  * `calibration/store.py`: `CalibrationStore` keyed by machine id plus `ClientSettingsProfile.calibration_key()`. It holds glyph scale and offsets, F3 geometry, the bastion entity-counter threshold (V09) and pie thresholds (V10), as JSON under `paths.calibration_dir`.
  * ObservationSources (`channel`, `provenance=PIXEL_OVERLAY`, `source_id`): F3Source, PieSource, SubtitleSource, ChatSource, BossBarSource, DeathSource.
* **Acceptance tests:**
  * Synthetic F3 screens (synthetic atlas plus synthetic lang, random coordinates, negative numbers, background noise, GUI scales 2 and 3) round-trip exactly.
  * Partial occlusion gives UNKNOWN.
  * `bastion_signal()` is computed.
  * Pie legend and subtitle round-trips.
  * Death-cause mapping.
  * Throughput under 15 ms per channel on a 1280x720 frame (benchmark with a generous bound).
* **Research:** design report "Perception: read the overlays with code"; safe report "Nether search", "Exit and stronghold", "Six builds"; `nether_bastion_fortress_pearls.md` section 2; `stronghold_and_dragon_fight.md` section 3; `rsg_speedrun_structure_and_requirements.md` section 4.

## M04 perception_hud_gui: HUD, hotbar/inventory/containers, recipe book, menus, settings verification

* **Owns:** `rsg/perception/hud/`, `rsg/perception/gui/`, `tests/perception_hud_gui/`.
* **Depends on:** M03 (`rsg.perception.text` for digits and labels).
* **Forbidden imports:** bodies, worldmodel, skills.
* **Deliverables:**
  * `hud/`: HUD bars and indicators into `HudState`.
    * Hearts (full, half, empty, absorption, poison and wither variants), hunger, air, armour, xp level, selected slot.
    * Hotbar and offhand `SlotReading`s: icons matched against jar item textures rendered at GUI scale; counts from font digits. Unknown and empty are distinct.
    * Effect icons, the fire / lava / underwater overlays, the attack-cooldown indicator, and mounted (boat).
  * `gui/`: `ScreenState`.
    * Screen classifier for every `ScreenType`.
    * Slot-grid geometry per screen and GUI scale, `SlotReading` per container slot, and the cursor stack.
    * Recipe book state and recipe buttons.
    * Widget rectangles with namespaced ids: `pause_menu.back_to_game`, `pause_menu.options`, `pause_menu.save_and_quit` (identified so InputPolicy can refuse it), `death.respawn`, `options.fov`, `inventory.recipe_book_toggle`, `recipe_book.recipe.<item>`, and so on.
    * `known_widgets()` for InputPolicy.
  * `gui/settings_check.py`: reads the options, video, controls and sound screens to verify `ClientSettingsProfile` (FOV, GUI scale, render and entity distance, brightness, subtitles, auto-jump, language, raw input). Returns a `SettingsVerification` report. Body M07 runs it before world load.
  * ObservationSources: HudSource (HUD, `PIXEL_HUD`) and ScreenSource (SCREEN, `PIXEL_GUI`).
* **Acceptance tests:** synthetic renders (synthetic icons and atlas) round-trip HUD values, stack counts and slot states; occlusion gives UNKNOWN; the screen classifier is correct on synthetic layouts; settings-verification parsing.
* **Research:** design report Perception; safe report Overworld (recipe book) and Six builds; `learned_pixel_agents_prior_art.md` section 7 (GUI difficulty); `survival_mechanics_and_safety_rules.md` sections 2-3.

## M05 perception_detector: learned detector interface, classical CV, eye tracker, hazards

* **Owns:** `rsg/perception/detector/`, `rsg/perception/vision/`, `tests/perception_detector/`.
* **Depends on:** core only.
* **Deliverables:**
  * `detector/`:
    * A `Detector` protocol.
    * `OnnxDetector` and `TorchDetector` (`@placeholder`, lazy import, NotConfigured without `models.detector_weights_path` and the class map, `@untested`).
    * Class-map schema.
    * Post-processing into `Detection`: bearing from FOV and frame geometry (perspective projection; vertical FOV setting), and distance from bbox height and entity-height facts.
    * An IoU tracker that assigns `track_id`.
    * The `DetectorLabel` schema shared with M21 for label projection.
  * `vision/` (classical, no weights needed):
    * F3+B hitbox outline extraction: entity boxes, the dragon head box, enderman boxes against the sky.
    * Lava and fire hazards, plus drops and void edges, into `HazardObservation`.
    * Thrown-eye tracker (sprite plus purple particles; rising or sinking; dropped or shattered) into `EyeThrow`.
    * End crystals on pillar tops.
    * Colour-mass bearings for bastion blackstone, fortress nether brick and warped forest teal.
  * ObservationSources: DetectionSource (DETECTIONS, `PIXEL_DETECTOR`), HazardSource (HAZARDS), EyeTrackSource (EYE_TRACK).
* **Acceptance tests:** bearing math at FOV 70 and 30; synthetic frames with drawn hitboxes, lava and eye sprites; tracker continuity; placeholders raise NotConfigured; classical detectors give UNKNOWN on blank frames.
* **Research:** design report Perception, "The hardest unsolved pieces"; safe report The End (F3+B) and Exit and stronghold; `learned_pixel_agents_prior_art.md`; `knowledge_heavy_harness_evidence.md` section 2 (VistaWise detector); `stronghold_and_dragon_fight.md` sections 1, 6 and 7.

## M06 worldmodel: fusion, dead reckoning, ledgers, coordinate book, death point, digest

* **Owns:** `rsg/worldmodel/`, `tests/worldmodel/`.
* **Depends on:** core only.
* **Forbidden imports:** bodies, skills, supervisor, strategist, arbiter.
* **Deliverables:** `WorldModel(ruleset, clock, bus, facts)`, which implements `WorldViewProvider` (`latest()`, `async next_view(after_seq)`).
  * `update(observation) -> WorldView`.
    * Position, dimension and facing come from F3. Without F3 they are dead-reckoned from the last fix, with decaying confidence (`DEAD_RECKONED`).
    * Per-channel freshness bounds mark readings STALE.
  * Holds the `WriterKey`s for the `InventoryLedger` and `CoordinateBook`.
    * A full inventory read (inventory screen) calls `commit_full`. A hotbar read calls `commit_partial`, which resolves pending deltas.
    * Accepts F3-anchored coordinate proposals.
    * Records portals on dimension change.
    * Records the bed spawn when the respawn message is read (`confirmed_by_message`).
    * Records eye throws.
    * Records the death point from the last F3 fix, with cause, `items_lost` for lava and void, and the despawn deadline: 6,000 ticks of loaded time per dimension; the Nether clock freezes while the player is in the Overworld.
  * Holds a reference to the `MilestoneLedger` for snapshots. Accepts `set_phase(phase, stage_epoch, key=<supervisor key>)` from the supervisor only.
  * `digest(view) -> dict`: stable key order, the compact state digest for the strategist and arbiter (position, dimension, inventory ledger, milestone clock, health, hunger, threats, coordinate-book summary).
* **Acceptance tests:** ruleset-mode views refuse SIM, STATE_LOS and PRIVILEGED readings; unknown is never a default; dead-reckoning drift bounds; a partial read cannot establish the inventory; pending supersession; death point and despawn timer, including the Nether freeze; digest key order is stable.
* **Research:** design report "Memory, skill learning and recovery"; safe report cross-cutting rules; `survival_mechanics_and_safety_rules.md` section 8; `jev_astra_and_claude_mcp_harness_teardown.md` (recovery tool, B-sections).

## M07 body_pixel: client shell, capture, input, pause actuator, PixelBody, self-test, doctor checks

* **Owns:** `rsg/shell/`, `rsg/bodies/pixel/`, `tests/body_pixel/`.
* **Depends on:** M03, M04, M05 (perception sources).
* **Forbidden imports:** `rsg.bodies.state|sim|hybrid`, eval, validation, training.
* **Deliverables:**
  * `shell/window.py`: macOS window discovery through pyobjc Quartz, matching `input.window_title_regex`, with geometry and Retina scale. Exactly one game window is required.
  * `shell/capture.py`: an mss region grab at 20+ Hz producing `Frame`s (BGR) with ids and timing; records `Layer.SHELL_CAPTURE`.
  * `shell/input.py`:
    * Quartz CGEvent injection, with pynput as fallback. Logical-to-physical key map from `ClientSettingsProfile.key_bindings`.
    * Relative mouse moves with a calibrated pixels-per-degree gain.
    * A focus check before every event batch: abort and `release_all` when focus is lost.
    * Maximum key hold. `release_all` on any exception.
    * Records `Layer.INPUT_INJECTION`.
  * `shell/killswitch.py`: a global operator hotkey that publishes `OperatorKill`, takes an OPERATOR lease and releases all keys.
  * `shell/pause.py`: the PauseActuator (Esc / F3+Esc) and a frozen-frame confirmer that diffs frames with the animated F3 and HUD regions masked, combined with menu detection from ScreenSource.
  * `bodies/pixel/__init__.py`: `build_pixel_body(settings, ruleset, clock, bus) -> ComposedBody`.
    * Capabilities: `aim_at_screen`, `can_pause`, `pause_variants` = {ESC_MENU} plus F3_ESC once V20 is validated, `real_cursor_gui`, the chord set.
    * Every chord and widget click goes through `InputPolicy.for_ruleset`.
    * `aim_at_screen` uses perspective math from FOV and resolution.
    * GUI slot clicks are mapped through ScreenState geometry.
  * `bodies/pixel/selftest.py`: the pre-run self-test, which runs inside the AGENT process. Checks: font atlas from the jar, F3 parse round-trip on a live frame, the chosen pause variant freezes the world, input latency, settings verification. A pause-tier ruleset run refuses to start unless it passes.
  * `bodies/pixel/doctor.py`: checks Screen Recording and Accessibility permissions (CGPreflightScreenCaptureAccess / AXIsProcessTrusted) and reports NotConfigured with instructions.
  * `shell/audio.py`: optional AUDIO channel source (`@placeholder` until `audio.enabled` and `audio.device` are set). Loopback capture yields `AudioCue`s with direction where stereo allows. Subtitles remain the primary sound channel.
* **Acceptance tests (all with fakes, no window):** aim math; focus-loss abort releases keys; denylist enforcement (chat, `/`, F3+C, Save and Quit); kill switch preempts; exception releases keys; capture timing recorded. Live-window tests are `untested_integration`.
* **Research:** design report "The stack, layer by layer" and "Speedrun.com would reject..."; safe report "A reflex-free route and a legal pause"; `scripted_bots_and_harness_tooling.md` sections 6-8; `rsg_speedrun_structure_and_requirements.md` section 1.

## M08 body_state: Mineflayer bridge, LOS-filtered StateBody, HybridBody, teacher recording

* **Owns:** `bridge/` (Node), `rsg/bodies/state/`, `rsg/bodies/hybrid/`, `tests/body_state/`.
* **Depends on:** core only. Hybrid pixel sources are loaded lazily by name.
* **Deliverables:**
  * `bridge/mineflayer/`:
    * `package.json` pins a mineflayer version that supports 1.16.1.
    * `bridge.mjs` is a WebSocket JSON-RPC server. It connects a bot to a local offline-mode 1.16.1 server and streams snapshots at 20 Hz.
    * **LOS filter:** entities only when raycast-visible within render or entity distance and the FOV; blocks only from rays inside the FOV (a visible-surface budget).
    * **F3 equivalence:** the same fields at the same numeric precision as the overlay, including `E: a/b`, mob-cap counts and the pie-chart spawner signal from loaded block entities.
    * Subtitles synthesized from sound events within range, with direction. Chat, action bar, boss bar and HUD values. Inventory only when the "inventory screen" is open, otherwise the hotbar.
    * Actions:
      * look: camera coupled to movement and smoothed;
      * control states;
      * dig and place on a face;
      * activate;
      * window clicks rendered as cursor paths for the teacher;
      * an optional freeze RPC for pause-tier rehearsal (Carpet `/tick freeze` issued by bridge infrastructure, `@untested`).
  * `bodies/state/`:
    * `StateBridgeClient(PrivilegedAdapter)` requires `MINEFLAYER_STATE_LOS` and `INPUT_PROTOCOL` tokens. The teacher variant requires `MINEFLAYER_STATE_FULL`.
    * StateSources per channel use `STATE_LOS` provenance and the exact `CHANNEL_PAYLOAD` types. Fields PixelBody could not observe stay None.
    * Units are converted at the boundary (`facing_from_mineflayer`).
    * An exact `TickSource`, a StateActuator, and `build_state_body(settings, ruleset, clock, bus, *tokens)`.
    * `recorder.py`: teacher episodes containing actions, camera and cursor paths, mirror-client frames and privileged labels, in the M21 episode format.
  * `bodies/hybrid/`: `build_hybrid_body(settings, ruleset, clock, bus, pixel_channels, *tokens)` uses the Mineflayer actuator and STATE_LOS sources, except for `pixel_channels`, which come from pixel perception of a real client mirroring the bot. This is the stage-two ladder: swap one channel at a time until completion holds within a few points.
* **Acceptance tests:**
  * The Python client runs against an in-process fake bridge (no Node needed).
  * The constructor refuses ruleset modes (`PrivilegedChannelForbidden`).
  * Unit-conversion pairs.
  * **Parity:** every StateSource payload validates against `CHANNEL_PAYLOAD`, and its None-field set matches PixelBody's.
  * LOS filter logic (JS tests via `node --test` when available, otherwise `untested_integration`).
* **Research:** design report "Data: distil privileged teachers" and "Build order"; safe report "Six builds" (5th); `scripted_bots_and_harness_tooling.md`; `jev_astra_and_claude_mcp_harness_teardown.md`; `jev_model_and_pvp_agent.md` section 5.

## M09 body_sim: toy simulator body and offline scenarios

* **Owns:** `rsg/bodies/sim/`, `tests/body_sim/`.
* **Depends on:** core only.
* **Deliverables:**
  * A deterministic seeded voxel simulator `SimWorld`, sufficient for skill, supervisor and strategist tests.
    * Blocks: air, stone, dirt, log, planks, gravel, sand, iron ore, coal ore, water, lava, obsidian, cobblestone, netherrack, nether gold ore, gold block, blackstone, nether brick, spawner, bedrock, end stone, crafting table, furnace, chest, bed, portal, frames.
    * Overworld, Nether and End.
    * Player physics: walk, sneak, sprint, jump, step-up; fall damage via the fact formula; lava, fire and drowning.
    * Hunger and regeneration; the day cycle with sleep (respecting the bed monster refusal box).
    * Inventory, a recipe subset and smelting (10 s).
    * Item entities with a 6,000-tick loaded-time despawn.
    * Death and respawn at a bed (spawn set only with the message).
    * Simplified mobs whose numbers come from facts: zombie, skeleton, creeper (fuse 1.5 s, cancel at 7), enderman (pearl 0.5, provoke on look), blaze (charge and volley cycle, rod 0.5), piglin (1.16.1 barter weights from facts, gold-armour neutrality, anger rules), ghast, dragon (perch `1/(3+c)`, crystals heal within 32, breath).
  * Structure stubs: village (blacksmith chest, golem), buried treasure at chunk-relative (9, 9), ruined portal, the four bastion types with gold, fortress with a spawner, a stronghold room graph with the portal room at depth 6 or more, and the End platform at (100, 49, 0) plus pillars.
  * A `ComposedBody` with SIM-provenance sources emitting `CHANNEL_PAYLOAD` types, an exact `TickSource`, and freeze support. `build_sim_body(settings, ruleset, clock, bus, scenario=None)`.
  * A scenario library: `dusk_on_surface`, `creeper_at_base`, `lava_pool_portal_site`, `booth_barter_site`, `spawner_bunker_site`, `stronghold_dig_site`, `stronghold_portal_room`, `end_arrival_gap`, `end_arrival_buried`, `perched_dragon`, `death_in_nether_items`, `death_in_lava`, `destroyed_chest`.
* **Acceptance tests:** determinism; damage numbers equal the calculators'; creeper cancel at 7 blocks; barter frequencies match the table; despawn timer; the dragon perch probability; all scenarios build.
* **Research:** safe report (killer table, playbook); `survival_mechanics_and_safety_rules.md`; `overworld_and_nether_entry.md`.

## M10 motor: verified primitives (Track A), reflexes, realtime policy runtime (Track B)

* **Owns:** `rsg/motor/`, `tests/motor/`.
* **Depends on:** M09 (SimBody, for tests).
* **Forbidden imports:** skills, supervisor, arbiter, strategist, bodies (tests may import `rsg.bodies.sim`).
* **Deliverables:**
  * `primitives/` (skills under the `motor.` namespace where useful). Each is slow and verified, returns evidence and refuses gated actions itself (never the block underfoot or overhead):
    * `aim.look_to(facing, tol_deg)`: closed loop on F3 facing, using `pause.step_then_pause` in the pause tier.
    * `aim.aim_at_detection(det, tol_px)`: needs the `aim_at_screen` capability.
    * `aim.align_on_eye(track)`: at FOV 30, sub-pixel stepping, returns the F3 yaw with an error estimate.
    * `blocks.break_target(face)` and `blocks.place_on(face, item)`, verified by the targeted-block line and hotbar counts.
    * `move.walk_to(xz, tol)`: F3-guided, step-ups, sneak within the edge margin, stops at the lava margin. Also `move.staircase_down(target_y)`, `move.staircase_up`, `move.pillar_up(n)`, `move.sneak_bridge(direction, n)`, `move.tunnel(direction, n, width=2, trench=True)`.
    * `items.select(item)`, `items.use(hold)`, `items.eat()`, `items.throw()`.
    * `gui.read_full_inventory()`: produces evidence for the WorldModel commit. Also `gui.craft(item, n)` (recipe book, with a manual 2x2 / 3x3 fallback), `gui.smelt(...)`, `gui.chest_put/take(...)`.
    * `look.sweep(fov=30, step_deg, read_fn)` for entity-counter and pie sweeps.
    * `settings.set_fov(v)` through options widgets.
  * `reflexes/`: the `reflex.*` skills named in `alarms.yaml`. They run under REFLEX leases in the realtime tier and as deliberate options otherwise.
  * `policy/` (Track B): a `VisuomotorPolicy` protocol and `VptPolicy` (`@placeholder`, lazy torch, NotConfigured without weights, `@untested`). `PolicySkill` streams `set_keys`/`look` at 20 Hz in 1-2-tick chunks, records MOTOR_INFERENCE and MOTOR_E2E latency, and falls back to `safe_idle` when the alarm fires (>200 ms).
* **Acceptance tests (SimBody and fakes):** aim converges under move-pause-check; primitives attach pixel/sim evidence and never fabricate success; gated actions are refused; reflex preemption and key release; the policy placeholder raises NotConfigured; chunk length is at most 2 ticks.
* **Research:** design report "The stack" and "Training the motor layer"; safe report "A reflex-free route and a legal pause" and "Six builds" (3rd); `learned_pixel_agents_prior_art.md`; `scripted_bots_and_harness_tooling.md` sections 1-4; `challenge_runs_and_workarounds.md`; `survival_mechanics_and_safety_rules.md` section 6.

## M11 gates: gate registry, gate predicates, option generator

* **Owns:** `rsg/gates/`, `tests/gates/`.
* **Depends on:** core only.
* **Forbidden imports:** supervisor, arbiter, strategist, runner, bodies.
* **Deliverables:**
  * `registry.py`: `GateRegistry(facts, predicates)` loads `load_gate_catalog()`, binds one `Gate` per entry, evaluates them and publishes `GateBlocked`. Gates that depend on untested or conflicting facts read `FactBase.value()` and report `used_conservative_fact`.
  * `predicates.py`: registers every `gates.*` predicate referenced in `gates.yaml`. An unknown predicate fails closed (the gate is active) unless the catalog says otherwise.
  * `options.py`: `OptionGenerator`.
    * Candidates come from the phase card's allowed skills and route mapping, the directive objectives and preferred skills, and supervisor-forced skills.
    * Filters: preconditions and required capabilities.
    * Then the gates, then scoring with directive `option_bias` and the risk policy.
    * Returns an `OptionSet` and publishes `OptionSetOffered` on every call.
* **Acceptance tests:**
  * Every catalog id has an implementation, and every `gates.*` predicate is registered.
  * **The dragon bed test:** `endgame.perch_bed` is offered only when the dragon is perched, `crystals_alive == 0` and an obsidian block is verified between player and pillow. It is removed in every other case, including a shield in hand.
  * Crystals are never punched. No sword is ever offered.
  * Piglin rules: gold before view, the 16-block disturbance rule, never hit.
  * Edge sneaking. Unknown readings fail closed.
  * Conservative-fact reporting.
  * Option sets are logged.
* **Research:** safe report ("Put knowledge in gates and tables", the killer table, Pearls, The End); `survival_mechanics_and_safety_rules.md` section 5; `nether_bastion_fortress_pearls.md` section 3; `stronghold_and_dragon_fight.md` sections 6-8; `jev_astra_and_claude_mcp_harness_teardown.md` (gating that cut decisions from 785 to 161).

## M12 skills_survival: cross-phase survival, banking, respawn, death recovery

* **Owns:** `rsg/skills/survival/`, `tests/skills_survival/`.
* **Depends on:** M10, M09.
* **Forbidden imports:** supervisor, arbiter, strategist, runner, bodies (tests may use sim).
* **Skill cards.** Each card gives entry, steps, exit predicate, abort conditions and fallback. Every skill declares gate tags and implements `safe_idle`.
  * `survival.eat` (INV-E). Entry: hunger ≤ 17 and health not full, or before any fight. Steps: select the highest-saturation food and eat until hunger is at least the risk policy's `pre_fight_min_hunger`. Exit: the HUD hunger increase is evidence. Abort: hostile within 3 blocks. Fallback: retreat, then eat.
  * `survival.sleep_or_seal_in` (dusk deadline). If a bed is placeable and no monster is in the refusal box, place the bed and sleep (5 s); the respawn message is evidence. Otherwise use `seal_in`.
  * `survival.seal_in` / `survival.reinforce_shelter` (INV-F). Two blocks thick or a 3x3 interior, roofed. Never the `shelter_1x1` tag.
  * `survival.seal_and_eat`: seal, eat to full, unseal.
  * `survival.break_line_of_sight`: step behind the nearest wall for at least 1 s.
  * `survival.set_respawn` (INV-D): place the bed, click it, read "Respawn point set" (lang key) as evidence. The CoordinateBook gets BED_SPAWN with `confirmed_by_message`.
  * `survival.place_spare_kit`: a chest with a spare pickaxe, food, blocks and a spare bed.
  * `survival.bank_objectives` (INV-C): cobblestone shell plus a chest at the Nether-side portal, before the fortress. Deposit pearls and spare potions, keeping one fire resistance.
  * `survival.bank_or_retrieve` (INV-A): deposit into a sealed chest beside the active respawn point, or carry.
  * `survival.death_recovery`.
    * Classify the death cause from DeathInfo, subtitles and hazards. Lava or void means unrecoverable: skip and re-plan from the spare-kit chest.
    * Otherwise the corpse run deadline is the despawn tick minus the travel estimate minus `corpse_run_margin_s`. Abort if it cannot be met.
    * Pick up the items and verify with a full inventory read.
* **Scenario tests (SimBody):** `dusk_on_surface` (sleep or seal before the 12,523 day-time tick); `creeper_at_base`; `death_in_nether_items` (recovered within the window); `death_in_lava` (skipped, re-plan); `destroyed_chest` (INV-A re-bank). Target: at least 99% pass after retries on the sim scenarios.
* **Research:** safe report ("Half of deaths happen in the bastion", cross-cutting rules, Portal: bed + chest); `survival_mechanics_and_safety_rules.md`; `challenge_runs_and_workarounds.md` section 5; `vals_ai_astra_minecraft_run.md` section 5; `jev_astra_and_claude_mcp_harness_teardown.md` (B2 recovery tool).

## M13 skills_overworld: Overworld decision tree and the portal set piece

* **Owns:** `rsg/skills/overworld/`, `rsg/skills/portal/`, `tests/skills_overworld/`.
* **Depends on:** M10, M09, M02, M12.
* **Overworld decision tree** (encoded as phase-card routes plus option rules):
  1. `overworld.spawn_survey`: one look from the nearest high ground, at most `structure_look_max_s`. Classify village, shipwreck, ruined portal and lava lake through the detector, and record coordinates. The 2-minute structure box is supervisor-owned (`ow.structure_box`).
  2. `overworld.loot_village`: tools first, then the blacksmith chest, beds and hay. The golem only from a pillar of the gated safe height (V13: 4 until validated) built before the first hit (100 HP, 3-5 ingots). A village alone gives 7+ iron only 31% of the time.
  3. `overworld.loot_shipwreck`, `overworld.buried_treasure`: treasure-map read, chunk-relative (9, 9) via the F3 Chunk line, dug by staircase.
  4. `overworld.ruined_portal_look`: one look (lighter 73%, gold 61%).
  5. `overworld.structureless` (route): 3 logs, table and sticks, wooden then stone pickaxe, iron only at Y ≤ 63 (never mountain faces), 8 iron ore, 20 cobble, coal, smelting at 10 s per item, flint from gravel (10%). `overworld.staircase_down` to Y 40-50 is the `ow.iron_deadline` fallback.
  6. `overworld.craft_kit`: recipe book with manual fallback. Bucket, flint and steel, iron pickaxe, shield, stone axe, boat, bed, about 245 food points. Armour only if found.
  7. `overworld.enderman_cell_hunt`: the overworld pearl fallback (night, 2-high roofed cell).
* **Portal set piece:**
  * `portal.find_lava`: surface pool within 3 minutes, else cave lava at Y ≤ 10 (route `portal.cave_lava`).
  * `portal.prepare_pool`: 10 sources; water already in or beside the frame cells.
  * `portal.cast`: 10 obsidian, corners optional. The candidate order is 10 lava trips and 4 water placements in 60-120 s (V01 untested). Water is never only underneath a lava cell (`gate.portal.water_before_lava`). Scaffolding is dirt or stone, never wood. A cobblestone or stone result is mined and recast. Magma ravines and diamond pickaxes are excluded.
  * `portal.light`: fire last.
  * `portal.set_base`: bed click with the respawn message, plus a spare-kit chest.
* **Scenario test:** `lava_pool_portal_site`, portal cast at least 99% after retries (sim). The real-client version is in M20 (V01, 50 casts).
* **Research:** safe report ("Overworld: eight iron...", "Portal: water first"); `overworld_and_nether_entry.md` (all); `survival_mechanics_and_safety_rules.md` section 6; `challenge_runs_and_workarounds.md` section 4.

## M14 skills_nether: arrival, search, bastion, booth, endermen, banking, fortress bunker, exit

* **Owns:** `rsg/skills/nether/`, `tests/skills_nether/`.
* **Depends on:** M10, M09, M02, M12.
* **Skill cards:**
  * `nether.arrival`: stay in the portal until the terrain loads, then wall the portal in cobblestone (blast resistance ≥ 3.5 resists ghasts).
  * `nether.gold_boots`: mine nether gold at least 16 blocks from any piglin, then craft and equip the boots. The gold-before-view gate applies.
  * `nether.structure_search`:
    * Search the ++ quadrant first.
    * Entity counter: `b − (M + C) ≥` the calibrated threshold (V09; treat 10-25 as partial) means a bastion is loaded. Then do a yaw sweep at FOV 30 and take the peak of `a`.
    * Pie chart: descend tick > level > entities > blockEntities, step render distance and chunk borders. This is a tie-breaker only (V10).
    * Record bearings and warped-forest coordinates in the CoordinateBook.
  * `nether.search_step_out`: step one region (432 blocks) outward along one axis.
  * `nether.travel`:
    * A fixed-Y tunnel above the Y 32 lava sea in a 2-wide trench.
    * Walled cobblestone bridges, crossed sneaking.
    * Plant warped fungus when stopping (hoglins keep 7 blocks away).
  * `nether.bastion_classify`: from outside. Three ramparts means Stables (leave); a bridge means Bridge; otherwise Housing or Treasure.
  * `nether.bridge_chalice`: approach the chalice end from outside, mine all 16 gold blocks from a 3-block pillar, retreat.
  * `nether.reachable_gold`: Housing or Treasure gold reachable without descending among piglins. Never the treasure room.
  * `nether.booth_barter` (V12):
    * Build a roofed 1x1 cobblestone booth with one head-height window near 3+ adult piglins, on solid floor.
    * Convert blocks to ingots and drop small batches through the window. Each ingot takes 6 s.
    * Collect outside wearing gold. Count after each batch.
    * Never hit a piglin; never open or break a chest or gold within 16 blocks unless walled in.
  * `nether.enderman_cell_hunt`: a 2-high roofed netherrack cell. Look at a head only from inside the cell (gate exception), swing at leg height through the opening. Budget about 24-36 kills.
  * `nether.bank_at_portal` (INV-C before the fortress).
  * `nether.fortress_approach`: under 2-high cover, so no blaze holds line of sight for 3 continuous seconds.
  * `nether.spawner_bunker`:
    * The cell is 1-2 blocks from the spawner, with a 1-wide, 2-high doorway (excludes wither skeletons) and a lid 2 above the spawner where blocks allow.
    * Drink the potion at the first sighting.
    * Full-cooldown axe swings, 3 per blaze.
    * Two charging and no potion: break line of sight. HP < 10: seal and eat.
    * Count rods to 7 (8). Leave by the covered route.
  * `nether.exit_home_portal`: return through the original portal. Educated travel only when 10 obsidian and a lighter came free.
* **Scenario tests (sim):** `booth_barter_site` (100 ingots: pearls, time, items lost); `spawner_bunker_site` (7 rods, no death), at least 99% after retries.
* **Research:** safe report (Nether search, Pearls, Fortress); `nether_bastion_fortress_pearls.md` (all); `survival_mechanics_and_safety_rules.md` sections 4-7.

## M15 skills_endgame: eyes and triangulation, stronghold, portal room, End arrival, crystals, perched dragon

* **Owns:** `rsg/skills/endgame/`, `tests/skills_endgame/`.
* **Depends on:** M10, M09, M02, M12.
* **Skill cards:**
  * `endgame.craft_eyes`: 14 eyes, or 16 when following eyes.
  * `endgame.throw_and_align`:
    * Throw, then align the crosshair on the hovering eye at FOV 30 with move-pause-check (`pause.step_then_pause`; F3+Esc only once V20 is validated).
    * Read the F3 position and yaw, and record an `EyeThrow`.
  * `endgame.triangulate`:
    * Walk about 300 blocks across the bearing and throw again; solve with the M02 two-ray and Bayesian solvers.
    * Third throw within about 150 blocks.
    * A final throw must sink before any digging (3-5 throws).
  * `endgame.follow_eye`: fallback, one throw per 200-300 blocks.
  * `endgame.dig_to_stronghold`:
    * At chunk-relative (3, 3) of the target chunk, by staircase (never straight down), with the water bucket on the hotbar.
    * Stop at any air opening.
    * Bedrock without stone bricks: `endgame.remeasure_stronghold`.
  * `endgame.stronghold_dfs`:
    * Depth-first from the five-way with a depth limit of 10 (supervisor deadline). Prefer five-ways and large rooms, turn back at libraries, mark explored exits with a block.
    * Hidden-room rule at five-ways entered facing north or west.
    * Silverfish and lava subtitles mean the room is near. The pie chart is a tie-breaker only.
  * `endgame.stronghold_backtrack`.
  * `endgame.portal_room`, in this order:
    1. Break the silverfish spawner (an axe one-shots silverfish).
    2. Place a block in the lava under the frame.
    3. `endgame.fill_frames_but_one` (INV-B).
    4. Bed with the respawn message.
    5. Chest with spare blocks, food, a tool and beds.
    6. The last eye.
  * `endgame.end_arrival`: read F3 at (100, 49, 0) facing west, F3+B on, camera pitched down; walk, or `endgame.end_bridge_west` (sneak-bridge along Z = 0), or `endgame.end_staircase_west`. Never pearl.
  * `endgame.shoot_crystals`: at least 32 arrows or snowballs, shot from more than 20 blocks from the fountain. After each crystal, let the fireball land, then step.
  * `endgame.caged_crystal`: pillar beside the tower with water placed at the base first (gate exception), open one bar, shoot from a few blocks back. Tops at Y 79 and 82.
  * `endgame.first_perch_watch`: in the open within 20 blocks for the first perch (vision-check reuse).
  * `endgame.perch_melee`: about 5 full-cooldown axe swings to the head per perch. Never jump; step out of breath.
  * `endgame.perch_bed`: optional; only with an obsidian block verified between player and pillow, crystals at 0 and the dragon perched (V06).
  * `endgame.exit_portal`: after the 200-tick death animation, enter; the credits are evidence.
  * `endgame.respawn_and_reenter`.
* **Scenario tests (sim):** `stronghold_dig_site` (two-throw triangulation with sinking-eye confirmation); `perched_dragon` (sitting-dragon fight), at least 99% after retries.
* **Research:** safe report (Exit and stronghold, Stronghold, The End, bed safety); `stronghold_and_dragon_fight.md` (all).

## M16 supervisor: milestone clock, deadlines, anti-stall, invariants, alarms, directive gate, executive loop

* **Owns:** `rsg/supervisor/`, `tests/supervisor/`.
* **Depends on:** M09 (tests driven by SimBody time advancement).
* **Forbidden imports:** strategist (it receives directives through a callback or queue), runner, bodies (except sim in tests).
* **Deliverables:**
  * `clock.py` `MilestoneClock(phase_table, ...)`:
    * Phase detection through exit gates (items via the ledger plus `supervisor.*` conditions), with stage-epoch increments and `PhaseChanged`.
    * Sub-route tracking for ROUTE_MINUTES.
    * Deadline evaluation for all five kinds, then `DeadlineExpired` and `FallbackTriggered`.
    * Threshold adjustments only within `DeadlineSpec.bounds`. A deadline can never be deleted.
  * `stall.py`: `AntiStall` (no ledger progress within `stall_seconds`: level 1 re-plan, level 2 scripted fallback, level 3 `core.route_change`) and `LoopDetector` (same call failing K = 3 times; position variance).
  * `invariants.py`: INV-A to INV-G as `supervisor.inv_*` predicates, evaluated at 1 Hz, with the `on_violation` actions.
  * `alarms.py`: `AlarmWatchdog` over `load_alarms()` at frame rate, with thresholds from the RiskPolicy in force. Pause tier: `PauseController.think`. Realtime tier: reflex under a REFLEX lease.
  * `directives.py`: `DirectiveGate`. Drops stale epochs, out-of-bound adjustments and preferred skills that were not offered. Applies the RiskPolicy update and publishes `DirectiveReceived` or `DirectiveDropped`.
  * `executive.py`: `Executive(...)`.
    * Loop: view, then forced actions (alarms, invariants, fallbacks), else `OptionGenerator`, then `Arbiter`. When the arbiter is UNAVAILABLE it falls back to a coded scheduler passed in by the runner.
    * Runs the call with `run_skill_call` under a body lease and credits milestones only when `outcome.credited_in(mode)` holds (MilestoneLedger key).
    * Strategist triggers; pause-tier think pauses around slow decisions.
  * `deaths.py`: Death handling and attribution (phase, cause, recoverable) into `DeathRecord`; schedules `survival.death_recovery` or re-plans.
  * Registers every `supervisor.*` predicate named in `phases.yaml` and `invariants.yaml`.
* **Acceptance tests (SimBody):**
  * The dusk deadline fires at day-time 12,523 and the sleep-or-seal fallback runs.
  * The iron deadline at minute 8 and the kit deadline at minute 12 force a re-plan.
  * The three stall levels.
  * Loop detection.
  * Directive bounds and stale drop.
  * Each invariant violation triggers its action.
  * Alarm actions differ by tier.
  * Reflex preemption.
  * Death recovery versus an unrecoverable lava death.
  * Milestones refused on SIM evidence in a ruleset-mode harness.
* **Research:** design report "Layers exchange skill calls", "Memory, skill learning and recovery"; safe report (the playbook table, Overworld deadlines, cross-cutting rules, carrier table); `vals_ai_astra_minecraft_run.md`; `jev_astra_and_claude_mcp_harness_teardown.md`; `survival_mechanics_and_safety_rules.md` section 8; `knowledge_heavy_harness_evidence.md` section 7.

## M17 arbiter: coded scheduler (the fallback), Jev, OpenJev, random (ablation)

* **Owns:** `rsg/arbiter/`, `tests/arbiter/`.
* **Depends on:** core only.
* **Forbidden imports:** supervisor, strategist, runner, bodies.
* **Deliverables:**
  * `CodedScheduler`: deterministic priority order (forced, then safety, then directive objectives, then phase default), parameters from the directive and digest, default abort conditions (for example `core.health_below` at the retreat threshold).
  * `JevArbiter`: `@placeholder`; TypeSafe hosted Jev, text-only; typed multiple-choice question over the offered options; NotConfigured without `models.jev_endpoint` and `TYPESAFE_API_KEY`; `@untested`. Note the 70-500 ms latency and the roughly 10% flips on identical input.
  * `OpenJevArbiter`: `@placeholder`; self-hosted DiffusionGemma-as-Jev; NotConfigured without `models.openjev_base_url`.
  * `RandomArbiter`: seeded uniform choice over the offered options; the ablation baseline.
  * `text_state.py`: stable-first text rendering of the digest plus options for the Jev-style models.
  * `build_arbiter(kind, settings, ruleset, bus)`.
  * All decisions pass through `validate_decision`; invalid answers are counted; `Layer.ARBITER` latency is recorded.
  * A Jev-style model is never placed at the motor base.
* **Acceptance tests:** coded choices on fixtures; random reproducibility; placeholders give UNAVAILABLE or NotConfigured (no fabricated decision); only offered options are ever chosen; latency recorded.
* **Research:** design report ("One of your two guesses survives", "Layers exchange skill calls"); `jev_model_and_pvp_agent.md`; `jev_astra_and_claude_mcp_harness_teardown.md` (sections A1-A3).

## M18 strategist: context assembler, LLM clients, directives, async scheduling, calculator tools

* **Owns:** `rsg/strategist/`, `rsg/llm/`, `tests/strategist/`.
* **Depends on:** M01 (cards, retrieval), M02 (calculator tools).
* **Forbidden imports:** supervisor, worldmodel, runner, bodies.
* **Deliverables:**
  * `llm/anthropic_client.py`: Python `anthropic` 1.x async client, default model `claude-opus-5-5`, adaptive thinking with `models.anthropic_effort`.
    * Prompt caching with `cache_control` on the stable prefix (PROTOCOL through LESSONS). Structured outputs for the Directive JSON schema; never forced tool choice.
    * Handle the `refusal` stop reason. NotConfigured without `ANTHROPIC_API_KEY`. `@untested` against the live API.
    * Read the claude-api skill reference before writing it.
  * `llm/openai_client.py`: GPT-6 Astra. NotConfigured without `models.openai_model` and `OPENAI_API_KEY`. `@untested`.
  * `strategist/protocol.py`: the fixed PROTOCOL block in our own words. Priorities include "bank finished objectives before the next risky leg" and "a lava death is a lost run, a mob death is lost minutes". It must be lint-clean against rejected claims.
  * `strategist/context.py`: `ContextAssembler`.
    * Builds a `StrategistRequest` in `CONTEXT_ORDER` with the goal and next milestone restated, at most 3 lessons, at most 3 modules, and a rolling summary (no transcript).
    * `GameText` goes only inside quoted data blocks.
    * Token estimate, with an optional exact count.
  * `strategist/parse.py`: model output to a `Directive`. Invalid output is rejected and counted, never repaired by guessing.
  * `strategist/scheduler.py`: an async loop. The state digest, next milestone and phase card arrive through callables injected by the runner (`WorldModel.digest`, the supervisor's milestone clock), so the strategist never imports the worldmodel or the supervisor.
    * Triggers: PhaseChanged, DeadlineExpired, FallbackTriggered, Death, InvariantViolated, StallDetected, plus a 10-30 s period.
    * Per-call budget 3-5 s (timeout gives TIMEOUT). Never blocking.
    * Pause tier: asks the supervisor for a think pause.
    * A result for an old stage epoch is dropped.
  * `strategist/tools.py`: exposes the M02 calculators as tools.
  * `strategist/lessons.py`: run-loop candidate writes through `LessonStore.write_candidate`.
  * Usage and cost accounting into `LlmUsage`.
  * `build_strategist(settings, ruleset, bus)`.
* **Acceptance tests:** context ordering, budget and goal restatement; chat injection stays quoted data; directive parsing fixtures (valid, out of bounds, unknown fields); stale drop; no keys gives UNAVAILABLE with no directive fabricated; tool dispatch; protocol lint.
* **Research:** design report ("Layers exchange skill calls", "Memory", "Cost"); safe report ("Put knowledge in gates and tables", self-written notes paragraph); `knowledge_heavy_harness_evidence.md` sections 3-7; `jev_astra_and_claude_mcp_harness_teardown.md` (A2, B-sections); `vals_ai_astra_minecraft_run.md` sections 3-6.

## M19 eval: campaigns, evaluator process, post-run oracle, verify-run, attribution, ablations, reports

* **Owns:** `rsg/eval/`, `tests/eval/`.
* **Depends on:** core only.
* **Forbidden imports:** strategist, supervisor, skills, motor. The agent may never import `rsg.eval`.
* **Deliverables:**
  * `campaign.py`: `CampaignSpec`.
    * Fields: regime, tier, N ≥ 100 consecutive fresh unfiltered seeds, a frozen source hash (`source_tree_hash`), model ids.
    * One `AttemptRecord` per world. Pass-bar evaluation from `benchmarks.yaml`. Never mixes regimes.
    * Seed-selection accounting: discarded worlds and all wall time.
  * `evaluator.py`: the EVALUATOR-role process during ruleset runs. A State Output reader, the SpeedRunIGT record (post-run), video hooks (OBS websocket, `@placeholder`), and a write-only result sink. No access to agent logs until termination.
  * `oracle.py` (EVAL_POSTRUN, nbtlib): level.dat seed, player data, advancements (kill dragon, enter End), stats, structure starts for ground truth (bastion and fortress positions, strongholds).
  * `verify_run.py`: cross-checks the event log against world data, the SpeedRunIGT record, source and config hashes, and the video.
  * `attribution.py`: per-phase splits against the Elo-band table (`phase_to_segment`); death attribution against the MCSR prior.
  * `ablations.py`: matrices for arbiter (decision model, coded, random), knowledge (none, cards, large KB), pause, and the perception ladder.
  * `field_tests.py`: the bastion-finder field test (100 seeds; bearing error and TP/FP against ground truth).
  * `reports.py`: markdown and JSON, including the RULESET.md declaration and the six-build checklist.
* **Acceptance tests:** synthetic NBT fixtures written with nbtlib; synthetic event logs; verify-run detects mismatches; pass-bar math; regimes stay unmixed; the evaluator refuses agent-log reads during a run (capability tokens).
* **Research:** design report ("Proper RSG for an AI needs its own rulebook", "'Consistently' and 'sub-10'", "Build order and evaluation"); safe report ("Six builds"); `rsg_speedrun_structure_and_requirements.md` sections 1, 2 and 5; `scripted_bots_and_harness_tooling.md` (MCSR mod stack); `jev_astra_and_claude_mcp_harness_teardown.md` (A4, verify-run).

## M20 validation: validation world, the 21 fact scenarios, set pieces, recovery drills

* **Owns:** `rsg/validation/`, `data/validation_results/`, `tests/validation/`.
* **Depends on:** M08 (bridge client and local server).
* **Deliverables:**
  * `harness.py`: VALIDATION role only (refuses other modes). A local 1.16.1 server through the M08 bridge and RCON (commands allowed). NotConfigured without the server, jar or RCON password. Captures evidence (logs, frames).
  * Writes `ValidationResult` overlays to `data/validation_results/` with a `FACT_WRITE` token.
  * `scenarios/v01_bucket_portal.py` through `scenarios/v21_loot_tables.py`: one module per row of `validation_facts.yaml`, with names matching `scenario_ref` exactly.
  * `set_pieces.py`: the five set-piece scenarios on real clients or worlds, with pass-rate targets (at least 99% after retries).
  * `drills.py`: the recovery drills from `benchmarks.yaml`.
* **Acceptance tests:** every V01-V21 has a module with a matching ref and a parsed spec; overlay files lint-load into `FactBase`; the harness refuses non-VALIDATION rulesets; integration runs are `untested_integration`.
* **Research:** safe report ("Twenty-one facts", "Six builds"); `survival_mechanics_and_safety_rules.md`; `overworld_and_nether_entry.md`; `nether_bastion_fortress_pearls.md`; `stronghold_and_dragon_fight.md`; `scripted_bots_and_harness_tooling.md` section 7.

## M21 training: teacher distillation, detector labels, IDM, policy fine-tuning (Track B)

* **Owns:** `rsg/training/`, `tests/training/`.
* **Depends on:** core only.
* **Deliverables:**
  * `episodes.py`: the episode dataset schema (frames, actions, camera and cursor paths, privileged labels, provenance) and readers.
  * `label_projection.py`: teacher block and entity knowledge to 2D `DetectorLabel`s with camera intrinsics (FOV, resolution).
  * `detector_train.py`: lazy torch, `@untested`.
  * `idm.py`: inverse dynamics trained on input-logged 1.16.1 play weighted to bastion, fortress, eye and End segments, then used to label speedrun video. `@untested`.
  * `vpt_finetune.py`: start from VPT weights with a KL penalty to the prior. `@untested`.
  * `dagger.py`: the teacher relabels the student's states in practice scenarios.
  * `training_mode.py`: refuses anything but `RunMode.TRAINING` and is the only user of `Channel.SYNC_STEPPING`.
  * `relay_1_16_1.md` plus a `relay.py` stub: an MCio-style relay or OS-level stepping design for 1.16.1 (MineRL and MineStudio target 1.16.5, MCio 1.21.3); NotConfigured.
  * Practice-scenario specs.
* **Acceptance tests:** schema round-trip; projection math on a synthetic camera; training mode refuses other rulesets; lazy imports only; placeholders raise.
* **Research:** design report ("Training the motor layer", "Data: distil privileged teachers", "Cost"); `learned_pixel_agents_prior_art.md`; `scripted_bots_and_harness_tooling.md` sections 5-6.

## M22 runner: wiring, CLI, manifests, doctor, end-to-end integration tests

* **Owns:** `rsg/runner/`, `rsg/cli.py`, `rsg/__main__.py`, `tests/runner/`, `tests/integration/`.
* **Depends on:** M01-M21.
* **Deliverables:**
  * `cli.py` with a typer `app`:
    * `rsg run --tier pause|realtime --mode ruleset|rehearsal|offline --body pixel|state|sim|hybrid`. It refuses `--body state|sim|hybrid` with a ruleset run.
    * `rsg doctor`: walks `ENABLEMENT` and module doctor checks.
    * `rsg ruleset`: prints RULESET.md.
    * `rsg selftest`: the pixel self-test.
    * `rsg lessons ...`: spawns a REVIEWER process.
    * `rsg eval ...`: spawns the EVALUATOR process.
  * `runner/wiring.py`:
    * Settings, then Ruleset, `install_ruleset`, and `install_process_guards` (game directory as forbidden root, jar allow-listed).
    * Clock, PauseController, accountant, bus (JSONL sink), LatencyMonitor.
    * Body via `rsg.core.registry`, then WorldModel.
    * FactBase, phase table, gates and options, skill registry (all skill modules' `register(registry)`), arbiter, strategist, supervisor executive.
    * `RunManifest` before the first tick; `AttemptRecord` after termination.
    * The evaluator as a separate OS process.
* **Acceptance tests:**
  1. Every external dependency unconfigured gives a NOT_CONFIGURED terminal status, zero milestones credited and `NotConfiguredEncountered` events.
  2. A SimBody end-to-end smoke run of a short scenario.
  3. Every skill, reflex and route name referenced in `rsg/core/data` resolves.
  4. Every gate tag in `gates.yaml` is declared by some skill.
  5. `--body state` with a ruleset run is refused.
  6. Each registry factory imports in its allowed mode and is refused by the guard in a ruleset child process.
  7. The manifest contains the ruleset hash and the source and config hashes.
* **Research:** design report ("The stack", "Build order and evaluation"); safe report ("Six builds"); `rsg_speedrun_structure_and_requirements.md` section 1; `scripted_bots_and_harness_tooling.md` sections 6-8.
