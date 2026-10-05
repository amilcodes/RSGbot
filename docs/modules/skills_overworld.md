# M13 skills_overworld: implementation notes

Owner paths: `rsg/skills/overworld/`, `rsg/skills/portal/`, `tests/skills_overworld/`, this file. Depends on `rsg.core`,
`rsg.motor` (M10), `rsg.skills.survival` (M12: `SurvivalRun`, `SkillFailure`, `Builder`, `build_box_shelter`, chest and
travel helpers, `survival.set_respawn` / `survival.place_spare_kit` as sub-skills), `rsg.knowledge` (M02: the goal graph,
recipes, the phase table) and, in the tests only, `rsg.bodies.sim` (M09) and `rsg.gates` (M11). It never imports the
supervisor, arbiter, strategist, runner or any body.

Tests: `.venv/bin/pytest tests/skills_overworld -q` (113 tests, about 3 minutes; the two scenario files are marked
`slow`). `.venv/bin/pytest tests/core -q` stays green (117).

No external dependency is involved (no model, no API, no client), so nothing here is a placeholder. Everything that needs
a game number reads it from the run's `FactBase` and raises `NotConfigured` (component `skills_overworld.facts`) when it
is missing, which `run_skill_call` maps to UNAVAILABLE. Unreadable perception is never "nothing there": the survey, the
lava sweep and the frame checks fail with `*.perception_unknown` instead. No outcome is SUCCEEDED or PARTIAL without
non-derived evidence (F3, screen, detection or hazard readings); on SimBody that evidence is SIM and is credited only
offline.

## What is here

| Path | Contents |
|---|---|
| `overworld/__init__.py` | `register(registry, with_portal=True)`, `OVERWORLD_SKILLS`, `OVERWORLD_SKILL_NAMES`, `get_skill`, re-exports |
| `overworld/base.py` | `FieldRun` (a `SurvivalRun` with the two configs and `FieldFacts`), `FieldSkill`, `field_spec`, the Overworld precondition |
| `overworld/facts.py` | `FieldFacts`: typed accessors, FactBase first, then the motor table, then `data/field_facts.yaml` |
| `overworld/data/field_facts.yaml` | the module facts no other table carries yet (water/lava flow, map scale, golem height, ...; see core request 3) |
| `overworld/config.py` | `OverworldConfig` (extras key `overworld_config`), `PortalConfig` (extras key `portal_config`): tuning only |
| `overworld/reasons.py` | `overworld.*` and `portal.*` reason codes |
| `overworld/events.py` | `SurveyDone`, `StructureLooted`, `PillarBuilt`, `PillarLeft`, `KitCrafted`, `DescentDone` |
| `overworld/signals.py` | `PillarTracker` (the `survival.pillar` producer), structure records from the coordinate book |
| `overworld/triage.py` | pure: detection classes to structure kinds, sighting merge, `rank_starts` (expected iron per second) |
| `overworld/route.py` | pure: keep-out boxes and `route_around` (corner detours round the pool and pits) |
| `overworld/common.py` | inventory reads, tool choice, sweeps, block search (`look_for_block`, `search_blocks` from rings), reaching, breaking, chest looting, collection |
| `overworld/survey.py` | `overworld.spawn_survey` |
| `overworld/village.py` | `overworld.loot_village` |
| `overworld/golem.py` | `overworld.golem_pillar`, `overworld.kill_golem` |
| `overworld/structures.py` | `overworld.loot_shipwreck`, `overworld.buried_treasure`, `overworld.ruined_portal_look` |
| `overworld/descend.py` | `overworld.staircase_down` |
| `overworld/kit.py` | `overworld.craft_kit`, `overworld.gather`; goal-graph plan, stations, smelting |
| `overworld/endermen.py` | `overworld.enderman_cell_hunt` |
| `overworld/testing.py` | test helpers: validated-fact overlay, structure records |
| `portal/frame.py` | pure: `FrameSite`, `FramePlan` (cells, cast order, trench, back wall, stands, pits), `water_contact`, `candidate_sites` |
| `portal/pool.py` | pure: lava cells from hazards, `LavaPool`, `scoop_options` |
| `portal/scan.py` | `sweep_for_lava` |
| `portal/ops.py` | the cast machinery: pours, scoops, ray occlusion, standing points, lava trips, one cell's touch cycle, recasts |
| `portal/skills.py` | `portal.find_lava`, `portal.prepare_pool`, `portal.cast`, `portal.light`, `portal.set_base` |
| `portal/signals.py` | `FrameCellTracker` (the `portal.frame_cell` producer), lava and frame records |
| `portal/events.py` | `LavaFound`, `FramePlanned`, `FrameCellChecked`, `CellCast`, `PortalLit` |

## Public API

```python
from rsg.skills.overworld import register, OVERWORLD_SKILL_NAMES, get_skill, PillarTracker, rank_starts, FieldFacts
from rsg.skills.portal import PORTAL_SKILL_NAMES, FrameCellTracker, FramePlan, FrameSite, water_contact
names = register(registry)          # 11 overworld.* + 5 portal.*
```

