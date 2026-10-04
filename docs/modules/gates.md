# M11 gates: implementation notes

Owner paths: `rsg/gates/`, `tests/gates/`, this file. Depends on `rsg.core` only, and imports no supervisor, arbiter, strategist, runner or body code.

Tests: `.venv/bin/pytest tests/gates -q` (259 tests; `test_review_fixes.py` holds the regression tests for the review findings). The core suite stays green.

## What is here

| File | Contents |
|---|---|
| `registry.py` | `GateRegistry(facts, predicates=None, *, catalog=None, bus=None, risk_policy=None, policy=None)`, `CatalogGate` (generic catalog entry), `PiglinDisturbanceGate`, `GATE_IMPLEMENTATIONS` (an explicit binding for each of the 32 catalog ids), `GateEvaluation`, `undeclared_gate_tags`, `missing_exception_skills` |
| `predicates.py` | One function per `gates.*` predicate (23 gate predicates and 3 exception predicates), `GATE_PREDICATES`, `register_gate_predicates(registry)`, `ARG_BUILDERS` and `build_args` (facts, risk policy and gate policy become predicate args) |
| `options.py` | `GatedOptionGenerator` (implements `rsg.core.gates.OptionGenerator`), `PhaseGuide` protocol, `StaticPhaseGuide(.from_cards)`, `ForcedOption`, `OptionScoring`, `OptionSource`, filter reason ids |
| `signals.py` | The `WorldView.extras` keys and payload models the predicates read (the producer contract), milestone ids, detection classes, `GATE_TAG_VOCABULARY`, `COMBAT_TAGS` |
| `policy.py` | `GatePolicy` (geometry stated in catalog rule text that is not yet a fact) and the three evidence levels |
| `testing.py` | Test builders: `gate_view`, `make_spec`, `skill_registry`, `det`, `hazard`, `coord`, `inventory`, `milestones`, `StubSkill`. Other modules' tests may use them. |

### Wiring (runner / supervisor)

```python
gates = GateRegistry(facts, predicate_registry, bus=bus, risk_policy=lambda: directive_gate.policy_in_force)
generator = GatedOptionGenerator(gates, bus, guide=phase_guide, capabilities=body.capabilities,
                                 predicates=predicate_registry)
option_set = generator.options(view, directive, skill_registry, forced=forced_options, routes=active_routes)
ok, blockers = gates.allows(view, skill_spec)   # re-check a forced call before running it (publishes nothing)
```

* `risk_policy` takes a `RiskPolicy` or a zero-argument callable. Gates read the edge margin, lava margin, voluntary drop and confidence floor from the policy in force, so a validated directive can only move these thresholds within the core bounds.
* `predicates` should be the run's shared `PredicateRegistry`, with all module predicates registered. The `gates.*` names are registered into it. If a `gates.*` name is already bound to a different implementation, `register_gate_predicates` raises: that namespace is owned here, and a silent override could weaken a gate.
* `guide` comes from M01. It needs `allowed_skills(phase)` (names or globs from the phase card) and `route_skills(phase, route_id)` (the route-id to skills mapping). `PhaseCard` has no route field, so M01 holds that mapping. `StaticPhaseGuide.from_cards(cards, routes)` adapts plain data.

## Gate evaluation, and how it fails closed

1. Every catalog `fact_ids` entry is read through `FactBase.value`. `GateDecision.fact_statuses` records each effective status, or `missing`. `used_conservative_fact` is set whenever any lookup used a conservative value. This is reported on every evaluation, active or not, because the gate exists because of that branch.
2. `applies_in`: a gate is skipped only when the dimension reading is confident (OK status, at or above the confidence floor) and outside the list. Unknown or low-confidence dimension means the gate applies.
3. Predicate: `PredicateSpec(name, args, on_unknown=TRUE)`. The gate is active on any of these: a missing fact, an args builder error, an unregistered predicate, or a predicate that raises.
4. Exceptions apply only if the exception predicate is TRUE on verified evidence (`on_unknown=FALSE`). If a gate lists exceptions but has no exception predicate, those exceptions never apply.
5. A gate implementation that raises removes everything it targets (`GateRegistry._safe_evaluate`).
6. `GateBlocked` is published for each active gate that removed at least one candidate. It carries `used_conservative_fact`.
7. Directives never loosen a gate. `evaluate` accepts the directive only because the protocol requires it.

