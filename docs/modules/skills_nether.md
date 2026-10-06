# M14 skills_nether: implementation notes

Owner paths: `rsg/skills/nether/`, `tests/skills_nether/`, this file. Depends on M10 (motor), M09 (body_sim, tests
only), M02 (calculators: the quadrant search order) and M12 (skills_survival: the run state, the placement solver,
the bank chest, travel, item collection, portal transit). Test commands: `.venv/bin/pytest tests/skills_nether -q`
and `.venv/bin/pytest tests/core -q`.

**Status: partial.** Every set piece is implemented and fails closed, but two acceptance criteria are not met in
the simulator: `spawner_bunker_site` (7 rods, no death, 99% after retries) and the enderman hunt's pearl yield.
Both are kept as `xfail(strict=False)` sweeps in `tests/skills_nether/test_scenarios.py` (see "Scenario results").

## What is here

Fourteen `nether.*` skills (register with `rsg.skills.nether.register(registry)`), each with typed params (every
param optional: forced calls send none), gate tags, budgets and `safe_idle` (release everything, stand still
sneaking):

| Skill | Set piece | Gate tags |
|---|---|---|
| `nether.arrival` | wait in the portal while the terrain loads, check the player stands in a portal block (looking down: F3 targeted block), step out, wall both portal faces in ghast-proof blocks only, one 1x2 doorway; the walled portal (doorway, axis, materials) is proposed to the coordinate book | - |
| `nether.gold_boots` | boots from ingots, a gold block, nuggets or nether gold ore (looked for in rounds from where it was first seen; a full look-round, level and down, with no piglin within the anger radius before every break, again every round and after every pick-up walk), crafted at a placed table and equipped; the armour slot read back | `mine_nether_gold` |
| `nether.structure_search` | the ++ quadrant first (calculator order); per probe: detector look-round, F3 entity counter `b - (M + C)` against the calibrated threshold (V09, 10-25 partial), FOV-30 yaw sweep for the bearing, the pie chart descent and the pie-ray (render distance down 4, up 3, chunk borders, one step across each border) for a spawner bearing (tie-breaker only, V10), F3 biome line for the warped forest | `lava_adjacent` |
| `nether.search_step_out` | one region (432, fact) outward along one axis, then a probe (the `nether.step_out_432` fallback) | `lava_adjacent` |
| `nether.travel` | at least the lava-sea clearance (re-checked after every leg), walk, 2-wide trench tunnel, walled sneak-bridges in ghast-proof blocks (no cell with an open side is ever crossed), the other axis first round a single obstacle, warped fungus planted on stopping | `lava_adjacent` |
| `nether.bastion_classify` | from outside, from up to four viewpoints (here, closer, a quarter probe step to either side): three ramparts Stables (leave, at any confidence), the bridge piece Bridge, else Housing/Treasure undecided; looks pooled only across separate viewpoints and only while they agree; a call is confident only at the risk policy's perception floor | `approach_piglins` |
| `nether.bridge_chalice` | a classified Bridge only; a route that comes at the chalice from outside; the column touching the pedestal, a pillar of at least 3 (up to the gold level), flood-fill mining of the 16 blocks (every break after a fresh full look-round), a sweep of the pedestal top, the drops below collected from every side, a 20-block retreat | `enter_bastion`, `loot_bastion`, `approach_piglins`, `break_gold_block` |
| `nether.reachable_gold` | a classified non-Stables bastion only; the same miner, never below the feet (never down among piglins, never the treasure room), then the retreat | same |
| `nether.booth_barter` | gold armour verified, 3+ adult piglins found, the floor and a 3-wide, 3-deep apron in front of the window seen solid with no lava (else the next heading toward the group; the floor is checked by looking before the build), a roofed two-column booth with one head-height window (non-netherrack blocks), batches of ingots dropped through the window, pearl stacks counted after every batch, the sill opened to collect wearing gold, an inventory read after each collection | `barter`, `approach_piglins` |
| `nether.enderman_cell_hunt` | the doorway faced toward the most endermen seen (camera pitched down outside the cell), a corner-filled two-column 2-high cell (cobblestone first), provoke from inside (gate exception), legs at full cooldown (never with a piglin or zombified piglin, or anything but the enderman, on the line), ghasts answered by closing the doorway, at most 36 kills per call | `look_at_enderman`, `melee`, `combat` |
| `nether.bank_at_portal` | INV-C: pearls, rods and spare potions into the survival bank chest at the Nether portal of the respawn base, one fire resistance kept | `open_chest` |
| `nether.fortress_approach` | the same covered site as the bunker, walked to in short legs under the sight guard (shield toward charging blazes; out of view when no shield; a self-defence swing at a blaze within reach) | `lava_adjacent`, `melee`, `combat`, `fight_blaze_open` |
| `nether.spawner_bunker` | site choice (covered preferred), sealed front-first build, the fight from the bunker, rod trips, retreat-and-heal, the exit back along the covered route walked in | `melee`, `combat`, `fight_blaze_open`, `lava_adjacent` |
| `nether.exit_home_portal` | travel back, walk in through the walled portal's doorway, the F3 dimension change as evidence; a portal put out is relit from outside with a carried lighter | `lava_adjacent` |