| Skill | Risk | Gate tags | Milestones |
|---|---|---|---|
| `overworld.spawn_survey` | safe | | |
| `overworld.loot_village` | low | `open_chest` | `ow.bed` |
| `overworld.golem_pillar` | low | | |
| `overworld.kill_golem` | medium | `attack_golem`, `melee`, `combat` | |
| `overworld.loot_shipwreck` | medium | `open_chest` | |
| `overworld.buried_treasure` | low | `open_chest` | |
| `overworld.ruined_portal_look` | low | `open_chest` | |
| `overworld.staircase_down` | medium | `lava_adjacent` | |
| `overworld.craft_kit` | safe | | `ow.bucket`, `ow.flint_and_steel`, `ow.iron_pickaxe`, `ow.shield`, `ow.boat`, `ow.bed`, `ow.kit_complete` |
| `overworld.gather` | low | `lava_adjacent` | |
| `overworld.enderman_cell_hunt` | high | `look_at_enderman`, `melee`, `combat`, `shelter` | |
| `portal.find_lava` | low | `lava_adjacent` | `portal.lava_found` |
| `portal.prepare_pool` | medium | `lava_adjacent` | |
| `portal.cast` | medium | `place_lava_frame_cell`, `lava_adjacent` | `portal.frame_cast` |
| `portal.light` | low | | `portal.lit` |
| `portal.set_base` | low | `uses_bed`, `open_chest` | `portal.respawn_set`, `portal.spare_kit_chest` |

Signals for the gates (keys from `rsg.gates.signals`): `FrameCellTracker` publishes `portal.frame_cell` (LEDGER: the frame
cell about to be cast and the water read in, beside and under it; withdrawn when that cell is cast or the reading ages);
`PillarTracker` publishes `survival.pillar` (CALCULATED: stand height measured from the ground two columns out, built
before the first hit). Both follow the `attach(bus)` / `reading_for(view)` shape of M12's `ShelterTracker`.

Data the skills return (`Outcome.data`): the survey returns the ranked start options (`TriageResult`); the village,
shipwreck and ruined portal return what was taken and what was seen (golem, obsidian count, lighter); the cast returns
per-cell results, recasts and the longest water lifetime; light returns the portal anchor.

## How the hard parts work

### The water-first cast as a "touch cycle"

The research candidate (10 lava trips and 4 water placements, water left standing beside the frame) does not survive the
simulator, and on reflection is fragile in the real client too: a water source left above the frame plane flows over the
edges, and on SimBody falling water also spreads sideways and floods the trench and the stands. The cast therefore keeps
water in contact with each cell only for the few ticks that cell needs:

1. For each frame cell in the plan's order (bottom B1, B2 in a dug trench; left L1-L3; right R1-R3; top T1, T2; corners
   optional), the plan names one contact cell beside or above it that is cast later than the cell itself (the trench
   corner, the next cell up, the top corners), so the water never sits only underneath.
2. Water is poured into the contact cell; the cell is re-read on F3 (`FrameCellChecked`: water in or beside the target,
   never only below), which is the `portal.frame_cell` reading the gate needs.
