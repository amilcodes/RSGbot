# M02 calculators: implementation notes

Owner paths: `rsg/calculators/`, `tests/calculators/`, this file. Depends on `rsg.core` only.
Test command: `.venv/bin/pytest tests/calculators -q` (221 passed, 7 skipped: the jar-backed loot figures and the
jar barter-table cross-check).

## What is here

Every calculator is a pure function `fn(facts: FactBase, **kwargs) -> CalcResult`, registered with
`@calculator(name, description)` in `rsg/calculators/base.py`. A `FactReader` records every fact id read
(`CalcResult.fact_ids_used`), every conservative value substituted for an untested or conflicting fact, and
every local default from `pending.py`; both are spelled out in `CalcResult.notes`. Monte Carlo calculators
take `seed` (default 1161) and record `seed` and `samples`.

Fact formulas are evaluated, not re-typed: `formula.py` is a small AST-whitelisted evaluator (numbers,
names, `+ - * / ^`, implicit multiplication `2P`, `min max floor ceil abs sqrt`, `;`-separated
assignments). It runs `explosion.formula`, `difficulty.easy_mob_damage_rule`, `fall.damage_formula` and
`dragon.perch_probability` straight from the fact base, so a validation overlay that corrects a formula
changes the output with no code change. Nothing reaches `eval`.

| Module | Tools (strategist names) | Method |
|---|---|---|
| `barter.py` | `barter_ingots_for_target`, `barter_success_probability`, `barter_expected_yield`, `barter_time`, `pearls_combined_probability`, `barter_monte_carlo` | exact DP over capped counts (+ seeded MC cross-check) |
| `kills.py` | `kills_for_drops` | binomial, log-space |
| `eyes.py` | `eyes_budget`, `eyes_needed`, `eyes_throws_supported` | closed form |
| `explosion.py` | `explosion_damage`, `explosion_safe_distance`, `explosion_table` | fact formula + Easy rule + armor |
| `fall.py` | `fall_damage`, `max_safe_fall` | fact formula; planning bound = same formula with `floor` -> `ceil` |
| `triangulation.py` | `triangulation_two_ray`, `triangulation_range_error`, `triangulate_stronghold`, `suggest_next_throw` | report formula; clean-room Bayesian posterior |
| `structures.py` | `nether_structures_monte_carlo`, `nether_no_fortress_inner_four`, `nether_quadrant_search_order`, `nether_region_info` | MC / exact |
| `strongholds.py` | `stronghold_distance_monte_carlo` | MC (modes origin, blind, educated, from_point) |
| `loot.py` | `loot_simulate`, `loot_scenario` | loot-table engine over `GameDataSource`; fact lookup without the jar |
| `dragon.py` | `dragon_perch_odds`, `dragon_strafe_odds`, `dragon_perches_needed` | closed form |
| `tools.py` | `tool_descriptions(style)`, `CalculatorToolbox`, `call_tool` | dispatch |

### For other modules

* **Strategist (M18).** `CalculatorToolbox(facts, game_data=None, jar_path=None)` or
  `CalculatorToolbox.from_settings(settings, facts)`; pass the knowledge module's full fact base.
  `toolbox.descriptions(style)` (preferred) or `tool_descriptions(style, facts=None)` gives strict schemas
  (`additionalProperties: false`, `$ref` inlined, tool-safe names) with `{{fact.id}}` placeholders rendered
  from the fact base (the module-level function uses the core facts unless `facts` is given, so M18 should
  switch to `toolbox.descriptions()` to see overlays in prompt text). `toolbox.call(name, args)` returns the
  `CalcResult`; `toolbox.call_json(name, args)` returns a compact dict (floats to 6 significant digits) for a
  tool_result block. Errors: `UnknownTool`, `ToolArgumentError` (pydantic or semantic, message is safe to
  hand back to the model), `CalculatorDataError` (an `RsgError`: malformed/inconsistent fact, fact formula
  that does not evaluate, missing fact, jar table that disagrees with the facts; retrying with other
  arguments will not help), `NotConfigured` (loot simulation without a usable jar). `toolbox.availability()`
  returns `HealthReport`s: loot DEGRADED without a jar, UNAVAILABLE when the configured jar is rejected (not
  1.16.1, no `version.json`, corrupt or unreadable; cached, never reopened), UNTESTED with a jar;
  `calculators.barter` UNAVAILABLE when the jar's `gameplay/piglin_bartering` disagrees with
  `barter.table_1_16_1` (then every barter tool raises `CalculatorDataError` with the diff). Tool descriptions
  are linted against `rejected_claims.yaml` in the tests.
