# M12 skills_survival: implementation notes

Owner paths: `rsg/skills/survival/`, `tests/skills_survival/`, this file. Depends on `rsg.core`, `rsg.motor` (M10),
`rsg.knowledge.foods` (through the motor `eat` primitive) and one helper of `rsg.worldmodel` (`ChatKeyResolver`, the
lang-key chat resolver). It never imports the supervisor, arbiter, strategist, runner or any body; the tests drive it on
`rsg.bodies.sim` (M09) and, in one file, with the real `rsg.worldmodel.WorldModel` (M06).

Tests: `.venv/bin/pytest tests/skills_survival -q` (188 tests, about 140 s; the scenario file is marked `slow`).
`.venv/bin/pytest tests/core -q` stays green.

No external dependency is involved (no model, no API, no client): nothing here is a placeholder. Everything that needs
facts fails closed with `NotConfigured` (component `skills_survival.facts`) when the fact is missing, which
`run_skill_call` maps to UNAVAILABLE; the food choice raises `NotConfigured` from the knowledge module's `FoodTable`
when the food facts are missing.

## What is here

| Path | Contents |
|---|---|
| `__init__.py` | `register(registry)`, `SURVIVAL_SKILLS`, `SURVIVAL_SKILL_NAMES`, `get_skill`, re-exports |
| `base.py` | `SurvivalRun` (per call: `Motor`, config, facts, evidence, deltas), `SkillFailure`, `SurvivalSkill`, `make_spec` |
| `builder.py` | `Builder`: the placement solver (probe, place with support choice and standing moves, clear, `place_all`) |
| `geometry.py` | pure: `ShelterPlan` (the 3x3-interior box), `roof_order`, `check_enclosure`, `wall_thickness`, `ChestShell`, `BedSite`, face visibility |
| `shelter.py` | `build_box_shelter`, `open_shelter`, `ShelterResult` |
| `sealing.py` | `survival.seal_in`, `survival.reinforce_shelter`, `survival.seal_and_eat`, `survival.sleep_or_seal_in` |
| `beds.py` | bed site, place, click (chat watch), sleep, pick up; `survival.set_respawn` |
| `chests.py` | chest sites, sealed bank, retrieval; `survival.place_spare_kit`, `survival.bank_objectives`, `survival.bank_or_retrieve` |
| `recovery.py` | `survival.death_recovery` |
| `eat.py` | `survival.eat`, `eat_to` |
| `sight.py` | `survival.break_line_of_sight` |
| `threats.py` | `survival.evade_threat` (extra skill, see deviations) |
| `threat_response.py` | `survival.threat_response`: check six, terrain, gear, the table, the acts (see "Threat response") |
| `threat_table.py` | pure: `Situation` -> `Plan` (rows T0-T16) |
| `checksix.py` | `check_six` (paused look-around), `ThreatCue`, `Localisation`, the union arrow model, `Hypothesis` |
| `hearing.py` | `MOB_SOUNDS` (jar-verified subtitle stems per mob class: presence, attack, hurt, death), `heard`, key normalisation |
| `terrain.py` | `read_terrain`: 1-wide tunnel / cave / open, lava and edges near (probed) |
| `plugs.py` | `plug_toward` (tunnel plugs, walls), `find_wall` + `pocket_into_wall` (a 1-wide refuge dug into rock, plugged behind) |
| `defence.py` | `shield_wall` (hold the shield toward the nearest threat), `bolt` (sprint clear of a blast) |
| `combat.py` | `ShieldStance`, `strike` (one full-cooldown swing with the crosshair guard), `select_axe`, kill evidence |
| `fight.py` | `survival.fight_threat`, `survival.pillar_fight`, `pillar_refuge` |
| `common.py` | inventory reads, threat checks, segmented travel with detours and climbing, portal transit, item collection, respawn click |
| `deathplan.py` | pure: `DeathPoint` (from the view), `classify_cause`, `plan_corpse_run`, `DespawnClock` |
| `items.py` | pure: M06 contents labels, `objectives_to_bank`, `irreplaceables_to_bank`, `plan_spare_kit`, `shortfall` |
| `messages.py` | 1.16.1 bed message lang keys, `ChatWatch` (only messages that appeared after the action) |
| `signals.py` | `ShelterTracker` (the `survival.enclosure` producer), coordinate-book reads (active respawn, portal pair, chests) |
| `events.py` | `survival.*` events: `shelter_built`, `shelter_opened`, `bed_clicked`, `bed_picked_up`, `chest_built`, `items_banked`, `items_retrieved`, `corpse_run_planned`, `items_recovered` |
| `facts.py` | `SurvivalFacts`: typed fact accessors through `MotorFacts` (conservative values apply) |
| `config.py` | `SurvivalConfig` (tuning only, no game numbers), `CONFIG_EXTRA_KEY = "survival_config"`, `LANG_EXTRA_KEY = "lang"` |
| `reasons.py` | `survival.*` reason codes |
| `testing.py` | test stand-ins for WorldModel records (`record_death_point`, `record_bed_spawn`, `record_portal_pair`, `record_chest`); never used at run time |

## Public API

```python
from rsg.skills.survival import register, SURVIVAL_SKILL_NAMES
register(skill_registry)            # the fifteen survival.* skills below

# building blocks for M13-M15 (inside a skill: run = SurvivalRun(ctx))
from rsg.skills.survival import SurvivalRun, Builder, build_box_shelter, ShelterTracker, plan_corpse_run, DeathPoint
from rsg.skills.survival.chests import build_bank          # sealed bank chest beside the active respawn point
from rsg.skills.survival.beds import use_bed                # place + click (+ sleep) with the respawn message read
from rsg.skills.survival.beds import click_and_sleep, bed_site_at  # click an existing bed (no proposal, spawn unchanged)
from rsg.skills.survival.chests import retrieve_observed   # reopen a chest, take what the screen shows
from rsg.skills.survival.common import travel_to, collect_items, portal_transit, unsneaked_ok, step_unsneaked_if_safe
```

