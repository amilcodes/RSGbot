# rsg-practice: design

rsg-practice is a Fabric mod for Minecraft Java 1.16.1. It lets rsg-agent test, train and score the agent on any part of the game without playing a full run. It provides five things:

1. **Scenarios.** `/rsgp scenario ...` and the `scenario.*` ops drop the player into a reproducible practice situation for every playbook phase and set piece.
2. **Ground-truth oracle.** A localhost, token-protected NDJSON server serves player, world, block, entity, structure, eye-target and dragon state, plus an event stream.
3. **Detector auto-labelling.** Each rendered frame's entity and block boxes are projected to screen space with the frame's own camera matrices, then streamed or written to JSONL.
4. **Tick control** (training only). Freeze, step N, tick rate, and a synchronous step-and-wait API.
5. **Validation experiments.** These are automated or semi-automated measurements of the validation facts in `rsg/core/data/validation_facts.yaml`, written as JSON keyed to the fact ids.
6. **Remote input** (training / practice only, off by default). Keyboard and mouse events sent over the oracle are applied inside the client through the vanilla input handlers, so the agent keeps playing while the window is covered and another application has focus. See [Remote input](#12-remote-input-training--practice-only).
7. **Frame export** (training / practice only, off by default). The client copies its own finished frame on the render thread (asynchronous pixel-buffer readback) and serves it on a sibling localhost socket, so a background session keeps seeing the game while its window is fully covered. See [Frame export](#13-frame-export-training--practice-only).
8. **Client control** (dev only). `autoload_world` opens a named singleplayer world when the title screen first appears, and `client.quit` saves and quits, for scripted restarts. See [Client control](#14-client-control-dev-only).

> **DEV / TRAINING / VALIDATION / EVALUATION ONLY. The mod is never loaded in a ruleset run.** It announces itself and writes marker files so that the Python side can refuse ruleset runs. If the ruleset sentinel file exists, it refuses to let the game start. See [Safety boundary](#6-safety-boundary).

Related documents: [PROTOCOL.md](PROTOCOL.md) is the exact wire protocol, and [../../docs/PRACTICE_MOD.md](../../docs/PRACTICE_MOD.md) is the user guide. The project terminology is in `docs/ARCHITECTURE.md`, `rsg/core/ruleset.py` and `rsg/core/data/*.yaml`.

---

## 1. Versions and build

| Item | Version | Why |
|---|---|---|
| Minecraft | 1.16.1 | `rsg.core.version.GAME_VERSION`; `fabric.mod.json` depends on exactly `1.16.1` |
| Yarn | `1.16.1+build.21` (v2) | newest yarn build for 1.16.1 |
| Fabric Loader | `0.19.5` | newest stable. Its classes are Java 8 bytecode (class major 52, checked), so it runs on the game's Java 8 runtime |
| Fabric API | `0.18.0+build.387-1.16.1` | newest Fabric API published for 1.16.1 |
| Fabric Loom | `1.17.21` | newest Loom whose plugin JVM requirement (21) the installed **openjdk 23** satisfies. Loom 1.18.x needs JVM 25 |
| Gradle (wrapper) | `9.5.1` (sha256 pinned in `gradle-wrapper.properties`) | Loom 1.17 needs Gradle 9.5 or later; 9.5.1 is the minimum compatible release |
| Bytecode | `--release 8` | the game runs on Java 8. JDK 23's javac still accepts `--release 8`, with an "obsolete" warning that is suppressed |
| JSON | Gson 2.8.0 (bundled with Minecraft) | no extra dependency. **Gson 2.8.0 has no `JsonObject#keySet` and no `JsonParser.parseString`**: use `entrySet()` and `new JsonParser().parse(...)` |
| Oracle transport | plain JDK sockets | no extra dependency. `com.sun.net.httpserver` was rejected because it cannot push a stream without chunked hacks |

**Mixin remapping.** Loom 1.17 no longer runs the Mixin annotation processor by default, so there is no refmap. At `remapJar` time tiny-remapper remaps the mixin targets to intermediary names. This was checked: the built jar's `DebugHudMixin` targets `method_1835` (`getLeftText`) and `MinecraftClientTitleMixin` targets `method_24287` (`getWindowTitle`). Mixin configs must not declare a `refmap`.

**Build status (2026-10-04).** On this machine, with network access, `./gradlew build` downloaded Gradle 9.5.1, Loom 1.17.21, the 1.16.1 jars, yarn and Fabric API. It compiled every class and produced `build/libs/rsg-practice-0.1.0.jar` (Java 8 bytecode) and a sources jar. `./gradlew runServer` ran the main entrypoint on a dedicated server, which stops at the unaccepted EULA as expected. It wrote `config/rsg-practice.json` (mode 0600) and `rsg-practice.marker.json`, and it loaded 23 scenarios and 12 kits. With `rsg-ruleset-run.lock` present, startup aborted with the sentinel `IllegalStateException`. The client run (`runClient`) has not been exercised yet: the core client mixins compile and remap, but they have not been applied to a live client.

Commands:

```bash
cd mods/rsg-practice
./gradlew build          # jar in build/libs/rsg-practice-<ver>.jar (copy to <instance>/mods/ with Fabric API 0.18.0+build.387-1.16.1)
./gradlew runClient      # dev client in ./run (edit run/config/rsg-practice.json to enable features)
./gradlew runServer      # dev server in ./run-server (needs eula=true, which you accept yourself)
```

The repository root `.gitignore` ignores `*.jar`, because Mojang jars must never be committed. `mods/rsg-practice/.gitignore` re-includes `gradle/wrapper/gradle-wrapper.jar`.

## 2. Package layout and ownership

All code is under `com.rsgagent.practice`. Each package has exactly one owner. Other components use only the public API listed in the table and never the internals.

| Package | Owner | Contents | Public API others may use |
|---|---|---|---|
| `core` | core (this scaffold) | `RsgPracticeMod` (main entrypoint), `RsgPracticeClient` (client entrypoint), `PracticeConfig`, `Json`, `SafetyGate`, `SafetyMarkers`, `Announcer`, `ComponentRegistry`, `PracticeComponent`, `PracticeContext`, `ServerHolder`, `Threads`, `ModInfo`; `core.client.{HudWatermark, ClientThreads}` | all |
| `core.api` | core | `OpRegistry`, `OpSpec`, `OpHandler`, `AsyncOpHandler`, `OpContext`, `OpException`, `OpThread`, `Streams`, `Channel`, `PracticeEvents` | all |
| `command` | scenario (except `CommandRoot`, owned by core) | `CommandRoot` (`/rsgp`, `status`, `help`), `CommandUtil` (gate + feedback helpers), `ScenarioCommand` (`list`, `scenario`, `kit`, `locate`, `player reset`, `difficulty`, `time`) | `CommandUtil` |
| `scenario` | scenario | `ScenarioComponent`, `ScenarioRegistry`, `ScenarioDefinition`, `KitPreset`, `ScenarioRunner`, `ScenarioRun`, `ScenarioPredicate`, `ScenarioProcedure`, `Procedures`, `ScenarioUtil`, `StructureLocator`, `LocatedStructure`, `BastionType`; `scenario.procedures.{Overworld,Nether,Stronghold,End}Procedures`, `Place` | `StructureLocator` (`list`, `nearest`, `startAt`, `describe`, `strongholdChunks`, `eyeTarget`, `kinds`, `canonicalKind`), `LocatedStructure`, `BastionType`, `ScenarioComponent#runner()/registry()/locateJson(server, args)`, `ScenarioRunner#start(server, player, def, variant, kit, params)` and `#statusJson()`, `ScenarioRun.anchors` (validate relies on the anchor name `pool`) |
| `oracle` | oracle | `OracleComponent`, `OracleServer` (transport, accept loop, sentinel watchdog), `OracleSession` (per-session reader/writer and send queue), `OracleOps`, `StateQueries`, `EventHooks`, `BlockCategories`, `DragonFightAccess`, `OracleClientAccess`; `oracle.client.{OracleClientBridge, ClientEventHooks}` | `StateQueries`, `EventHooks` (mixins only), `OracleClientAccess` |
| `label` | label | `LabelComponent`, `LabelCategory`, `LabelSettings`, `LabelClassMap`; `label.client.{Labeller, CameraSnapshot, Projector, BlockScanner, Occlusion, LabelFileSink, FrameTag, DebugOverlay}` | `LabelComponent.currentFrame()` (used by `clock.sync`) |
| `tick` | tick | `TickComponent`, `TickController`, `TickCommands`, `StepRequest`, `ClientLink`, `tick.client.ClientTickGate` | `TickComponent.controller()`: read-only status for oracle `state.snapshot`; `setRate` (TICK-gated) used by `validate.Lab#setTickRate` for V15 |
| `input` | input | `RemoteInputComponent` (ops, config, watchdog timer), `RemoteInputState` (lease, phases, queue, logical held keys, deny list, render snapshot), `RemoteEvent`, `VirtualKeys`; `input.client.RemoteInputController` (render thread) | none |
| `frame` | frame | `FrameExportComponent` (`frame.status` op, frame socket start), `FrameServer` / `FrameSession` (frame socket, PROTOCOL.md section 15), `FrameStore` (CPU frame pool, demand), `FrameEncoder` (crop, downscale, channel order, row flip); `frame.client.FrameCapture` (render thread, PBO readback) | none |
| `control` | control | `ClientControlComponent` (`client.quit` op, autoload install); `control.client.ClientControl` (title-screen autoload, quit) | none |
| `validate` | validate | `ValidateComponent`, `ExperimentDefinition`, `Experiment`, `StagedExperiment`, `ExperimentRegistry`, `ExperimentManager`, `ExperimentRun`, `Lab` (recorded changes and undo), `Stats`, `ValidateHooks`, `EyeOfEnderAccess`, `ValidationResultWriter`, `validate.experiments.*` | none |
| `mixin.<component>` | that component | mixin classes, pre-declared in the mixin configs (below) | none (mixins call into their owner's package) |

Resources (`src/main/resources`):

| File | Owner | Contents |
|---|---|---|
| `fabric.mod.json` | core | entrypoints, mixin configs, `depends` (minecraft 1.16.1, fabricloader >= 0.11, fabric, java >= 8), `custom.rsg-practice` flags |
| `rsg-practice.mixins.json` | core (list), components (entries) | common mixins |
| `rsg-practice.client.mixins.json` | core (list), components (entries) | client mixins |
| `rsg_practice/scenarios.json` | scenario | scenario catalogue (section 3) |
| `rsg_practice/kits.json` | scenario | kit presets |
| `rsg_practice/experiments.json` | validate | 21 experiments keyed to V01-V21 |
| `rsg_practice/label_classes.json` | label | label class -> Python detector class (`det_cls`); override in `config/rsg-practice/label_classes.json` |

### Pre-declared mixins

Every mixin below exists and is implemented (round 1). The table lists the targets actually used. Accessor mixins name fields by intermediary (`field_NNNNN`) whenever yarn 1.16.1 leaves them unnamed. A static audit (ASM, against the 1.16.1 intermediary jar) confirmed that every target class, method, `@At` INVOKE/FIELD target, constant, shadow and accessor in the remapped jar exists. `defaultRequire: 1` makes an injector that matches nothing fail at startup instead of silently doing nothing.

| Config | Class (`com.rsgagent.practice.mixin.` + name) | Target (yarn 1.16.1) | Owner | Purpose |
|---|---|---|---|---|
| client | `core.DebugHudMixin` | `DebugHud#getLeftText` RETURN | core (**done**) | append the RSG PRACTICE tag after the vanilla F3 lines |
| client | `core.MinecraftClientTitleMixin` | `MinecraftClient#getWindowTitle` RETURN | core (**done**) | window title suffix ` \| RSG PRACTICE` |
| main | `oracle.LivingEntityMixin` | `LivingEntity#damage`, `#onDeath`, `#onStatusEffectApplied/Removed` | oracle | damage, entity_killed, effect events |
| main | `oracle.ServerPlayerEntityMixin` | `ServerPlayerEntity#damage`, `#onDeath`, `#changeDimension`, `#teleport(ServerWorld,…)`, `#dropItem`, `#setSpawnPoint`, `#sendMessage` | oracle | death, dimension_change, item_drop, spawn_point_set, chat |
| main | `oracle.PlayerManagerMixin` | `PlayerManager#respawnPlayer` | oracle | respawn |
| main | `oracle.ItemEntityMixin` | `ItemEntity#onPlayerCollision` | oracle | item_pickup |
| main | `oracle.PlayerAdvancementTrackerMixin` | `PlayerAdvancementTracker#grantCriterion` | oracle | advancement |
| main | `oracle.ServerPlayerInteractionManagerMixin` | `ServerPlayerInteractionManager#tryBreakBlock`, `#interactItem`, `#interactBlock` | oracle | block_broken; block events for bucket, flint and steel and fire charge use (`via`) |
| main | `oracle.BlockItemMixin` | `BlockItem#place(ItemPlacementContext)` | oracle | block_placed |
| main | `oracle.ExplosionMixin` | `Explosion#collectBlocksAndDamageEntities` (`power` field) | oracle | explosion |
| main | `oracle.EnderDragonFightMixin` | `EnderDragonFight` (`crystals`, `dragonKilled`, `#crystalDestroyed`) | oracle | crystals, dragon state. Dragon phase changes are polled once per server tick while the End main island is loaded, not hooked through `PhaseManager` |
| main | `scenario.SinglePoolElementAccessor` (interface) | `SinglePoolElement.field_24015` (template location; unnamed in yarn 1.16.1) | scenario | bastion type from the start piece |
| main | `tick.MinecraftServerMixin` | `@Redirect` of the single `tick(BooleanSupplier)` call inside `MinecraftServer#runServer` (`method_29741`), plus `@ModifyConstant(50L)` on the four `50L` constants there | tick | freeze, step, rate |
| main | `validate.SpawnHelperMixin` | `@ModifyArg` on the mob passed to `ServerWorld#spawnEntity` inside the 6-argument `SpawnHelper#spawnEntitiesInChunk` | validate | first natural monster spawn tick (V08) |
| main | `validate.EyeOfEnderEntityMixin` | `EyeOfEnderEntity#moveTowards(BlockPos)` RETURN, `#tick` TAIL; implements `validate.EyeOfEnderAccess` | validate | eye target and sink (V11), `eye_thrown` event |
| main | `validate.PiglinBrainMixin` | `PiglinBrain#loot`, `#consumeOffHandItem`, `#doBarter` | validate | barter accounting (V12), `barter` event |
| client | `oracle.client.MinecraftClientScreenMixin` | `MinecraftClient#openScreen(Screen)` | oracle | screen_open / screen_close |
| client | `label.WorldRendererMixin` | `WorldRenderer#render(MatrixStack, float, long, boolean, Camera, GameRenderer, LightmapTextureManager, Matrix4f)` HEAD | label | capture view and projection matrices |
| client | `label.GameRendererMixin` | `GameRenderer#render(float, long, boolean)` TAIL | label | frame counter, run the labeller, optional frame tag |
| client | `tick.client.RenderTickCounterMixin` | `RenderTickCounter#beginRenderTick(long)` HEAD, cancellable | tick | client tick lockstep |
| client | `input.MouseInvoker` (interface) | `Mouse`: `@Invoker` `onMouseButton` (`method_1601`), `onCursorPos` (`method_1600`), `onMouseScroll` (`method_1598`); `@Accessor` `activeButton` (`field_1780`) | input | deliver remote events through vanilla; reset the drag button on a hard release |
| client | `input.KeyboardInvoker` (interface) | `Keyboard`: `@Invoker` `onChar` (`method_1457`) | input | character input for text fields |
| client | `input.InputUtilMixin` | `InputUtil#isKeyPressed(long, int)` HEAD, cancellable (`method_15987`) | input | a virtually held key reads as pressed (real OR virtual) |
| client | `input.MouseMixin` | `Mouse#isCursorLocked()` HEAD, cancellable (`method_1613`); `#onMouseButton / #onCursorPos / #onMouseScroll` HEAD, cancellable | input | in-game "cursor locked" while engaged and unfocused (attack-hold mines); physical-event filter |
| client | `input.KeyboardMixin` | `Keyboard#onKey` (`method_1466`), `#onChar` HEAD, cancellable | input | physical-event filter |
| client | `input.GameRendererFocusMixin` | `GameRenderer#render(float, long, boolean)` HEAD; `@Shadow lastWindowFocusedTime` (`field_3998`) | input | hold back pause-on-lost-focus while engaged (options.txt untouched) |
| client | `input.MinecraftClientInputMixin` | `MinecraftClient#render(boolean)` HEAD and before `Mouse#updateMouse()` (`method_1523`, INVOKE `method_1606`); `#onWindowFocusChanged(boolean)` HEAD (`method_15995`); `#openScreen` RETURN (`method_1507`); `@Shadow attackCooldown` (`field_1771`) | input | drain remote events, apply look, suspend on focus gain, `attackCooldown` parity with the skipped `lockCursor` |
| client | `frame.MinecraftClientFrameMixin` | `MinecraftClient#render(boolean)` INVOKE `Framebuffer#endWrite()` (`method_1240`; the only call), before it | frame | the finished frame is in the main framebuffer: issue / collect the asynchronous readback |

Further useful yarn 1.16.1 names: `ChunkGenerator.field_24749` (stronghold chunk positions, for V19), `ChunkGenerator#locateStructure(ServerWorld, StructureFeature, BlockPos, int, boolean)`, `StructureAccessor#getStructureStart(ChunkSectionPos, StructureFeature, StructureHolder)`, `StructureStart#getChildren/getBoundingBox/getPos`, `MinecraftServer#method_16208` (runs tasks until tick end), `MinecraftServer.timeReference`, `WorldSavePath.ROOT`, `RenderTickCounter#beginRenderTick`. An implementer who needs a new mixin adds it to the config in the same change and lists it in this table.

### Component lifecycle

`RsgPracticeMod.onInitialize()` (main, both physical sides) does the following in order:

1. `SafetyGate.assertNotRulesetRun()`, which throws if `<gamedir>/rsg-ruleset-run.lock` exists.
2. Loads `config/rsg-practice.json`, creating it with safe defaults and a random token if it is missing.
3. Installs the gate and the announcer.
4. Writes the game marker.
5. Calls `ComponentRegistry.initAll(ctx)`, which runs `init` on **oracle, scenario, label, tick, validate, input, frame, control** in that order. The oracle goes first so its transport exists before anyone publishes.
6. Registers `/rsgp` through `CommandRegistrationCallback` (`CommandRoot` then each component's `registerCommands`) and the server lifecycle hooks: `ServerHolder`, the world marker, `onServerStarted`/`onServerStopping`, and the `world_loaded`/`world_unloaded` events.

`RsgPracticeClient.onInitializeClient()` registers the HUD watermark callback, which is off unless configured, then calls `initClient` on every live component. A component that throws during any lifecycle call is marked failed and skipped afterwards. `/rsgp status` and the `status` op report it.

Ops are registered in `init` through `OpRegistry.register(OpSpec...)`. The scaffold declares every op in PROTOCOL.md: implemented ones with real handlers, and the rest with `OpSpec.todo(...)`, which answers `not_implemented`. Re-registering a `todo` name with the real handler replaces it. Re-registering a real handler throws.

## 3. Scenario system

### Definitions (data-driven)

Built-in definitions live in `rsg_practice/scenarios.json` and `rsg_practice/kits.json`. Overrides go in `<gamedir>/config/rsg-practice/scenarios/*.json` and `.../kits/*.json`, where the same id replaces the built-in. A scenario definition (`ScenarioDefinition`) has these fields:

| Field | Meaning |
|---|---|
| `id` | dotted id, e.g. `fortress.blaze_bunker` |
| `phase` | `phases.yaml` phase id (`overworld_kit`, `portal`, `nether_search`, `pearls`, `fortress`, `exit_locate`, `stronghold`, `end_arrival`, `dragon`) or `survival` |
| `procedure` | Java procedure name (`Procedures`); `static` = generic setup only |
| `dimension`, `difficulty` (always `easy` in the catalogue), `day_time`, `weather` | applied before the procedure |
| `kit` | kit preset id, overridable with `--kit` |
| `effects` | `[{id, seconds, amplifier}]` |
| `player` | `{health, food, saturation, gamemode, clear_inventory, set_spawn}` |
| `params` | procedure parameters with defaults, overridable with `--param k=v` |
| `variants` | number of distinct reproducible variants; variant `n` picks e.g. the n-th nearest matching structure |
| `success` / `fail` | scoring predicates (below) |
| `time_limit_s` | outcome `timeout` after this many seconds of server ticks |
| `fact_ids`, `set_piece`, `notes` | links to validation facts (V-ids) and the five set pieces |

Kit slots are `hotbar.0`-`hotbar.8`, `main.0`-`main.26`, `armor.head|chest|legs|feet`, `offhand` or `any`. An optional `nbt` field holds SNBT (for example the fire-resistance potion).

**Scoring predicates** (`success` means all hold; any `fail` predicate ends the run as failure):

| Kind | Fields | Holds when |
|---|---|---|
| `inventory_count` | `item` (id, `a\|b` alternatives, `#tag`), `min` | the player holds at least `min` |
| `inventory_all` | `items: [{item, min}]` | every entry holds (used for the Overworld exit gate) |
| `event` | `event`, optional `source_attacker` (entity id or `#hostile`) | an event of that type (matching) was posted since start |
| `dimension` | `is` | the player is in that dimension |
| `within_anchor` | `anchor`, `radius`, `horizontal` | the player is within `radius` of a recorded anchor |
| `distance_from_anchor` | `anchor`, `min` | the player is at least `min` away |
| `within_xz` | `center: [x, z]`, `radius` | horizontal distance to the centre is at most `radius` |
| `block_near_anchor` | `anchor`, `block`, `radius` | such a block exists near the anchor |
| `blocks_around_anchor` | `anchor`, `block`, `min` | at least `min` such blocks are within 3 blocks |
| `elapsed` | `seconds` | that many seconds of server ticks have passed |
| `health_below` / `health_at_least` | `hp` | health comparison |
| `day_time_reached` | `t` | overworld day time reached `t` |
| `dragon` | `crystals_max` and/or `dead` | dragon fight state |
| `recovered_items_frac` | `min` | the share of the death-drop item count back in the inventory |

### Catalogue (`scenarios.json`, 25 scenarios, 15 procedures)

| Scenario id | Procedure | Kit | What the procedure must do |
|---|---|---|---|
| `spawn.structureless` | `spawn_variant` (`kind=structureless`) | none | find a dry-land spot with no village, shipwreck or ruined portal within 160 blocks; day 0 |
| `spawn.village_golem` | `spawn_variant` (`kind=village`, `require_golem`) | none | spawn 24-64 blocks from a village whose golem exists (spawn one at the village centre if none, recorded) |
| `spawn.shipwreck_treasure` | `spawn_variant` (`kind=shipwreck`, `prefer_with=buried_treasure`) | none | spawn near a shipwreck, preferring one with buried treasure within 128 blocks |
| `spawn.ruined_portal` | `spawn_variant` (`kind=ruined_portal`) | none | spawn 16-48 blocks from a ruined portal |
| `portal.lava_pool_cast` | `lava_pool` | portal_cast | find a surface pool with at least 10 sources (or generate one with `generate=true`); anchor `pool`; set piece, V01 |
| `portal.cave_lava_cast` | `lava_pool` (`surface=false`, `max_y=10`) | portal_cast | fallback `portal.cave_lava_y10`: a cave lava surface at Y 10 or below (1.16 caves flood with lava there), player on the cave floor beside it; with `generate=true` a sealed stone chamber with a pool is built (recorded); anchor `pool` |
| `nether.arrival` | `nether_arrival` | nether_entry | build an overworld portal, let vanilla place the Nether side, and put the player inside it; anchor `portal` |
| `nether.structure_search` | `nether_arrival` (`locate_structures=true`) | nether_entry | as `nether.arrival`, then anchors the nearest bastion, fortress and the nearer of the two (`structure`) from the structure starts (scoring only); success = gold armour held and within 48 blocks of `structure` (phase nether_search gate) |
| `bastion.bridge` / `.housing` / `.treasure` / `.stables` | `bastion_approach` | bastion_approach (no gold) | n-th nearest bastion of that type (type from the start piece template id); teleport 40 blocks outside, facing it; anchor `bastion` |
| `pearls.barter_booth` | `barter_booth` | pearls_barter | flat Nether pad with N adult piglins (and optional babies) within 6 blocks; optional prebuilt 1x1 booth; set piece, V12 |
| `pearls.warped_enderman_cell` | `warped_forest` | pearls_endermen | warped forest location (biome search) with N endermen nearby |
| `fortress.blaze_bunker` (+ `_fire_res`) | `fortress_spawner` | fortress (+ potion and effect) | n-th nearest fortress blaze spawner; player 24 blocks away on the bridge under cover; anchor `spawner`; set piece, V03/V04/V17 |
| `exit.eye_triangulation` | `eye_start` | eye_throw | n-th stronghold; start `distance` blocks from the vanilla eye target at bearing `bearing_deg` (or from the variant); anchors `eye_target`, `stronghold_start`; set piece, V11 |
| `stronghold.entry` | `stronghold_entry` | stronghold | surface above the starter staircase (dig-down start) or inside it; anchors `starter_staircase`, `portal_room`; V16 |
| `stronghold.portal_room` | `stronghold_portal_room` | stronghold | inside the portal room doorway, spawner intact, frames empty; anchor `portal_room` |
| `end.arrival` | `end_arrival` | dragon | teleport through a vanilla End portal so the platform is generated; variants open, gap (void gap of `gap_width` 20-30 blocks west of the platform, default 22), overhang, buried_shallow, buried_deep (forced by editing terrain around the platform) |
| `end.crystals_intact` | `end_fight` (`crystals=all`) | dragon | fresh dragon fight, 10 crystals, player on the main island |
| `end.dragon_perch` | `end_fight` (`crystals=none`, `dragon_phase=landing`) | dragon | crystals removed and the dragon forced to land; player near the fountain; V05/V06 |
| `recovery.death` | `death_recovery` | overworld_exit | set a bed spawn, then kill the player `death_distance` away (fall); items drop; anchor `death_point` |
| `survival.night_shelter` | `night` | night | day time 12000 on open terrain; survive to 23500 (sleeping or sealed in) |
| `survival.creeper_ambush` | `creeper_ambush` | overworld_exit | creeper spawned 4 blocks behind the player at night |

Every run records a `scenario-record@1` (PROTOCOL.md section 9) with the world seed, variant, kit, params, anchors and procedure details (bastion type, structure positions, whether terrain was generated or natural), so a run is reproducible given the world seed and variant. Procedures that cannot find a natural site within `search_radius` fail with a clear error. They never fabricate a site silently. The ones that support `generate=true` record `"generated": true`.

### Runner semantics (`ScenarioRunner#start`, server thread)

The runner works in this order:

1. Check the gate (MUTATE) and stop any active run (outcome `aborted`).
2. Set difficulty Easy (unlocked), day time, weather, and the `doDaylightCycle` game rule unchanged.
3. Reset the player: health, food, saturation, fire ticks, all effects, fall distance, velocity, gamemode.
4. Clear the inventory and apply the kit.
5. Apply effects.
6. Teleport to the dimension and run the procedure.
7. Record the run, call `noteFeatureUsed(server, "scenario", id)` and publish `scenario_started`.

Procedures may queue deferred setup steps that need the world to tick (golem check, portal transit, dragon spawn, End terrain). Setup counts as complete only when that queue is empty, and **the scenario clock (`time_limit_s`) starts only then**. While tick control has the world frozen, deferred steps do not advance, so `scenario.start` times out; unfreeze (or step) during setup.

Scoring re-checks predicates every 20 ticks and right after a matching event. It ends with `scenario_finished` (`success | failure | timeout | aborted`), which is written to `<output>/scenarios/<run_id>.json`.

Implementation notes (round 1):

* Commands: `/rsgp list`; `/rsgp scenario list|start <id>|<id>|status|stop|reset` with `--variant n` (alias `--seed-variant n`), `--kit <preset>` and `--param k=v` (value parsed as JSON); `/rsgp kit list|apply <preset> [--keep]`; `/rsgp locate <kind> [--type --max --radius --dim]`; `/rsgp player reset [--clear] [--kit]`; `/rsgp difficulty <level>`; `/rsgp time <ticks|day|noon|dusk|night|midnight>`. `/rsgp scenario <id>` is shorthand for `start <id>`.
* Ops: `scenario.start` and `scenario.reset` are async (wait for deferred setup, 120 s); `structures.locate` is async (60 s); `scenario.status`, `scenario.stop` and `kit.apply` run on the server thread.
* `LocatedStructure` JSON adds `starter_staircase`, `portal_room_facing`, `spawner_pieces` and `pieces`. The eye target is always vanilla's own answer (V11), never an assumed chunk centre.
* `end.arrival` variants: `natural` (platform as generated), `open`, `gap`, `overhang`, `buried_shallow`, `buried_deep`.
* Records add `setup.generated` (with the edited boxes) and the deferred-setup timings.
* The lava-pool search, fortress spawner scan and stronghold room scan generate full chunks on the server thread; expect a freeze of several seconds during setup.
* Definitions are read from `rsg_practice/scenarios.json` and `config/rsg-practice/scenarios/` (not `data/rsg-practice/scenarios/`).

## 4. Ground-truth oracle

* **Transport.** NDJSON over TCP on `127.0.0.1:<oracle.port>` (default 47615). The bind address is hard-coded to the loopback address. Non-loopback peers are closed immediately. Off by default: the oracle needs `dev_mode=true` **and** `oracle.enabled=true` in the config file. Neither commands nor ops can switch it on.
* **Auth.** The first line must be `hello` carrying the 64-hex-char token from `config/rsg-practice.json` (or the `RSG_PRACTICE_TOKEN` env var). The comparison is constant-time, the hello deadline is 5 s, and the token is never logged. A wrong token gets `unauthorized` and the connection is closed.
* **Ops** are registered by components (`OpRegistry`). Each op declares a gate level (READ, MUTATE, TICK), a thread (IO, SERVER, CLIENT) and sync or async. The oracle checks the gate per request, so a session opened in a cheats world loses MUTATE when the user switches to a world without cheats.
* **State.** `StateQueries` builds the JSON for `state.player`, `state.world`, `state.blocks`, `state.entities`, `state.structures`, `state.eye_target`, `state.dragon` and `state.snapshot`. All reads happen on the server thread, and `state.snapshot` is one consistent read within one tick. Angles follow the F3 convention: yaw is wrapped to (-180, 180] with 0 = south (+Z) and 90 = west (-X), and pitch is positive looking down. This matches `rsg.core.units`.
* **Events.** The `mixin.oracle.*` hooks call `EventHooks`, which calls `PracticeEvents.post(...)`. The bus delivers synchronously to in-process listeners (scenario scoring, experiments) and enqueues to the `events` channel. Payload schemas are in PROTOCOL.md section 7.
* **Eye target.** `state.eye_target` calls the same method vanilla `EnderEyeItem#use` calls (`locateStructure(world, STRONGHOLD, pos, 100, false)`) and reports the result unchanged with its chunk-relative offset. It never hard-codes (8, 8), because that is validation fact V11.

## 5. Detector auto-labelling

* **Where.** On the render thread, only on the physical client. `WorldRendererMixin` captures, at the head of `WorldRenderer#render`, the model-view rotation matrix (top of the `MatrixStack`), the projection `Matrix4f` argument, the camera position (`Camera#getPos`, so third person is handled) and `tickDelta`. The projection argument already includes FOV changes (sprint, speed, FOV setting), view bobbing, hurt tilt and nausea exactly as rendered. `GameRendererMixin` at the tail of `GameRenderer#render` increments the frame counter and calls `Labeller`.
* **What.** Two kinds of boxes are produced:
  * Entities within `labels.max_entity_distance` (default 64), with `cls = "entity:<type id>"`. Each box is the entity's interpolated AABB (`Entity#getBoundingBox` offset by `lerp(prevPos, pos, tickDelta) - pos`). The dragon is also emitted per part, and its head as `dragon_head`.
  * Block categories within `labels.block_radius` (default 24) of the camera: `lava`, `fire`, `nether_portal`, `end_portal`, `chest` (chest, trapped chest, barrel, ender chest), `spawner`, `obsidian_frame` (obsidian adjacent to a portal block or in a frame shape), `end_portal_frame` (attribute `eye`), `bed`, `magma`, plus entity-derived `eye_of_ender`, `end_crystal`, `dragon_breath` and `dragon_part`. A special entity class replaces the generic `entity:` box, so one entity never yields two boxes. Every box also carries `det_cls`, the Python detector class name from `rsg_practice/label_classes.json`. Block boxes are per block, nearest first, capped by `max_per_category`. `merge=component` merges 6-connected blocks of one category.
* **Projection.** Each of the 8 corners `c - camPos` gives `clip = P * V * (c, 1)`. Edges crossing the near plane are clipped instead of dropped. The NDC result maps to framebuffer pixels with the origin at the top left. The output is `bbox` (unclipped) and `bbox_clipped` (intersected with the framebuffer). A box entirely off-screen or behind the camera is omitted.
* **Visibility.** `vis` is the fraction of up to `labels.occlusion_samples` points (centre plus shrunken corners) whose raycast from the camera reaches the box without a block hit (client world, `RayTraceContext.ShapeType.VISUAL`, `FluidHandling.NONE`; yarn 1.16.1 calls it `RayTraceContext`, not `RaycastContext`). It is null when sampling is off. Its purpose is to filter fully occluded labels from training data.
* **Rate and cost.** Labelling runs every `labels.every_n_frames` frames, and only if `dev_mode`, `labels.enabled` and a listener (a subscribed session or the file sink) are all present. Otherwise the per-frame cost is one volatile read. Serialisation happens on the oracle writer thread.
* **Nothing is drawn by default.** `labels.debug_draw` (boxes) and `labels.frame_tag` (a 1-pixel strip at the top left encoding the frame counter in 32 black/white cells, so captured video can be matched frame-exactly) are opt-in and contaminate frames by design.
* **Alignment.** Each label message carries `frame`, `wall_ms` (epoch) and `mono_ns` (`System.nanoTime`), taken at the end of `GameRenderer#render`, just before the buffer swap. The Python capture side runs the `clock.sync` op (NTP-style: send t0, receive the server's `wall_ms`/`mono_ns`, record t1) to map the mod's clocks onto its own and to estimate the offset. `frame_tag` is used when exact matching is needed. With the file sink, labels go to `<output>/labels/<session>.jsonl`, one message per line.

## 6. Safety boundary

The mod is a privileged channel: it exposes unfiltered state, can change the game and can stop time. `rsg.core.ruleset` never grants such channels to the AGENT in `RULESET_*` modes, and the mod enforces its own side of the boundary in layers:

1. **Ruleset sentinel, hard stop.** If `<gamedir>/rsg-ruleset-run.lock` exists at game start, the main entrypoint throws `IllegalStateException` and the game does not start (tested). The Python ruleset runner should create this file before launching or attaching to the game and remove it after the run, so the mod can never be live during a ruleset run even if its jar was left in `mods/`. While the game is running, `SafetyGate` re-checks the sentinel at most once per second and refuses every feature (`ruleset_run`) if it appears.
2. **Announcement** (always on while loaded; there is no config to disable it):
   * F3 left column: a blank line plus `RSG PRACTICE <version> [dev|inactive] <flags>` appended **after** the vanilla lines. Vanilla line positions do not change, and the Python overlay reader can detect the tag.
   * Window title suffix ` | RSG PRACTICE`. `PixelBody`'s window finder can refuse such a window.
   * Optional HUD watermark (`hud_watermark`, off by default, because anything on the HUD ends up in training frames).
3. **Marker files.**
   * `<gamedir>/rsg-practice.marker.json` (`rsg-practice/marker@1`) is written at every start with the mod loaded, whatever `dev_mode` says. The mod never deletes it, so a crash cannot hide it. The ruleset preflight refuses while it exists. To return an instance to ruleset use, remove the jar and this file.
   * `<world>/data/rsg_practice.json` (`rsg-practice/world-marker@1`) is written when any world is opened with the mod loaded, and updated with each gameplay-changing feature used (`features_used.scenario|kit|tick|validate|command`). The post-run evaluator (`EVAL_POSTRUN`, which may read world files) must refuse to certify a world that carries it.
4. **Off by default; gate per call.** With `dev_mode=false` (the default) only the announcement, markers and `/rsgp status|help` work. Every command and op calls `SafetyGate.refusal(level, server)`:
   * READ needs `dev_mode`.
   * MUTATE also needs a loaded world with cheats allowed, or a dedicated server.
   * TICK also needs `tick.enabled` and an integrated server.
   * Every level needs the sentinel to be absent.
   * Commands also need permission level 2.
5. **No ambient gameplay change.** Nothing changes gameplay unless a command or op explicitly invokes it. Mixins are inert unless their feature is active: event hooks only post when `dev_mode` is on, tick hooks read an unfrozen 20 TPS controller (exactly vanilla), and the labeller does no work without a listener. The F3 tag and the title suffix are the only always-on changes, and neither affects gameplay.
6. **Oracle exposure.** The oracle binds to loopback only, needs both config flags, needs a token, and is limited to `max_clients`. The token file is written with owner-only permissions where the file system supports POSIX permissions.
7. **Python side.**
   * Every Python client of the mod must be a `PrivilegedAdapter` with these `REQUIRED_CHANNELS`:
     * `state.*` and events: `MINEFLAYER_STATE_FULL` ("unfiltered state"), or a new dedicated channel.
     * labels: `TEACHER_LABELS`.
     * `tick.*`: `SYNC_STEPPING`.
     * `scenario.*`, `kit.*`, `world.command`, `validate.*`: `COMMANDS`.
     * `input.*` and the `input` channel (remote input, section 12): `INPUT_MOD` (TRAINING / TRAINER and VALIDATION / VALIDATOR only).
   * Every reading it produces carries `Provenance.PRIVILEGED`.
   * Such clients live under a package in `AGENT_FORBIDDEN_MODULES` (for example `rsg.validation.practice`, `rsg.training.practice`).

   The resulting grants are: TRAINING/TRAINER may use everything, VALIDATION/VALIDATOR may use state, events, scenarios and experiments, TEACHER may use state and labels, and a ruleset AGENT can construct none of these clients. These Python changes belong to the core owner and are listed in `docs/PRACTICE_MOD.md`.

## 7. Threading model

| Thread | Runs | May touch |
|---|---|---|
| Server thread (integrated or dedicated) | world ticks, commands, MUTATE/READ ops with `OpThread.SERVER`, scenario setup and scoring, experiment `begin/tick/finish`, event hooks for server events | server world, players, entities |
| Client render thread | rendering, `Labeller`, `OpThread.CLIENT` ops, client event hooks (screens), the client tick gate | client world, camera, screens, options |
| `rsgp-oracle-accept` (daemon) | accepting sockets | nothing in the game |
| `rsgp-oracle-<n>-read` per session | parsing lines, hello/auth, dispatch, IO ops, async op handlers, awaiting futures | nothing in the game; it hands work to the owning thread through `Threads.server` / `ClientThreads.client` |
| `rsgp-oracle-<n>-write` per session | draining the bounded send queue, JSON serialisation of pushes | nothing in the game |

The rules are:

* Game state is read and written only on its owning thread. Producers on game threads build a `JsonObject` (cheap) and call `Streams.publish`, which only enqueues and never blocks.
* Each session has a bounded send queue (`oracle.send_queue`). For `labels`, a full queue drops the oldest messages and counts the drops in the next label message (`dropped`). For the other channels, a full queue closes the session with `slow_consumer`, because silent loss of events would corrupt scoring.
* A request times out after `request_timeout_ms` (default 5 s) unless its spec sets its own timeout; `tick.step` with wait uses a long one. A timeout answers `timeout` and cancels the pending future if it has not started.
* **The server task queue keeps running while ticks are frozen.** The tick mixin cancels only the world tick, not `runServer`'s task draining, so SERVER ops and commands answer while frozen. This invariant is what makes step-and-observe possible.
* Responses may be out of order across requests. Clients correlate them by `id`. Within one session, pushes on one channel are in order.

## 8. Tick control (training only)

* **Granted only where `Channel.SYNC_STEPPING` is granted** (TRAINING/TRAINER in `rsg.core.ruleset`), and only with `dev_mode`, `tick.enabled`, an integrated server, a cheats world and no sentinel (gate level TICK). Tick control can never be enabled from inside the game alone: the config flag is read from the file at startup.
* **Server.** `MinecraftServerMixin`:
  * `@Redirect` of the single `tick(BooleanSupplier)` call inside `runServer`: while frozen the whole tick is skipped, including `IntegratedServer#tick` and Fabric's START/END server tick events (so scenario scoring and experiments also freeze). The loop still drains the server task queue, so ops, commands and client packets keep being processed. If a pause menu swallows a stepped tick, `getTicks()` does not advance and the step is retried rather than counted.
  * The four `50L` constants in `runServer` become `TickController.msPerTick()`: 50 normally, `round(1000/tps)` at another rate, and 1 ms polling while frozen.
  * `timeReference` is re-based after a freeze, rate change or reset, so there is no "Can't keep up" backlog and no catch-up burst.
  * Inert unless `TickController.engaged()` (one volatile read).
* **Client lockstep.** `RenderTickCounterMixin` (HEAD, cancellable) gives each frame 0 client ticks while frozen, or exactly 1 for a granted step, with `tickDelta` held at 1.0. For each lockstep tick the client runs tick k, a barrier travels through the client channel's event loop, the server channel's event loop and the server task queue, then the server runs tick k. If the client is absent or has not drawn a frame for over 1 s, the tick runs server-only and counts as `degraded_ticks`. The client player's movement packets are then processed in the same step. Acceptance test: after `tick.step {n:1}` with W held, the client and server player positions agree to 1e-6, and both advanced by exactly one tick of walking.
* **API.** `tick.freeze`, `tick.unfreeze`, `tick.rate {tps}`, `tick.step {n, wait, timeout_ms, lockstep, await_frame}` and `tick.step_observe {n, observe, timeout_ms, lockstep, await_frame}`. Commands: `/rsgp tick status|freeze|unfreeze|reset|step [n]|rate <tps>` (all but `status` need the TICK gate and permission level 2). The last one steps, then returns a `state.snapshot` taken while frozen after the n-th tick, which is the synchronous loop a training harness uses. Notifications go on the `tick` channel. Unloading the world, failing the gate or unfreezing resets to vanilla and fails pending steps with `aborted`.
* **Pause interaction.** The integrated server also skips ticks while the game menu is open (vanilla). `tick.step` refuses with `conflict` while the game is paused by a menu.
* **Training harness.** Run with uncapped FPS and vsync off (each lockstep tick needs at least one rendered frame, two with `await_frame`) and `pauseOnLostFocus:false`. While frozen, GUI clicks, chat and mouse look still apply immediately, and other mobs use vanilla client interpolation (frames can lag server ground truth by up to 3 ticks).

## 9. Validation experiments

`rsg_practice/experiments.json` holds 21 entries. Their ids equal the `scenario_ref` suffixes in `validation_facts.yaml` (`v02_shield_vs_blasts`, ...) and their `fact_ids` equal the YAML's (checked by script). Each entry has `mode` (`automatic`, `semi_automatic`, `observe_only`, `not_applicable`), `operator` (agent, human, either, none), an optional `scenario` for setup, a `procedure`, `params` and a `sample_size`.

| V | Experiment | Mode | How the mod measures it |
|---|---|---|---|
| V01 | `v01_bucket_portal` | semi (agent) | records each lava/water placement in `portal.lava_pool_cast` and the resulting block (obsidian, cobblestone or stone), cast time and retries |
| V02 | `v02_shield_vs_blasts` | automatic | detonates a bed (Nether, End), a respawn anchor (Overworld) and an End crystal at 0-6 blocks, with a shield raised or not (shielded samples use an unarmoured husk stand-in, because a real client drops a server-raised shield within a tick; the result also gives the Easy player equivalent), and with obsidian cover or none; records HP lost and the shield flag from the damage event; the player is healed between samples |
| V03 | `v03_projectile_damage` | automatic | blaze small fireball, skeleton arrow, drowned trident and ghast fireball on Easy and Normal; `launch=mob` lets a real mob shoot, `launch=spawn` spawns the projectile with the mob as owner and vanilla velocity |
| V04 | `v04_fire_res_vs_blaze` | automatic | fireball volleys and blaze melee with Fire Resistance active |
| V05 | `v05_dragon_breath` | automatic | forces the sitting-flaming phase with the player on the fountain (or spawns the identical cloud); records HP/s, cloud radius over time and lifetime |
| V06 | `v06_bed_perched_dragon` | semi (either) | a bed under the perched head from an obsidian stance; records dragon HP removed and player HP lost |
| V07 | `v07_crystal_melee` | automatic | server-side `player.attack(crystal)` in the open and behind a block |
| V08 | `v08_bed_spawn_and_dusk` | automatic | a daytime bed use through the vanilla interaction, then death and respawn location; probes the first tick a bed accepts sleep; records the first natural outdoor monster spawn tick (`SpawnHelperMixin`) |
| V09 | `v09_entity_counter` | observe | client F3 entity line plus ground truth: nearest bastion distance, bearing, type and persistent entity count |
| V10 | `v10_pie_chart` | observe | ground-truth spawner positions/distances and render distance (the pie chart itself is read by Python) |
| V11 | `v11_eye_target` | automatic | spawns `EyeOfEnderEntity` at offsets around the stronghold and calls `moveTowards(locateStructure(...))` as the item does; tracks rise/sink, end point, shatter vs drop |
| V12 | `v12_booth_barter` | semi (either) | barter events, time per ingot, items lost (babies, lava, despawn), piglins served |
| V13 | `v13_golem_pillar` | automatic | player on pillars 3 and 4 with an angry golem; golem attack attempts and damage; reach geometry from the pillar top |
| V14 | `v14_boat_fall` | automatic | drops in a boat from 5-60 blocks onto stone; damage and boat survival |
| V15 | `v15_corner_hits` | automatic | 1x1, 1x1 double wall and 3x3 cells with husks outside for 5 min of game time each; with `use_tick_rate` and the TICK gate allowed the server runs at `tick_rate` (default 100 TPS) via `Lab#setTickRate`, restored afterwards; otherwise about 15 min wall time; hits received |
| V16 | `v16_guide_statements` | automatic | piece-graph BFS start to portal room for 50 strongholds; fortress bearing distribution; perch/strafe from `dragon_phase` events |
| V17 | `v17_snowball_blaze` | automatic | snowballs owned by the player kill 20 blazes; rods dropped |
| V18 | `v18_water_trap` | observe (human) | dragon position and phase near the trap |
| V19 | `v19_stronghold_rings` | automatic | first-ring stronghold distances from `ChunkGenerator.field_24749` in this world (Python repeats over worlds) |
| V20 | `v20_pause_frame` | semi (agent) | server tick, world time and moving-entity positions across Esc / F3+Esc pauses (Python does the frame diffs) |
| V21 | `v21_loot_tables` | automatic | Monte Carlo of the route's chest tables and the barter table from the integrated server's 1.16.1 `LootManager`, rolled as `LootableContainerBlockEntity` / `PiglinBrain` roll them; per-item presence, mean and count histogram per table; Python's exact odds from the jar JSON stay the reference |

Operator commands: `/rsgp validate <fact-id|V-id|experiment|all> [json-params]` (`all` queues every automatic experiment in V order), `list`, `status`, `results`, `abort`, `run <experiment> [json]`, and `mark <key> [value]` (`mark done` finishes a semi-automatic run). One experiment runs at a time, re-checking the gate each tick. `Lab` records every block, entity, difficulty, game rule, time, weather and tick-rate change and the subject's full state, and restores them after the run, including after abort or error (restoring time of day also resets the day counter). V08 kills the player once (instant respawn on for the run). V14 uses the real player as rider by default. V05 perch mode needs a live dragon.

Every run writes `rsg-practice/validation-result@1` to `<output>/validation_results/<V-id>/<run_id>.json` (PROTOCOL.md section 10) and publishes it on the `validate` channel. **The mod measures; Python decides.** The result carries samples, a summary, `measured_values` keyed by fact id and a provisional `verdict`. The Python validation module (VALIDATOR role, `Channel.FACT_WRITE`) applies the pass criterion from `validation_facts.yaml` and writes the `rsg.core.knowledge.ValidationResult` overlay into `data/validation_results/` with `evidence_refs` pointing at the result file. The mod never writes into the Python `data/` tree. Experiments that need the real player first heal and re-equip the player and restore its position after each sample. All experiments run on Easy unless their params say otherwise, and they record the difficulty actually in force.

## 10. How Python talks to the mod

1. The user enables the mod: they set `dev_mode` and `oracle.enabled` in `config/rsg-practice.json` and create the world with cheats allowed.
2. A Python VALIDATOR, TRAINER or TEACHER process constructs a `PracticeOracleClient(PrivilegedAdapter)` with the tokens for the channels it needs. In a ruleset run construction raises before any socket is opened.
3. The client connects to `127.0.0.1:<port>`, sends `hello` with the token, checks `protocol == 1` and `minecraft_version == "1.16.1"`, subscribes to channels, and issues requests (asyncio streams, one JSON object per line).
4. Typical loops:
   * **Validation:** `validate.run`, then wait for `validate_finished` on the `validate` channel, then read the result file and update the fact overlay.
   * **Scenario scoring / B3 set pieces:** `scenario.start`, let the agent play through PixelBody (OS input into the real client), and receive `scenario_finished`.
   * **Detector data:** subscribe to `labels` while recording the screen; align with `clock.sync` (and the frame tag if needed).
   * **Training:** `tick.freeze`, then repeat inject input, `tick.step_observe {n:1}`.
   * **Teacher labels:** `state.snapshot` per decision.
5. Every reading the client turns into an `Observation` or `WorldView` field is tagged `Provenance.PRIVILEGED`, so `rsg.core.ruleset.provenance_allowed` keeps it out of REHEARSAL and ruleset world views automatically.

## 11. Implementation status (round 1, 2026-10-04)

All components are implemented and `./gradlew build` produces `build/libs/rsg-practice-0.1.0.jar` (Java 8 bytecode, class major 52). Every op declared in PROTOCOL.md has a real handler. Verified so far:

* The oracle socket layer (auth, protocol mismatch, busy, oversize lines, pipelining, subscribe filters, `clock.sync`) against a running dev server.
* All 9 server-side mixin target classes load with the mixins applied on a dev server (stopped at the EULA, which nobody accepted on the user's behalf).
* Static audit of every mixin in the remapped jar against the 1.16.1 intermediary jar: 91 checks, 0 errors.
* The label projection against the game's own matrices in a test harness.

Not yet run: anything that needs a loaded world (scenarios, state ops, events, experiments) and the client (`runClient`: labels, lockstep, screen events).

Round 2 (2026-10-06): the remote-input component (section 12) compiles and remaps; the static mixin audit passes with 113 checks and 0 errors (the 7 new client mixins included). It has not been applied to a live client yet.

Acceptance for the whole mod, beyond each component's own tests:

* With `dev_mode=false`, a world played with the mod loaded behaves exactly like vanilla, apart from the F3 tag and the title. Check this with a fixed-seed replay comparing entity positions and RNG-dependent outcomes over 1,200 ticks.
* No feature works in a world without cheats.
* With the sentinel present the game does not start.
* A Python client with a wrong token is disconnected.

## 12. Remote input (training / practice only)

**Purpose.** The PixelBody normally sends OS (Quartz) events, which macOS delivers only to the frontmost application, so the game must hold focus and the Mac is unusable during a run. Remote input lets a TRAINING or practice (VALIDATION) process keep playing while the operator works in other applications. The agent still perceives only rendered pixels: Python captures the game window's own image (`CGWindowListCreateImage` of that one window, `rsg.shell.window_capture.WindowImageGrabber`), never the screen region, so a covering application's pixels never reach perception or the models. Only the input path changes: events travel over the oracle (`input.*`, PROTOCOL.md section 14) and are applied inside the client.

**Off by default.** `"remote_input": {"enabled": true}` in `config/rsg-practice.json` (read at game start, no op can change it), plus `dev_mode`, the oracle, a cheats-enabled singleplayer world not open to LAN, and the physical client (gate level `REMOTE_INPUT`). Python needs `Channel.INPUT_MOD`, which `rsg.core.ruleset` grants only to TRAINING / TRAINER and VALIDATION / VALIDATOR; ruleset runs never get it and the ruleset sentinel refuses every feature anyway.

**Delivery (render thread).** `MinecraftClient#render(boolean)` HEAD drains the queue: this is where vanilla applies the GLFW events polled at the end of the previous frame, before ticks and the tick-lockstep gate, so the "inject input, then `tick.step_observe`" loop works without focus. Events go through the vanilla handlers (`Keyboard#onKey`, `Keyboard#onChar`, `Mouse#onMouseButton`, `#onCursorPos`, `#onMouseScroll`; the private ones via `@Invoker`), so key bindings (`timesPressed`, `isPressed`), screens, F3 combinations, Esc / F3+Esc pause, shift-click (`InputUtil.isKeyPressed` reads virtual keys), drags and the macOS Ctrl+click rule are exactly vanilla. Look counts are applied just before vanilla's `Mouse#updateMouse()` with its own arithmetic (`g = (0.6 s + 0.2)^3 * 8`, `changeLookDirection`, yaw/pitch `0.15 g` degrees per count), so a calibrated `AimGain` stays valid; `input.engage` reports `deg_per_count`.

**Focus (nothing global is faked).** `isWindowFocused` is never faked (it would grab the cursor the moment the operator clicks the window, and add real mouse motion to the camera). Instead, while engaged and unfocused:

* `Mouse#isCursorLocked()` reads true in game with no screen or overlay, which only `handleBlockBreaking` consumes (holding attack mines); the real field is never written, so the cursor is never grabbed or warped;
* `GameRenderer#render` HEAD keeps `lastWindowFocusedTime` at "now", so the lost-focus pause menu does not open (`suppress_focus_pause`, the user's `pauseOnLostFocus` stays);
* a screen closed while unfocused sets `attackCooldown = 10000`, as the skipped `lockCursor` would have;
* physical presses, cursor moves, scrolls and characters reaching the covered window are dropped (releases pass); physical cursor moves and scrolls are dropped while the window is focused too, until a real key or click suspends remote input.

The window gaining focus (`suspend_on_focus_gain`) or a real key or click in the focused window (`suspend_on_physical_input`) suspends remote input after a hard release: the operator takes over, and Python sets the operator pause until the hotkey resumes.

**Safety.** One lease per session; a hard release on session close, heartbeat lapse (`heartbeat_timeout_ms`, default 500), gate loss, sentinel, world unload, suspension, `input.release_all` and `input.disengage`, and an exception while applying an event or in the render hook (suspends, never crashes the game); events are stamped with the release epoch they were queued in, so none is applied after a later release; heartbeat reconciliation of held keys plus `max_hold_ms`; a deny list (F3+C, chat, command, fullscreen) on top of Python's `PhysicalDenylist`; disclosure through the F3 tag (`input=REMOTE`) and the world marker (`features_used.remote_input`). The render-thread hooks are installed only when `dev_mode` and `remote_input.enabled` are both set at startup; otherwise every mixin is a single volatile read.

**Operating rules (macOS).** Vsync off and a fixed `maxFps` (vanilla 1.16.1 has no unfocused frame cap, but GLFW's NSGL backend sleeps an occluded vsync window); never minimize or fullscreen the game and keep it on the active Space (the window server then has no image); keep a strip of the window visible so App Nap does not throttle the process. Python's guard stops input below 20 fps for 2 s, when the client stopped rendering, or when the window left the screen.

**Frames.** The window image (`WindowImageGrabber`) goes stale while the window is fully covered (measured 2026-10-06 16:25: byte-identical frames at 58 fps). With frame export (section 13) a background session reads the client's own framebuffer instead (`ModFrameGrabber`), which stays live covered, minimized or on another Space.

**Not implemented.** `NSProcessInfo` activity assertions (App Nap opt-out) and key repeat. Acceptance tests that need a running client (attack-hold mining unfocused, bow timing, look gain within 1e-4, shift-click QUICK_MOVE, pause/F3 combinations, every release trigger within one frame, physical scroll dropped, 55+ fps covered with a strip visible, window frames free of other applications' pixels) have not been run.

## 13. Frame export (training / practice only)

**Purpose.** In background play (section 12) the agent must keep seeing the game while the operator's windows cover it. The window server's image of a fully covered window is not refreshed (live 2026-10-06 16:25: `CGWindowListCreateImage` returned byte-identical frames for 10 s while the client rendered at 58 fps and the camera turned), so the agent was blind. Frame export reads the frame inside the client, where it is always current, and serves it to the agent. Privacy is unchanged or better: the mod only ever has the game's own pixels.

**Off by default.** `"frame_export": {"enabled": true}` (read at game start, no op changes it), plus `dev_mode` and `oracle.enabled` (the frame socket uses the oracle token), a cheats-enabled singleplayer world not open to LAN and the physical client: gate level `FRAME_EXPORT`, identical to `REMOTE_INPUT` with its own flag. Python needs `Channel.FRAME_MOD` (TRAINING / TRAINER and VALIDATION / VALIDATOR only); a ruleset PixelBody refuses a grabber whose `capture_path` is `mod`, and the sentinel refuses everything anyway. The render hook is installed only when both flags are set at startup; otherwise the mixin is one volatile read.

**Hook (what the player sees, nothing excluded).** `MinecraftClient#render(boolean)`, immediately before its only `this.framebuffer.endWrite()` (yarn 1.16.1 lines: `gameRenderer.render` (world, hand, HUD, F3, chat, screens, the loading overlay), `toastManager.draw`, `drawProfilerResults`, then `endWrite`, `framebuffer.draw(fbW, fbH)` (an unchanged blit to the window, colour channels only) and `window.swapBuffers()`). The main framebuffer is the window's content at framebuffer resolution (Retina: 2 px per point), so the exported frame has the size and layout of the window image's content crop. Every later vanilla step is a copy, so nothing the human sees is missing.

**Readback (render thread, asynchronous).** Capture runs only while a client wants frames (`FrameStore` demand: each `frame.get` registers its region for `linger_ms + timeout_ms`, each stream for its period; the union rectangle, full frame if anyone wants it, at the highest wanted rate capped by `max_hz`). Per captured frame: make the main framebuffer the read framebuffer (it is already bound there; only re-bound, and restored after, if something else is), set the pack pixel-store defaults, bind the next free PBO of a ring of `pbo_slots` (3), `glReadPixels(x, fbH - y - h, w, h, GL_BGRA, GL_UNSIGNED_INT_8_8_8_8_REV, 0)` (the drivers' native order: no conversion), `glFenceSync` when `ARB_sync` / GL 3.2 exists, restore the previous pack binding. This only queues a GPU copy. On later frames, oldest first: a PBO whose fence signalled (without fences: two frames later; forced after six) is copied into a free CPU buffer (`glGetBufferSubData`, one memcpy) and published with its metadata (client frame counter, wall and monotonic time, world time, server tick, framebuffer and window size, GUI scale, FOV option and world FOV, paused / focused / screen open). No GL call ever waits for the GPU in the common case. Without PBOs (GL < 2.1) the read is synchronous (`allow_sync_readback`). After `idle_release_ms` without demand the PBOs and CPU buffers are freed. GL state: only the read-framebuffer binding, the `GL_PIXEL_PACK_BUFFER` binding and the four pack pixel-store values (alignment, row length, skip rows / pixels) are touched, each saved with `glGetInteger` and restored in a `finally` (vanilla sets its own pack alignment before every texture read-back, so nothing depends on ours). Viewport, blend, textures and matrices are never touched. The first three captures check `glGetError`; an error or any exception disables export for the session, unbinds the pack buffer and frees the PBOs, fences and CPU buffers (logged, never a crash).

**Serving (off the render thread).** `FrameStore` hands the latest published frame to a session (reference counted: a referenced buffer is never written; `cpu_buffers` (3) bounds memory). The session worker crops, integer-downscales (block mean or centre), converts the channel order and flips the rows while it holds the reference, releases it, then writes header plus payload. A slow client therefore neither stalls the game nor pins buffers, and the oracle socket never carries megabytes of pixels (its events, acks and input heartbeats stay prompt).

**Cost.** Measured off-game on this Mac (M4, JDK 23): encoding a full 2880x1744 frame to BGR 2.8-3.4 ms, to BGRA 3.7-4.2 ms, box /2 7.5-8.8 ms, box /4 5-6.7 ms, a 900x700 F3 crop 0.3-0.4 ms, a hotbar strip 0.03 ms; a 20 MB direct-buffer copy 1.2 ms; a full-frame `frame.get` round trip through the real `FrameSession` (encode plus 15 MB over loopback plus numpy) p50 6.0 ms, max 7.5 ms; a 900x200 region p50 0.3 ms. Estimated render-thread cost per captured full frame (not measured in the game yet): under 0.2 ms to queue the read, plus the PBO-to-CPU copy of 20 MB, roughly 1.5-5 ms on unified memory; at the default 30 Hz on a 60 fps client that is every second frame, inside a 16.7 ms frame that today takes well under the cap, so the client should stay at 60 fps. A small region costs proportionally less (an F3 block is about 1/8 of the bytes). `frame.status` reports the live numbers (`render_cost_us`, `fps`, `forced_waits`), and `python -m rsg.shell.mod_frames bench` measures them in the running game.

**Python.** `rsg.shell.mod_frames.ModFrameGrabber` (a `Grabber`, `covered_safe = True`, `capture_path = "mod"`) maps `ScreenCapture`'s content rectangle onto the full framebuffer (sub-regions: points times the backing scale from the content's top-left), requests a frame newer than the previous one and at most 100 ms old, and adds `shell.capture_path: "mod"` plus the mod's frame counter, age and server tick to every frame's meta. `build_pixel_body(..., input_path="mod")` selects it automatically when the process holds `FRAME_MOD` and the practice config enables frame export (else the window image, with a warning); `rsg.live.background.BackgroundInput` builds it from its practice client config, and attempt records carry `capture_path`. `python -m rsg.shell.mod_frames compare` checks one window-image frame against one mod frame (size, offset, mean difference, colour bias) during the live bring-up.

**Headless Linux (later).** Nothing in the path needs a visible window or the window server: under Xvfb with Mesa, or VirtualGL on a GPU node, the same PBO readback runs; the Python side then uses `ModFrameGrabber` without a window (`window=None` returns the full frame). A frame source that does not need a `GameWindow` geometry is still to be written for that case.

**Not verified in a running game yet.** The GL path (PBO readback, fences on the macOS 2.1 legacy context, per-frame cost, fps with full frames at 30 Hz), the window-vs-mod comparison (size on Retina, colour management: the window image may be colour-matched by the window server), and frames while the window is covered or minimized.

## 14. Client control (dev only)

`autoload_world` (top-level config key; a folder name under `saves/`): with `dev_mode`, when the title screen first appears after launch (resource loading finished, about 1 s on the title screen), `ClientControl` shows "Reading world data" and calls `MinecraftClient#startIntegratedServer(name)` from the client task queue: the world list's Play button path. Once per launch (a later Quit to Title stays on the title screen); a missing `saves/<name>/level.dat`, a world whose `session.lock` is held (open in another game) or whose `DataVersion` is not exactly this game's (the world list would ask a human before converting or downgrading it) is logged and nothing happens (autoload never creates, converts or upgrades a world); every step is logged at WARN (`AUTOLOAD`). `client.quit` (oracle op, READ gate, `allow_client_quit: true`) runs `MinecraftClient#scheduleStop` on the render thread: the Quit button's path (`stop()` saves the world and stops the integrated server). With both, a scripted restart is: `client.quit`, wait for the process to exit, the launcher's Play click, and the world opens by itself. Neither can run in a ruleset run (the sentinel stops the game from starting, and the mod is never installed there).