Supporting modules: `geometry` (frames, the bunker and cell plans, the quadrant probe points, slit aiming, the
portal faces, `outside_route`), `reading` (entity counter, pie chart, bastion type and pooled sightings, the sight
tracker, piglin groups), `cells` (building a plan from inside: `PlanBuilder`, `GuardedBuilder`,
`build_plan_retrying`, `open_window`, `keep_open`/`reopen`), `combat` (best axe, shield up/down, the swings and the
line checks), `gold` (`PiglinSweep`, `mine_gold_cell`), `facts` (`NetherFacts`), `config` (`NetherConfig` in
`ctx.extras["nether_config"]`), `events` (the `nether.*` events), `signals` (`NetherSignals`: events -> the four
extras the gates and the supervisor read), `reasons`.

## Public API

```python
from rsg.skills.nether import register, NETHER_SKILLS, NETHER_SKILL_NAMES, get_skill
from rsg.skills.nether import NetherConfig, NetherFacts, NetherSignals, NetherRun, NetherSkill
names = register(skill_registry)                 # the fourteen nether.* skills

signals = NetherSignals(); signals.attach(bus)   # for whoever builds the view (see the core change request)
extras = signals.readings_for(view)              # nether.blaze_bunker / bastion_type / search_progress / bastion_gold
```

Building blocks other modules may reuse (inside a skill: `run = NetherRun(ctx)`): `NetherRun.ghast_proof_materials()`,
`cells.GuardedBuilder` (the survival placement solver, patient with endermen under the crosshair),
`cells.build_plan_retrying`, `cells.keep_open`/`cells.reopen`, `gold.PiglinSweep`,
`reading.pooled_bastion_detection`, `endermen.head_offsets`, `fortress.shield_facing`, `geometry.outside_route`,
`base.patient`.

API changes in the review round (all additive except the two marked):

* `travel.bridge_step` now returns a `BridgeStep` (CONTINUE / REACHED / REFUSED / UNWALLED) instead of a bool
  (**changed**; only this module calls it).
* `combat.swing_facing(run, st, facing, target)` takes the detection the aim was computed for (**changed**; only
  this module calls it). New: `protected_near_line`, `other_on_line`, `PROTECTED_CONE_DEG`, `AIM_TOL_DEG`.
* `reading.pooled_bastion_detection(..., positions=, min_separation=, types=, rampart_counts=)`;
  `SightTracker.update(tick, dets, facing_yaw=None)` and `SightTracker.blind`.
* `gold.mine_gold_cell(..., sweep=None)`, `gold.PiglinSweep`, `gold.SWEEP_PITCHES`.
* `search.probe(run, *, use_pie=None)`, `search.border_step`; `geometry.outside_route`.
* `fortress.SightGuard(..., may_swing=False)` with `trail`, `mark`, `break_sight`; `fortress.exit_route`,
  `thin_route`, `walk_route_covered`, `open_back`.