3. Lava is poured into the target (from the spare bucket in two-bucket mode, or fetched from the reservoir pit four
   blocks in front in one-bucket mode, parking the water bucket's contents in a parking pit meanwhile).
4. The water is scooped back at once (`CellCast.ticks_water_alive`; at most about 9 ticks seen, below the 5-tick flow
   interval times two) and the cell is read back: obsidian is kept, cobblestone or stone is mined and recast
   (`recast_budget`), lava left is reported.

The back wall (16 non-flammable blocks; the high rows from a two-block pillar that is removed again) stops lava and water
from leaving the frame plane behind; the stands are one block in front (`w = -1`) so every face is in reach and visible;
walking routes go round keep-out boxes (pool, pits) so the motor's lava stop never fires; pours aim at points of faces
the thick-ray occlusion model sees (margin 0.06) and try other stands for the scoop when the first is blocked.
`portal.prepare_pool` chooses the site from rings facing the pool, validates it with probes (must-be-solid before and
after the trench dig, must-be-clear), digs, builds the scaffold and stages the first contact water only inside the
trench, so the gate opens for `portal.cast` and nothing has flowed.

### Golem

`overworld.golem_pillar` walks to `golem_stand_blocks` from the idle golem, measures the stand height from the ground two
columns out (the pillar column itself is occluded), and pillars to the gated safe height (`golem.safe_pillar_height`,
conservative 4 until V13 validates 3). `overworld.kill_golem` refuses off the pillar (`overworld.not_on_pillar`, the gate
also removes `attack_golem` until `survival.pillar` verifies), waits the axe cooldown before each aim, aims at the
golem's top, and reports `overworld.golem_out_of_reach` honestly when the golem's top is out of entity reach from that
height (which is the case at 4 blocks in the simulator: with the conservative fact the kill path is reached only once
the validation overlay says 3).

### Structures

Structure chests and beds are found by `search_blocks`: a look from the current spot, then from ring points round the
structure (walls and doors hide contents from most sides), each candidate located exactly from the F3 targeted block.
Far cells are reached by a routed walk first, then the nearest stands. Buried treasure follows the map's X to about
`map.treasure_blocks_per_pixel`, then reads the F3 Chunk line for the chunk-relative (9, 9) column and digs it from the
side. The shipwreck search backs out when breath runs low (`breath_avoidance`).

## Scenario results (SimBody)

* `lava_pool_portal_site`, the M13 scenario: find, prepare, cast, light with at most one re-issue per skill. In the test
  suite 10 one-bucket and 4 two-bucket seeds pass; a wider sweep (one-bucket seeds 11-50, two-bucket seeds 5-12) is
  reported in "Sweep" below. Invariants checked on every seed: water checked in or beside each target before its lava,
  water alive at most 20 ticks per pour, at least 10 obsidian, player alive at full health with no lava/fire/fall/drowning
  damage, water bucket kept. `portal.set_base` puts the respawn and a spare-kit chest within 8 blocks of the portal.
* Gate test: `gate.portal.water_before_lava` removes `portal.cast` until `portal.prepare_pool` staged the water, and the
  signal is withdrawn after the last cell.
* Overworld scenarios (hand-built worlds): kit crafting from the goal graph (table, sticks, pickaxes, furnace, smelting),
  missing materials reported, gathering logs, buried treasure (two layouts), golem (validated-3 kill, conservative-4
  out_of_reach), village (chest, bed, hay), ruined portal look, staircase descent (two seeds and a band from params), spawn
  survey (with and without structures), shipwreck safe back-out.

### Sweep

Same scenario, same invariants, outside the suite's seeds (run on 2026-10-04 after the last code change): one-bucket
seeds 11-50 40/40 and two-bucket seeds 5-12 8/8 (48 passed, about 6 minutes). Together with the suite: 50/50 one-bucket and
12/12 two-bucket with at most one re-issue per skill, against the 99% target. This is SimBody only (see V01 below).

## Deviations from docs/MODULES.md

* **Cast pattern:** the touch cycle above replaces "10 lava trips and 4 water placements": water is placed and scooped
  once per cell (10-14 placements), each living a few ticks. Same safety rule (water never only underneath lava), and the
  frame never floods. Timing on a real client is V01's question.
* **`portal.prepare_pool`** stages only contained water (in the trench contact cell), not water beside every frame cell.
* **Extra skills:** `overworld.golem_pillar` and `overworld.kill_golem` split the golem out of `loot_village` so the
  `attack_golem` tag is only on the skill that runs on the verified pillar; `overworld.gather` is the structureless
  route's single-material step. `overworld.structureless` is a route of `gather`, `craft_kit` and `staircase_down`, not
  a skill.
* **Survey ranking** is in `triage.rank_starts` (expected iron per second inside the `ow.structure_box` deadline), the
  arbiter decides.

## Core change requests

1. **A path for skill-produced extras into the WorldView** (seconding M12's request 2): `ExtrasProvider` with `key` and
   `reading_for(view)`, held by the WorldModel. `FrameCellTracker` (`portal.frame_cell`) and `PillarTracker`
   (`survival.pillar`) already implement it; without it the two gates they feed stay closed outside tests.
2. **`CoordinateBook.propose_update`** (seconding M12's request 3): a ruined portal or village marked looted, a frame
   WAYPOINT that became a lit OW_PORTAL, are re-proposals today.
3. **Facts** (`rsg/core/data/facts_core.yaml` or the knowledge module's `data/facts/`): move the ids in
   `rsg/skills/overworld/data/field_facts.yaml` (`fluid.water_flow_interval_ticks`, `fluid.water_flow_range_blocks`,
   `fluid.lava_flow_range_overworld_blocks`, `map.treasure_blocks_per_pixel`, `golem.height`,
   `daycycle.monster_spawn_end_tick`, `portal.min_interior`, `block.preferred_tool`) so the module table can go;
   `FieldFacts` already prefers the FactBase.

## Requests to other modules

* **M09 body_sim:** falling water onto water should not spread sideways (vanilla only spreads a falling column when it
  lands); it floods the frame in the simulator and forced the touch cycle's speed. Mob hurt subtitles for the golem
  (the kill skill reads them when present).
* **M06 worldmodel:** adopt `FrameCellTracker` and `PillarTracker` (core request 1); mark the VILLAGE / RUINED_PORTAL
  records `looted` from `StructureLooted`.
* **M16 supervisor:** attach both trackers to the bus at start-up; route `portal.surface_lava` as find, prepare, cast,
  light with one re-issue each.

## Untested until enabled

* Real-client pours, scoops and the water lifetime per cell (V01, 50 casts): the cast is tested only on SimBody.
* Flowing water pushing the player off a stand in the real client.
* The golem safe height (V13): the kill path is exercised with a validated-3 overlay; the conservative 4 reports
  out_of_reach in the simulator.
* The shipwreck in real water (breath, hull entry); only the safe back-out is asserted in the sim.
* `overworld.enderman_cell_hunt` is only guard-tested (night, tags); the provoke and leg-swing loop needs a real client.
* Pixel-profile detections (noisy distances, no position tags) for structure surveys beyond the simulator's profile.
