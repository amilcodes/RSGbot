# M13 skills_overworld: implementation notes

Owner paths: `rsg/skills/overworld/`, `rsg/skills/portal/`, `tests/skills_overworld/`, this file. Depends on `rsg.core`,
`rsg.motor` (M10), `rsg.skills.survival` (M12: `SurvivalRun`, `SkillFailure`, `Builder`, `build_box_shelter`, chest and
travel helpers, `survival.set_respawn` / `survival.place_spare_kit` as sub-skills), `rsg.knowledge` (M02: the goal graph,
recipes, the phase table) and, in the tests only, `rsg.bodies.sim` (M09) and `rsg.gates` (M11). It never imports the
supervisor, arbiter, strategist, runner or any body.

Tests: `.venv/bin/pytest tests/skills_overworld -q` (about 140 tests, about 4 minutes; the scenario files are marked
`slow`). `.venv/bin/pytest tests/core -q` stays green (117).

No external service is called here (no model, no API, no client), but most skills read the pixel profile's **detector**
and the real client's HUD/F3 overlay through M05; until those exist the skills fail closed exactly as described under
"Enablement" below. Everything that needs a game number reads it from the run's `FactBase` and raises `NotConfigured`
(component `skills_overworld.facts`) when it is missing, which `run_skill_call` maps to UNAVAILABLE. Unreadable perception
is never "nothing there": the survey, the structure and golem searches, the treasure-map read, the lava sweep and the
frame checks fail with `*.perception_unknown` instead. No outcome is SUCCEEDED or PARTIAL without non-derived evidence
(F3, screen, detection or hazard readings); on SimBody that evidence is SIM and is credited only offline.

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
| `overworld.enderman_cell_hunt` | high | `look_at_enderman`, `melee`, `combat` | |
| `portal.find_lava` | low | `lava_adjacent` | `portal.lava_found` |
| `portal.prepare_pool` | medium | `lava_adjacent` | |
| `portal.cast` | medium | `place_lava_frame_cell`, `lava_adjacent` | `portal.frame_cast` |
| `portal.light` | low | | `portal.lit` |
| `portal.set_base` | low | `uses_bed`, `open_chest` | `portal.respawn_set`, `portal.spare_kit_chest` |

Signals for the gates (keys from `rsg.gates.signals`): `FrameCellTracker` publishes `portal.frame_cell` (LEDGER: the frame
cell about to be cast and the water read in, beside and under it; withdrawn when that cell is cast, when a failed cast
publishes its withdrawing check, or when the reading ages); `PillarTracker` publishes `survival.pillar` (CALCULATED: the
verified stand, built before the first hit). Both follow the `attach(bus)` / `reading_for(view)` shape of M12's
`ShelterTracker`, and `reading_for` answers only for an *observed* view: the position and dimension must be status OK
with a provenance the run mode accepts as observational evidence (`signals.observed_value`); a stale, low-confidence,
dead-reckoned, assumed or ledger value yields no reading, so a guess never opens a gate. The reading's confidence never
exceeds the position's and it carries the position's stamp.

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
4. The water is scooped back at once (`CellCast.ticks_water_alive`; 6-9 ticks on SimBody) and the cell is read back:
   obsidian is kept, cobblestone or stone is mined and recast (`recast_budget`), lava left is reported.

**Timing.** Every aim of the cycle (`look_at`, `_aim_any`, the scoops, `_mine_out`) runs with the motor's
move-pause-check (`stepping=None`, the config default, on in the pause tier), as do all other looks and breaks of the
module: in the pause tier the world advances only during a mouse move, a click or a capture, so the water's lifetime is
the sum of the action steps, not the agent's latency. A contact outside the trench is additionally guarded by
`ops.water_window_ticks` (config `contact_water_max_ticks`, default fact `fluid.water_flow_interval_ticks` x
(`reservoir_front_blocks` - 1) = 15 ticks: flowing water cannot reach the reservoir pit in that time). Past it before the
lava pour, no lava is poured (the lava goes back, the water is scooped); past it at the scoop, the cell is kept but the
cast stops. Both end with `portal.water_window`, so a cast whose latency cannot keep the window (the realtime tier, a
slow capture path) stops after one cell instead of flooding the site cell after cell. Trench contacts are contained and
not guarded.