### Evidence levels (asymmetric, in `policy.py`)

* **danger**: any value-carrying reading (OK, LOW_CONFIDENCE or STALE) proves a hazard is present.
* **confident**: OK status, confidence at or above `RiskPolicy.min_perception_confidence`, and not ASSUMED. This is required to conclude a hazard is absent.
* **verified**: confident, and the provenance is either observational evidence in the view's mode (`evidence_allowed`) or one of the derived provenances the signal contract accepts for that extras key (`signals.DERIVED_EVIDENCE_BY_KEY`, column "verifying derived" below). This is required for positive safety conditions: obsidian cover, perched dragon, zero crystals, gold armour worn, the 2-high cell, the bunker, the pillar, frame-cell water, and water at the pillar base.

ASSUMED (a skill's predicted state) and DEAD_RECKONED never verify anything, for any key. Keys whose values are honestly derived in a real RULESET run (tracker counts, fused geometry, ledger entries committed from pixel evidence) accept LEDGER and/or CALCULATED; keys that must be read off the screen (bed cover from the F3 targeted block, aim target) accept pixels only. Without this, in RULESET runs the gold-armour, blaze-bunker, golem-pillar and walled-chest conditions could never be met (armour slots are only visible while the inventory is open; geometry and counts are derived).

## Signal contract for producers (extras keys)

When a key is absent the dependent gate stays closed. These are **untested until the producers exist** (M06, M12-M15).

| Key | Payload | Producer | Verifying derived provenances | Read by |
|---|---|---|---|---|
| `endgame.dragon` | `DragonState(mode, distance_blocks, perches_completed)` | M15 tracker (owns the perched/flying decision) | CALCULATED | perched_only, first_perch_in_open, never_jump_near, never_on_pillar_while_flying, camera-down head exception, bed exception |
| `endgame.crystals_alive` | `int` | M15 crystal tracker | CALCULATED, LEDGER | perched_only, bed exception (or milestone `dragon.crystals_cleared`; any crystal detection vetoes) |
| `endgame.bed_cover` | `BedCover(block_id, between_player_and_pillow)` | M15 (F3 targeted block) | none (pixels only) | bed exception (block must equal fact `bed.blast_shield_block`) |
| `endgame.pillar_climb` | `PillarClimb(water_at_base)` | M15 | LEDGER | caged-crystal exception |
| `endgame.aim_target` | `AimTarget` | M15 | none (pixels only) | camera_down_while_moving (DRAGON_HEAD only with a verified perched dragon) |
| `survival.enclosure` | `Enclosure(walled_in, roofed, interior_height_blocks, wall_thickness_blocks)` | M12 | LEDGER, CALCULATED | enderman cell exception (height < fact `enderman.height`), piglin chest opening |
| `survival.pillar` | `PillarStand(standing_on_top, height_blocks, built_before_engagement)` | M12/M13 | LEDGER, CALCULATED | golem.pillar_first (height >= fact `golem.safe_pillar_height`, conservative 4) |
| `survival.boat_drop_plan` | `float` | M12/M13 | CALCULATED | boat.untested_drop (only once V14 validates; whole tested heights only) |
| `nether.blaze_bunker` | `BlazeBunker(in_bunker, doorway_width_blocks, doorway_height_blocks, spawner_distance_blocks)` | M14 | LEDGER, CALCULATED | blaze.doorway_only (height < fact `wither_skeleton.height`, width 1, spawner distance known and in [1, 2]) |
| `nether.bastion_type` | `str` | M14 | (danger/confident only) | bastion.stables_skip (also reads `CoordKind.BASTION` attrs `bastion_type`) |
| `portal.frame_cell` | `FrameCell(water_in_or_beside, water_only_below)` | M13 | LEDGER | portal.water_before_lava |
| `worldmodel.armor_worn` | `ArmorWorn(items, complete)` | M06 (PIXEL_GUI while the inventory is open, then the LEDGER entry committed from it) | LEDGER | piglin.gold_before_view (HUD armour 0, or a complete read without gold, vetoes) |
| `worldmodel.mob_tracks` | `tuple[Detection, ...]` | M06 (recently seen, now out of view; mobs and `hazard.lava`) | (danger/confident only) | piglin radius, enderman, zombified piglin, wither skeleton, the three lava gates |

Payloads may be model instances or dicts that validate. A malformed payload counts as unknown. For tuple payloads (`mob_tracks`) every element is validated as a `Detection`; one malformed element makes the whole reading unable to prove absence (a valid danger element still counts).

Gold armour is also verified without `armor_worn`: the supervisor milestone `nether.gold_boots_on` plus a verified HUD armour of at least 1 (the armour bar is always on screen). Residual risk, documented: if the boots break while other armour is worn and no armour-slot read contradicts it, this path stays open until the next armour read.

Core fields the predicates read: `dimension`, `position`, `detections` (`entity.minecraft.piglin|zombified_piglin|enderman|wither_skeleton|end_crystal|ender_dragon`, `hitbox.dragon.*` with optional tags `perched` / `flying`, and `hazard.lava`), `hazards` (DROP depth, LAVA, VOID, UNKNOWN; yaw offset for "behind"), `hud` (armour, effects), the inventory ledger (fire-resistance potions), coordinate book (`BED_SPAWN.confirmed_by_message`, `BANK_CHEST.sealed/near_respawn/respawn_entry_id`, `BASTION.bastion_type`), and milestones (`end.arrived`, `end.inside_ring`, `nether.gold_boots_on`, `dragon.first_perch`, `dragon.crystals_cleared`, `dragon.killed`).

Producer obligations that the gates rely on (they fail closed when unmet):

* **Dragon tags.** M15's tracker owns the perched/flying decision (`endgame.dragon`). Dragon detections may carry `perched` or `flying`. An untagged detection (for example M05's F3+B extractor classes `hitbox.dragon.head` with `hitbox_visible`/`head_hypothesis`) means "mode unknown": it neither vetoes a verified PERCHED state nor verifies one. A `flying` tag always vetoes.
* **Bank chests.** The banking skill must set `respawn_entry_id` on the BANK_CHEST entry to the BED_SPAWN entry it was placed beside. A chest without the link never passes the bank gate.
* **End entries.** The supervisor records `end.arrived` on every End entry, including a re-entry after a death (`MilestoneLedger.record` appends, so records are chronological).
* **Blaze bunker.** `spawner_distance_blocks` is the horizontal distance from the doorway opening to the spawner block.
* **Lava detections.** `hazard.lava` detections (in view or tracked) with `distance_est` and `yaw_offset_deg` make the edge, lava-behind and scaffold gates active. They never prove that lava is absent; that still needs a confident `hazards` reading.