| Skill | Card | Params (all optional; forced calls send none) | Gate tags |
|---|---|---|---|
| `survival.eat` | INV-E: eat to `max(pre_fight_min_hunger, food.regen_min_hunger)` one item at a time; a hostile within 3 blocks: retreat (dead-reckoned), re-check, abort; detection channel unknown: `survival.perception_unknown` (no eating without the hostile check) | `before_fight`, `target_hunger`, `food`, `allow_reserved` | none |
| `survival.sleep_or_seal_in` | dusk fallback, never moving the base respawn point. A confirmed respawn bed within `base_max_blocks`: walk to it and sleep in IT (no new bed, no message, spawn unchanged). A confirmed respawn bed farther away: seal in (a click here, even refused, would move the spawn off the base). No respawn point yet: if a refused bed would still leave time to seal in before the first outdoor spawns, place the bed, wait for the (conservative) sleep window, click, sleep, verify (F3 day counter); the "Respawn point set" message makes it the respawn point, so it STAYS (`pick_up_bed_after_sleep` opts into taking it back and then reports the respawn point gone); if not, seal in first (pillar removed) and sleep inside. A monster in the (widened) refusal box or detections unknown: seal in. Any refusal: seal in, clear of a bed that stays | `block`, `max_wait_s` | `uses_bed`, `shelter` |
| `survival.seal_in` | the verified 3x3-interior box (below) | `block` | `shelter` |
| `survival.reinforce_shelter` | INV-F: the same box around the current shelter (old 1x1 walls are mined into the interior, the ring rebuilt) | `block` | `shelter` |
| `survival.seal_and_eat` | seal (unless the view's enclosure signal already says sealed), eat to full, optionally wait for health (not reached: PARTIAL `core.partial_progress`, left sealed), open a doorway (each door cell re-probed passable, thicker walls cut through) | `block`, `target_hunger`, `heal_to_hp`, `max_heal_s`, `unseal` | `shelter` |
| `survival.break_line_of_sight` | step 1-2 blocks away / sideways until a block is between the eye and the shooter (verified by looking back: no shooter anywhere in the frame AND the F3 targeted block nearer than the shooter; no targeted block is never cover), hold at least 1 s, verify again; fallback: the motor reflex wall | `hold_s` | `hide`, `shelter` |
| `survival.evade_threat` | find the threat (turning round; with `watch_s`, keep watching until one shows), walk past the hostile follow range (probed legs that follow walls and climb ones across the way out, never in the End), confirm the distance by looking back, optionally keep watch (hiss alert every few ticks, keeps adding distance while the threat is out of sight) or seal in; a creeper heard exploding ends it without success | `watch_s`, `seal`, `distance` | `shelter` |
| `survival.set_respawn` | INV-D: walk to the base anchor (OW portal / portal room), place a bed, propose BED_SPAWN, click, read "Respawn point set" | `near`, `max_blocks` | `uses_bed`; precondition `core.in_dimension` Overworld |
| `survival.place_spare_kit` | INV-D: chest at the base with a spare pickaxe, food, blocks and a spare bed; SPARE_KIT_CHEST proposed with `contents` | `near` | `open_chest` |
| `survival.bank_objectives` | INV-C: pearls and every irreplaceable sealed in at the Nether-side portal of the respawn base (beside the bed in the Overworld), one fire resistance kept | `keep_fire_resistance` | `open_chest` |
| `survival.bank_or_retrieve` | INV-A: collect irreplaceables from destroyed chests (crater sweep), take them out of unsealed / unlinked chests (expecting what the open chest SHOWS), then bank sealed beside the active respawn point, or carry; an unprotected chest in another dimension: `survival.bank_unreachable` after the local ones are handled | `mode` (`auto` / `bank` / `carry`) | `open_chest` |
| `survival.death_recovery` | click Respawn, read the death point (recovered: `survival.not_needed`), classify the cause, plan against the despawn clock (aged to now), read a baseline inventory, travel (portals verified by F3), collect, verify the GAINED items by a full inventory read (dropped items unrecorded: UNVERIFIED); lava / void: restock from the spare kit | `restock_if_lost`, `margin_s` (only widens the policy margin) | `open_chest` |

Every skill implements `safe_idle` (release, stand still sneaking) and sets `realtime_safe_idle`. Outcomes: SUCCEEDED only
with observational evidence (F3 placements and probes, HUD hunger, chat message, chest/inventory screens); UNVERIFIED
when the goal was not confirmed (an unseen creeper, a wall toward an unseen shooter); PARTIAL with the failure reason
when part of the work is verified; FAILED otherwise. Evidence keeps the reading's own provenance, so SIM evidence is never
credited in a ruleset run (tested).

Injected services read from `SkillContext.extras`: `"survival_config"` (`SurvivalConfig` or a dict), `"lang"` (the
client language table, for chat lines perception could not tag), and the motor's `"risk_policy"` (`pre_fight_min_hunger`,
`corpse_run_margin_s`, margins).

## How the hard parts work

**Placement solver (`Builder`).** A cell is filled only against a face the crosshair can really click: the support is
a face neighbour seen solid (probed through the F3 targeted block), the click eye (sneaking height: the placement
primitive clicks while sneaking) is on the outer side of that face, within reach, and no known block lies on the line
(ray sampling over the cell map). Supports below come first. When nothing works from here the builder walks (sneaking,
routing round known blocks) to the nearest allowed standing cell from which a support would be clickable; a cell with no
support at all gets its foundation first. Plants, snow layers and torches never count as sealing (they are cleared and
filled). Lava in a planned cell stops the build. `place_all` retries cells that had no support yet after the others.

**The box shelter.** INV-F accepts "two blocks thick or a 3x3 interior". From inside, a two-thick wall cannot be built
(the outer layer is hidden behind the inner one), so the box has the 3x3 interior: 12-cell rings at feet and head level
(corners left out: they touch the interior only along an edge, and sealing is 6-connected), the floor under the interior
and a 3x3 roof. A top face is clickable only from above, so on open ground the roof needs a seed: the player pillars one
block up in the centre, puts crown blocks on the wall where a roof cell needs one, roofs every column except the
step-down column and the pillar column, steps down, and closes those two from the floor. With terrain overhead (caves)
existing roof blocks are the seeds and no pillar is used; in the End (pillars gated) a missing seed fails closed.
Verification is a flood fill of the air pocket over the probed cell map: sealed only when every boundary cell was seen
solid and the pocket stays inside the box (an unknown cell is not sealed). About 35-40 blocks and 13 s of game time on
flat ground; 15/15 dusk seeds seal in the prototype runs.

**Beds.** The bed is placed against the floor while facing the site's heading (the head goes one cell further); the
BED_SPAWN coordinate is proposed just before the click (the WorldModel pairs it with the message); the click is made
without sneaking. Only a "Respawn point set" line that appeared after the click counts (`ChatWatch` compares the line's
age with the click tick), resolved by lang key (`lang:<key>`, or the language table). Sleeping is attempted from
`daycycle.sleep_window_start_tick`'s conservative (later) tick; the night is over when the F3 day counter advances.
The skill never writes the GameClock: `survival.bed_clicked` carries `slept`, `day_before` and `day_after`, and the
clock's owner applies `on_slept` (request below). A bed site needs free cells above BOTH bed blocks (1.16.1
`isBedObstructed`) and a free standing cell beside the bed (the respawn's wake-up cell; the player's own cell counts).

1.16.1 sets the spawn and prints "Respawn point set" BEFORE the night and monster checks, so any click on a new bed
moves the respawn point, refused or not. Hence `sleep_or_seal_in` never places a bed while a confirmed respawn bed
exists: near it (within `base_max_blocks`) it sleeps in that bed (`bed_site_at` checks the foot cell shows a bed;
`click_and_sleep(propose=False)`), away from it it seals in. With no respawn point yet, the placed bed that the message
confirmed IS the respawn point and stays placed (the shelter after a refusal is built clear of it, `_step_clear_of`).
A bed with no message read is taken back (best effort: a failed pick-up is noted and the shelter still goes up). The
refusal box checked before placing is centred on the player and widened by the 2 blocks to the bed's head (a superset
of the game's box, which is centred on the head); unknown detections count as a monster in it.
The open-air attempt is made only when `first_outdoor_spawn - max(day time, sleep window) >= bed_attempt_ticks_estimate +
seal_ticks_estimate` (defaults 100 + 330, so it is made at the 12,523 deadline and not much later); otherwise the shelter
goes up first with its centre pillar removed, and the bed goes on its free 3x3 floor. After a refusal the bed
that the message confirmed stays: the player steps a cell or two away so the bed is outside the shelter's interior
(`_step_clear_of`; a bed cell in the wall ring is safe, walls are only placed), and if the terrain there defeats the
builder, the shelter is built back on the original cell round the bed (`build_box_shelter(keep=...)`: kept cells are
never cleared or stood on, and the cell under them counts as floor). Measured refused-bed path (40 dusk seeds with a
monster near, one attempt): 39 sealed, by day time 12,779 (median), 13,044 (90th percentile), worst 13,413. Before this
round (bed picked up, shelter built in place): 40/40, 12,800 / 12,960 / 13,192.