**Failures clean up.** Any failure inside a cell's cycle after the water went in (a pour, a scoop, an aim, a walk, the
window guard) first publishes a withdrawing `FrameCellChecked` (the gate closes again) and runs `ops.clear_water`: a lava
bucket held in one-bucket mode goes back into the reservoir (decided from the hotbar as read now, not the ledger), then
every water source the call placed is scooped back, from other stands if needed, only while the lease is held and the
call is not cancelled. Whatever could not be scooped is named in the outcome's notes.

**Resume.** `portal.prepare_pool` on a recorded frame (a `WAYPOINT` with `purpose: portal_frame`, proposed as soon as
the scaffold stands) does not look for a new site: it stages the water of the next uncast cell when its contact is in
the trench, or runs a water-only check beside it (poured, read on F3, scooped straight back), which re-opens
`gate.portal.water_before_lava` for the retried `portal.cast`. A frame that already reads obsidian everywhere is
reported as such.

The back wall (16 non-flammable blocks; the high rows from a two-block pillar that is removed again) stops lava and water
from leaving the frame plane behind; the stands are one block in front (`w = -1`) so every face is in reach and visible;
walking routes go round keep-out boxes (pool, pits) so the motor's lava stop never fires; pours aim at points of faces
the thick-ray occlusion model sees (margin 0.06) and try other stands for the scoop when the first is blocked.
`portal.prepare_pool` chooses the site from rings facing the pool, validates it with probes (must-be-solid before and
after the trench dig, must-be-clear), digs, builds the scaffold and stages the first contact water only inside the
trench, so the gate opens for `portal.cast` and nothing has flowed. `portal.light` waits for flowing water in the
interior to drain (fact water flow interval x range), scoops a remaining source only with an empty bucket held, and
records a portal that already burns in the frame (a retry after a lit-but-unread attempt) from its F3 read without
lighting again; fire is last (fact `portal.frame` `fire_last`).

### Cave lava

The cave route stops above the 1.16 lava-flooded cave layer, never level with it: `overworld.staircase_down` with
`cave_lava: true` targets `descend.cave_band` = (top of fact `caves.lava_flood_y_range` + 1, + 2), feet at Y 11-12, and
`portal.find_lava(cave=True)` accepts exactly that band and looks down first (`cave_lava_scan_pitches`).

### Golem

`overworld.golem_pillar` walks to `golem_stand_blocks` from the idle golem and pillars to the gated safe height
(`golem.safe_pillar_height`, conservative 4 until V13 validates 3). A pillar higher than the voluntary-drop limit needs a
step beside its base to come down; a golem on that step stands h - 1 below the feet, so the skill refuses
(`overworld.pillar_unsafe`) before building when h - 1 < `golem.cannot_attack_above` (2.75). After building it measures
the stand (`golem.survey_pillar`): the height above the ground two columns out, the four cells beside the top block open,
and every standable surface in the eight neighbouring columns and the four columns two out at least the attack limit
below the feet (the far top half of a low neighbouring cell is probed, since the pillar hides its near half); an
OCCLUDED or UNKNOWN probe there fails closed. Only a verified stand publishes `PillarBuilt`.

`overworld.kill_golem` re-checks the same stand (`overworld.not_on_pillar` otherwise), swings an axe at full cooldown at
the top of the golem's box (facts `golem.height`, `golem.width`, entity reach), and counts a hit only on a hurt subtitle
or the golem turning angry. The golem counts as dead only on **positive evidence**: its death subtitle, its drops (iron,
poppy) detected where it stood, or `golem_death_empty_sweeps` readable looks in a row (one straight down at the pillar's
foot) without it *and* landed hits whose damage (fact `axe.stone.damage`) adds up to its health (fact `golem.health`). An
empty or unreadable look is never a kill: the player stays on the pillar and the skill ends with
`overworld.golem_survived` or `overworld.perception_unknown`. Only then does it climb down by the step column and pick up
the iron. From the conservative 4 blocks the golem's top is out of entity reach in the simulator, reported honestly as
`overworld.golem_out_of_reach`.