* **Endgame skills (M15).** `BayesianSolver(facts, sigma_deg=..., outlier_prob=0.01, min_sigma_deg=None)`;
  `ThrowObservation.from_eye_throw(EyeThrow, base_sigma_deg=0.3, min_sigma_deg=None)` converts perception's
  `EyeThrow` (sinking/rising included). The alignment residual is added in quadrature to `base_sigma_deg`,
  and the solver never uses less than its `min_sigma_deg` (default: its `sigma_deg`), so an optimistic
  residual cannot make the posterior overconfident; unusable residuals (NaN, negative, total > 45 degrees)
  give `None`. `two_ray(..., chunk_offset=...)` and `snap_to_chunk_target(x, z, offset)` REQUIRE the offset:
  pass `eye_target_offset(FactReader(facts))` (the eye target changed in 1.19). `solver.posterior(throws, top_k)` -> `StrongholdPosterior` (candidates with
  chunk, eye target, staircase `(4, 4)` and dig `(3, 3)` coordinates from `stronghold.staircase_chunk_offset`,
  probability, distance, per-throw residuals; warnings for > 3 sigma residuals, throws beyond the radius where
  a second-ring stronghold can be the nearest (`ring2_safe_radius`, ~2,330 blocks with the conservative band),
  single-throw fixes, a candidate cap; the tool wrappers copy these warnings into `CalcResult.notes`). `solver.suggest_next_throw(throws, baseline=300)` -> `NextThrowSuggestion`
  (`throw_across_bearing` with the point and walk yaw, or `go_confirm` at MAP >= 0.95). `two_ray(...)` is the
  report formula for a quick fix. Dig only after a sinking eye.
* **Supervisor / gates.** `explosion_damage`, `explosion_safe_distance`, `fall_damage`, `max_safe_fall` are
  plain functions usable in gate predicates (they are pure and cheap).
* **SimBody (M09).** "Damage numbers equal the calculators'": call `explosion.explosion_breakdown(...)` /
  `fall.fall_damages(...)` with a `FactReader`.

## Report figures and where they are tested

| Figure (MODULES.md M02) | Result | Test |
|---|---|---|
| Ingots for 12 pearls 44 / 97 / 116; 14 pearls 52 / 107 / 128 | exact 44 / 96 / 116 and 52 / 107 / 128 | `test_barter_kills_eyes.py` |
| P(12 pearls) 16 / 12 / 4 blocks = 98 / 93 / 40%; P(14) 16 / 12 = 97 / 90% | 98.3 / 93.6 / 40.4; 97.3 / 90.4 | same |
| Fire resistance within 45 / 64 ingots 89 / 95.5% (closed form) | equals `1 - (1 - 20/423)^n` | same |
| ~75 string per 100 ingots; 10 obsidian median 102; 2 / 10 min per 100 ingots | 75.7; 102; 2.0 / 10.0 | same |
| Endermen 24 expected, 32 -> 94.5% (12), 36 -> 93% (14); blazes 14, 20 -> 94% | identical | same |
| 28% need all 12; 14 eyes: 4 throws 99.2%, 6 throws 96.5%; 16 eyes 8 throws 99.7% | 28.2; 99.2; 96.5; 99.7 | same |
| Bed 36.5 / 26.7 / 18.3 at 0 / 2 / 4, 1 blocked; creeper 22.5 / 17.5 | identical, cross-checked against the `calculated` facts | `test_damage_and_dragon.py` |
| Fall `floor(d-3)`, `ceil(d-3)` planning, 23.5 lethal | max safe fall at 20 HP = 22 (planning) | same |
| Two-ray snaps to `(16i+8, 16j+8)`; range error 420 / 25 | identical (and vs `triangulation.error_example`) | `test_triangulation.py` |
| P(no fortress in inner 4) 0.13 | 0.1296 exact | `test_structures_strongholds.py` |
| Nearest bastion median ~275, P(<400) ~0.84; fortress ~305, ~0.75; path median ~635, p90 ~830 | 273 / 0.84; 301 / 0.75; 636 / 829 | same |
| ++ quadrant first | ++, then +- / -+, then -- | same |
| Strongholds from origin 1,670 / 2,090; blind 1,080 / 1,770; educated ~320 | see "Deviations" | same |
| Loot 31 / 61 / 74 / 97%; ruined portal 73 / 61% | engine tested on synthetic tables; real tables are `untested_integration` | `test_loot.py` |
| Perch 1/(3+c); 0 crystals: 90% within 6; perches axe-only 4, with beds 2 | 91.2%; 4; 2 once bed damage is validated (see below) | `test_damage_and_dragon.py` |

