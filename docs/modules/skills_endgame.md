# M15 skills_endgame: implementation notes

The endgame set pieces, from the first eye of ender to the credits: 20 registered `endgame.*`
skills, the `endgame.*` extras signals the gates and the supervisor read, and the pure
geometry behind them. Everything reads the game through the motor's fresh captures (F3, HUD,
detections, the eye track, subtitles, the boss bar); nothing is assumed, and a missing reading,
item, dimension or fact stops the skill with a registered reason.

## What is here

| File | Contents |
|---|---|
| `__init__.py` | `register(registry)`, `ENDGAME_SKILLS`, `ENDGAME_SKILL_NAMES`, `get_skill` |
| `base.py` | `EndgameRun` (extends `SurvivalRun`: endgame config/facts, `emit`, `subskill`), `EndgameSkill`, `endgame_spec` (adds the `core.in_dimension` precondition) |
| `config.py` | `EndgameConfig` (`extras["endgame_config"]`): tuning and playbook policy only |
| `facts.py` | `EndgameFacts`: run FactBase, then the motor table, then `data/endgame_facts.yaml` |
| `data/endgame_facts.yaml` | projectile ballistics, bow charge curve, crystal hitbox, frame count, exit portal, sitting scan box, pillar centres (cited) |
| `reasons.py` | the `endgame.*` reason codes |
| `events.py` | the `endgame.*` events (throws, estimates, dig, rooms, frames, arrival, crystals, bed cover, pillar climb, aim, swings, exit) |
| `signals.py` | `EndgameSignals` (event-fed extras), `DragonTracker` (`endgame.dragon`), supervisor payload mirrors, coordinate-book reads |
| `memory.py` | `EndgameMemory`: the run's throws, room tree and crystal states (see "Run memory") |
| `geometry.py` | bearings, chunks and the (3, 3) dig cell, the frame ring fit, room range scans (exits, walls, centre, indentations, hidden-room rule), ring crossings, projectile integration and launch pitch, melee stances, ring/arc waypoints, crystal visibility |
| `common.py` | positions, dimension checks, proposals, inventory counts, eating |
| `travel.py` | `travel_overland`: hundreds of blocks of trees, hills and water (climb steps, cut trunks, budgeted drops, detours) |
| `eyes.py` | `endgame.craft_eyes`, `endgame.throw_and_align` (`measure_throw`) |
| `triangulate.py` | `endgame.triangulate`, `endgame.follow_eye`, `endgame.remeasure_stronghold` |
| `dig.py` | `endgame.dig_to_stronghold` |
| `stronghold.py` | `endgame.stronghold_dfs`, `endgame.stronghold_backtrack` (room tree, range scans, exit order, hidden rooms, markers) |
| `combat.py` | full-cooldown axe swings (`strike`), silverfish clearing |
| `careful.py` | cell-by-cell steps next to enclosed lava (the portal room) |
| `portal_room.py` | `endgame.portal_room`, `endgame.fill_frames_but_one` (frame ring reading and filling) |
| `arrival.py` | `endgame.end_arrival`, `endgame.end_bridge_west`, `endgame.end_staircase_west` |
| `crystals.py` | `endgame.shoot_crystals`, `endgame.caged_crystal` (ground stations, the tower climb) |
| `dragon.py` | `endgame.first_perch_watch`, `endgame.perch_melee`, `endgame.perch_bed`, `endgame.exit_portal` |
| `respawn.py` | `endgame.respawn_and_reenter` |

Tests: `tests/skills_endgame/` (registry and contracts, geometry, facts and config, signals and
gates, planning helpers, fail-closed behaviour, SimBody scenarios).

## Public API

```python
from rsg.skills.endgame import register, ENDGAME_SKILLS, get_skill
names = register(skill_registry)                      # the 20 endgame.* skills

from rsg.skills.endgame import EndgameSignals, DragonTracker, EndgameFacts
signals = EndgameSignals(); signals.attach(bus)       # endgame.dig / portal_frames / stronghold_search /
                                                      # arrival / crystals_alive / bed_cover / pillar_climb / aim_target
for p in signals.providers(): worldmodel.add_extras_provider(p)   # once core has ExtrasProvider (CR 1)
worldmodel.add_extras_provider(DragonTracker.from_facts(EndgameFacts(fact_base)))  # endgame.dragon
# (the tracker's game numbers, fountain, eye height, death animation and bowl, are required: from_facts)

from rsg.skills.endgame import EndgameConfig          # extras["endgame_config"]
from rsg.skills.endgame.memory import EndgameMemory   # extras["endgame_memory"] (optional, one per run)
```