## Deviations and decisions

* **Piglin disturbance gate is stricter than one predicate.** The catalog rule says breaking a chest, gold block or nether gold ore angers piglins regardless of line of sight. So `PiglinDisturbanceGate` lets walls restore `open_chest` only. The break tags stay removed while any piglin is, or may be, within the radius (extra predicate `gates.piglin_within_16`).
* **"Within 16" includes out-of-view piglins.** If M06 publishes `worldmodel.mob_tracks`, those tracks count as well. An unknown distance counts as within the radius.
* **`gates.end_arrival_complete` follows arrival episodes and is determinate.** TRUE (no leaving the ring) when a confident End position is within fact `end.pillars.ring_radius` of the fountain axis. Otherwise FALSE while an arrival episode is open (the latest `end.arrived` record is later than the latest `end.inside_ring` record), so a re-entry after a death can bridge in again. Otherwise TRUE once `end.inside_ring` was reached or the dragon phase runs, and FALSE before any arrival (the arrival procedure itself bridges from the platform outside the ring). Likewise `first_perch_pending` is TRUE until the dragon tracker or milestone says the first perch has ended.
* **`lava_behind`**: lava within the margin counts unless its bearing is known and strictly within ±45° of the crosshair (`GatePolicy.lava_front_half_angle_deg`, which can only be lowered). Sides and unknown bearings count as behind, because knockback is not exactly opposite the crosshair.
* **Boat drops** are trusted only at a planned height within 0.1 block of a whole height (V14 tests whole heights), inside the V14 procedure range 5..60 (`GatePolicy.boat_drop_tested_*`, stricter-only), and not failing. A validation overlay may give `measured_value: {failing: [...], tested: [lo, hi]}` to narrow the range; a plain list is the failing heights.
* **Blaze bunker** also needs the doorway 1-2 blocks from the spawner (`GatePolicy.bunker_spawner_*_distance_blocks`, stricter-only); an unknown distance never verifies.
* **Wither skeleton "in reach"** is treated as any wither skeleton in view, whatever the distance. A melee exchange is never wanted.
* **Bank chest**: the nearest bank chest in the current dimension must be `sealed`, `near_respawn` and carry `respawn_entry_id` equal to the latest message-confirmed `BED_SPAWN` entry id. A missing link means not ok. No confirmed respawn point means the gate is active.
* **Option set `removed`** also lists candidates removed by filters, using `filter.*` ids (`filter.unknown_skill`, `filter.phase`, `filter.capability:<flag>`, `filter.capability_unknown:<flag>`, `filter.precondition:<pred>`, `filter.precondition_unregistered:<pred>`, `filter.precondition_error:<pred>`, `filter.invalid_params`, `filter.excluded_namespace`, `filter.not_offered`) next to `(skill, gate_id)` pairs. Collaborator failures are logged against the pseudo skill `*`: `filter.guide_error:<Exc>`, `filter.capabilities_error:<Exc>`, `filter.risk_policy_error:<Exc>`, `filter.generator_error:<Exc>`. To count gate removals, filter on the `gate.` prefix.
* **Every call publishes `OptionSetOffered`.** A raising guide gives no guide candidates, a raising capability source means capabilities unknown, a raising risk-policy source means the core RiskPolicy for scoring (the gates already failed closed on the same error), a raising precondition removes only that skill, and any other unexpected error yields an empty option set, which is still logged.
* **Directive candidates.** `preferred_skills` only boost skills that are already candidates (core: "must be among offered options"); others are dropped as `filter.not_offered`. The `exclude_namespaces` (`reflex`, `motor`) apply to every source except `forced`, so a directive or route can never surface a primitive that may not declare gate tags. Directive `skill` objectives outside the phase card are still candidates (they pass the `SkillSpec.phases` filter and all gates); restricting them to the card is left to the supervisor.
* **Forced options** (`forced=`) skip the phase filter but not capabilities, preconditions or gates. Forced options with invalid params are removed. Directive objective params that do not validate are dropped, and the arbiter fills them.
* **A stale directive** (wrong stage epoch) is ignored entirely: no candidates, no bias, and `directive_id=None`.
* **Without a guide**, phase candidates are the skills whose `SkillSpec.phases` names the phase or is empty. The `reflex.*` and `motor.*` namespaces are never phase candidates.
* **Scoring only orders the options.** It never removes one (`OptionScoring`): forced options come first, then objective (plus priority), preferred, route and phase sources, plus `option_bias`, plus a milestone-objective bonus. A risk-class penalty doubles when health is below `retreat_health_hp` or unknown. Fight-tagged skills are penalised when hunger is below `pre_fight_min_hunger` or unknown.

