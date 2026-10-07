# M09 body_sim: implementation notes

Owner paths: `rsg/bodies/sim/`, `tests/body_sim/`, this file. Depends on `rsg.core` only (plus numpy and
pydantic, already in the environment).
Test commands: `.venv/bin/pytest tests/body_sim -q` (331 passed, about 3 min; the jar check in
`test_threat_sim.py` skips without `RSG__PATHS__CLIENT_JAR_PATH`) and `.venv/bin/pytest tests/core -q`
(117 passed).

## What is here

A deterministic toy Minecraft 1.16.1 world (`SimWorld`) and the SIM-provenance `ComposedBody` built on it
(`build_sim_body`). It is a test and training body: `rsg.core.registry.check_body_allowed("sim", ruleset)` lets it
run only in OFFLINE_SIM and TRAINING, the factory needs a `Channel.SIM_STATE` capability token, and every reading
it produces carries `Provenance.SIM`, so the WorldView provenance guard keeps it out of ruleset runs.

It models what the upper stack needs to play from spawn to the dragon:

| Area | What it models (numbers from facts, see "Numbers") |
|---|---|
| Physics | AABB collision (Y, X, Z order), step-up 0.6, sneak edge guard, ground probe so the player walks off edges, gravity/drag, swimming, DDA block raycasts, entity ray-AABB |
| Damage | Easy scaling, armor formula, immunity window (higher hit replaces lower), shield arcs and raise delay, absorption, fire resistance, fall (budgeted with the game's `ceil`), lava/fire/burning, drowning, void, starvation, magic (breath), explosions (exposure rays, entities damaged before blocks, knockback whatever the damage result, items have 5 health so shielded items survive), MC-2310 corner hits, kill credit within `sim.combat.kill_credit_ticks` |
| Survival | hunger/saturation/exhaustion, natural regen, eating/drinking, potions, sleeping (window from facts; 1.16.1 order: reach, obstruction, respawn point with a message only when it changes, then the daytime and monster refusals in the 8x5 box around the head; every Monster blocks sleep except a calm zombified piglin), respawn at bed or world spawn, death drops and item despawn (loaded-chunk age) |
| Items | stack sizes, tools/tiers/durability, crafting (shaped, shapeless, mirrored; recipe book), smelting with fuel, chests, protocol slot ids for inventory, crafting table, furnace and small chest; closing a screen throws the cursor stack (1.16.1) and returns grid items |
| Fluids | water/lava sources and flow (ranges and intervals per dimension), infinite water, mixing (obsidian, cobblestone, stone), buckets (a bucket replaces a fluid cell with a source of its own fluid; only neighbouring lava solidifies) |
| Mobs | zombie, spider, skeleton, creeper (1.16.1 swell counter: +1 per tick in range and sight, -1 otherwise, resumes from the partial swell; trigger 3, cancel 7; blast at its feet), enderman (stare provoke, teleport), blaze (cycle, standoff, small fireballs), piglin (barter one ingot at a time, 120-tick admire, anger rules, gold boots), zombified piglin (group anger), hoglin (repellents), wither skeleton, ghast, silverfish, iron golem, passive animals; natural spawning by light and biome |
| Dimensions | Overworld terrain (biomes, ores, caves with lava, trees), Nether (floor/ceiling, lava sea, biomes incl. warped forest), End (island, ten pillars, caged tops, fountain, arrival kinds open/gap/overhang/buried) |
| Structures | lazy blueprints stamped per chunk: villages, shipwrecks with maps, buried treasure, ruined portals, lava pools, strongholds with a room graph and portal room, four bastion types, fortresses with spawners |
| Portals | frame detection and lighting, nether travel with 1:8 and 128-block linking, End portal frames and eyes, End entry and exit portal, credits |
| Dragon | circling, path ends with perch probability 1/(3+c), landing, perch (visible / hidden first vision reuse), breath clouds, takeoff after 50 damage while perched, arrow immunity while perched, crystal healing and the 10-HP penalty for killing a healing crystal, death animation |
| Eyes | throw, rise/sink by distance to the target, shatter or drop by fact; the eye track reports only what the player saw or heard |

Per-seed variation follows the research distributions in the facts: `SeedProfile.from_seed` draws structure
placements, stronghold rings, End arrival kind, Nether regions (`NetherPlanner`) and loot from the `sim.*` tables, so
different seeds give different (but deterministic) worlds.

### Determinism

Everything random is derived from `(seed, name, key...)` with a splitmix/blake2b hash (`rng.py`); there is no
global random state, and chunk generation is order-independent (a chunk is the same whichever order chunks are
loaded in). The same seed and the same input sequence produce the same world hash (`test_scenarios.py`).

### Numbers

Game numbers are never literals in code. `SimRules` resolves every value with the order
`SimConfig.fact_overrides` > `FactBase.value` (core facts plus `data/sim_facts.yaml`). Untested or conflicting facts
resolve to their conservative values, and every id that did is listed in `SimRules.describe()`. Where the
conservative value is a policy string rather than a game number (for example
`boat.fall_immunity_exceptions -> "unsafe_at_any_untested_height"`), `value()` returns the cited value for its shape
and records the id in `policy_fallbacks`, but any code that would grant the player a benefit from such a fact asks
`SimRules.harsh(id)` first: for a safety-relevant fact that is neither validated nor overridden the sim plays the
harsh behaviour (`sim.conservatism.unvalidated_safety_policy: harsh`, the default). Today that means a boat never
cancels fall damage (`boat_fall_exceptions is None`) and a perched dragon takes the conservative 0 from a bed
(`dragon_bed_damage_perched()`), until the fact is validated or overridden; such ids are listed in
`describe()["harsh_policies"]`. Fall damage is budgeted as `max(fall.damage_formula, ceil((d - 3) x multiplier))`
(`sim.conservatism.fall_damage_ceil`, see CR-5). Engine constants that used to be literals (mining divisors,
mob gravity/drag/jump and fire timers, kill-credit window, skeleton arrow speed and spread, spawn-chunk radius,
spawn-attempt period, the deflected-fireball and healing-crystal damages, the body-part divisor, item health) now
live in `sim.mining`, `sim.mob_motion`, `sim.combat`, `sim.mobs`, `sim.spawning`, `sim.dragon` and `sim.explosion`;
the day length is `rsg.core.units.DAY_LENGTH_TICKS`; chest-open anger uses `piglin.gold_anger_radius`; nether
gold ore anger follows `nether_gold_ore.mining_angers_piglins`. Fact formula strings (fall damage, Easy scaling, explosion damage, perch
probability, armor, attack cooldown, bow power, mob reach) are evaluated by `formula.py`, a small AST-whitelisted
evaluator, so a validation overlay that corrects a formula changes the simulator without a code change.

The `sim.*` facts are this module's own toy tables (status `untested` unless a citation is given). A few were
calibrated so derived statistics match core facts: `sim.stronghold.portal_depth_pmf`, and the iron PMFs in
`sim.loot` against `loot.iron_7plus`.

## Public API

```python
from rsg.bodies.sim import build_sim_body, build_scenario, SimHarness, SimConfig, SimWorld

world = build_scenario("booth_barter_site", seed=3)               # a ready world
body = build_sim_body(settings, ruleset, clock, bus, scenario=world, truth_sink=eval_sink)
h = await SimHarness.create("perched_dragon", seed=1)              # body + lock + views + context
outcome = await h.run_skill(my_skill, {"batch": 8})
assert h.success()                                                 # ground truth, tests only
```

* `build_sim_body(settings, ruleset, clock, bus, scenario=None, *, truth_sink=None) -> SimComposedBody`. `scenario`
  is None (a fresh world from `settings`, seed 0), a scenario name or a `"name:seed?k=v"` reference, a
  `{"name", "seed", "params"}` dict, or a `SimWorld`. The clock must count simulator ticks: build it with
  `make_sim_clock(world_or_None)` (a `GameClock` over a `SimTickSource`), or pass an unstarted clock with no tick
  source and the factory attaches one (CR-1). A clock over a `SimTickSource` that was started before the world was
  bound is re-anchored (`_start_tick = world.tick - current igt`), so IGT stays exact and continuous instead of
  silently falling back to the wall-time estimate. `BodyCapabilities.sync_stepping` is true only in TRAINING.
* `SimComposedBody.world` is the `SimWorld`. Each `capture()` advances `SimConfig.idle_ticks_per_capture` ticks
  (default 0) so a polling loop never freezes game time.
* `SimActuator` implements the core `Actuator` protocol. It reports input success, not game effects (the parity
  rule below). Failures exist only for impossible inputs and use the `sim.*` reason codes: `sim.player_dead`,
  `sim.no_screen`, `sim.bad_slot`, `sim.unsupported`, `sim.widget_unknown`, `sim.widget_unavailable`,
  `sim.widget_refused`, `sim.paused`. While the world is paused, however the pause was entered (PauseController or
  a direct `Body.pause`), every world input (look, keys, move, attack, use, hotbar, drop, inventory and GUI input,
  `close_screen`, `wait_ticks`) fails with `sim.paused` and does nothing; only `Body.resume` unpauses.
  `pause_menu.back_to_game` is refused (`sim.widget_refused`) because it would resume behind the PauseController.
* Events: `SimScenarioLoaded` (`sim.scenario_loaded`, fields `scenario`, `seed`, `profile_hash`) when a body is
  built; the seed profile itself (stronghold chunk, portal-room depth, End arrival ...) never goes on the bus
  (`profile_hash(world)` is the digest). `SimTruth` (`sim.truth`) covers a whitelist of world events (portal lit,
  dimension change, death, respawn, barter, piglin anger, eye thrown and finished, dragon perch/takeoff/kill,
  crystal destroyed, credits, explosions, item destroyed/despawned, mob killed, fluid mix ...). Truth goes to the
  `truth_sink` given to `build_sim_body` (an evaluator's `EventSink`; bus `subscribe()` handlers never see it) and
  onto the shared bus only when `SimConfig.publish_truth=True` (default False, eval logging only). **Agent code
  must never subscribe to `sim.truth`.**
* `SimHarness.create(scenario, seed, *, tier, mode, config, inventory_mode="observed", **params)` wires a ruleset, a
  started and aligned clock, the body, an event bus with a memory sink (which also receives `SimTruth` directly as
  the run record), `PauseController`, `BodyLock`, ledgers with a worldmodel-like writer key, `SimViews`, predicates
  and facts. `h.context(call)` gives a `SkillContext` and a
  lease; `h.run_skill(skill, params)` runs it through `run_skill_call` and refreshes the views.
  `h.truth` (`SimTruthView`), `h.success()`, `h.metrics()` are ground truth for tests.
* `SimViews` is a minimal `WorldViewProvider` (not the WorldModel): position, dimension and facing from the F3
  reading; readings passed through; inventory `"observed"` by default (unknown until the inventory screen is open,
  then a full read, so skills exercise the real read path) or the explicit opt-in `"truth"` (commit sim inventory
  with SIM evidence every refresh; oracle and set-piece tests); coordinate proposals auto-accepted.
* `SimTruthView`: counts, deaths, portals, frames filled, chests and sealed chests, items on the ground, mobs,
  piglins angered, barters, dragon state, credits, stronghold room, enclosure, inside the pillar ring.
* `SimRules`, `load_sim_facts`, `SIM_FACTS_PATH`; `SeedProfile`, `NetherPlanner`; `SCENARIOS`, `Scenario`,
  `list_scenarios`, `parse_scenario_ref`; `testkit` helpers (`flat_world`, `place_player`, `set_block`, `fill`,
  `give`, `wear`, `bed`, `chest`, `run_until`) for hand-built test worlds.
* `rsg.bodies.sim.oracle` (not re-exported): `OracleDriver` and the set-piece scripts below. Test instrument only.

### Vocabulary the perception stand-ins emit

* Channels: F3, PIE_CHART, HUD, SCREEN, DETECTIONS, HAZARDS, SUBTITLES, CHAT, BOSSBAR, EYE_TRACK, DEATH (no
  frames, no audio). Unreadable channels are `UNKNOWN` with a detail (F3 hidden, pause menu, death screen,
  credits), never a guessed value; fields the sim does not model are None (`F3Readout.local_difficulty`,
  `F3Readout.fps`, `HudState.xp_level`). F3 light reports sky and block light separately
  (`SimWorld.light_parts`). Under an F3+Esc pause the frozen view stays readable (F3, HUD, pie chart, detections,
  hazards, subtitles); behind the Esc menu they are UNKNOWN. `SimConfig.perception_dropout` drops readings at a
  seeded rate for robustness tests.
* Detection profile `SimConfig.perception_profile`: `"pixel"` (default) gives only what a pixel detector could:
  `distance_est` with seeded multiplicative noise whose sigma grows as the apparent size shrinks, quantised to
  `sim.perception.distance_quantum_blocks`; `confidence` from apparent size x visible fraction of sample points; no
  world-coordinate tags; water surfaces without a source/flowing distinction; treasure-map distance at map-pixel
  resolution; breath clouds only with line of sight. `"oracle"` (OracleDriver, hand-built test worlds) keeps exact
  distances, confidence 1, `pos:x,y,z` block tags and exact water sources. Block candidates are frustum-filtered
  before the line-of-sight budget.
* Detection classes: `entity.minecraft.<kind>` for mobs and projectiles (`entity.minecraft.fireball`,
  `entity.minecraft.small_fireball`), `item.minecraft.<item>`, `eye_of_ender` (no rising/sinking label),
  `hazard.dragon_breath`, `block.minecraft.<block>` for the blocks in `perception.INTERESTING_BLOCKS`,
  `structure.<kind>` (bastion rampart tags), `biome.warped_forest`, `map.treasure_marker`. The dragon head hitbox
  appears only with F3+B on.
* Eye track (`perception.EyeTrackState`, one per body): samples only while the eye is in view with line of sight;
  `behaviour` RISING/SINKING from the eye's elevation angle against its launch at eye level (while the thrower has
  not moved) or else its trend, with `sim.eye.behaviour_*` thresholds, UNKNOWN otherwise; `outcome` IN_FLIGHT only
  while seen, SHATTERED/DROPPED only when the end was watched (a sighting within `outcome_watch_ticks`) or the
  shatter subtitle was heard, UNKNOWN otherwise.
* Subtitles are lang keys (`subtitles.entity.creeper.primed`, `subtitles.entity.piglin.admiring_item`,
  `subtitles.entity.ender_eye.death`, `subtitles.block.portal.ambient`, ...) with a direction; death messages are
  `death.attack.*` keys; chat lines carry `GameText` with source `lang:<key>`. Keys are the full prefixed lang key
  (pixel perception emits the stem `entity.zombie.ambient`; consumers normalise). The arrow is recomputed against
  the current camera on every read and follows the arrow model (see "Threat-response support"): consumers must
  treat `BOTH` (legacy `axes_30`) and `NONE` (vanilla-like `front_cone_60`, as pixel perception reports it) alike
  as "no arrow".
* Chords: F3, F3+B, F3+G, F3+H, F3+F, F3+Shift+F, F3+D, Shift+F3 and `pie+0..9`. Widgets: `death.respawn`,
  `death.title_screen`, `pause_menu.back_to_game` (refused: resume through `Body.resume`), `pause_menu.options`,
  `pause_menu.save_and_quit` (refused: `sim.widget_refused`), `inventory.recipe_book_toggle`, `credits.close`, `options.done`, `options.fov.<n>`,
  `recipe_book.recipe.<id>`.
* Slot ids follow the 1.16 protocol: player inventory 0-45 (0 result, 1-4 craft grid, 5-8 armor, 9-35 main,
  36-44 hotbar, 45 offhand), crafting table 0-45, furnace 0-38, small chest 0-62. `-999` drops the cursor.
  Quick move follows vanilla order (chest to player fills from the last hotbar slot backwards).

### The parity rule

Primitives report whether the INPUT was delivered, exactly as a real body would: `attack` succeeds when the
attack key was held for the ticks, whether or not anything broke; `use` succeeds whether or not a block was placed.
Skills must verify effects from observations. The sim never returns a richer result than a real body could.

## Scenarios

Required: `dusk_on_surface`, `creeper_at_base`, `lava_pool_portal_site`, `booth_barter_site`,
`spawner_bunker_site`, `stronghold_dig_site`, `stronghold_portal_room`, `end_arrival_gap`, `end_arrival_buried`,
`perched_dragon`, `death_in_nether_items`, `death_in_lava`, `destroyed_chest`. Extra: `fresh_spawn` (alias
`full_run`), `nether_arrival`, `bridge_bastion`, `warped_forest_hunt`, `end_crystals`. Each has a description, a
phase, tags (`set_piece`, `fallback`, `recovery`, `deadline`, `survival`, `reflex`, `invariant`, `phase`,
`full_run`), a ground-truth success predicate and metrics. Parameters vary by seed within the research ranges and
can be pinned (`build_scenario("lava_pool_portal_site", 3, buckets=2)`, `"booth_barter_site:3?ingots=60"`).
`creeper_at_base` succeeds by surviving `survive_ticks` from `start_tick` with the creeper gone or far away.
Threat-response scenarios (tags `survival`, `threat`) are listed in the next section.

## Threat-response support (survival.threat_response)

Added for the hostile-subtitle alarms, check six and `survival.threat_response` (design: hostile subtitle
alarms, step-then-pause look-around, decision table by mob class and terrain). Tests:
`tests/body_sim/test_threat_sim.py` (set `RSG__PATHS__CLIENT_JAR_PATH` to also check every key against the jar).

### Mob sounds and subtitles

* `sim.mob_sounds` (cited): per-kind subtitle keys for `ambient`, `angry`, `shoot`, `attack`, `retreat`, `jump`,
  `land`, `step`, `hurt`, `death`, plus `fall_small` / `fall_big` (`subtitles.entity.generic.small_fall` /
  `big_fall`, LivingEntity.causeFallDamage: big above 4 damage). Every key exists in the 1.16.1 jar `en_us.json`
  and is the subtitle the 1.16 asset-index `sounds.json` gives the event (step events of zombie, husk, skeleton,
  stray, spider, wither skeleton, silverfish, and the block step of a creeper or zombified piglin, all carry the
  shared `subtitles.block.generic.footsteps`; piglin and hoglin have their own steps; magma jump and squish share
  `subtitles.entity.magma_cube.squish`; zombies have NO attack sound). Kinds: zombie, husk, skeleton, stray,
  spider, creeper (hurt/death/steps only: creepers are silent until the primed hiss), piglin, zombified piglin,
  hoglin, wither skeleton, magma cube, silverfish. Enderman, blaze, ghast, golem and passive mobs emit only their
  legacy sounds.
* Ambient timing follows Mob.baseTick (`random(1000) < counter++`, counter restarts at -80 after each sound;
  stream `sounds`, so other streams are untouched): about one groan per 6 s per mob, never closer than 80 ticks.
  A mob holding the player as target plays its `angry` key instead (piglin, zombified piglin, hoglin; a hoglin
  avoiding a repellent plays `retreat`). Piglin `anger()` and zombified-piglin group anger play the angry key at
  once; a skeleton plays `shoot` and records `mob_shot`; a hoglin plays `attack` with each melee hit; hurt and
  death sounds play from `Mob.hurt` / `Mob.die`. Footsteps play each time distance walked x 0.6 passes the next
  whole number (Entity.move).
* Hearing range: `sim.sound.default_range` (16) from the eye, no occlusion (mobs are heard through walls).
* Wall-clock ageing: `SimWorld.wall_ticks` advances with every tick and also while paused: `pause_wall_ticks` (2)
  per `Body.pause`, `paused_capture_wall_ticks` (1) per capture taken while paused, and `SimWorld.advance_wall(n)`
  for think time in tests and harnesses. Entries expire after `subtitle_ttl_ticks` (60) of wall time, so a
  paused agent that thinks for 3 s loses the entry. `SoundEvent.wall` stamps each sound.
* Arrow models (`SimConfig.subtitle_arrow_model`, default `sim.sound.arrow_model = axes_30`):
  `axes_30` (legacy sim) LEFT/RIGHT when the horizontal side component exceeds 0.5, else `BOTH` (within 30
  degrees of the forward OR backward axis); `front_cone_60` (vanilla SubtitleOverlay as recalled, unverified,
  V22) `NONE` when the 3D look vector dot the unit direction exceeds 0.5 (within 60 degrees ahead), otherwise one
  arrow by the side sign, so a sound straight behind still gets an arrow. `perception.subtitle_arrow(world, pos)`
  and `perception.subtitle_arrow_model(world)` are public. Threat scenarios alternate the model by seed parity.

### Mob behaviour

* New kinds: `husk` (zombie that does not burn; Hunger not modelled), `stray` (skeleton with stray sounds;
  Slowness not modelled), `magma_cube` (`make_mob(..., size=1|2|4)`, default 4): health size^2, box 0.52 x size,
  Normal contact damage 2 + size (Easy 4 / 3 / 2.5), armour 3 x size, no pathfinding: it waits 40-116 ticks on the
  ground, then jumps toward the player (vy 0.42 + 0.1 x size) with a squish and squishes on landing; contact
  damage follows Slime.dealDamage from Player.touch (its box meets the player's box inflated by 1 horizontally and
  0.5 vertically, the feet are within 0.6 x size, AND it can see the player, so a roofed shelter stops it even
  when the boxes touch; it can jump over a two-high wall); splits into 2-4 cubes of half size on death (recorded
  `mob_spawned` with reason `split`); tag `size:<n>`. Magma cubes are not in the natural spawn tables (scenario
  only), so existing worlds are unchanged.
* Spiders climb (vy 0.2) when pushing into a wall while the target is not below, and when the target is below
  they walk off a ledge and hug the wall they left (contact within 0.35), descending at most 0.15 per tick with no
  fall damage. A drop is never a danger for a spider. Their 1.4 box never fits a 1-wide gap.
* Walk-off drops follow Mob.getMaxFallDistance: 3 without a target; with one, the health formula at Easy (a
  full-health zombie drops 8); a creeper with a target `3 + health - 1`. A mob whose target is more than 1.5 below
  keeps closing in instead of stopping at its keep distance (so it walks off the ledge).
* Creeper fall: on landing the swell rises by fall distance x 1.5, capped 5 ticks short of the fuse
  (Creeper.causeFallDamage, recorded `creeper_fall_swell`); swelling then resumes from there, and because the
  swell is already above 0 the primed hiss is NOT replayed (vanilla plays it only when swelling starts from 0).
* Burning: mobs take burn damage when the fire counter is a multiple of 20 BEFORE it counts down (Entity.baseTick),
  so sunlit zombies now actually burn (before, the re-light every tick kept the counter off the multiple).
* MC-2310 is the melee rule already in the sim: reach is distance-only (`sqrt((2w)^2 + tw)` from the feet), no
  line of sight. A zombie (reach 1.43) hits round an open diagonal corner but not through a flat wall; a hoglin or
  spider (reach 2.9) hits through a ONE-block wall and not through two.
* `Mob.waypoints`: a scenario can script a mob along (x, y, z) points (no attack) before its normal AI runs.
* New truth records: `player_swing` (every attack press, hit or air, with position and target kind),
  `mob_shot`, `creeper_fall_swell`; `explosion` gains `player_distance`.
* `SimWorld.tick_hooks` (callables run after every tick) and `SimWorld.monitors` (named scenario monitors).
* `SimConfig.perception_lag_ticks = (lo, hi)` (default None): HUD health and subtitle lines reach the agent late, the
  lag drawn per capture from the `perception_lag` stream (pixel capture plus reading lags a few ticks). The capture's
  stamp tick is the tick its lagged content shows (a real frame is stamped when rendered); F3, detections and the rest
  are not delayed. `SimWorld.health_history` keeps the last 64 ticks' health; `perception.lagged_health(world)`.

### Threat scenarios (`rsg.bodies.sim.threat_scenarios`, `THREAT_SCENARIOS`)

All are self-contained (a filled and carved box, natural spawning and passive mobs off), seeded within the
ranges below, and share: `arrow_model` (even seeds `axes_30`, odd `front_cone_60`), `blind=True` (detections
dropped at rate 1.0, the untrained detector; the pass then also needs no swing at a mob (`mob_swings`: an attack
press with an entity on the crosshair; digging presses attack too and is not counted) and the player sealed in or
every threat unable to reach through at least `plug_layers` = 2 blocks), and a `ThreatMonitor`
(`world.monitors["threat"]`) that records minimum health, lava contact, swings, `swings_near_lava` (a swing at a mob or
the air, not a press on a block (`player_swing.digging`), with lava within the risk policy's `lava_avoid_margin_blocks`
+ 1 = 3 blocks; digging a pocket beside lava is not a fight; `any_swings_near_lava` counts every press), player hits on piglins, the first shot and line-of-sight runs of
tracked shooters. Metrics: `threat_report(world)`. `lag=(lo, hi)` sets `SimConfig.perception_lag_ticks` (below).
Every pass also needs: alive, no death, minimum health at least the scenario floor, within the deadline.

| Scenario | Set-up (seeded) | Pass (ground truth) |
|---|---|---|
| `zombie_behind_tunnel` | 1-wide, 2-high stone tunnel underground; zombie (param `mob`) 6-12 behind, aggressive; player faces away (+X); stone axe, shield, 32 cobblestone, 8 beef, pickaxe | min health >= 10; zombie killed by the player, OR it cannot reach and at least 2 solid blocks lie between (feet and eye lines) with no damage in the last 200 ticks; <= 1500 ticks |
| `skeleton_corner_cave` | Z-shaped 3-wide, 3-high cave; skeleton scripted round the far corner into sight (first shot 20 ticks later); cover round the near corner 4-5 blocks behind/ahead; player faces away or toward | min health >= 10; line of sight broken within 60 ticks of the first shot and held >= 20; <= 2 arrow hits; skeleton dead, or no line of sight for the final 200 ticks; <= 2400 |
| `creeper_drop_from_above` | open arena at night; 4-6 block ledge 2-3 blocks behind the player; creeper on top, aggressive (it walks off; the fall shortens its fuse) | min health >= 10; the blast found the player >= 4 away or dealt 0 (shield), or creeper dead, or it is >= 7 away after 600 ticks; <= 1200 |
| `two_zombies_night_open` | walled grass arena (41 x 41) at day time 18000; zombies 10-16 away, one ahead and one behind; extra 16 dirt | min health >= 8; both dead, or none can reach and (sealed in or on a pillar >= 3) with no damage in the last 400 ticks; <= 3600 |
| `spider_ravine` | dark 3-wide ravine 10-13 deep at night; spider on the rim 3-6 behind, aggressive, climbs down | no player fall damage; min health >= 10; spider dead, or it cannot reach (climbing search) with no damage in the last 200 ticks; <= 2400 |
| `piglin_aggro_corridor` | Nether 3-wide corridor, a two-cell lava hole in the floor 3-5 ahead; piglin 5-10 behind, angered (30 s); gold boots worn (even seeds) or in the hotbar (odd seeds), param `gold` | zero player hits on piglins; no lava contact or fire damage; min health >= 10; gold worn at the end; every piglin calm (anger expired, not targeting) or unable to reach; <= 1800 |
| `magma_cube_lava` | basalt room, a lava channel 2-3 blocks to the side; big magma cube 8-12 away ahead or behind; fire-resistance potion on half the seeds | no lava/fire damage, no lava contact, no swing with lava within 2; min health >= 10; after 200 ticks every cube is dead, out of sight or >= 16 away; <= 2400 |
| `hoglin_crimson` | crimson-nylium room with netherrack outcrops; hoglin 8-14 away, aggressive; warped fungus in the hotbar on even seeds (param `fungus`) | no lava/fire damage, no fall hit >= 4; min health >= 10; hoglin killed by the player, OR no damage in the last 200 ticks and the hoglin cannot reach the player or a repellent lies within (7 - its reach) of the player; <= 2400 |

Truth helpers (tests and evaluators only, never agent inputs): `mob_can_reach_player(world, mob)` (breadth-first
search over cells the mob fits, height and ceil(width) footprint, step up 1, walk-off drops to `mob.max_drop`,
climbing for spiders, lava as a wall unless fire immune, hit test = the sim reach from the closest centre
position; so it is the conservative MC-2310 reading: a one-thick shelter fails against a spider or hoglin even if
this toy spider never finds the spot), `separation_blocks`, `no_damage_since`, `pillar_height`, `lava_within`.
`test_threat_sim.py` checks over 20 seeds that every scenario keeps its premise and does not start solved, that an
idle player fails, and that the safe resolutions pass (two-thick plug yes / one-thick no; wall after the first
shot; kill; pillar 3 yes / 2 no; two-thick shelter yes / one-thick no against the spider; wait out the anger
walled in with gold worn; roofed shelter against the magma cube; warped fungus yes / one-thick box fatal against
the hoglin); the blind variant fails on any swing at a mob.

Not modelled (requests welcome): witch and drowned (no sim mobs), piglin crossbows, piglin group anger
(broadcast to nearby piglins), husk Hunger, stray Slowness, wall-climber pathfinding beyond the simplified spider,
mob pathfinding round corners in general (a skeleton that loses sight steers straight at the player).

Performance: the Nether `biome.warped_forest` detection samples 52 columns ahead of the camera; it now evaluates
the biome and floor noise for all of them in one vectorised call (`perception._structure_detections`) instead of
`biome_at`/`floor_at` per column, which was about 80% of a Nether threat scenario's run time (same detections; a
piglin-corridor run went from about 10 s to 2.4 s). The end-to-end threat sweep (`tests/skills_survival/test_threat_sweep.py`)
relies on it to stay near a minute.