Every skill accepts empty params (forced supervisor calls send none). Optional params:
`craft_eyes {target, following}`, `throw_and_align {bearing_hint, pickup}`,
`triangulate {baseline_blocks, max_throws, reuse_book}`, `follow_eye {leg_blocks, max_throws}`,
`remeasure_stronghold {max_throws}`, `dig_to_stronghold {x, z}`, `stronghold_dfs {max_depth,
max_rooms}`, `portal_room {enter, set_base}`,
`end_arrival {hitboxes}`, `shoot_crystals {stations}`, `caged_crystal {bearing, pillar}`,
`first_perch_watch {max_ticks}`, `perch_melee {max_swings, wait_for_perch_ticks}`,
`perch_bed {bed}`, `exit_portal {max_wait_ticks}`, `respawn_and_reenter {restock}`.

## How the set pieces work

**Eyes.** `craft_eyes` reads the full inventory, grinds rods into powder only as needed and crafts
up to 14 (16 when following), verified by the screen counts; short materials give PARTIAL
`endgame.craft_short` with only what was made. `measure_throw` stands still for a second (a
moving throw desyncs the eye), sets FOV 30 through the options screen (pause tier only), throws,
and aligns on the hovering eye with the motor's `align_on_eye` (move-pause-check via the
`Stepper`; F3+Esc is not used until V20). An eye that left the view it was thrown in is found by
a look round while it hovers. The yaw's sigma is the solver sigma combined with the alignment
error; without the pause tier the FOV cannot be set and the sigma is widened by the FOV ratio.
The behaviour (rising / sinking) and the end (dropped / shattered) are watched; a dropped eye is
walked to and picked up (knocked down from leaves when caught above head height). Each throw is
proposed as `EYE_THROW` and published as `endgame.eye_measured`.