### Review round 1 (all findings accepted)

* Mob tracks given as dicts are validated as `Detection`s; a malformed element keeps absence unprovable.
* The bank chest needs an explicit `respawn_entry_id` link. The gate still judges the bank chest nearest the player, because the view does not say which chest a store skill targets. With the explicit link, a wrong nearest chest can only make the gate stricter.
* Boat drops are limited to whole heights in the V14-tested range.
* Verified evidence is defined per extras key, so realistic RULESET provenances (LEDGER armour, CALCULATED crystal count, LEDGER bunker) work. ASSUMED and DEAD_RECKONED never verify.
* The option generator always publishes, removes a raising precondition, and guards the guide, capability and risk-policy sources.
* `exclude_namespaces` applies to every non-forced source. `preferred_skills` only boost existing candidates.
* Untagged dragon detections are "mode unknown"; only a `flying` tag vetoes.
* The blaze bunker needs a spawner distance of 1-2 blocks.
* The camera-down head exception needs a verified perched dragon.
* `end_arrival_complete` is episode-based and position-aware.
* `hazard.lava` detections feed the three lava/edge gates, as danger evidence only.
* The lava front half-angle is 45 degrees, so sides count as behind.

### Operational consequence of failing closed

With the hazards channel UNAVAILABLE (no hazard detector yet), the edge and lava gates remove `sprint`, unsneaked edge moves and all `melee`/`combat` options everywhere. With detections UNAVAILABLE, every option touching piglins, endermen and wither skeletons is removed. This is intended. The doctor and runner should report it as degraded availability rather than work around it.