* `bastion.require_type`, `pillar_height`, `retreat_from`, `collect_below`, `settled`, `pool_sightings`;
  `ChaliceParams.allow_unclassified` and `ReachableParams.allow_unclassified` (validation runs only).
* `barter.apron_cells`, `site_safe`, `site_headings`.
* Events: `PortalWalled.materials`, `BastionClassified.confidence`, `BunkerLeft.route` (optional fields).
* Config: `piglin_sweep_ticks`, `pie_settle_ticks`, `pie_drop_chunks`, `pie_raise_chunks`, `classify_viewpoints`,
  `booth_apron_blocks`, `break_sight_ticks`; `enderman_max_kills` default 36 (was 40); `bridge_walls=False` now
  means "never bridge".

## How the hard parts work

**Fail closed.** Every skill checks the dimension on F3 first (`nether.perception_unknown` when F3 is unreadable,
`nether.wrong_dimension` elsewhere; the exit too). Unknown detections never count as "no piglin": gold is never
broken blind (`nether.perception_unknown`), a piglin with an unknown distance counts as within the radius. Success
is always observational: worn boots from the armour-slot read, rods and pearls from an inventory read (never a
kill tally), the walled portal and the bunker from per-cell probes, the exit from the F3 dimension. A missing fact
raises `NotConfigured` (`skills_nether.facts`), which `run_skill_call` maps to UNAVAILABLE.

**Gold and piglins.** Breaking a gold-type block angers piglins within the radius whether or not they see it, and
mining faces the gold. So every break (`gold.mine_gold_cell`) needs a `PiglinSweep`: a full look-round, eight looks
level and eight looking down (a piglin at the foot of the pillar is below a level view), taken at most
`piglin_sweep_ticks` ago and since the last walk, plus a clear current view. A piglin found ends the skill with
`nether.piglin_near` before anything is broken. The chalice and reachable-gold skills refuse an unclassified
bastion (`nether.bastion_type_unknown`; `allow_unclassified` for validation only) and a Stables always.

**The chalice.** The stand is the column touching the pedestal on the player's side, reached by
`geometry.outside_route` (straight in when the line never comes nearer the bastion centre than the stand; else out
to a ring of `approach_bastion_blocks` round the centre, along it, and in). The pillar is at least
`chalice_pillar_blocks` high (three) even when the gold is level with the floor, up to the gold level (bounded); a
pillar that falls short refuses to mine. Drops that fall off the pedestal are collected from the floor, from each
side of the cluster in turn. Afterwards the player retreats `retreat_after_gold_blocks` (20) on the side it came
from. Gold at floor level: only what is in reach from three up is taken (measured: none in the hand-built case).

**Bastion type.** Successive frames of one far structure repeat the same error, so they are never pooled:
`pooled_bastion_detection` keeps the best confidence per viewpoint (looks within a quarter probe step, 16 blocks, are
one viewpoint) and noisy-ORs viewpoints only while they agree on the type. Any look that reads as Stables wins
outright (leaving is always safe; a Stables read succeeds at any confidence); looks that disagree are never decided
by majority (the type tags are dropped: undecided). The call is confident only at the risk policy's
`min_perception_confidence` (0.8 by default); the `nether.bastion_type` reading carries the pooled confidence, and
the BASTION entry carries the type only for a confident call or a Stables (a guess goes to `bastion_type_guess`),
so a weak Bridge read never opens `enter_bastion`/`loot_bastion` or the chalice.

**Building from inside.** `PlanBuilder` drives the survival placement solver over a `StructurePlan` (clear the
interior, walls lowest first, a roof seeded by crown blocks placed from a raised stand, verification of every cell
by looking). The plan's openings are marked for the solver in its lava set (it never fills them as a foundation);
`PlanBuilder.openings` remembers which ones are openings, and `cells.reopen` lifts the marker for the one break
that reopens a filled opening (real lava the solver saw is never lifted). `GuardedBuilder` retries a probe,
placement, break or walk that the motor refused because an enderman wandered under the crosshair.