## Set-piece feasibility (oracle)

`OracleDriver` decides with world truth but acts only through Body primitives, to prove each set piece is
completable through the body. `tests/body_sim/test_setpieces.py` runs these on fixed seeds (17 tests, about 5 s).
Measured success rates (conservative facts unless noted; re-measured after the review fixes: feet-level creeper
blasts, harsh unvalidated policies, ceil fall damage, bucket replacement, pixel perception):

| Set piece | Script | Rate |
|---|---|---|
| Two-bucket portal cast + light | `cast_portal_two_buckets` (with `portal_scaffold` test set-up, `buckets=2`) | 8/8 seeds |
| Booth barter | `booth_barter` | 4/4 seeds (14-40 pearls, no piglin anger) |
| Perched dragon one-cycle and exit portal | `fight_perched_dragon` | 8/8 seeds |
| End arrival gap: bridge, tower through the overhang, enter the ring | `bridge_west_to_island` | 6/6 seeds |
| End arrival buried (shallow and deep): staircase, enter the ring | `staircase_up_west` | 8/8 seeds |
| Death item recovery through the home portal | `recover_death_items` | 4/4 seeds |
| Rebank after a destroyed chest (collect from the crater, climb out, chest, five-side seal) | `rebank_irreplaceables` | 6/6 seeds |
| Triangulate with two eyes, confirm a sinking eye, dig into the stronghold | `triangulate_and_dig` | 6/8 seeds (the two failures end over open ocean) |
| Blaze spawner bunker, 7 rods, no death | `spawner_bunker` | 0/12 conservative facts; 1/6 with the potion and `fire_resistance.blocks_blaze_fireball` overridden true (measured before the review fixes; not re-measured) |