### Structures

Structure chests and beds are found by `search_blocks`: a look from the current spot, then from ring points round the
structure (walls and doors hide contents from most sides), each candidate located exactly from the F3 targeted block.
Village chests next to a blacksmith marker (`blacksmith_markers`: a grindstone) are opened first; beds of every colour
count (fact `tag.items.beds`, loot pattern `minecraft:*_bed`). Far cells are reached by a routed walk first, then the
nearest stands. Buried treasure follows the map's X to about `map.treasure_blocks_per_pixel`, then reads the F3 Chunk
line for the chunk-relative (9, 9) column and digs it from the side. The shipwreck search backs out when breath runs low.
Structure positions from the survey or a detection are estimates and are proposed CALCULATED with the detection's
confidence; only cells read off the F3 targeted-block line (the treasure chest, the lit portal) carry the F3 provenance.
Until `CoordinateBook.propose_update` exists, a looted structure is a re-proposal with `looted: true`, and
`signals.structure_records` drops every record of the same kind within the kind's merge radius of a looted one, so the
same village or wreck is never offered twice.

### Kit, gathering and survey

`overworld.craft_kit` gathers by default (`gather: true` since 2026-10-06): with Claude at the top level the Opus
strategist's directive names `overworld.craft_kit` without params, which replaced the segment goal's `gather: true`,
and the live S1 attempt 20261006-110322-llm then failed `kit_incomplete` in 5 s with no offered option that gathers.
`gather: false` is the craft-only mode.

`overworld.craft_kit` reports the kit complete (and may claim `ow.kit_complete`) only when the knowledge module's
`exit_gate_check` finds the whole item part *and* the food budget (`food_points_min` 245, fact
`food.hour_budget_points`; safe foods only) met in a fresh inventory read; otherwise `overworld.kit_incomplete` with the
shortfall (`food_points` in points, rounded up). `overworld.gather` mines iron ore only at or below the top of fact
`ore.iron_y_range` (never mountain faces); ore seen only above it ends with `overworld.iron_above_range` without moving
toward it. `overworld.spawn_survey` records which yaw sectors were unreadable; above `survey_max_blind_share` of the
captures it fails closed (`overworld.perception_unknown`, after recording what it did see), and its "no structure in
view" evidence only ever comes from a capture whose detection reading was OK. Seconds are converted with
`rsg.core.version.TICKS_PER_SECOND` everywhere.

## Scenario results (SimBody)

* `lava_pool_portal_site`, the M13 scenario: find, prepare, cast, light with at most one re-issue per skill. In the test
  suite 10 one-bucket and 4 two-bucket seeds pass; a wider sweep (one-bucket seeds 11-50, two-bucket seeds 5-12) is
  reported in "Sweep" below. Invariants checked on every seed: water checked in or beside each target before its lava,
  water alive at most 20 ticks per pour, at least 10 obsidian, player alive at full health with no lava/fire/fall/drowning
  damage, water bucket kept. `portal.set_base` puts the respawn and a spare-kit chest within 8 blocks of the portal.
* Gate test: `gate.portal.water_before_lava` removes `portal.cast` until `portal.prepare_pool` staged the water, and the
  signal is withdrawn after the last cell. The cast invariant is checked on event order: every `CellCast` directly
  follows a water check of its own target.
* Failure paths (`test_portal_failures.py`): a reservoir that does not fill the bucket ends with `portal.scoop_failed`,
  no water source of the cast left, the gate closed; `portal.prepare_pool` resumes the recorded frame, the gate reopens
  and the retried cast and light finish. A cell forced to cobblestone is mined and recast to obsidian (attempt 2). Agent
  latency of 40 ticks before the lava pour or 100 ticks before the scoop stops the cast with `portal.water_window` after
  that one cell, no water source left, the player unhurt.