## Deviations and decisions

* **Barter is exact, not Monte Carlo.** Ingots are independent table draws, so a DP over capped counts gives
  exact CDFs (and joint targets such as 12 pearls plus one fire resistance). The report's 97 at the 90% point
  is 96 exactly (its 100,000-sample simulation is within 1). `barter_monte_carlo` reproduces the simulation
  method and the tests check it against the DP.
* **Strongholds: the band.** `stronghold.first_ring_radius` is CONFLICTING, so `FactBase.value` returns the
  conservative 1,280-2,816 envelope. With it, the median from the origin is ~1,597 (the notes' 1,595 from
  exactly the origin); the report's 1,670 / 2,090 came from 1,408-2,688. Both are tested (`band` override).
  The gap is the band, not the start disc. V19 settles it; a validated overlay flows through automatically
  (tested).
* **Strongholds: educated travel.** The report's "median ~320, p90 ~800" equals `|U - 1760|` with `U` one
  uniform radius in 1,408-2,688, i.e. it ignores that the eye points at the NEAREST of three strongholds.
  The default model (`bearing_target="nearest"`) gives ~265 (fact band) / ~205 (1,408-2,688);
  `bearing_target="uniform_single"` reproduces 320 / 800 and says so in the notes.
* **Dragon with beds.** `dragon.bed_damage_perched` is UNTESTED with conservative value 0, so
  `dragon_perches_needed(beds_per_perch=1)` plans 4 perches (beds add nothing) and says so, until V06 writes a
  measured value; with a measured 55 the answer is 2 (tested through a validation overlay). Each perch is a
  sequence of damage events (`perch_plan`) that ends with the event taking sitting damage above
  `dragon.sitting_takeoff_damage`; that event still lands, so axe-only is 6 x 9 = 54 per perch, and after
  45 of melee the first real bed ends the perch. `beds_per_perch` > 1 therefore never plans more than one
  real bed (the note cites the playbook's one obsidian-shielded bed per perch) and never a one-cycle kill
  (rejected claim RC-S4); tested for 2-4 beds.
* **Bayesian solver.** Clean-room from the concepts in Ninjabrain's public PDF only: ring prior (count,
  band), the "nearest stronghold to every throw position" factor (the other first-ring strongholds at
  +-120 degrees with radius quantiles, AND the second ring: 6 strongholds, uniform phase, radius uniform in
  4,352-5,888, pending facts `stronghold.second_ring_*`; exactly 1 whenever no ring-2 point can be that near,
  so it costs nothing near the origin), normal or von Mises angle likelihood mixed with an outlier
  probability, sinking/rising factors from `eye.sink_distance_blocks`. The nearest factor is applied by branch
  and bound over ALL candidates sorted by the other terms (exact to 1e-9 of the mass; an optional
  `max_prior_candidates` cap reports the bound on the skipped mass as a warning and in
  `dropped_mass_bound`). Band and snapping: the conflicting fact's conservative 1,280-2,816 is the wiki's
  envelope, which already contains the biome snap, so it is used unblurred; a validated generator band
  (V19, e.g. 1,408-2,688) is blurred by `stronghold.biome_snap_chunks` x 16 (`band_includes_snap` overrides
  the automatic choice). Throws beyond `ring2_safe_radius` warn; throws where no first-ring candidate can be
  the nearest (e.g. 6,000 blocks out) raise instead of returning a fabricated fix. Tested for accuracy,
  calibration (an offline check over 150 synthetic worlds measured the true chunk in the 90% credible set
  91% at sigma 0.3 and 96% at sigma 0.1; with perception claiming 0.01 degrees while the true error is 0.2,
  98.7% and a mean MAP probability of 0.11 against a 17% MAP hit rate, i.e. conservative), a test that a tiny
  per-throw sigma leaves the posterior unchanged, an end-to-end test with `rsg.core.units.yaw_to` and
  `EyeThrow`/`Facing`, outlier robustness, sinking eyes and the go-confirm switch. With two throws 300 blocks apart at ~1,600 blocks the posterior
  spread is ~40-100 blocks at sigma 0.3, which is why the playbook adds a third throw within ~150 blocks and
  a sinking-eye confirmation.
* **Margins.** `margin_hp` in `max_safe_fall` and `explosion_safe_distance` is health that must REMAIN:
  damage is allowed while `hp - damage >= margin_hp` (strictly `> 0` when the margin is 0, so 0 HP is never
  "safe"); both share `base.survives`. At 20 HP, margin 6 -> 17 blocks (14 damage leaves exactly 6).