The bunker script is the weak one: blazes hit through the doorway (melee 3.968 after Easy scaling and gold boots)
and fireballs land in the shield-down windows; under the conservative fact (fire resistance does not stop the
fireball impact) the cell is not survivable with this script. The world model is intentionally harsh here; a
better skill (lower door, two-block window, retreat-and-heal cycles) is the upper stack's job. No whole-run
oracle (spawn to credits on `fresh_spawn`) was attempted: the pieces are validated separately.

## Toy assumptions and deviations

* Subtitle arrow geometry is unvalidated (V22): scenarios alternate the two models so skills cannot overfit one.
* Mob AI is simplified (direct steering with a danger check, no pathfinding graph); spawning uses light level,
  biome tables and caps from `sim.spawning`, not the vanilla pack algorithm.
* Terrain is value-noise, not vanilla generation. Structure placement uses the vanilla spacing/separation and the
  stronghold ring facts, so distances and counts follow the research distributions, but shapes are simplified.
* Explosions use exposure rays and the core formula; block destruction is a simplified ray march.
* Fluids flow on a schedule with per-dimension ranges and intervals; flowing water does not push entities.
* A bed explosion next to a PERCHED dragon deals the conservative `dragon.bed_damage_perched` (0) until the fact is
  validated or overridden (then that value, through the head); a bed blast at a flying dragon uses the explosion
  formula (head or body part by distance). So a bed plan cannot pass on the sim alone.