* Overworld scenarios (hand-built worlds): kit crafting from the goal graph (table, sticks, pickaxes, furnace, smelting),
  missing materials reported, gathering logs, buried treasure (two layouts), golem (validated-3 kill, conservative-4
  out_of_reach, no descent on an empty look after a hit, refusal of a stand with a bump within the attack limit), village
  (chest, bed, hay), ruined portal look, staircase descent (two seeds and a band from params), the cave band and cave lava
  found looking down from it, iron above its range refused, spawn survey (with and without structures, most of the
  horizon unread), treasure map unreadable, shipwreck safe back-out, a kit without food reported incomplete.

### Sweep

Same scenario, same invariants (event-ordered water check before each lava pour, player unhurt, water bucket kept),
outside the suite's seeds, re-run on 2026-10-05 after the review fixes (pause-stepped looks, the water-window guard):
one-bucket seeds 11-50 40/40 and two-bucket seeds 5-12 8/8, longest contact water 8 ticks on every seed (window 15). Together with the suite: 50/50 one-bucket and
12/12 two-bucket with at most one re-issue per skill, against the 99% target. This is SimBody only (see V01 below).

## Deviations from docs/MODULES.md

* **Cast pattern:** the touch cycle above replaces "10 lava trips and 4 water placements": water is placed and scooped
  once per cell (10-17 placements), each living a few ticks. Same safety rule (water never only underneath lava), and
  the frame never floods. Timing on a real client is V01's question.
* **Cast timing relies on pause-stepping:** the cycle is correct only while the contact water is scooped before it
  spreads. In the pause tier the move-pause-check makes that window the action steps alone; without it (realtime tier)
  the agent's latency adds to the window, and the `portal.water_window` guard stops the cast after the first overrun
  rather than containing the water. Scaffold containment of the open-plane contacts is the follow-up if V01 shows
  realtime windows over the limit.
* **`portal.prepare_pool`** stages only contained water (in the trench contact cell), not water beside every frame
  cell; on a recorded frame it resumes (stage or water-only check) instead of planning a new site.
* **Cave route band:** the staircase stops at Y 11-12, above the flooded layer, instead of descending to Y 10.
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
   `daycycle.monster_spawn_end_tick`, `portal.min_interior`, `block.preferred_tool`, `golem.width`) so the module
   table can go; `FieldFacts` already prefers the FactBase.

## Requests to other modules

* **M09 body_sim:** falling water onto water should not spread sideways (vanilla only spreads a falling column when it
  lands); it floods the frame in the simulator and forced the touch cycle's speed. Mob hurt subtitles for the golem
  (the kill skill reads them when present).
* **M06 worldmodel:** adopt `FrameCellTracker` and `PillarTracker` (core request 1); mark the VILLAGE / RUINED_PORTAL
  records `looted` from `StructureLooted` (until then `signals.structure_records` filters by proximity to a looted
  re-proposal).
* **M16 supervisor / phase card:** the cave route (`portal.cave_lava`) should call `overworld.staircase_down` with
  `cave_lava: true` (band Y 11-12) before `portal.find_lava(cave=True)`; the phase table's `portal.cave_lava_y10`
  text ("cast at cave lava at Y 10 or below") describes where the lava is, not where the feet go.
* **M16 supervisor:** attach both trackers to the bus at start-up; route `portal.surface_lava` as find, prepare, cast,
  light with one re-issue each.

## Enablement

Every search in this module reads perception the offline build does not have yet. Until M05's pixel profile (trained
detector weights, HUD/F3 overlay readers on a real client) exists, the detection channel is UNAVAILABLE and the skills
end as follows; none ever reports "not found" from an unread channel:

| Skill | Detector classes / channels it needs | Outcome while the channel is unavailable |
|---|---|---|
| `overworld.spawn_survey` | `structure.village`, `structure.shipwreck`, `structure.ruined_portal`, `structure.lava_pool`, `structure.buried_treasure`, hint classes (`entity.minecraft.iron_golem`, `entity.minecraft.villager`, `block.minecraft.hay_block`, `block.minecraft.*_bed`, `block.minecraft.bell`, obsidian), `map.treasure_marker`; HAZARDS for lava | `overworld.perception_unknown` (all or more than `survey_max_blind_share` of captures unread) |
| `overworld.loot_village`, `overworld.loot_shipwreck`, `overworld.ruined_portal_look` | `structure.<kind>` (when no record exists), `block.minecraft.chest`, `block.minecraft.*_bed`, `block.minecraft.hay_block`, `block.minecraft.grindstone`, `block.minecraft.obsidian`; SCREEN for chests | `overworld.perception_unknown` (`common.sweep` raises when every capture is unread) |
| `overworld.golem_pillar`, `overworld.kill_golem` | `entity.minecraft.iron_golem` (with the `aggro` tag), `item.minecraft.iron_ingot`, `item.minecraft.poppy`; SUBTITLES | `overworld.perception_unknown` (staying on the pillar during the fight) |
| `overworld.buried_treasure` | `map.treasure_marker` on the held map; F3 Chunk line | `overworld.perception_unknown` (never `marker_unseen`) |
| `overworld.gather`, `overworld.staircase_down` (ore mining), `overworld.craft_kit` (gather mode) | `block.minecraft.<ore or log>` | `overworld.perception_unknown` |
| `overworld.enderman_cell_hunt` | `entity.minecraft.enderman` and hostiles, `item.minecraft.ender_pearl`; SUBTITLES | `overworld.perception_unknown` |
| `portal.find_lava`, `portal.prepare_pool` | HAZARDS (lava cells) | `portal.perception_unknown` |
| `portal.cast`, `portal.light` | F3 targeted block / fluid; `block.minecraft.nether_portal` or SUBTITLES as alternatives for the light read | `portal.perception_unknown` / `motor.f3_unreadable` |

## Untested until enabled

* Real-client pours, scoops and the water lifetime per cell (V01, 50 casts): the cast is tested only on SimBody, and
  only in the pause tier's world model. The realtime-tier window (agent latency between the pour and the scoop) is
  guarded (`portal.water_window`) but its rate of stops is unmeasured.
* Flowing water pushing the player off a stand in the real client.
* The golem safe height (V13): the kill path is exercised with a validated-3 overlay; the conservative 4 reports
  out_of_reach in the simulator. The golem death subtitle and hurt subtitles exist only on a real client (the
  simulator proves death through the drops).
* The shipwreck in real water (breath, hull entry); only the safe back-out is asserted in the sim.
* `overworld.enderman_cell_hunt` is only guard-tested (night, tags); the provoke, the leg-swing loop and the kill
  evidence (death subtitle, pearl at the doorway) need a real client.
* Pixel-profile detections (noisy distances, no position tags) for every search above, beyond the simulator's profile.
* `FrameCellTracker` and `PillarTracker` as gate inputs in a real run (core change request 1 and the supervisor attaching
  them).

## Review fixes (2026-10-05)

All 25 review findings resolved: the reservoir-scoop TypeError and every mid-cycle failure now clean up the cast's water
and withdraw the check (`clear_water`); `portal.prepare_pool` resumes a recorded frame so a retried cast is offered by
the gate; the golem is dead only on positive evidence and the stand check covers the eight neighbouring columns against
`golem.cannot_attack_above`; the trackers read only observed values; iron is refused above its range; looted structures
leave the candidates; the kit counts the food budget; the cave route stops above the flooded layer; the light drains or
scoops the interior without a bucket failure and records an already-lit portal; `portal.set_base` keeps a sub-skill's
deltas on UNAVAILABLE; provenance of estimated positions is CALCULATED; seconds use `TICKS_PER_SECOND`; beds of every
colour; blacksmith chest first; the survey fails closed on a mostly unread horizon; endermen kills need evidence and the
`shelter` tag is gone; the cast and all other looks run pause-stepped, with the `portal.water_window` guard; the reason
`portal.cobble_result` uses the core's registered description ("lava hit flowing water") so registering it twice agrees.

## Live segment S1 (wood to stone tools), 2026-10-06

Decisions taken while running live segment `S1_wood_to_stone` (rsg.live) on the real client; tests in
`tests/skills_overworld/test_kit_from_scratch.py` (sim `fresh_spawn` seeds 0 and 2: empty inventory to a stone pickaxe and
a stone axe with `craft_kit {items, gather: true}`).