## Untested until enabled

* All producer-side extras keys listed above. The predicates are tested with synthetic payloads only.
* Producer obligations listed under the signal contract (dragon tags, `respawn_entry_id` link, `end.arrived` on every entry, bunker spawner distance, provenances).
* `GatePolicy.block_reach_fact_id` (`player.block_reach_blocks`): absent from the facts. The conservative fallback of 6 blocks is used and reported as `missing`.
* Integration checks for the runner: `undeclared_gate_tags(all_skill_specs)` must be empty, and `missing_exception_skills(registered_names)` must be empty once M12-M15 register `endgame.perch_bed`, `endgame.caged_crystal`, `nether.enderman_cell_hunt` and `overworld.enderman_cell_hunt`.

## Core change requests

1. **Facts for catalog geometry** (`rsg/core/data/facts_core.yaml`). This would let `GatePolicy` drop its literals.
   * `player.block_reach_blocks`: value 4.5, unit blocks, status cited, source to be confirmed by the M01 reviewer (survival block-interaction reach in 1.16.1, e.g. https://minecraft.wiki/w/Player). Used by `gate.portal.scaffold_not_wood`.
   * `dragon.jump_guard_radius_blocks`: value 20, unit blocks, status recommendation, source https://mcsr.miraheze.org/wiki/Dragon_fight_mechanics (the 20-block fountain radius of the breath/vision rules). Used by `gate.dragon.never_jump_near`.
   * Then add both to the `fact_ids` of those two gates in `gates.yaml`.
   * `boat.fall_immunity_tested_range_blocks`: value [5, 60], status from V14's procedure. Then the overlay's `{failing, tested}` measured value or this fact replaces `GatePolicy.boat_drop_tested_*`.
   * `blaze.bunker_spawner_distance_blocks`: value [1, 2], status recommendation (safe-completion report, Fortress procedure). Add it to `gate.blaze.doorway_only` `fact_ids`; it replaces `GatePolicy.bunker_spawner_*_distance_blocks`.
2. **`PredicateRegistry.definition(name) -> PredicateDef`** (`rsg/core/predicates.py`), so that `register_gate_predicates` can detect foreign implementations without reading `_defs`:
   ```python
   def definition(self, name: str) -> PredicateDef:
       return self._defs[name]
   ```
3. **`OptionGenerator.options` keyword arguments** (`rsg/core/gates.py`), so the supervisor can pass forced skills and active routes through the protocol type:
   ```python
   def options(self, view: WorldView, directive: Directive | None, registry: SkillRegistry, *,
               forced: Sequence[Any] = (), routes: Sequence[str] = ()) -> OptionSet: ...
   ```
   Until then, `GatedOptionGenerator.options` accepts them as optional keywords, which stays compatible with the current protocol.
4. **Optional:** add `OptionSet.filtered: tuple[tuple[str, str], ...]` and the matching `OptionSetOffered.filtered`, so that filter removals are kept apart from gate removals in `removed`. Until then they share `removed` and are told apart by the `filter.` prefix.