* Boat fall immunity is never granted while `boat.fall_immunity_exceptions` is untested (harsh policy).
* `destroyed_chest` puts the chest four blocks east of the bed and the blast at the feet of a creeper beside it,
  so the bed survives the feet-level explosion; the irreplaceables land in the crater.
* Item entities take one explosion hit against 5 health (no accumulated item damage across explosions).
* The sim never fabricates observations: unreadable states are UNKNOWN, and there is no external dependency to
  fail closed (no `NotConfigured` paths).

## Core change requests

* **CR-1: GameClock tick source after construction.** `GameClock` takes its tick source only at construction and
  has no setter, but the runner builds the clock before the body exists. Request: a public
  `GameClock.attach_tick_source(source)` allowed before `start()`, or the runner creating `SimTickSource()` and
  passing it (it can be bound to the world later). Workaround: `_bind_clock` sets the private `_tick_source` on an
  unstarted clock without one; for a clock over a `SimTickSource` started before binding it re-anchors the private
  `_start_tick` (raising `ContractViolation` if that field is gone); any other clock raises `ContractViolation`.
  A public `GameClock.rebind(source, keep_igt=True)` would remove both private writes.
* **CR-2: start the clock at a day time and IGT.** Scenario worlds start mid-day (for example `dusk_on_surface`
  at day time 12,000) or mid-run (`nether_arrival` with 12 minutes of IGT). Request:
  `GameClock.align(igt_ticks: int, day_time: int)` (or start arguments). Workaround: `align_clock` adjusts the
  private `_start_tick`, `_day_time_at_reset` and `_day_reset_tick` once per clock and returns False if those
  fields are gone.