**Triangulation.** The calculators' `BayesianSolver` (posterior over first-ring chunk targets) and
`two_ray` cross-check. The first throw (or the book's), then a walk of about 300 blocks across
the bearing (the solver's `suggest_next_throw` side), a second throw, the third within about
150 blocks of the estimate, then the dig spot of the best chunk and a confirming throw: digging
is allowed only after an eye sinks there with the posterior concentrated (3 to 5 throws). Every
throw is gated by the eyes calculator: the eyes still held must fill the portal with 0.9
probability after another throw (or lose at most 0.1). `follow_eye` throws once per leg
(200-300 blocks) along the last bearing; once the throws make the solver's best chunk likely the
walk goes straight to its eye target, and a bearing that turned round halves the leg.
A behaviour-only throw (the eye seen rising or sinking but never aligned on) is recorded with
`yaw` None and gives no bearing: the measurement throws again before solving.
`remeasure_stronghold` (bedrock without bricks) climbs back to open sky by staircase and runs
the triangulation again with every earlier bearing kept, but the chunk dug to bedrock is out of
the posterior (`drop_excluded`: its candidates removed, the rest renormalised) and no throw
made before the call may confirm the next dig: a fresh eye must sink at the new estimate.

**Dig.** At the estimate's chunk-relative (3, 3) cell (`stronghold.staircase_chunk_offset`), water
bucket on the hotbar, a sinking eye at the chunk's eye target and a chunk not already dug to
bedrock (none of these is a call parameter: no decision layer can switch them off; an
explicit `x`/`z` only moves the spot; the drop budget is `EndgameConfig.entry_drop_max_damage_hp`, at most 4), the motor's one-step `staircase_down` alternately east and west: two
columns, never a shaft under the feet. An opening stops the dig: the drop is measured by
looking down it from the sneak-held edge; it is entered only within the fall-damage budget, or
onto water poured on the landing block. Stone bricks there (or around) mean the stronghold;
a cave is entered and the dig goes on. Bedrock without bricks fails `endgame.bedrock_no_bricks` and records the chunk as excluded
(`EndgameMemory.excluded_chunks` and a `WAYPOINT` entry with `stronghold_excluded_chunk`); the
supervisor's `exit.bedrock_no_bricks` fallback is `remeasure_stronghold`, and a dig at an
excluded chunk fails `endgame.dig_excluded`.

**Stronghold search.** Rooms are read with a full-circle range scan at body height (the F3
targeted block gives each ray's distance); openings are found per axis (stronghold pieces run
along X and Z), the player settles between opposite walls, rooms split by bars are scanned from
both sides. Detections classify a room: frames (the portal room), bookshelves (a library: dead,
turn back), bars. Exits are ordered: toward frames or the spawner first, then toward silverfish
or lava subtitles, straight ahead, then the longer opening (a corridor or large room); the
Shift+F3 spawner slice is read only for the exits sharing the top score and orders only those
(`use_pie_chart`, V10). A room with three or more exits is a five-way only when its geometry
fits one (a heuristic, `_five_way_geometry`: wall-to-wall interior inside
`five_way_interior_blocks` on both axes, and an upward range scan finding an opening at a
second, raised level); larger rooms and junctions are not, so the hidden-room rule (a five-way
entered facing north or west: a flush wall with an indentation on its side gets a probe) never
breaks their walls, and the five-way depth the supervisor's deadline counts from is not reset
by them. An exit is explored only once F3 shows the player past its wall; one that cannot be
crossed (or leads back into the same room) is marked dead, never its own child; walking back
up checks arrival within 3.5 blocks of the parent's centre (`endgame.room_unreadable`
otherwise). Silverfish are swung at between rooms and between a room's scans, looking round
pitched down whenever health is not full. Explored exits get a marker block on the doorway floor's corner. The
search is depth-first over the recorded tree with a depth limit of 10 rooms; it climbs back to
ancestors (and descends into recorded children that still have work) so a later call continues
where an earlier one stopped, and exits skipped at a smaller limit are reopened by a deeper call.
`stronghold_backtrack` (the `stronghold.branch_depth` fallback) walks back to the nearest
five-way ancestor with an exit whose child stays within the depth limit (the root when no
five-way qualifies), marking every room passed as skipped, and takes its best crossable exit:
never one room up and straight back down into the over-deep branch (`backtrack_target`).

**Portal room**, in the playbook's order: silverfish in reach axed (one swing each: fact
`silverfish.health` against `axe.stone.damage`), the spawner found (the room's sweep pitches
plus two steeper ones, from this side and then the far side of the ring), pinned by F3 and
broken; a spawner never found fails `endgame.spawner_not_broken` unless an earlier call broke
it (`EndgameMemory.spawner_broken`): step 1 is never skipped silently. Blocks placed in the
lava under the portal from on top of a frame (no pool cell verified covered fails
`endgame.lava_not_covered`); every frame but one filled (INV-B),
each frame's eye state read from its detection and never clicked unknown; `survival.set_respawn`
(the respawn message) and `survival.place_spare_kit` near the entrance, away from the lava;
then the last eye; the portal blocks are the evidence and the player steps in (the End's F3).
"Portal blocks" means the exact class `block.minecraft.end_portal` or the F3 targeted block
`minecraft:end_portal` on an interior cell (looked at again from the nearest side's platform
spot: from below the platform the frames hide it); a frame detection
(`block.minecraft.end_portal_frame`) is never one. The player steps off a frame only after
the interior beside it reads as portal blocks (`endgame.portal_not_active` otherwise: an unlit
ring's interior is the lava pool). `respawn_and_reenter` reads the frames' eye states before
deciding whether to place a missing eye.
Movement on the platform is `careful_step`: cell by cell, sneaking, floor probed solid and never
lava. The frame ring is fitted from F3-pinned frame cells (`fit_frame_ring`), one pin per
distinct direction.

**End arrival.** F3 read at the platform, F3+B hitboxes on, camera pitched down. The platform is
classified from probes west of it (open, overhang, gap, buried); a gap is sneak-bridged due west
along Z = 0, a buried platform is staircased up the west side (stepping over the void under an
overhang is built first). The walk in goes between two pillars and stops a few blocks inside
the ring. Jumps (steps, staircases) only after a look round finds no dragon within the gate
policy's jump-guard radius (`dragon_jump_guard_blocks`, 20) on readable looks (an unreadable
detection channel is never "clear"); no pearl is ever thrown. F3+B is a toggle: it is pressed
at most once per run, only while no detection of the run has shown the `hitbox_visible` tag
(`EndgameMemory.hitbox_pressed` / `hitboxes_seen`).

**Crystals.** Shot, never punched. A crystal sighting is matched to a pillar by its bearing
against the fact pillar centres (`end.pillar_centres`, pillars not recorded destroyed first),
which also gives the range and the crystal's world point; the launch pitch comes from the
vanilla per-tick projectile integration with the projectile facts. Every sweep counts its
readable looks (the detection channel known at the perception floor): an unreadable look is
never "no crystal here". A hit is confirmed only from where the player stands after the
flight (a dodge moves it: the direction is recomputed from the crystal's world point): two
readable looks there without a crystal AND a readable sweep round that spot with none on its
pillar (`confirm_gone`); an explosion heard is noted, never the proof, and an unreadable look
back leaves the crystal standing. A fresh sighting on a pillar recorded destroyed revives it.
`endgame.aim_target` is set to `end_crystal` only when the aimed snapshot shows a crystal where
the solution expects it, and reset to `none` after the release.

`shoot_crystals`: ground stations stand more than 20 blocks from the fountain, across the
island from the pillar still to be seen and between two pillars; the view is swept again
before every shot and, if a dodge ended inside the exclusion radius, the player walks back out
to the station circle first (breath escapes during the crystal stage try headings that stay
outside it first). A station counts as "looked from" only when most of its looks were
readable. No readable look at all: UNAVAILABLE (`core.unavailable`); no crystal ever sighted:
FAILED `endgame.no_crystal_visible`. SUCCEEDED (crediting `dragon.crystals_cleared`) only when
every pillar is recorded destroyed; otherwise PARTIAL `endgame.crystals_remaining` with
`data["climb"]` (caged crystals standing, and with the opt-in below the pillars never seen).

`caged_crystal` is the tower climb (the gate exception of `gate.dragon.never_on_pillar_while_flying`):
stand next to the tower on an axis spot inside the pillar ring (the climb never paths outside
it), put water at the base in the cell beside the climb column (verified by the F3 targeted
fluid, then deepened into a three-block column so a fall at any speed is caught), pillar up
beside the tower until its top or cage but never past the climb ceiling (the highest caged top,
fact `end.pillars.caged_tops_y`, plus `climb_top_margin_blocks`; `endgame.caged_setup_failed`
otherwise), open a 3x2 window in a cage, bridge out to the crystal blast's safe distance
(straight back from a cage, at least `caged_standoff_blocks`; sideways from an open top), its
far end inside the ring, then shoot: every other tower's crystal in view first, dodging between
the two ends of the bridge after each fall, this tower's last. Down by stepping off into the
water column, swim out, take the water back. By default only caged towers are climbed. The
separately reviewed opt-in `EndgameConfig.climb_hidden_towers` (default off) also climbs towers
whose crystal was never seen from the ground (ceiling: the tallest top, fact `end.pillar_top_y`,
plus the margin): needed only in the simulator, where the crystal stands on the obsidian top
instead of a bedrock block above it (body_sim request 3b). SUCCEEDED only when every pillar is
recorded destroyed; a climb that took its tower's crystal while others stand is PARTIAL
`endgame.crystals_remaining`.

**Dragon.** `DragonTracker` and `read_dragon` decide perched / flying / dying / dead from
detection tags, a body still over the bowl, and the boss bar; unknown stays unknown; a dying
dragon is remembered for the run. `first_perch_watch` walks into the watch band (9-16 blocks
from the fountain, inside the scan box) and side-steps until the sky above is open
(`endgame.watch_position` otherwise), goes back there after every breath escape, and succeeds
(crediting `dragon.first_perch`) only when the perch starts with the player re-checked in the
band, under open sky and within the scan box's vertical reach of the dragon
(`endgame.first_perch_hidden` otherwise). `perch_melee` swings the axe at the head at full
cooldown (HUD indicator), about five per perch (the calculators' `melee_hits_until_takeoff`),
from a stance beside the head (out of the breath footprint in front), never jumping (breath
escapes pass `allow_jump=False` and let the motor sneak near edges); health is checked before
anything else each round (retreat out of the scan box and eat at the retreat threshold), breath
clouds are stepped out of, `max_failed_escapes` failed escapes in a row stop with
`endgame.breath_blocked`, and each swing is checked against the boss bar. It credits no
milestone: a landed perch is not the kill. `perch_melee` and `perch_bed` refuse unless the
crystals are verified down (`crystals_cleared_verified`: none in view and every pillar recorded
destroyed, or the `dragon.crystals_cleared` milestone, or `endgame.crystals_alive` reading 0;
pillars never seen are unknown, never zero). `perch_bed` (optional, V06) is refused unless the
dragon is perched, health is at least 10 and two obsidian are held; it lays a bed across the
line to the head with two obsidian between the click stance and the pillow, verifies on the F3
targeted block that obsidian is on the eye-to-pillow line (`endgame.bed_cover`), and abandons
the set-up at the first hit. `exit_portal` moves only on positive evidence of the death (a
`dying` tag or the boss bar at zero, a dying dragon recorded this run, the death subtitle, or
exit-portal blocks in the fountain): a dragon seen alive fails `endgame.dragon_alive`, an unseen
dragon with the boss bar unread `endgame.dragon_state_unknown`. It waits out the 200-tick death
animation and walks into the fountain's portal blocks; the credits are the evidence, and only
they credit `dragon.killed` and `dragon.exit_portal_entered`. `respawn_and_reenter` presses
Respawn, restocks from the spare-kit chest, reads the ring and its eye states, places a missing
last eye and steps through.

## Run memory

Under the WorldModel a skill cannot change an accepted coordinate entry: a re-proposal at the
same place merges as a duplicate and its attrs are dropped, and `EYE_THROW` proposals are retired
(the WorldModel records throws from the eye-track readings itself, with `alignment_error_deg`).
The state later calls must see as it last was (explored exits, fallen crystals, the aligned yaw
and honest sigma of each throw) is therefore also kept in `EndgameMemory`: the one in
`extras["endgame_memory"]` when the runner passes one, else one per event bus (held weakly).
Readers merge it with the coordinate book (memory first), so a fresh process still continues
from the book. It also keeps the run's other bookkeeping: chunks dug to bedrock without
bricks (`excluded_chunks`, also proposed as `WAYPOINT` entries), crystals seen only from a climb
(`climb_only`), the spawner broken (`spawner_broken`), the F3+B toggle state (`hitbox_pressed`,
`hitboxes_seen`) and the tick the dragon was first seen dying (`dragon_dying_tick`). `record_from_entry` reads the WorldModel's throw records too.

## Scenario results (SimBody)

Each set piece on its scenario, pause tier, full fact base, a failed step re-issued once.
Re-swept on 2026-10-05 after the review fixes (scratch sweeps, nothing left in tests/).

| Scenario (skills) | Seeds tried | Result |
|---|---|---|
| `stronghold_dig_site` (triangulate, dig, dfs) | 1-8 | 8/8 into the portal room, no death |
| `stronghold_dig_site` (triangulate, dig, dfs depth 2, backtrack, dfs) | 7 | the shallow search fails `dfs_exhausted`, the backtrack `no_backtrack`, the deeper call reopens and reaches the portal room |
| `stronghold_portal_room` (portal_room) | 1-12 | 12/12 |
| `stronghold_portal_room` (portal_room, death, respawn_and_reenter) | 3 | back in the End |
| `end_arrival_gap` / `end_arrival_buried` (end_arrival) | gap 1-8, buried 1-10 | 8/8, 10/10 |
| `perched_dragon` (watch, melee, exit_portal; crystals recorded down) | 1-8 | 8/8 credits, no death, no jump within 20 blocks of the living dragon |
| `perched_dragon` + bed and obsidian (perch_bed) | 1-6 | 1 detonation behind a verified shield, 5 abandoned at the first breath hit; never an unshielded click |
| `end_crystals` (shoot_crystals, caged_crystal x <= 5, `climb_hidden_towers` opt-in) | 1-14 | 10/14 every crystal down; 4/14 (seeds 2, 5, 12, 13) stopped alive with `endgame.missing_items` (the scenario's 128 cobblestone run out on the third or fourth climb); no death |
| `stronghold_dig_site` (follow_eye) | 7 | sank after 4 throws |

The `end_crystals` runs: the ground stations take the low towers in sight; the first climb (a
tall, hidden-top tower, opt-in) takes every other tall tower's crystal in view from its top;
one or two more climbs take the rest. Before the review the sweep was 13/14, but climbs then
stood on tangential spots and bridged outside the pillar ring; now every spot, water cell and
bridge end is inside the ring, so more climbs start from the inward spot and blocks run out
sooner (fail-closed, alive). In 1.16.1 the hidden-top climbs are not needed (body_sim request
6b), so this cost is the simulator's.

The review sweeps found and fixed: silverfish chewing the player during a room's scans (the
search now guards between scans, looking round pitched down whenever health is not full;
`stronghold_dig_site` seed 5 had died), the frames hiding the lit portal from below the
platform (the check is repeated from the nearest side's platform spot), the respawn skipping a
missing last eye (the frame states were never read), sideways bridges ending outside the ring
(the water goes on the outer side, an inward bridge is the last resort), and a crash computing
the descent heading after an aborted bridge.

## Deviations from docs/MODULES.md

* `endgame.shoot_crystals` and `endgame.caged_crystal` both credit `dragon.crystals_cleared` and
  both succeed only when every pillar (fact count) is recorded destroyed; progress short of that
  is PARTIAL `endgame.crystals_remaining` (the loop detector counts PARTIAL as progress). The
  data lists what is left for the climb (`climb`).
* `endgame.caged_crystal` climbs caged towers only, under a ceiling of the highest caged top plus
  `climb_top_margin_blocks`. Climbing towers whose crystal was never seen from the ground is the
  separately reviewed opt-in `climb_hidden_towers` (default off), used by the simulator tests
  only (body_sim request 3b: the sim's crystal hides on the widest tops). Remaining risk with
  the opt-in: standing at height (up to the tallest top) while the dragon flies, mitigated only
  by the verified water column at the base.
* `endgame.caged_crystal` never paths outside the pillar ring: spots, water cells and the bridge
  end must be inside it (no `allow_outside_ring`, so no `leave_pillar_ring` tag). A tower whose
  inward spots are all blocked fails `endgame.caged_setup_failed`.
* `endgame.perch_bed` lays the bed across the line with two obsidian on the floor (the eye sees the
  bed's foot over them, not its pillow) instead of one obsidian on the bed: a block on a bed's
  9/16-high top is not where the eye-to-pillow line passes. It abandons at the first hit
  (`endgame.breath_blocked`): the bed is optional.
* Stations are half a pillar spacing off the opposite point (the pillars stand in opposite pairs:
  straight across is in front of a pillar, where an escape from a fireball cloud is blocked).
* The five-way classification is a heuristic (size band plus a raised-level opening): the
  simulator's rooms are uniform cells with floor-level doorways, so none of them is a five-way
  there, the hidden-room probe never runs in the sim, and the backtrack goes to the root.
* The stronghold signal (`endgame.stronghold_search.depth_rooms`) is the depth below the last
  five-way (the supervisor's meaning); the skill's own depth limit counts from the room it
  entered, which is never smaller, so the skill stops first.
* `endgame.dig_to_stronghold` takes only `x`/`z`: the sinking-eye and water-bucket rules are not
  parameters, and the entry-drop budget is the operator's `entry_drop_max_damage_hp` (at most 4).

## Tests

`.venv/bin/pytest tests/skills_endgame -q`: 137 tests (about 6-7 minutes; the scenario file is
marked `slow`):

* registry and contracts: names the cards, phases, invariants and gates use; tags (including
  `leave_pillar_ring` on the arrival only and `unsneaked_move_near_edge` exactly where a measured
  drop is taken); milestones (`dragon.killed` only on `exit_portal`, none on `perch_melee`);
  dimension preconditions; reason codes; the dig's safety rules are not parameters;
* pure helpers: geometry, facts and config, excluded chunks leaving the posterior, stale
  sinking throws never confirming a re-dig, the backtrack target (the last five-way, never one
  room up), the pie chart breaking only top-score ties, the climb ceiling, the crystal count
  verified only on positive evidence, the crystal's world point after a dodge, pillar matching
  that prefers pillars not recorded destroyed, the tracker's game numbers from the facts;
* fail-closed on SimBody: F3 hidden; no sinking eye; short materials; no ammunition or bow;
  the bed without its shield; a living dragon; the dragon unseen with the boss bar unread
  (`endgame.dragon_state_unknown`, no step toward the bowl); crystal detections unreadable
  (UNAVAILABLE, no arrow); an unlit ring with frames in view (`portal_not_active`, never over
  the interior); the spawner missing (`spawner_not_broken`, no frame filled); nothing to put in
  the lava (`lava_not_covered`); a behaviour-only throw (`yaw` None, sinking); a re-measure
  after a miss (another chunk, the excluded chunk never dug); the wrong dimension; a missing
  fact is UNAVAILABLE; SIM evidence never credited in a ruleset run; the realtime tier;
* SimBody scenarios on a subset of the swept seeds (dig site 5 and 7 with no wall broken by the
  search, portal room 1/4/7/10, respawn, arrival gap and buried, `end_crystals` 8 and 3 with the
  aim target reset after every confirmed release and every climb under its ceiling, perched
  dragon 1-4 with no jump near the living dragon, perch bed 2 and 5).

## Review fixes (2026-10-05)

Every critical and major finding of the review was fixed, and every minor one; none rejected.
Public API changes: `DigParams` lost `require_sinking`, `require_water` and
`max_entry_drop_damage_hp` (now `EndgameConfig.entry_drop_max_damage_hp`, at most 4);
`DragonTracker` requires its game numbers (use `DragonTracker.from_facts`);
`step_out_of_breath` returns `None` (no cloud) / `True` / `False` (walled in);
`StrongholdSearch.go_through` returns `None` when the doorway was not crossed;
`pick_tower` takes `include_unseen`; `bridge_plan` takes `standoff` and `side`;
`portal_active` may walk to the nearest side's platform spot. New: `CrystalSweep`,
`sweep_view`, `confirm_gone`, `crystal_point`, `climb_ceiling`, `in_ring`,
`crystals_cleared_verified`, `death_evidence`, `watch_spot_ok`, `EscapeCounter`,
`backtrack_target`, `drop_excluded`, `throw_key`, `interior_is_portal`, `portal_block_dets`,
`excluded_chunks` / `exclude_chunk`, `press_hitboxes_once`, config fields
`climb_hidden_towers`, `climb_top_margin_blocks`, `max_failed_escapes`,
`dragon_jump_guard_blocks`, `five_way_interior_blocks`, `five_way_upper_pitch_deg`,
`watch_open_sidesteps`, reasons `endgame.dig_excluded`, `endgame.watch_position`,
`endgame.dragon_state_unknown`, facts `eye.flight_distance_blocks`,
`end.platform_half_width_blocks`, `end.pillar_top_y` (and a fallback `player.max_health`).

## Core change requests

1. **A path for skill-produced extras into the WorldView** (seconding M12's request 2 and M13's): an
   `ExtrasProvider` protocol (`key`, `reading_for(view)`) the WorldModel calls after building
   each view. `EndgameSignals.providers()` and `DragonTracker` already have that shape; without
   it the gates never see `endgame.bed_cover`, `endgame.pillar_climb`, `endgame.aim_target`,
   `endgame.crystals_alive`, `endgame.dragon`, nor the supervisor `endgame.dig`,
   `endgame.portal_frames`, `endgame.stronghold_search`, `endgame.arrival`.
2. **Attribute updates by proposers** (seconding M12's request 3): `CoordinateBook.propose_update`.
   Today the room tree's exit states and the crystal states live in `EndgameMemory` for that
   reason; with it they could live in the book alone.
3. **Facts into the shared tables** (`rsg/core/data/facts_core.yaml` or the knowledge module's
   `data/facts/`): every id in `rsg/skills/endgame/data/endgame_facts.yaml` (`projectile.arrow`,
   `projectile.snowball`, `bow.power_formula`, `bow.full_charge_ticks`, `end_crystal.hitbox`,
   `end_portal.frame_count`, `end.exit_portal`, `dragon.sitting_scan_box`,
   `dragon.head_hit_cooldown_ticks`, `end.pillar_centres`, `eye.flight_distance_blocks`,
   `end.platform_half_width_blocks`, `end.pillar_top_y`), so the knowledge importer and the
   validation overlays own them. `EndgameFacts` already prefers the run's FactBase.

## Requests to other modules

1. **gates (M11): the caged-climb exception cannot be met before the skill starts.**
   `gate.dragon.never_on_pillar_while_flying` keeps `endgame.caged_crystal` only when
   `gates.water_at_pillar_base_verified` holds, but the water is placed and verified by the skill
   itself (and published as `endgame.pillar_climb`) before its first climb step; while the dragon
   flies the option is removed before it can run. Proposal: treat the exception skill as offered
   when the dragon flies, and keep the predicate for removing `climb_pillar` / `stand_on_pillar`
   from every other skill; the skill refuses to climb before the water is verified (the motor's
   `pillar_up` in the End needs `allow_in_end`, which only this skill passes, after the check).
2. **gates (M11): the perch-bed exception cannot be met before the skill starts either.**
   `gate.bed.outside_overworld` keeps `endgame.perch_bed` (tag `uses_bed`) only when
   `gates.bed_blast_cover_verified` sees a verified `endgame.bed_cover`, but that reading is
   published by the skill itself, after it has laid the shield and the bed, and cleared when it
   ends (`endgame.bed_cover_cleared`); at decision time the option is always removed, so the
   optional bed is never offered in a real run (the signals test injects the reading first).
   Proposal (mirroring request 1): offer the exception skill when the dragon is perched with the
   crystals verified at 0 (`gates.dragon_not_perched_or_crystals_alive` false) and let the skill
   verify the cover before the click, which it already does (it never clicks without the F3
   cover reading); keep `gates.bed_blast_cover_verified` for every other bed user. The
   alternative, splitting the skill (a set-up skill without `uses_bed` that places obsidian, a
   click skill gated on the cover), does not work as such: placing the bed is itself `uses_bed`.
3. **gates (M11): `gate.edge.sneak_near_edge` per skill is coarse for measured drops.** The
   skills that take a measured drop by an unsneaked step now declare `unsneaked_move_near_edge`
   (triangulate, follow_eye, remeasure_stronghold, dig_to_stronghold, the three arrival skills,
   shoot_crystals, caged_crystal, exit_portal). The gate removes them whenever any edge is within
   the margin at decision time, which can strand the End arrival on a gap platform (the void
   within two blocks, and no other skill reaches the island). Proposal: evaluate the edge rule
   per primitive (the motor already refuses a void edge, measures every drop and takes one only
   within the fall-damage budget), or except the arrival skills while `gates.end_arrival_complete`
   is false.
4. **supervisor (M13): state checks for the dragon milestones.** `dragon.killed` is now credited
   only by `endgame.exit_portal` (the credits), so the gates' `_dragon_dead` turns true only at
   the end; a state check (boss bar 0 or a `dying` / `dead` `endgame.dragon` reading) would credit
   it at the death itself. `dragon.crystals_cleared`: a state check on `endgame.crystals_alive`
   = 0 with a complete count (all ten `end_crystal_pillar` WAYPOINT entries "destroyed" needs core
   request 2 first: a re-proposal at the same place drops its attrs today).
5. **body_sim (M09): falling into one block of water at speed is not caught.** `_fluid_state` is
   read before the move, so a player who passes from air onto the floor of a 1-deep water cell in
   one tick takes the full fall damage (`_land` checks only the block below the feet). Vanilla
   1.16.1 `LivingEntity.updateFallState` re-checks the water after the move. The climb works
   round it with a three-deep water column.
6. **body_sim (M09): End pillar geometry.** (a) The sim's spike centres use a different rounding
   than vanilla's `floor(42 cos(2(-pi + pi/10 i)))` (fact `end.pillar_centres`): several differ by
   a block. (b) The sim's crystal stands on the obsidian top; vanilla puts a bedrock block on the
   top and the crystal on it, a block higher, which changes what is visible from the ground (the
   widest tops hide their crystal from every ground station in the sim). With (b) fixed the sim
   runs would not need `climb_hidden_towers`.
7. **runner (M22):** pass one `EndgameMemory` per run in `extras["endgame_memory"]` (the per-bus
   fallback works too), attach `EndgameSignals` to the bus, and register `EndgameSignals.providers()`
   and `DragonTracker.from_facts(EndgameFacts(facts))` as extras providers once core request 1
   lands. `climb_hidden_towers` stays off in real runs.
8. **perception (M03-M05):** the eye tracker's `EyeThrow.aligned_facing` and
   `alignment_error_deg` feed the WorldModel's throw records; `endgame.throw_and_align` reads the
   aligned yaw from the motor result, so the two agree only if perception fills them. The
   detector should emit the exact class `block.minecraft.end_portal` for lit portal blocks
   (distinct from `block.minecraft.end_portal_frame`) and the `hitbox_visible` tag on entity
   detections when F3+B is on.

## Untested until enabled

* Everything on a real client: eye alignment at FOV 30 on real pixels, the F3 range scans in a
  real stronghold, frame eye-state detection (`filled` / `empty` tags), crystal and dragon
  detection at range (tags `caged`, `perched`, `hitbox_visible`), breath-cloud detection with
  `radius:` tags, the HUD attack-cooldown indicator, the eye tracker's samples.
* `use_pie_chart` (V10 thresholds), F3+Esc stepping (V20), the bed damage to a perched dragon
  (V06: conservative 0 in the sim, so the bed never shortens the fight there).
* The overland traveller over real terrain at scale (rivers, ravines, oceans).
* The extras signals reaching the gates and the supervisor (core request 1).
* The five-way heuristic (size band, raised-level opening) and the hidden-room probe in a real
  stronghold (the sim has neither five-way geometry nor hidden rooms).
* `confirm_gone`'s focused sweep and `fire`'s aim confirmation on real detections at 50-90 blocks.