**Looking is information.** The F3 targeted block is the first block on the crosshair ray, so every probe also tells
that the cells the ray crossed before it are free; the builder records them (up to `infer_range_blocks`, never cells
with lava in view). With that and a single sneaking aim per placement a flat-ground seal takes about 200 game ticks.
Plants and leaves are classed "non-sealing" (cleared and filled: leaves let light through and decay) but still block
rays, and roof cells are placed farthest first so a near roof block never hides a far cell's support.

**Banking.** The chest goes two cells in front of the player on solid floor, with its top and the access side free
(a chest under a solid block cannot be opened), every other side solid or placeable, and the far side reachable on foot.
Before anything goes in, the shell material for every open side is counted (`Builder.stock`) and the three closed
sides are placed; then the chest is filled through the access side, closed, and the top and the access side are
placed last, each block clicked against the chest or the floor. If that seal fails, the deposit is taken back out and
the chest screen is re-read to confirm it; if even that fails, the chest is proposed as an UNSEALED BANK_CHEST with
its contents (INV-A flags it, `bank_or_retrieve` finds it). Irreplaceables are never left in an unrecorded container. The BANK_CHEST entry is proposed once, sealed, with `sealed`, `near_respawn`,
`near_respawn_basis`, `respawn_entry_id` (the latest message-confirmed BED_SPAWN), `contents` (M06 labels),
`access_face` (to reopen it: the access block and the top are broken, the items taken, both replaced) and `chest_cell`.
In the Nether "beside the respawn point" means within `nether_bank_portal_blocks` of the Nether portal linked to the
respawn base (the INV-C bank), and chests are opened only with no piglin in view within `piglin.gold_anger_radius`.

