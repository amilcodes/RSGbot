# M09 body_sim: implementation notes

Owner paths: `rsg/bodies/sim/`, `tests/body_sim/`, this file. Depends on `rsg.core` only (plus numpy and
pydantic, already in the environment).
Test commands: `.venv/bin/pytest tests/body_sim -q` (245 passed, about 75 s) and `.venv/bin/pytest tests/core -q`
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
  `death.attack.*` keys; chat lines carry `GameText` with source `lang:<key>`.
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