* **Barter bounds.** Ingot budgets are capped at 20,000 (`MAX_INGOTS`), each target count at 2,000, a joint
  DP state at 250,000 cells and enderman kills at 10,000 (schema `le=` bounds plus checks), so a tool call
  cannot loop or allocate without bound; the kill distribution uses the log-space binomial (no overflow at
  1,000+ kills); probabilities are clamped to [0, 1]. `barter_monte_carlo` caps trials at 200,000, runs in
  chunks of 50,000, and treats unfinished sequences as needing more than `max_ingots` (quantiles beyond the
  finished share are `null`; the mean is flagged a lower bound).
* **Barter table vs jar.** `verify_barter_table(reader, data)` (`@untested`) maps the jar's
  `gameplay/piglin_bartering` entries onto the fact keys (soul-speed book/boots, fire-resistance potions by
  NBT) and lists every weight/count difference; the toolbox runs it once per jar (tested on synthetic tables
  including the 1.16.2+ pearl weight 10).
* **Descriptions cite facts.** Game numbers in tool and parameter descriptions are `{{fact.id}}`
  placeholders (barter examine seconds, baby fraction, gold-block ingots, basalt assumption, fortress
  probability, perch formula, fall formula, frame count); derived example figures were removed.
* **Nether strip.** `nether_region_info` returns `in_start_free_strip` (renamed from `in_separation_strip`):
  no structure START chunk lies there, but fortress and bastion pieces can extend into it.
* **Educated travel geometry.** The exit point is where the bearing from the home portal reaches Overworld
  radius `nether_radius` x 8 from (0, 0) (`exit_along_bearing`); `start_radius` must be smaller than that
  radius. With `start_radius=0` this is unchanged.
* **Band override.** `stronghold_distance_monte_carlo(band=...)` lists `stronghold.first_ring_radius` as
  consulted but not as conservatively used, and says in the notes that the override replaces the conflicting
  fact and is unverified until V19.
* **Explosions.** Outside the blast sphere (impact <= 0 at exposure 1) damage is 0; the formula's "+1"
  applies only inside it. Armor uses a local formula (pending fact). Only Easy and Normal are modelled
  (ruleset runs are Easy).
* **Structures.** Distances are to start-chunk centres; the basalt failure share is an assumption (0.16)
  exposed as `basalt_fail` and reported as `(assumption)` in the notes.
* **Loot.** The engine supports the 1.16 chest/mob subset and raises `UnsupportedLootFeature` for anything
  else rather than mis-simulating. Without the jar, `loot_scenario` returns the researchers' calculated facts
  with `method="lookup"`; `loot_simulate` raises `NotConfigured` (config key `paths.client_jar_path`).
  `tools.open_client_jar` is `@untested` (needs the user's jar).
* **Precision.** `CalcResult.value` keeps full float precision for programmatic callers; only
  `CalculatorToolbox.call_json` rounds (6 significant digits) to keep model context compact.

## Untested until enabled

* `rsg.calculators.tools.open_client_jar` and the jar path of `CalculatorToolbox` (needs
  `RSG__PATHS__CLIENT_JAR_PATH`); `tests/calculators/test_loot.py::test_real_tables_reproduce_researchers_figures`
  (6 cases) and `tests/calculators/test_barter_kills_eyes.py::test_fact_barter_table_matches_the_real_jar` run
  when that env var points at the user's 1.16.1 jar. Rejected jars (wrong version, no `version.json`,
  corrupt) are tested with synthetic files.
* `rsg.calculators.barter.verify_barter_table` against the real jar (tested on synthetic tables only).
* Validation against the practice mod's oracle (`mods/rsg-practice`, `state.eye_target`, `state.structures`)
  belongs to M20; the solver's inputs and outputs use the same F3 conventions, so a validation scenario can
  feed oracle throws into `BayesianSolver` and compare with `state.eye_target`.

## Core change request

**What.** Add these facts to `rsg/core/data/facts_core.yaml` (or to `data/facts/` via the M01 importers). The
calculators currently use local defaults from `rsg/calculators/pending.py`, keyed by exactly these ids;
`FactReader.pending` prefers the fact base, so once the facts exist the local defaults stop being used with no
code change (a test then asks for the default to be deleted).

**Why.** "Nothing hard-coded that a fact provides": these numbers are game mechanics (or one modelling
assumption) that no core fact provides yet, and results that use them currently carry a
"local defaults pending a core fact" note.