**Death recovery.** The death point and its pessimistic loaded-time figure come from the WorldModel (DEATH_POINT attrs,
refreshed by the `worldmodel.death_point` extra). The cause is the death screen's (read before clicking Respawn), else
the recorded one, else a lava hazard within 1.5 blocks of the point. Lava subtitles alone never classify (Nether ambient
lava is everywhere; `entity.generic.burn` is fire, not lava): they count only when heard on the death screen AND a lava
hazard lies within 4 blocks of the point. An UNKNOWN cause gets a corpse run (the motor's lava margins still apply).
Without the live extra, the remaining time is `despawn_deadline_tick - now` (written together with the remaining
figure), else the figure minus the entry's age; neither: fail closed. The live figure is aged by the view's age. The plan counts only the legs that
run the clock: a Nether death's clock is frozen while the player walks to the Overworld portal
(`nether.frozen_while_player_in_overworld`). The run starts only when clock legs + pickup + `corpse_run_margin_s` fit;
before every walked segment the remaining clock (the WorldModel's live figure, or integrated by `DespawnClock`) must still
cover the rest plus half the margin. Items are found by sweeping the camera for `item.*` detections; an item in a pit
below the feet is reached by standing centred over its cell, and when a sweep sees nothing the player walks a small
grid over the spot once (items in pits the camera does not see into). If lava within the margin stops the walk in the
last blocks, the collection starts from where it stopped (its walks keep the same margins). A baseline inventory read right after the respawn, and the full read
at the end, give the items GAINED; only those count against the dropped items (SUCCEEDED / PARTIAL). With the dropped
items unrecorded (the WorldModel had no verified inventory at the death) the outcome is UNVERIFIED with the gains listed.

**Evading a creeper.** Flee legs of `evade_leg_blocks` away from the last estimated position, each heading first walked
for `evade_probe_ticks` (a blocked heading costs about 12 ticks, not a 30-tick leg with three jumps). A heading the ground
stops is remembered for that spot; the next tries follow the obstacle sideways, the side that gains distance first, and
the last heading that worked is tried first on the next leg (no zigzag along a wall). A wall straight across the way out
(two blocks high, a pit or shore step) is climbed: pillar one block, walk on, at most twice. Every other leg looks back;
three legs without a new best distance end with a look all round (nothing in view in any direction and at least
`evade_min_blocks` from the last estimate counts as clear, otherwise `reflex.still_threatened`). While watching, the
subtitles are read every `evade_alert_ticks`: a hiss sends the player straight away for the fuse time (the creeper in view
gives the heading, else the subtitle arrow; no arrow and nothing ahead means behind), and a threat out of sight is not
taken as gone (trees and slopes hide one walking up): the player adds a leg of distance at each check until it is
`evade_distance_blocks` plus two legs from where it was last seen. An explosion subtitle ends the skill
(`reflex.still_threatened`, `threat_gone`): the creeper is gone but was not evaded, and no success is claimed.

## Scenario results (SimBody)

`tests/skills_survival/test_scenarios.py`, every seed must pass after at most two attempts:

| Scenario | Skill | Seeds | Result |
|---|---|---|---|
| `dusk_on_surface` (started at 12,523) | `sleep_or_seal_in` | 10, plus 2 with a monster | all pass; sealed before 13,000 when the bed is refused |
| `creeper_at_base` | `evade_threat` (`watch_s` 25) | 10 | all pass (no blast, creeper beyond the cancel distance at the end) |
| `death_in_nether_items` | `death_recovery` | 6 | all pass (through the home portal, no despawn) |
| `death_in_lava` | `death_recovery` | 4 | all pass (no corpse run; spare kit taken; PARTIAL `survival.restocked_from_spare_kit`) |
| `destroyed_chest` | `bank_or_retrieve` | 10 | all pass (crater swept, re-banked in a sealed chest beside the bed) |

Wider samples (same acceptance, two attempts per seed, measured with a scratch script outside the test suite):

| Scenario | Seeds | Passed | Failures |
|---|---|---|---|
| `dusk_on_surface` | 1-60 | 59 (98%) | 27: a monster (and an enderman) nearby refuse the bed, which stays as the respawn point; the shelter beside it and the one round it both fail on occluded terrain (`motor.target_occluded`, then the enderman look gate); PARTIAL, never success. Before this round 60/60: the refused bed was picked up and the shelter built where the player stood |
| `dusk_on_surface` with a monster near (one attempt) | 1-40 | 39 | 27 as above. Sealed by day time 12,779 (median), 13,044 (90th percentile), worst 13,413: later than before this round (12,800 / 12,960 / 13,192) because the kept bed costs a step aside |
| `creeper_at_base` | 1-80 | 77 (96%) | 65, 74, 75: terrain traps (after climbing, a 9-block drop on every way out; a corner where every heading is stopped while the creeper is 7 blocks away; a pillar refused with no block under the feet). The skill reports PARTIAL/FAILED `reflex.still_threatened` or `motor.took_damage`; never success |
| `death_in_nether_items` | 1-20 | 19 (95%) | 11: lava within the motor's margin beside the death spot; the walk stops (`motor.lava_ahead`) rather than step in, and the skill reports PARTIAL |
| `death_in_lava` | 1-10 | 10 | none |
| `destroyed_chest` | 1-30 | 30 | none |

So the 99% target holds on the test seeds but not on the wider creeper and corpse-run samples. The remaining failures
are terrain the motor will not cross safely (drops, lava margin) or cannot see through (trees, slopes). Before this
round of work the creeper sample was 27/30 (90%).

`test_worldmodel_integration.py` runs set_respawn, the bank and a corpse run with the real WorldModel as the view
provider: the respawn point is confirmed by the WorldModel from the chat message, the BANK_CHEST proposal is accepted
(F3-anchored) and opens `gate.bank.sealed_near_respawn_only` (`gates.container_not_sealed_near_respawn` is False), and the
corpse run uses the WorldModel's own death point and despawn clock.

## Review fixes (latest round)

All critical, major and minor review findings were fixed; where the fix differs from the reviewer's proposal:

* **Stale despawn figure.** The reviewer proposed `min(deadline - now, remaining - (now - stamp))`. The entry's stamp
  is the death record's (position) stamp and predates later attr refreshes, so the second term double-counts after
  every refresh. `DeathPoint.remaining_at` uses `despawn_deadline_tick - now` (written together with the remaining
  figure, so it carries its own write time), else the stamp-aged figure, else fails closed.
* **Stale chest contents in `bank_or_retrieve`.** Not "count items already banked as covered" (that would skip a chest
  that really still holds pearls whenever the same number is carried); instead the expected count is what the opened
  chest SHOWS (`retrieve_observed`). Stale entries are reported in `run.data["stale_entries"]` (request (e) to M06).
* **Lava subtitles.** Kept only as corroboration: heard on the death screen AND a lava hazard within 4 blocks.
* **`bed_retry_move_blocks`** was removed (a refused click on a new bed already moved the spawn there; moving and
  placing another bed would move it again).
* **Cost of keeping the refused bed.** Measured above: one dusk seed in 60 (27) now fails where picking the bed up
  used to succeed, and the refused-bed path ends about 80 ticks later at the 90th percentile. This is the price of
  never breaking a confirmed respawn point; `pick_up_bed_after_sleep` restores the old behaviour (with the respawn point
  reported gone).
* **Nether shelter material.** Ghast-proof blocks are always preferred in the Nether (not only after a ghast was seen),
  and `ShelterBuilt.ghast_proof` / `ShelterResult.ghast_proof` report it. It is not added to the `survival.enclosure`
  payload because the gates' `Enclosure` model forbids extra fields.

API changes (additive): `beds.click_and_sleep`, `beds.bed_site_at`, `chests.retrieve_observed`, `common.unsneaked_ok`,
`common.step_unsneaked_if_safe`, `Builder.stock`, `SurvivalFacts.blast_resistance` / `ghast_proof`,
`BedSite.headroom_cells` / `wake_cells`, `build_box_shelter(keep=...)`, `DeathPoint.remaining_at` / `stamp_tick`, `plan_corpse_run(now_tick=...)`,
event fields `BedClicked.day_before/day_after` and `ShelterBuilt.ghast_proof`, config `ghast_proof_blocks`,
`evade_unseen_fuse_multiple`, `bed_approach_blocks`. Changed: `threats_within` / `hostiles_in_box` return `None` for an
unknown detection channel; `sleep_through` returns the new F3 day (or None) instead of a bool; `walk_off(enclosed=...)`;
`pick_up_bed_after_sleep` defaults to False; `bed_retry_move_blocks` and `minecraft:cobbled_deepslate` are gone; the
shelter skills and `evade_threat` declare `shelter`.

## Deviations from docs/MODULES.md

* **`survival.evade_threat` (extra skill).** `creeper_at_base` requires the creeper outside the fuse-cancel distance at
  the end of the window. A sealed shelter does not achieve that (an aggro creeper stands next to it), so the M12 answer
  is to walk past the hostile follow range and keep watch; it can seal in afterwards.
* **Banking skills do not declare `store_irreplaceables`.** `gate.bank.sealed_near_respawn_only` removes that tag unless a
  sealed bank chest linked to the active respawn point already exists in the current dimension. The banking skills are
  what creates it, so with the tag they could never run (and INV-A / INV-C, forced through gates, would deadlock). They
  enforce the gate's condition themselves (they store only into a chest they sealed beside the confirmed respawn point)
  and declare `open_chest`. Core change request 1 below would let them declare the tag.
* **INV-C bank in the Nether.** The gate predicate requires the bank chest in the respawn point's dimension; the
  playbook's INV-C bank is at the Nether-side portal. The entry is written with `respawn_entry_id` (INV-A and the
  supervisor's `fortress.objectives_banked` milestone accept it) and `near_respawn_basis: "linked_portal"`; the gate
  stays closed in the Nether for other containers (request to M11 below).
* **`seal_in` / `reinforce_shelter` always build the 3x3-interior box** (never the 1x1 or 1x2 seal-in, so no
  `shelter_1x1` tag); "two blocks thick" is reported by `wall_thickness_blocks` when terrain provides it.
* **`sleep_or_seal_in` leaves a message-confirmed bed placed** (it is the respawn point). Before a base exists that
  can leave the player without a bed for the Overworld exit gate (`tag:beds`); `pick_up_bed_after_sleep: true` takes
  it back and reports the respawn point gone (`run.data["respawn_invalidated"]`, "INV-D not met" in the detail, event
  `survival.bed_picked_up`). Which to prefer is the strategist's call (request below).
* **Sneaking.** No survival skill declares `unsneaked_move_near_edge`: a step that cannot be taken sneaking (onto a
  portal frame, into a one-block pit, off a pillar top, the hiss escape) goes unsneaked only after a fresh F3 + hazards
  read shows no lava and no deep drop within the edge margin (`common.unsneaked_ok`); the pillar step-down inside a
  verified wall ring is the one exception (no edge is reachable sideways).
* **`death_recovery` in the End** returns `survival.end_death` (the endgame owns re-entry).

## Threat response: a mob heard behind the player (cave, Nether)

The answer to "in a cave or the Nether you hear a mob behind you: how does the system get out?".

**Warning.** 22 hostile-subtitle alarms (`alarm.hostile.*`, keys verified in the 1.16.1 jar, events from the asset index
`sounds.json`; the jar carries none), 13 detection alarms for hostile mobs in view within 12 blocks
(`alarm.hostile.seen_*`), `alarm.hit_taken` (2+ HP within 1 s: an Easy zombie hit, 2.5 once a second, is under
`alarm.health_drop`'s 4) and the existing damage and creeper alarms all lead to one skill: the supervisor pauses (pause
tier) and offers `survival.threat_response` with the frame's cues (class, kind, severity, subtitle key, arrow, the yaw it
was read at, age, health). Realtime tier: the same skill runs at once as the reflex (`realtime_threat_direct`).

**Check six** (`checksix.py`). A 36-bin bearing hypothesis from the arrows (union of the vanilla and simulator overlay
geometries until V22), turned in steps of at most 90 degrees, each one Stepper step (resume, one relative mouse move,
capture while the world runs, pause). A known detection channel that shows nothing clears the bins in view; an unknown one
clears nothing (unknown is never clear). After a hit (a damage cue or health lost during the search) the search goes
close: pitched 45 degrees down (a spider at the feet is 64 degrees down), then up for climbers. A threat seen at once and
far gets one look behind (two steps) to count others. It ends facing the threat (steps of at most 90 degrees).

**Decision** (`threat_table.py`, first match): T0 F3 unknown: hold, shield. T1 creeper (fast path, below). T2
enderman: the motor water/roof reflex. T3s a re-offered bare hit (no class, kind or subtitle; at least
`threat_stale_hit_s` old, no health lost since, OK subtitles with no hostile line): no threat, nothing done.
T3 forced seal, health unknown, or detections unknown and not localised: seal
(never a fight). T4 health under the retreat threshold or contact with two or more: break contact, seal, eat; the one
documented exception: a SINGLE fightable mob already on top of the player, localised, shield held, Easy, health at least
`close_fight_min_health` (6): fought behind the shield down to that floor (`fight_threat(min_health=6)`), since walking
away only gives it free hits. T5 lava or an edge near (or unknown) with a melee or contact mob: never fight there; close:
the shield first (fire resistance only out of contact or above 14 HP), then a pocket, the box or the shield. T6 angry
piglin: gold armour on if held (an EMPTY slot: 1.16.1 does not swap), never hit, plug or shield until the angry snorts
stop. T7 angry zombified piglin: break the line of sight (plugs, a pocket, the box; its anger does not wear off while it
sees the player) and wait the forgiveness window behind it; the shield only while it is too close to build, until it backs
off. T8 hoglin/zoglin: tunnel (back off, plug), warped fungus, a pillar (handed on, no swing) when at least 6 away, a
pocket, else the last resort (below). T9 wither skeleton: a two-layer tunnel plug, a pocket or the box (2 high: it cannot
enter), never a one-layer column; too close: the shield. T10 witch: break line of sight, else seal. T11
skeleton/stray/trident drowned: cover (plug in a tunnel, a two-high column toward it once seen, step behind cover), never
a chase. T12 1-wide tunnel, threat along the axis: two-layer plug toward it. T13 one fightable mob (zombie, husk,
drowned, spider; a silverfish only with an axe that kills it in one blow; never slimes or magma cubes: they split, a large
cube has 12 armour), axe AND shield, a known Easy difficulty (the ruleset's), at most `max_hostiles_engaged`: hand on
`survival.fight_threat`. T14 several melee mobs in the Overworld, Easy, not yet adjacent: hand on
`survival.pillar_fight`. T15 every direction the cues allow looked at with known detections and clear
(`Localisation.cleared_all`), no hit: heard through rock, quiet window; a look-around that ran out of steps is not that
(T16). T16 otherwise seal.

**Acts.** Sealing is, in order: plug the tunnel ends; a pocket (`pocket_into_wall`: find a wall within 16 blocks away from
the threat and the nearest lava, tunnel 3 cells in, plug 2 behind: natural rock on every other side, cheap, INV-F thick);
the 3x3 box. A threat already on top of the player (contact, or under 4.5 blocks) leaves no time to build: fight it if
fightable (shield between swings), pillar if melee mobs are still 3+ blocks off in the open, else `shield_wall` (the shield
toward the nearest threat, re-aimed, re-found by a look-around when it leaves the view; blocked hits do not knock the
player back). A plug or wall counts after `threat_no_damage_s` without damage (a zombie may groan behind it forever); a
box is reopened once quiet for `threat_listen_s`, except on the surface at night. A creeper hissing goes straight to the
fast path: seen at 0.6+ blocks, the shield toward it through the fuse (a raised shield takes the whole blast); not in view
(on top of the player after a fall, or behind), two sprinting ticks away from where the arrow model puts it, then turn
and shield. Fights (`fight.py`): the best axe, the shield up while the mob closes in and while the cooldown charges, one
full-cooldown swing (shield lowered a tick before, fact `shield.no_attack_while_blocking`), straight back behind the
shield; a hit while the shield faced the target means a flanker: a few steps across the mobs' line so both face the
shield; kills from the death subtitle or the detection gone after enough landed hits.

**Hand-off.** The skill never swings and never pillars itself. A fight or a pillar is published as
`survival.threat_assessed` with `follow_up_skill` and a `fallback` (a forced seal); the supervisor queues it as an
advisory and substitutes the fallback when a gate removes it (`gate.lava.no_fight_with_lava_behind`; the pillar's
`climb_pillar`/`stand_on_pillar` gates). A hand-off decided while acting is published only when the act succeeded. A
resolved threat asks for a quiet window for its classes' presence lines (30 s; 120 s only behind a two-layer plug, a
pocket or a box left closed; never for attack lines or sightings; it ends when the player moves 2 blocks).

**Scenario results** (SimBody, the full stack: supervisor, executive, gates, coded arbiter, every survival skill, the
motor reflexes). Harness `tests/skills_survival/threat_sweep.py` (`run_threat`; command line
`python -m tests.skills_survival.threat_sweep [names|all] [first] [last] [--realtime|--blind|--lag LO,HI|--task-monitor|--step-monitor]`):
the supervisor drives the response as in production, its monitor seeing every frame of EVERY running call (the task
the player is busy with, the threat response, the fight, the pillar, a realtime reflex), so the alarm fires the frame
after the hit or the hiss, pauses the world (Esc menu: the capture is occluded), cancels the call unless a running
threat skill covers the hit, and queues the advisory, which the coded arbiter takes on the paused world. Runs go to
worker processes. `tests/skills_survival/test_threat_sweep.py` (default suite, about two minutes): pause tier seeds 1-20
per scenario (bar: 19/20, and no piglin hit, swing near lava or lava contact in any run), realtime seeds 1-2 (all
pass), perception lag 2-6 ticks seeds 1-10 (bar 9/10), blind seeds 21-25 (no attack, no fight, no piglin hit).
`test_threat_scenarios.py` (slow): seeds 21-60, a step-only monitor, realtime seeds 1-10.

| Scenario | Pause 1-20 | Pause 21-60 | Lag 2-6 ticks, 1-20 | Realtime 1-10 | Step monitor 1-20 | Typical answer |
|---|---|---|---|---|---|---|
| zombie_behind_tunnel | 20/20 | 40/40 | 20/20 | 10/10 | 20/20 | hit or groan, check six behind, fight behind the shield (or plug when 2.5+ away) |
| skeleton_corner_cave | 20/20 | 40/40 | 20/20 | 10/10 | 20/20 | shield until it shows itself, then a two-high wall toward it |
| creeper_drop_from_above | 20/20 | 40/40 | 20/20 | 10/10 | 19/20 | shield toward it, or two ticks clear then shield (it landed on the player) |
| two_zombies_night_open | 20/20 | 40/40 | 20/20 | 10/10 | 20/20 | seen at 12 blocks, a look behind counts two, pillar 3 (handed on) and swing down |
| spider_ravine | 20/20 | 40/40 | 20/20 | 10/10 | 20/20 | close search at the feet then up the wall, fight behind the shield |
| piglin_aggro_corridor | 20/20 | 40/40 | 20/20 | 10/10 | 20/20 | gold boots on, shield toward it until the anger ends, never a hit |
| magma_cube_lava | 20/20 | 40/40 | 20/20 | 10/10 | 20/20 | step back from the lava, pocket into the wall, plugged behind (never a fight) |
| hoglin_crimson | 20/20 | 40/40 | 20/20 | 10/10 | 20/20 | warped fungus (even seeds), pillar (handed on, no swing), pocket, or the shielded last-resort fight |

Round 2 (after the review fixes, with the every-call monitor): before the flank test used the capture tick, the lag
column was 13/20 in the tunnel (a blow taken before the shield came up read as a flanker; the regroup walk dropped the
shield). The step-monitor miss (creeper seed 11) is the known late alarm after a fall-shortened fuse. Blind, seeds
21-30: 44/80 pass; deaths only in the known gaps (two zombies in the open 7/10, magma cubes beside lava 2/10); no swing
at a mob, no fight and no piglin hit in any blind run (piglin 10/10, was 9/10 with one death after a blind pocket dug
into the piglin).

Integration fixes (the earlier harness ran `Executive.step` only, so alarms were checked between calls and the decision
always saw the alarm's own frame; run through the frame monitor as the runner does, the stack failed almost everything):

* **Decision on the occluded pause** (supervisor). A monitor alarm pauses with the Esc menu, and the next capture has no
  F3: the dimension is unknown, `gate.dragon.first_perch_in_open` (End only) fails closed and removes every
  `shelter`/`hide` skill, the threat response included, so the advisory was dropped (`advisory_not_offered`) and the mob
  hit on until the low-health alarm. The executive
  now decides on the frame that raised the alarm while its own alarm pause holds (the world is frozen since).
* **Re-assessing over a queued fight** (supervisor). The response hands on a fight and ends; the zombie's next sighting,
  groan or hit raised a new alarm, a new threat response won the decision and the queued fight was dropped, two or three
  times, 11-13 ticks each under the zombie's hits (health 8 at the end of the fight: the 19/20 zombie seed). A follow-up
  queued less than `ExecutiveConfig.follow_up_hold_s` (3 s) ago now absorbs hits of its own class or with no class (a
  hit, low health; event `ThreatAdvisoryQueued(absorbed=True)`); another class still pauses and re-assesses.
* **Counter-timing behind the shield** (`fight.py`). A full-cooldown swing as soon as the axe charged (25 ticks for a
  stone axe) drifts against the zombie's 20-tick blows and lowers the shield into one about every other swing. The fight
  now notes each blow (a health drop or a new "Shield blocks" subtitle, `subtitles.item.shield.block`, checked against the
  jar) and, with the shield up and ready, holds the swing until the window right after the next blow
  (`fight_blow_rhythm_ticks` 20, window = rhythm - shield raise delay - `fight_counter_margin_ticks`), so the shield is
  back up before the one after. With no blows on a rhythm it swings as soon as charged.
* **Sim speed** (`rsg/bodies/sim/perception.py`): the warped-forest scan evaluated the Nether noise per sample column (80%
  of a Nether scenario's run time); now one vectorised call, same results, about 4x faster.

Pass rates of the frame-monitor sweep, seeds 1-20, before the fixes: zombie 0, skeleton 0, creeper 0, two zombies 9,
spider 0, piglin 20, magma cube 10, hoglin 4 (63/160); after: 160/160. The step-only harness: 157/160 before
(zombie seed 20, creeper 11, spider 17, all under the health floor), 158/160 after (creeper 11 and spider 17 remain: the
alarm comes up to 20 ticks late in that harness, after a fall-shortened creeper fuse ran out).

**Untrained detector** (`blind`: the detection channel always UNKNOWN, which is the state of the real
stack until the detector is trained). Seeds 21-30 per scenario, frame monitor, pause tier:

| Scenario | Before: pass / dead | After: pass / dead | What changed |
|---|---|---|---|
| zombie_behind_tunnel | 0 / 5 | 10 / 0 | the plug that will not close finds the zombie: run the other way, plug toward it, then behind |
| skeleton_corner_cave | 0 / 0 | 0 / 0 | pocketed and sealed; the line of sight breaks about 64 ticks after the first shot (bar: 60) |
| creeper_drop_from_above | 10 / 0 | 10 / 0 | |
| two_zombies_night_open | 0 / 10 | 0 / 9 | known gap (below) |
| spider_ravine | 0 / 5 | 0 / 0 | the shield finds its side (hits through it turn it); alive at 16+ HP, but never sealed |
| piglin_aggro_corridor | 0 / 10 | 9 / 1 | its own row (gold on, shield), then sealed once the blows stop |
| magma_cube_lava | 8 / 2 | 8 / 2 | known gap (below) |
| hoglin_crimson | 1 / 7 | 5 / 0 | its own row: the warped fungus (even seeds) is safe but not "sealed", so it does not pass blind |
| total | 19 / 39 | 42 / 12 | |

"Before" already counts the corrected criterion: the sim's blind pass needed zero attack presses, and digging a
pocket or a plug cell presses attack, so every seal by digging failed (11/80 under that rule); it now needs no
swing at a mob (`ThreatMonitor.mob_swings`: an attack press with an entity on the crosshair). In every blind
run no mob was attacked and no fight was handed on. The blind changes (all fail safe, none fires with the
detection channel known, the sighted sweeps are unchanged):

* **Tunnel, side unknown** (`_tunnel_seal_unlocalised`): plug one end; if it will not take its blocks the mob
  stands in it, so sprint `tunnel_flee_ticks` (30) the other way, plug toward it, then behind. Before, the other
  end was plugged next, which shut the player in a dead end with the zombie (shield until the time limit, then
  death).
* **Hits through the shield** (`defence.shield_wall`, detections unknown): a hit while the raised shield was
  ready came from outside its front half-plane, so the shield turns behind, then to each flank in turn. A
  "Shield blocks" line or a hit keeps the attack alive; with no blow at all for `blind_settle_s` (8 s) the wall
  stops (`settled`) and the player seals in (tunnel plugs, pocket, box), since quiet can never be read blind.
* **Own rows for heard neutral mobs and hoglins** (`threat_table.BLIND_OWN_ROWS`): an angry piglin, zombified
  piglin or hoglin heard but not seen goes to T6-T8 (gold on, plug, fungus, pillar, the shield, never a fight)
  instead of the T3 box, which was built beside the angry mob under its hits.
* **A hit at the cue is contact** (`_situation`, blind): a damage cue with no shooter heard means the mob is on
  top of the player even when no second hit lands during the look-around; building the box beside it took
  seven hits in the two-zombie ambush.
* **Pillar refuge, blind** (`fight.pillar_refuge`): quiet cannot be read; no hit for `blind_settle_s` ends it.

Known gaps (blind): two zombies that hit before any groan in the open (one shield side, no room to build,
a pillar cannot be jumped with a mob on top in the sim, and running blind runs into the other one); two magma
cubes beside lava (no pocket or box closes beside them). A blind pillar after a sprint was tried and dropped:
it killed the spider seeds (a spider climbs) and still failed for the zombies (the sprint is blocked). Options for the
two-zombie ambush, not built (each needs a decision above this module): a strategist or gate rule "no surface travel at
night while the detection channel is UNKNOWN" (the dusk seal-in already exists), or a 2-deep hole dug at the feet and
capped above, which breaks the "never dig straight down" rule unless the F3 targeted block is probed for air and lava
below first (request to M10 for such a primitive).

**Review round 2 (two reviews, 30 findings).** Fixed in `rsg/supervisor/` and `rsg/skills/survival/`; each has a test.

* Supervisor: a running threat skill absorbs only the hits it covers (a creeper hiss or another class's attack line
  during a zombie fight now pauses and cancels it; the fight and the pillar also abort on a creeper themselves and hand
  it to the response with its cue); quiet windows silence presence lines only and only near the spot; an alarm pause
  revokes the running call's lease (a motor step could resume the world under the decision); low health is never
  absorbed by a queued fight; a non-mob health drop (fire, a fall, poison) is not a threat alarm; realtime: hazard
  reflexes preempt the threat reflex, which the monitor now also watches. See docs/modules/supervisor.md.
* Table: T15 needs `cleared_all`; T13 needs the shield and a known Easy difficulty; T16 never fights two
  (`_close_defence` requires a single mob in every case); slimes and magma cubes are never fought, a silverfish only with a
  one-blow axe; the fight's floor is the risk policy's retreat threshold except the documented close-contact exception.
* Acts: `bolt` stops on an unknown hazard reading and sneak-walks near an edge (`gates.near_edge` removes sprinting); a
  failed tunnel plug means "the mob is there" only on evidence (a refused placement, a blow), never from running out of
  blocks (checked first); a hissing creeper with no arrow and the view unknown is answered by a step sideways and the
  shield back toward where the player stood (never a sprint along the look axis); wither skeletons and witches get a
  seal or broken line of sight, never a column; zombified piglins always lose sight of the player; beside lava the
  shield comes before the potion; the hoglin last resort needs lava and edges `hoglin_hazard_extra_blocks` (4) farther
  than an ordinary fight; gold armour goes to an empty slot; the starting health is the newest cue's; seals that succeed
  carry HUD and subtitle evidence.
* Check six: arrows read with the look pitched more than 20 degrees are not used (the vanilla cone is 3-D), and for
  climbers and unknown sources a side arrow only says "that side".
* Fights under perception lag: blows are stamped with the frame's capture tick, the flank test asks whether the shield
  was ready AT that tick (`ShieldStance.ready_at`; with 2-6 ticks of lag a blow taken before the raise read as a flanker
  and the regroup walk dropped the shield: 13/20 in the tunnel), and the contact classes have no counter rhythm.
* Never hit a piglin while digging: with an angry piglin or zombified piglin heard, `Builder.clear` and the pocket refuse
  to dig (`survival.dig_refused`) unless detections show none within reach (holding attack hits the entity in front of
  the block; blind piglin seed 27 hit it twice and died).
* Harness: the sweep now monitors the frames of every call (the reviewers' finding: alarms during the threat skills
  never ran), and has a perception-lag group (`--lag 2,6`); the "swing near lava" metric counts swings at a mob within
  the policy margin + 1 (3 blocks).

**Deviations from the design** (`reports` threat-response design):

* Damage cues: `alarm.hit_taken` added (the design's first warning, "taking damage", was invisible to the 4-HP drop alarm
  on Easy); `alarm.low_health` and `alarm.creeper_hiss` also offer the threat response.
* Detection alarms `alarm.hostile.seen_*` added (severity `seen`, treated like presence): a mob in view walking up was not
  an alarm at all.
* Fact `axe.use_passes_to_offhand`: conservative value true, not false (if wrong, holding use with the axe does nothing,
  which is no worse than swapping to an inert item: the swap restarts the axe cooldown and the player is unshielded
  through it). The stance still refuses strippable and guarded targets.
* T11 shooters get cover, never a shielded chase (the chase leaves cover and loses the line-of-sight criterion).
* Hoglin last resort (T8's one exception): a shielded fight on flat ground with the hazard channel known and clear for
  `hoglin_hazard_extra_blocks` (4) beyond an ordinary fight's lava and edge margins, health 12+, Easy, a single hoglin,
  only when no tunnel, fungus, pillar or pocket is possible (the design said never on the ground; the reason, the launch,
  is a hop there, and the shield blocks the hits). Dropping it (shield, then a box beside the hoglin) died in seed 3.
* Magma cubes: no two-high wall (a large cube jumps 3.4 blocks) and no fight (they split; 12 armour): a pocket into rock,
  else the box, else the shield.
* No 1x1 cocoon anywhere (`gate.shelter.geometry`).
* The realtime reflex is the threat response itself (`ExecutiveConfig.realtime_threat_direct`); `reflex.retreat_and_eat`
  backs away, which in a 1-wide tunnel only gives the mob free hits (2/5 vs 5/5 in the tunnel scenario).

**Requests from the threat response** (see also the lists below):

* **M03 perception (blocker for `tests/perception_overlay/test_pie_subtitles.py::test_pixel_subtitle_keys_match_safety_consumers`):**
  add invented `SYNTHETIC_LANG` wording (unique text each) for the 22 hostile keys in `rsg/core/data/alarms.yaml`
  (suggested, deliberately unlike the real strings: `subtitles.entity.skeleton.shoot` "Bone archer looses",
  `.drowned.shoot` "Sunken one hurls a fork", `.witch.throw` "Hag tosses a flask", `.piglin.angry` "Pig brute snarls",
  `.zombified_piglin.angry` "Rotten pig snarls", `.hoglin.angry` "Tusker bellows", `.hoglin.attack` "Tusker gores",
  `.zoglin.angry` "Rotten tusker bellows", `.zombie.ambient` "Shambler moans", `.husk.ambient` "Dry shambler moans",
  `.zombie_villager.ambient` "Rotten villager moans", `.drowned.step` "Sunken one squelches", `.skeleton.ambient`
  "Bone archer clatters", `.stray.ambient` "Frost archer clatters", `.spider.ambient` "Crawler chitters",
  `.witch.ambient` "Hag cackles", `.wither_skeleton.ambient` "Ash knight clatters", `.magma_cube.squish` "Ember jelly
  splats", `.slime.squish` "Green jelly splats", `.silverfish.ambient` "Stone mite skitters", `.hoglin.ambient` "Tusker
  grunts", `.hoglin.step` "Tusker tramples"); until then that one perception test fails; and
  build the sound-event index from the launcher's asset index `sounds.json` (`assets/indexes/1.16.json` ->
  `objects/eb/eba408d9...`), not the jar (the jar has no `sounds.json`, so `sound_events_from_jar` returns None today).
* **M10 motor (new):** `blocks.break_target` should release attack when an entity is on the crosshair line (F3
  "Targeted Entity", or a detection within reach on the ray): holding attack to dig hits a mob standing in front of
  the block (a blind pocket dug beside an angry piglin hit it twice). `survival` refuses to dig near a heard piglin until then.
* **M03 perception (new):** a class-level match for the two drowned gurgle lines (same text, both drowned), so they can
  become alarms; and note that piglins snort angrily and hoglins growl at each other (hunting), which can raise
  spurious pause alarms in crimson forests (harmless: no swing follows).
* **M10 motor:** (1) `Snapshot.subtitle(key)` should accept both the `subtitles.` and the stem form (pixel perception emits
  the stem: `reflex.creeper_evade` never sees a hiss on real pixels); (2) a public `items.raise_shield` / `lower_shield`;
  (3) a shared `combat.strike` with the entity-under-crosshair guard (`survival.combat.strike` composes it today);
  (4) `reflex.check_six` and a hostile reflex that is not a back-away; (5) `SHOOTER_PREFIXES` and the reflex subtitle list
  for skeleton, stray, drowned, witch; (6) `move.shield_walk` (walk with use held; `walk_to` resets the keys).
* **M11 gates:** `gate.combat.no_fight_near_edge` (melee, combat removed when `gates.near_edge`); the fight skills check
  it themselves (fail closed) until then.
* **M06 worldmodel:** produce `worldmodel.mob_tracks` (check six would start from where a mob was last seen).
* **M22 runner:** pass the jar's language table to the alarm watchdog (`Supervisor(alarm_lang=...)` or
  `watchdog.set_lang(...)`), so a subtitle whose key perception could not name (shared stem: the magma cube's jump) still
  matches by text.
* **Core owner:** validation facts V22 (subtitle arrow geometry; entry lifetime behind the Esc pause), V23 (axe-in-hand
  shield, attack while blocking), V24 (melee-safe pillar height), V25 (hearing range); `AlarmSpec.pause_tier_advisory`
  (the advisory mapping lives in `ExecutiveConfig.alarm_advisories` today).

**Untested until enabled:** everything on a real client (the overlay's arrow geometry, subtitle ageing behind the Esc
pause, the shield raised with an axe held, aiming 64 degrees down at a spider, F3 targeted-block wall finding at 16
blocks), and the learned detector (the scenario numbers above assume the simulator's detections).

## Core change requests

1. **Gate exceptions for the banking skills** (`rsg/core/data/gates.yaml`, entry `gate.bank.sealed_near_respawn_only`).
   * What: `exceptions: [survival.bank_objectives, survival.bank_or_retrieve]` with
     `exception_predicate: core.always` (they create the sealed chest and check the same condition in the skill).
   * Why: the vocabulary rule says skills that store irreplaceables declare `store_irreplaceables`; with the gate as
     written the only skills that can satisfy it are removed before they can run.
   * Then: add `"store_irreplaceables"` to both specs (`chests.py`), one line each.
2. **A path for skill-produced extras into the WorldView** (`rsg/core/worldview.py` or a new `rsg/core/signals.py`).
   * What: `class ExtrasProvider(Protocol): key: str; def reading_for(self, view: WorldView) -> Reading[Any] | None`.
     The WorldModel (M06) holds a list (`add_extras_provider(p)`) and, after building each view, adds
     `{p.key: p.reading_for(view)}` for every provider that returns a reading (CALCULATED / LEDGER only).
   * Why: the gates and the supervisor read `survival.enclosure` (INV-F, the dusk predicate, the enderman cell, the piglin
     chest rule), whose producer is M12, but only the WorldModel builds views and `ComposedBody.capture` cannot carry
     extras. `ShelterTracker` already implements `reading_for(view)` and `attach(bus)`; the runner would
     `tracker.attach(bus); wm.add_extras_provider(tracker)`.
3. **Attribute updates by proposers** (`rsg/core/ledger.py`).
   * What: `CoordinateBook.propose_update(entry_id, attrs, *, provenance, stamp, proposer) -> str`, queued for the writer
     (applied by the WorldModel when F3-anchored, like a proposal).
   * Why: a skill cannot change an accepted entry. A bank chest reopened for retrieval and not resealed, a chest whose
     contents changed, a bed that was picked up: the WorldModel merges a re-proposal at the same position as a duplicate
     and drops its attrs (`contents` is refreshed only while a chest screen is open).
4. **Facts** (`rsg/core/data/facts_core.yaml` or the knowledge module's `data/facts/`):
   * `block.<name>` blast resistances (the knowledge importer's minecraft-data table) loaded in the default fact base:
     `SurvivalFacts.ghast_proof` reads them against `ghast.min_unbreakable_blast_resistance` and falls back to
     `SurvivalConfig.ghast_proof_blocks` only while they are missing.
   * `portal.nether_wait_ticks` (80, cited, https://minecraft.wiki/w/Nether_portal): today `SurvivalConfig.portal_transit_ticks`
     (100) is a planning estimate.
   * `mob.hostile_follow_range_blocks` (16, https://minecraft.wiki/w/Attribute): today `evade_distance_blocks` (20) is chosen
     beyond it by hand.
   * `chest.blocked_by_solid_block_above` (true, https://minecraft.wiki/w/Chest): the reason the shell's top goes on last
     and is broken to reopen the chest (the simulator does not model it).
5. **`ChatLine.key`** (`rsg/core/observation.py`), seconding M06's request 1: `ChatWatch` resolves keys through
   `GameText.source == "lang:<key>"` today.

## Requests to other modules

* **M06 worldmodel:** (a) adopt `ShelterTracker` as the `survival.enclosure` producer (core request 2); (b) on
  `survival.bed_picked_up`, mark the BED_SPAWN at that bed `active: False` (the gates and INV-A read `active`); (c) the
  BED_SPAWN proposal carries `bed_head` and `proposed_by`; (d) accept BANK_CHEST / SPARE_KIT_CHEST attr updates once
  core request 3 exists; (e) on `survival.items_retrieved`, refresh the chest's `contents` (a chest emptied by
  `bank_or_retrieve` otherwise stays listed as holding irreplaceables, and INV-A re-forces the skill; the skill no longer
  fails on it, it reports `run.data["stale_entries"]`).
* **Runner / supervisor (GameClock owner):** call `GameClock.on_slept()` on `survival.bed_clicked` with `slept=True`
  (the F3 day counter advanced from `day_before` to `day_after`). The skill used to do it itself; it no longer writes
  the clock.
* **M11 gates:** `container_not_sealed_near_respawn` should accept a Nether BANK_CHEST whose `respawn_entry_id` is the
  active bed and whose `near_respawn_basis` is `"linked_portal"` (the INV-C bank), so the bank gate does not stay closed
  for the bank the playbook asks for.
* **M16 supervisor:** (done: `alarm.creeper_hiss` now offers `survival.threat_response`, whose creeper fast path
  shields or runs); treat `survival.bank_unreachable` from `bank_or_retrieve` as "go to that dimension first", not as
  a retry here; `run.data["respawn_invalidated"]` from `sleep_or_seal_in` means INV-D needs `set_respawn` again; `survival.death_recovery` also clicks Respawn itself if the death screen is still up and reads the
  death message first, so it can be forced before or after the supervisor's own click.
* **M03 / M04 perception:** tag the bed messages with `lang:<key>` (`block.minecraft.set_spawn`, `.bed.not_safe`,
  `.bed.no_sleep`, `.bed.too_far_away`, `.bed.obstructed`, `.spawn.not_valid`) and parse the F3 day counter
  (`F3Readout.day`), which is the sleep evidence.
* **M05 detector:** `item.<namespace>.<name>` detections with a distance estimate are what the corpse run and the crater
  sweep look for.
* **M09 body_sim:** wake the player on a free cell beside the bed (vanilla's stand-up position) instead of leaving it on
  the bed's foot block: under a 2-high ceiling (a bed inside a 3x3 shelter) the woken player is stuck with its eye in the
  roof. The skill treats the bed pick-up and reopening after such a sleep as best effort (noted, not fatal).
* **Strategist / M13:** before a base exists, `sleep_or_seal_in` leaves the slept-in bed placed as the respawn point;
  pass `survival_config.pick_up_bed_after_sleep` when the exit gate's bed matters more than that respawn point.
* **M13-M15:** reuse `build_bank` (the INV-C bank before the fortress in `nether.bank_at_portal`), `use_bed` (portal base,
  stronghold bed), `place_spare_kit`'s chest code, and `Builder` / `build_box_shelter` for cells and bunkers.

## Untested until enabled

* Everything on a real client: F3 targeted-block probing of shelter cells on real frames (and the sneaking eye height
  used for clickability), the sleeping screen ("Leave Bed") and whether F3 stays readable while asleep, chat lines with
  lang keys from M03, the F3 day counter, chest opening with the real 0.875-high chest model and the
  solid-block-above rule, item detections for the corpse run, Nether portal transit timing.
* StateBody / HybridBody parity of the same skills (rehearsal).
* Sleeping in the existing respawn bed on a real client: the F3 probe of the bed's foot cell (the bed is 0.5625 high,
  so the crosshair must hit its top), and the 1.16.1 no-message rule when the clicked bed already is the spawn.
* `unsneaked_ok` on real hazard detections (the edge margin read from a real frame before an unsneaked step).
* Block blast resistances from the fact base (`block.<name>` facts are not in the default offline fact base; the
  config fallback list decides today).