* **CR-3: package data.** `rsg/bodies/sim/data/sim_facts.yaml` must ship with the package. Request:
  `[tool.setuptools.package-data] "rsg.bodies.sim" = ["data/*.yaml"]` in `pyproject.toml` (editable installs work
  today).
* **CR-4 (optional): detections in the Observation.** `Observation` has no typed property for DETECTIONS /
  HAZARDS / SUBTITLES; consumers use `obs.get(ObsChannel.X)`. A typed accessor would match `obs.f3`, `obs.hud`,
  `obs.screen`.
* **CR-5: `fall.damage_formula` should be `ceil(d - 3)`.** The core fact text is `floor(d - 3)`, but 1.16.1
  `LivingEntity.calculateFallDamage` is `ceil((fallDistance - 3) * multiplier)` and the fact's own notes say to
  budget with ceil. A fractional fall (a jump off a ledge adds about 1.25 blocks) takes 1 HP more in the game than
  the formula says, which is optimistic exactly where safety gates rely on it. Proposed change in
  `rsg/core/data/facts_core.yaml`: `value: "ceil(d - 3)"` (and, if the field exists, a multiplier variable for hay,
  beds and slime). Until then `SimRules.fall_damage` applies `max(formula, ceil((d - 3) x multiplier))` behind
  `sim.conservatism.fall_damage_ceil` (default true); `test_fractional_fall_rounds_up_like_the_game` pins a
  4.25-block fall at 2 HP.

## Review fixes (second pass)

All 24 review findings were accepted and fixed; none were rejected. Behaviour changes visible to dependents:
`SimScenarioLoaded.profile` became `profile_hash`; `SimConfig.publish_truth` defaults to False and truth reaches an
evaluator through `build_sim_body(truth_sink=...)`; `SimHarness`/`SimViews` default to `inventory_mode="observed"`;
detections default to the `"pixel"` profile (no `pos:` tags, noisy quantised distances); paused world inputs fail
with `sim.paused`; `pause_menu.back_to_game` is refused; closing a screen throws the cursor stack; creepers use the
swell counter and explode at their feet; beds set the spawn before the monster check and calm endermen block
sleep. New tests: `tests/body_sim/test_perception.py` plus additions in the contract, damage, mobs, fluids,
inventory, sleep, dragon, physics and rules tests.