```yaml
  - id: recipe.gold_block_ingots
    title: Gold ingots crafted from one block of gold
    value: 9
    unit: ingots
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Block_of_Gold
    status: cited
  - id: recipe.blaze_powder_per_rod
    title: Blaze powder crafted from one blaze rod
    value: 2
    unit: items
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Blaze_Powder
    status: cited
  - id: end_portal.frame_count
    title: Frame blocks in an End portal
    value: 12
    unit: frames
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/End_portal
    status: cited
  - id: armor.damage_reduction
    title: Fraction of damage removed by armor points and toughness
    value: "min(20, max(armor/5, armor - 4*damage/(toughness + 8)))/25"
    unit: fraction
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Armor
    status: cited
  - id: player.max_health
    title: Player maximum health without effects
    value: 20
    unit: hp
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Health
    status: cited
  - id: nether.structure_placement_range_chunks
    title: Chunks per axis in which a Nether structure start can lie inside its region
    value: 23
    unit: chunks
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Bastion_Remnant
    extra_sources: [https://github.com/Cubitect/cubiomes/blob/master/finders.c]
    status: cited
  - id: nether.bastion_basalt_fail_fraction
    title: Share of bastion attempts that fail in basalt deltas (assumption)
    value: 0.16
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Basalt_Deltas
    status: untested
    notes: Researchers' assumption from the biome's volume share; not measured.
  - id: stronghold.biome_snap_chunks
    title: Maximum per-axis stronghold displacement by the biome search
    value: 7
    unit: chunks
    version: "1.16.1"
    source_url: https://github.com/Ninjabrain1/Ninjabrain-Bot/blob/main/triangulation.pdf
    status: cited
  - id: stronghold.second_ring_radius
    title: Second-ring stronghold distance band from the origin
    value: [4352, 5888]
    unit: blocks
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Stronghold
    status: cited
    notes: Wiki envelope (biome snapping included); the eye points at the nearest stronghold of any ring.
  - id: stronghold.second_ring_count
    title: Strongholds in the second ring
    value: 6
    unit: strongholds
    version: "1.16.1"
    source_url: https://minecraft.wiki/w/Stronghold
    status: cited
  - id: dragon.strafe_probability
    title: Strafe chance after a failed perch roll (d = player distance to the fountain, c = crystals)
    value: "1 - ((floor(d^2/512) + 1)/(floor(d^2/512) + 2)) * ((c + 1)/(c + 2))"
    version: "1.16.1"
    source_url: https://mcsr.miraheze.org/wiki/Dragon_fight_mechanics
    status: cited
```

**Why the ring-2 facts.** The solver must count second-ring strongholds in the "nearest stronghold"
factor and warn when a throw is far enough out for one to be the nearest
(`research_notes/.../stronghold_and_dragon_fight.md`, wiki citation).

**Optional (non-blocking).** `CalcResult` could carry `used_conservative: tuple[str, ...]` and
`pending_defaults: tuple[str, ...]` fields so consumers need not parse `notes`. Proposed code in
`rsg/core/knowledge.py`:

```python
class CalcResult(BaseModel):
    ...
    used_conservative: tuple[str, ...] = ()
    pending_defaults: tuple[str, ...] = ()
```

`FactReader.result` would then fill both (the notes text would stay for the strategist).

## Review response (second pass)

All review findings were applied; none rejected. API changes, all in this module:

* `two_ray(..., chunk_offset=...)` and `snap_to_chunk_target(x, z, offset)` no longer default the offset
  (use `eye_target_offset(FactReader(facts))`).
* `ThrowObservation.from_eye_throw` gained `base_sigma_deg` (residual added in quadrature) and returns
  `None` for unusable residuals; `ThrowObservation.sigma_deg` can only widen the solver sigma.
* `BayesianSolver` gained `min_sigma_deg` and `band_includes_snap`; `max_prior_candidates` now defaults to
  `None` (all candidates). `StrongholdPosterior` gained `min_sigma_deg`, `band`, `snap_blur`,
  `ring2_safe_radius` and `dropped_mass_bound` (all with defaults).
* `nether_region_info` value key `in_separation_strip` -> `in_start_free_strip`.
* `max_safe_fall` / `explosion_safe_distance`: `margin_hp` is now "at least this much remains" (one step less
  conservative than before, matching the field description).
* New: `CalculatorDataError` (`rsg.calculators.base`, re-exported), `verify_barter_table`,
  `jar_barter_table`, `perch_plan`, `exit_along_bearing`, `ring2_safe_radius`, `CalculatorToolbox.jar_error`,
  `CalculatorToolbox.barter_table_diffs()`, `tool_descriptions(..., facts=...)`, `render_fact_placeholders`.
  `FactReader` shape errors are now `FactShapeError` (subclass of `CalculatorDataError` and `TypeError`), so
  existing `except TypeError` callers keep working.