**Swings.** `swing_at` aims `bias` below the centre and checks the residual against `-bias` (the centre sits above
the crosshair); one correction, then no swing above `AIM_TOL_DEG`, and every re-found target is checked again for
the enderman class and for a piglin or zombified piglin on the line. `swing_facing` (the bunker's slit aim) and the
enderman leg swing read the detections after the turn and refuse when a piglin or zombified piglin is near the
crosshair line (not farther than the target) or the first entity on the line is not the target's class.

**Blaze exposure.** `SightTracker` matches untracked blazes by world bearing (the detection's, else the snapshot
facing plus its offset); a blaze it cannot match makes it `blind`, and the exposure then counts as at the limit.

**The spawner bunker** (`spawner_bunker_site`). The plan is `geometry.BunkerPlan`: a 2-high fighting cell and a side
nook outside the spawner's spawn volume (fact `spawner.spawn_volume`), a 1-high firing tunnel and a head-height
window. What made it survivable in the sim:

1. *Site.* `choose_site` prefers the closest site whose cells are under cover (a fortress corridor roof), probed at
   the underside of the ceiling block; without cover it falls back to the gate policy's 1-2-block gap.
2. *Sealed, front-first build.* The window is built closed and the window column goes in first, then the tunnel,
   then the side and back walls; the filler is broken once the bunker is verified (`open_window`).
3. *The sight guard on the way and between placements.* Shield toward the charging blazes (their mean bearing);
   with no shield, out of view back along the path walked; a self-defence swing at a blaze within attack reach
   (declared `fight_blaze_open`, see the core change request). Stepping back with the shield lowered when two or
   more charge was tried in the open and measured worse (seed 2 died twice within 400 ticks: blazes follow and hit
   the player on the way); the two-charging rule applies in the bunker's nook.
4. *Retreat and heal.* Health under the risk policy's retreat threshold during the build sends the player out of
   the activation radius, facing the way the blazes come, to eat and heal.
5. *The fight.* Shield up toward the tunnel; a blaze within reach through the window is swung at with a
   full-cooldown axe swing (only with a clear line); the player steps into the nook when two or more blazes in view
   are charging, or with no raised shield before any one completes its charge; fire resistance at the first
   sighting; hunger and low health handled in the nook (heal to the threshold plus `heal_margin_hp`); rods fetched
   through the opened tunnel floor when no blaze has been in view for a while, the expected drops estimated from the
   kills since the last collection only; rods counted by a full inventory read. The fight is bounded by the call's
   remaining budget.
6. *Re-issue.* A call that finds the player standing in a bunker whose cells all look built fights on from it.
7. *Leaving* (`leave`): the back wall of the fighting cell is opened and the player walks out along the route it
   came in by (the sight guard's trail, reversed and thinned), published in `nether.bunker_left` (`route`).

**The hunting cell.** Corner-filled (MC-2310), cobblestone first; the player fights from the back column; the
provoke tracks the head; ghasts close the doorway. The hunt loop now ends with the call's remaining budget less
`fight_reserve_ticks`, counted when the loop starts (the build used part of the budget), so the door is reopened,
the last pick-up made and the inventory read before `run_skill_call` would time the call out.

**Search accounting.** A quadrant counts as searched only once a probe was taken inside its box; the search is
`exhausted` (and fails `nether.quadrants_exhausted`) only when every inner quadrant had a probe and nothing was
found. A walk cut short by `max_points` or by unreachable probe points fails `nether.no_structure_signal` with
`exhausted=False`, so the supervisor does not take the step-out fallback on an incomplete search.

## Scenario results (SimBody)

All scenario tests are marked `slow`. A seed passes when one of up to two attempts satisfies the scenario's ground
truth (the supervisor re-issues a failed set piece; a dead player is never re-issued).

| Scenario | Skill | Seeds in the test | Result |
|---|---|---|---|
| `booth_barter_site` | `booth_barter` | 1-6 | all pass (no piglin angered, nothing destroyed). Seed 1 first died here after this round's changes (a piglin pressed against the sill was hit the moment the block broke); fixed by keeping the line to a broken booth block clear up to the attack reach beyond it |
| `spawner_bunker_site` | `spawner_bunker` | 1, 2, 5 (regression) + 3, 4, 6-12 (`xfail` sweep) | **7 of 12 within two attempts** (1, 2, 4, 5, 7, 10, 11), 4 rods short (3, 6, 8, 9: 4-6 rods), **1 death** (12, in the build). Target 99%: not met |
| `nether_arrival` | `arrival` | 2-5 | walled with one doorway in ghast-proof blocks (or PARTIAL `nether.portal_unwalled`) |
| `bridge_bastion` | `bastion_classify` | 1-4 | never misread: seed 1 Bridge confident; seeds 2-4 undecided at about 0.71 pooled over up to four viewpoints (the gates stay shut). The confident-Bridge criterion is an `xfail` sweep (seed 1 XPASS) |
| `bridge_bastion` (`bastion_type=stables/housing/treasure`) | `bastion_classify` | 1, 3 | Stables read (and left) on both; Housing/Treasure undecided (the sim tags one rampart for them) |
| `bridge_bastion` | `structure_search` | 1-3 | the bastion bearing within 16 blocks of the truth on the first probe |
| `spawner_bunker_site` | `fortress_approach` | 1, 3 | at the covered site, alive |
| `warped_forest_hunt` | `enderman_cell_hunt` | 1, 2 (9,000-tick budget) | alive, the 2-high roofed cell verified; the pearl target is an `xfail` sweep (0-1 pearls per call) |

Hand-built worlds (`tests/skills_nether/test_handbuilt.py`, enclosed `nether_box` arenas): gold boots from ingots,
a block and ore, and the refusal with a piglin behind the player; travel through a wall, over a drop (a walled
bridge: a floor block and a wall block each side per cell), the refusal at an open lava channel, the stop when a
bridge wall cannot be placed (back on the ground, never on the unwalled cell) and the refusal to bridge with
netherrack; the planted fungus; travel to a recorded structure; the chalice (16 of 16 on three seeds, from the
three-block pillar, then the retreat), its refusals (a piglin in range, a piglin behind the stand found by the
downward look-round, an unclassified bastion, a classified non-Bridge), level gold mined only from the pillar;
reachable gold never below the feet, refused for an unclassified bastion and a Stables; the pie-ray (a spawner 150
blocks east: bearing east, render distance and chunk borders restored, the one-point search not exhausted); the
arrival refusing outside a portal and never walling with netherrack; the booth refusing a site with lava under the
apron; the exit through an open, a walled and a put-out portal (relit), and the unlit report without a lighter;
INV-C banking at the portal; the step-out.

### Bunker measurements

Measured on `spawner_bunker_site` with the test protocol (up to two attempts, the second re-issued only to a live
player; the sim's conservative facts; 60% of seeds carry a fire resistance potion). The sim is not exactly
reproducible run to run (seed 2 gave 7 then 8 rods in two runs of the same code), so single-seed results move.

| Version | Result |
|---|---|
| The original (interrupted) implementation, one attempt | 2 of 3 seeds; one death walking into the first wave at an open site |
| Building at the gate policy's 1-2-block gap in the open (`bunker_max_gap=2`), one attempt | 0 of 4 survived the first wave |
| Previous round's default (covered site, sealed build, retreat-and-heal, hide rule, resume) | 4 of 12 (2, 5, 8, 10); 6 rods short; 2 deaths in the build (11, 12) |
| This round, shield-only guard on the approach and build (as the gate asks) | seed 2 died twice within 400 ticks (blazes follow; stepping back with the shield lowered got the player hit, then burning) |
| This round, self-defence swings kept, stepping back only without a shield | seeds 2 and 5 pass; 8 rods short (pre-collection fix) |
| **This round, shipped** (plus rods fetched as soon as one is likely out, rods counted by an inventory read) | **7 of 12** (1, 2, 4, 5, 7, 10, 11); rods short 3 (4), 6 (5), 8 (6), 9 (5); **death: 12** |

Every rods-short seed ends its second attempt with `no axe`: the axe wears out in the first attempt (14-25 kills
observed), and the re-issued call can no longer attack; the kill rate is bounded by the sim's blaze standoff (see
the body_sim request). The one death (seed 12) is in the first seconds of the build. **The 99% target is not met in
the sim.** `BUNKER_SEEDS` (1, 2, 5) is a regression guard, not a rate claim; the rest of seeds 1-12 run as an
`xfail(strict=False)` acceptance sweep.

## Deviations from docs/MODULES.md

* **Bunker distance.** The spec puts the cell 1-2 blocks from the spawner. In the sim a site that close and in the
  open could not be built under the first wave (0 of 4), so the default prefers a covered site up to
  `bunker_max_gap` (8) window-to-spawner blocks, falling back to the 1-2-block gap; `prefer_policy_gap=True` or the
  `gap` param restores the spec geometry. The published `BunkerBuilt.spawner_distance_blocks` is the true distance.
  The doorway is the 1-high window (width 1, height 1 < the wither skeleton's 2.4), stricter than the 2-high
  doorway the spec names. The "lid 2 above the spawner" is not built (it needs standing over the spawner in the
  open).
* **Fortress approach "under 2-high cover".** No roofed corridor is built. The approach is shield-timed exposure in
  short legs (the shield goes up toward any charging blaze, and before any blaze holds sight for its charge time
  minus a margin), out of view when there is no shield, and the site itself is chosen under existing cover where
  there is one. Request M20 validation (below).
* **"Two charging and no potion: break line of sight"** is applied in the bunker (the nook) and, in the open, only
  without a shield; with a shield the shield is held toward the charging blazes (measured: stepping back in the open
  got the player killed; see "How the hard parts work").
* **Booth.** Two columns (a 1x1 roofed cell cannot be roofed from inside without a crown: the second column is the
  step-down cell), still one head-height window. Counting: pearl stacks in view are counted after every batch (a
  lower bound of one pearl each) and trigger a collection when they could make the target; the exact count is the
  inventory read after each collection. The booth floor is checked by looking before the build (with the apron)
  but not listed among the plan's cells: listing it (`floor=True`, so it would be re-verified and repaired)
  slowed the build enough on `booth_barter_site` seed 2 for the group to wander off (both attempts stalled).
* **Enderman cell.** Corners filled and cobblestone before netherrack (a ghast fireball breaks netherrack); the
  research names a netherrack cell.
* **Travel over open ground.** In the default `auto` mode the travel walks open ground and tunnels (2-wide trench)
  only where a wall stops it, rather than tunnelling every leg at a fixed Y: tunnelling every leg was the slowest
  part of the search in the sim, and the walk primitive keeps its own lava, drop and void refusals. The feet are
  kept at or above the lava-sea clearance (`nether.lava_sea_y` + `travel_clearance_blocks`), re-checked after
  every leg (a staircase up when a walk went downhill below it); `mode="tunnel"` tunnels every leg.
* **Travel over lava.** A lava channel the walk stops at (2-block margin) cannot be bridged: `motor.sneak_bridge`
  centres on the current cell first, which the walk refuses next to lava. The travel reports
  `nether.travel_blocked` (never an unwalled crossing); see the cross-module request.
* **Arrival waits** `arrival_wait_ticks` (60) rather than reading a "terrain loaded" signal: there is none.
* **Pie-ray** steps one chunk border in each cardinal direction, then the diagonals, from the probe point (the
  research's "step across the chunk border in each direction"); the PandapigGamer refinement (repeat at five chunks
  less after travelling) is not done. A spawner entry that stays at four chunks less is reported "near" without a
  bearing.

## Core change requests

1. **Blaze self-defence vs `gate.blaze.doorway_only` (new, blocking for gated runs).** The fortress approach and
   the bunker build swing at a blaze that comes within attack reach (in the sim a shield-only approach died on
   every regression seed: blazes follow the player and melee), so they declare `fight_blaze_open` (with
   `melee`/`combat`). The gate removes that tag wherever `gates.not_in_blaze_bunker` is not False: everywhere
   outside a verified bunker, and inside this module's default covered bunker too (its true spawner distance, up to
   8, is published and falls outside the policy's [1, 2]). Under the catalog as written, the generator therefore
   never offers `nether.fortress_approach` or `nether.spawner_bunker` (fail closed: no rods in a gated run).
   Request one of: (a) add both skills to `gate.blaze.doorway_only.exceptions`, scoped in the rule text to
   self-defence swings at a blaze within attack reach during the approach and the build plus the fight from the
   bunker; (b) a new vocabulary tag (for example `defend_blaze_in_reach`) for close-range self-defence that the gate
   does not remove, which this module would then declare instead of `fight_blaze_open`; or (c) a policy decision
   that the approach and build are shield-only, in which case this module drops the swings (one flag in
   `SightGuard`) and the measured sim deaths become the accepted cost.
2. **Extras from module signals.** Skills cannot write `WorldView.extras`; `NetherSignals` turns the `nether.*`
   events into the `nether.blaze_bunker`, `nether.bastion_type`, `nether.search_progress` and `nether.bastion_gold`
   readings (CALCULATED; the bastion type with its pooled confidence). Request: a WorldModel hook (or a runner wiring
   rule) that merges `signals.readings_for(view)` from registered module signal providers into every view, as for
   the survival module's `ShelterTracker`.
3. **Facts to move into `data/facts/`.** The module table `rsg/skills/nether/data/nether_facts.yaml` carries ids no
   other table has: `spawner.spawn_volume`, `piglin.anger_seconds`, `piglin.size`, `blaze.size`,
   `blaze.melee_range_blocks`, `enderman.width`, `enderman.health`, `melee.mob_reach_blocks` (untested, conservative
   2.0), `nether_gold_ore.nugget_drop`, `axe.iron.cooldown_s`, `axe.iron.damage`, `potion.fire_resistance_seconds`,
   `warped_fungus.plantable_on`, `bastion.rampart_count`. Also `block.basalt` and `block.nether_bricks` blast
   resistance (without them only the survival config's fallback list counts as ghast-proof, which excludes both).
4. **Validation scenarios** (M20): (a) whether the 1-2-block bunker can be built in the real game under the first
   wave, to settle the bunker-distance deviation; (b) whether the shield-timed approach (no roofed corridor) keeps
   every blaze's continuous sight under its charge time in a real fortress.

## Cross-module requests

* **motor (M10): `sneak_bridge` next to lava.** With `allow_over_lava=True` the initial `center()` (a `walk_to`) is
  still refused by the lava-ahead margin, so a walled bridge cannot start at a lava channel's edge. Request: centre
  with the sneak edge guard and no lava refusal when `allow_over_lava` is set (the bridge itself is the walled
  crossing).
* **motor (M10): a raised-shield primitive.** The skills hold `use` with a shield in the offhand through
  `MotorContext.set_keys` and re-face with raw relative looks (pausing would drop the key). A motor primitive that
  holds the shield toward a bearing while waiting would remove that duplication (also wanted by M15).
* **motor (M07/M10): the pie-ray chords.** The pie-ray needs Shift+F3, the pie digits, F3+F, F3+Shift+F and F3+G on
  the body; SimBody has them. A body without them skips the steps it cannot do (noted on the outcome); the pixel
  body's chord support must be confirmed.
* **body_sim (M09): bastion stub layouts.** In `bridge_bastion` the piglins wander within ten blocks of the bastion
  centre, so one is almost always within 16 blocks of the chalice and the scenario's `piglins_angered == 0` cannot be
  met by any skill that obeys the anger rule; the chalice is tested on hand-built worlds instead. Housing and
  Treasure carry the tag `rampart_count:1` (the fact says two adjacent ramparts), so they stay undecided. Structure
  detections are scored by visible fraction, so most far looks stay under the 0.8 perception floor.
* **body_sim (M09): blaze standoff.** Blazes hold a random 2-6 block standoff, so most never come within melee reach
  of a bunker window; the real game's blazes do close in. The rods-per-minute measured in the sim is therefore a
  lower bound.

## Review round (2026-10-05): findings and what was done

Every critical and major finding was fixed; every minor one was fixed as well (none rejected). In brief:
the full piglin look-round before every gold break (level and down) in the chalice, reachable gold and gold boots;
the chalice and reachable gold refuse an unclassified bastion; no pooling within one viewpoint and no majority over a
Stables or disagreeing look; signals carry the pooled confidence and a confident call needs the perception floor;
honest gate tags (`approach_piglins` on the classifier, `melee`/`combat`/`fight_blaze_open` on the approach and the
bunker, with the gate conflict filed above); openings tracked apart from lava; protected-mob and first-entity checks
on every swing path; the swing residual fixed; the search exhausted only when every quadrant had a probe; the
shield wait bounded by elapsed ticks; the arrival checked in a portal and walled in ghast-proof blocks only; strict
walled bridges; the booth site and apron checked; the pie-ray implemented; rods and pearls counted by inventory
reads with drops estimated from kills since the last collection; the hunt budget from the remaining call budget;
`SightTracker` matching by facing and failing closed; `use_pie` threaded; warped-forest bearings without a made-up
position; the chalice pillar precedence, height and retreat; the exit's unknown dimension; the cooldown through
`TICKS_PER_SECOND`; `enderman_max_kills` 36; the FOV from `ClientSettingsProfile`; `heal_margin_hp`; the covered
exit route; acceptance sweeps as `xfail(strict=False)`. While re-measuring, booth seed 1 exposed a hit piglin when
the sill broke with one pressed against its far side: a booth block is now broken only with the line clear up to
the attack reach (fact) beyond it. Also found while testing: `probe_points(max_points=1)`
returned two points (fixed); the ore search lost ore it walked away from (rounds now look again from where the ore
was first seen and retry a missed cell once).

## Untested until enabled

* Everything on a real client (pixel body): the entity counter threshold (V09), the pie-ray (V10), the booth
  throughput (V12), the bunker against real blazes, the enderman provoke through a real detector's box.
* The pie-ray on the pixel body depends on its chord support (see the cross-module request).
* The detector confidences of real far bastion views against the 0.8 perception floor.

## Known limits

* **Bunker yield in the sim.** See "Bunker measurements": the kill rate is bounded by the sim's blaze standoff, and
  one axe wears out before seven rods on the slow seeds (the skill uses the best axe carried; crafting a spare is the
  supervisor's kit decision, not this skill's).
* **Enderman hunt yield in the sim.** The cell is safe (no death in the measured seeds), but pearls come slowly:
  few endermen cross the doorway's view, a provoked enderman that teleports next to the cell lands behind a wall
  or on the roof as often as in front of the doorway (it is ignored after `enderman_stuck_ticks`), and pearls drop
  at half the kills. The scenario's 12-pearl success is not reached within one call's budget (xfail sweep).
* **Bastion type in the sim.** Bridge is read confidently on seed 1 only; seeds 2-4 stay undecided at about 0.7
  pooled over four viewpoints (fail closed: the gates stay shut).
* `nether_arrival` is an open, hostile world (ghasts, skeletons, magma): the arrival walls the portal, but the later
  skills there take hits that a supervisor alarm (reflexes) would answer; the bank and exit are therefore tested on
  enclosed hand-built worlds.