1. **Re-plan after every step.** `craft_kit` runs the first runnable step of the goal-graph plan, re-reads the inventory and
   re-plans (`craft_max_passes`, default 16). Before, a gather step never refreshed `counts`, so the next pass gathered the
   logs again (sim seed 1: 6 logs, then a timeout), and the oak-named later steps could not use birch or spruce logs.
2. **Any wood.** A log gather step accepts every Overworld log (`gather_any_wood`); the re-plan then crafts that wood's planks.
3. **Explore.** Nothing of a source in view: up to `explore_legs` legs of `explore_leg_blocks` along the facing's cardinal
   heading (turning right when blocked), scanning after each.
4. **Stone by staircase.** No stone around the feet: `dig_for_stone` digs the motor's 1-wide staircase one step at a time
   (never straight down) until enough cobblestone came out of the cleared front columns (`stone_dig_max_steps`).
5. **Stations.** A station placed in this call is walked back to before a new one is placed, and counts as held in the plan
   (no second crafting table); placement sites include one level up or down (a 1-wide staircase has no level site).
6. **Crosshair scan.** One open-loop relative turn and one capture per grid point (`scan_turn`), closed-loop `look_to` only
   when the turn misses by more than 2 degrees or an enderman is under the crosshair. Live: three perception passes per look
   made a 72-point scan cost about 90 s of in-game time under load. Leaves within reach are broken (`clear_leaves`, at most
   3, lowest first) when a canopy's refined scan sees only leaves (an oak's trunk base hidden behind leaves at feet level).
7. **Approach digs.** `approach` falls back to `walk_through` when travel_to's detours are spent; against a soft wall two or
   more high `walk_through` clears the two cells above the foot block (a step walk_to jumps), not a tunnel (a tree on a bank
   two blocks above the player: the agent side-stepped along the bank until the stall fallbacks fired).
8. `craft_kit` budget 12000 default and max ticks (the pixel body gathers and crafts far slower than the sim, and the
   pixel clock estimate runs ahead of the oracle's IGT: a 7200-tick budget expired at about 250 s of real IGT).
10. **Drops.** `collect_drop` checks the hotbar count right after a break and then walks onto the broken cell's column
   and four points round it, stopping as soon as the count rose; the survival collection (item-detection sweeps the
   weight-less detector never satisfies, then a 25-point grid walk) is only the fallback. Live: minutes per log before.
11. **Trunks.** After a log, the cells above it (and one below) are probed in place before any new scan; a cell that could
   not be reached or broken is skipped for the rest of the call; a refused overhead / underfoot break steps out of the
   column (`step_off`) and retries.
12. **Sightlines.** `reach_cell` breaks up to three soft blocks (leaves, dirt, wood; never containers) that stop the
   crosshair in front of the target (`clear_sightline`).
9. Skills of this module log `run.note` and progress traces (`FieldRun.trace`) at INFO: the live `run.log` shows the plan,
   scans and canopy refinements.
13. **Station memory across calls.** The runner puts an `OverworldMemory` in the skill context extras
   (`overworld_memory`); `craft_kit` keeps its placed stations there, so a re-chosen call walks back to the table
   instead of gathering a log for a second one (live S1 attempt 6). Picked-up stations leave the memory.
14. **Stone re-dig.** When no staircase heading can be dug from here, the gather walks an exploration leg and digs again.
15. Explore scans after a leg use `explore_scan_pitches` (two rows) instead of the three-row scan.
16. **Staircase re-runs.** A `dig_for_stone` step stopped by `motor.hazards_unreadable` (the block broke, but the opened
   cell lay outside the verified view) is re-run up to `stone_dig_rechecks` (4) times: the re-run probes each cell of
   the front column again, and lava in an opened cell reads on the F3 targeted-fluid line and stops the step with
   `motor.lava_ahead` (live S1 attempt 8: about 2 minutes lost per stopped step).
17. **The table goes along.** Before a gather step, when later plan steps need the crafting table, `carry_stations`
   picks up the stations of this run that are within reach (count-verified); `ensure_station` then places the table
   where the gather ended (live S1 attempt 10: 6 cobblestone at 495 s, then ~100 s climbing back to the table).
