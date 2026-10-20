# RSG-2 overnight run (2026-10-19): analysis and lessons

**The run**
- Segment `FULL_rsg_lives`, attempt `../live/attempts/i1/FULL_rsg_lives/20261019-015613-direct2-i1`.
- World RSG-2: a fresh seed, vanilla rules on Easy.
- Pilot: GPT-6-Astra (`pure-astra-lockstep`), the first full run in lockstep game time.

**What was analysed offline, with no game running**
- `decisions.md`, `commander.jsonl` (1817 actions, advisories, tree events), `events.jsonl`, `model_calls.jsonl`, and
  `oracle.jsonl` (the true pose and health about once a second).
- The saved world, read from its region files (`rsg/live/world_files.py`).

## Timeline (game time, wall time)

| # | Event | IGT | Wall |
|---|---|---|---|
| 38 / 47 | wooden / stone pickaxe | 1.8 / 2.1 min | 0.3 / 0.4 h |
| 53 | first iron ore | 2.6 min | 0.5 h |
| 115 / 154 | 5 iron ingots / water bucket | 3.8 / 4.2 min | 1.0 / 1.2 h |
| 185 | wool ×3 and mutton (bed and food for the kit gate) | 4.9 min | 1.4 h |
| 493 | slept in its bed; the night skip worked in lockstep | 10.6 min | 3.5 h |
| 714 | blind staircase into lava; **died**, lost everything | 16.6 min | 4.9 h |
| 883 / 1193 | stone tools again / flint | 19.3 / 23.2 min | 5.7 / 7.4 h |
| 1337 | last decision. At 10:15 an `operator_focus` input fault paused the run, and it sat frozen ~12 h | 26.0 min | 8.3 h |

- **The start was fast.** Iron and a water bucket by 4.2 min IGT is competitive with human early-game pace.
- **Then 12.4 min IGT with no new tools.** First food and the bed, for the kit gate; then a search for more iron and
  gravel; then the death.

## 1. DROP AHEAD false alarms (the user's question)

The forward look-ahead stopped **143 of 342 forward moves of 10+ ticks (42%)**. On the same harness without lockstep
the rate was 11% and 21% (the two 10-18 Astra runs).

Every stop was re-checked offline: the true pose came from the oracle at the action's game tick, the true terrain from
the region files, and the probe's own rule was replayed with exact rays.

| Verdict | Stops | What it means |
|---|---|---|
| The path was walkable, and the replayed rule walks on | **111 (78%)** | the live reads were wrong |
| The rule itself stops on safe ground | 20 (14%) | a geometry or rule problem |
| A real drop, or water | 12 (8%) | correct stops |

### Cause 1: in lockstep, F3's targeted block lags turns (about 78%)
- **The mechanism.** The game computes F3's *Targeted Block* with `Entity.rayTrace(20.0, tickDelta=0, false)`
  (`DebugHud`, from the 1.16.1 bytecode). With tickDelta 0, `getPitch`/`getYaw` return `prevPitch`/`prevYaw`, which are
  updated only when a tick runs.
- **Why lockstep triggers it.** The world is frozen, so a turn changes F3's *Facing* line at once but its *Targeted
  Block* only after the next tick.
- **How the harness lost the tick.** The probe used to wait 1 + 2 ticks around each look-ahead turn. The 10-18 lockstep
  change (`3c979ed`) dropped those waits to make turns free. So in lockstep each probe look reads the block hit at the
  **old** angle and tests it against the **new** pitch. It looks like a side face, the ground "ends", and the move
  stops: "the ground falls away right in front of you".
- **Reach.** Any read of F3's target after a frozen turn has the same lag. That includes `mine_target` checks and the
  model's own "F3 confirms ..." statements after a look.

### Cause 2: the probe ran crouched, with standing geometry (part of the rest)
- In 29 of the 143 stops the oracle shows the player crouched while the probe ran. The probe runs only when the harness
  believes the player is standing.
- The geometry assumes a 1.62 eye; crouched it is 1.27. The motor already knows the held-sneak eye height
  (`facts.eye_height_for(sneak_held)`), but the probe uses the constant.

### Cause 3: smaller issues
- Probing in mid-air: a move started during a jump; 4 cases had `on_ground` false.
- A side face at or below foot level read as "the ground ends", where the ray had crossed a 1-2 block dip and hit its
  far wall.
- A wall reported as a drop.

### The model's workaround
- It learned that crouched moves, sideways moves and moves under 10 ticks skip the probe.
- 288 of its moves were sideways, with a `look_at` before and after. That is why `look_at` is a third of all actions
  (646).
- It also toggled sneak 129 times.
- The workaround also switched the safety check off.

## 2. The death (#714, IGT 16.6 min)

**What led to the dig: coded scaffolding, not the model alone**
- The objective tree had split `iron_ore` into `strip_mine → staircase_to_y50`.
- `rsg/core/data/phases.yaml` has the deadline `ow.iron_deadline`: "No iron in hand by IGT minute 8: stop looking for
  caves and staircase to Y 40-50".
- 21 s before the dig, a stall advisory said "no ledger progress for 362 s" (`core.route_change`).
- The model wrote "act on the stall warning by switching to a bounded underground survey" and ran `stairs dy=-12`.

**The miss**
- 11 s (wall) before the damage, perception raised `alarm.lava_in_view: lava at 0.6 blocks`.
- `stairs` does not listen to alarms. It stops on its own lava check (the F3 target and fluid in front) or on damage.
  It stopped on damage (20 → 16), 11 blocks down.

**The escape failed in three ways, with unlimited thinking time (the world is frozen while the model thinks)**
1. The water was poured at a wall (`px:1000/610`), not at the feet.
2. `move keys=back,jump` is relative to facing. After aiming the water, "back" pointed deeper into the lava, not up the
   steps.
3. `pillar` while standing in lava placed nothing (13 → 4 → dead).

**The cost**
- Iron, the bucket, food, the bed and the tools were lost.
- 9.4 min IGT and 3.4 h wall later, it had only stone tools, a furnace and 1 flint again.
- Without the bed, the next night cost 24 HP to zombies in 2.5 min IGT (four episodes, 23.0 to 25.4 min).

## 3. The gate shapes the play (it explains the "odd" behaviour)

The `overworld_kit` exit gate (`phases.yaml`) asks for:
- bucket, flint and steel, iron pickaxe, shield, stone axe;
- a boat, a bed;
- **64 cobblestone and 245 food points**.

The objective tree and the advisories derive from it, so:
- **Sheep:** killed for 3 wool (the bed) and mutton.
- **Pigs, cows and chickens; 12 cooked mutton:** the food points. Food never fell below 16 during the run.
- **Staircases:** the iron deadline's fallback.

## 4. Other notable things

- **Lockstep works.** IGT per action was 0.87 s, against ~6 s on 10-18; the night skip with a bed works.
  - Six step errors: three "client absent or stalled", three "no presented frame". All were retried without harm.
- **Advisories are ignored.** The supervisor offered 45 forced actions (threat response at low health, sleep or seal
  in at dusk), and the model declined all 45. It slept in a bed later on its own.
- **Harness friction.** The bed placement was refused twice by the motor's unreadable-slot check; 34 input batches
  were aborted ("focus lost while keys were held").
- **Perception mix-up.** A wolf was chased as a sheep (chapter 32).
- **The run froze silently.** A focus fault at 10:15 paused it, and it sat frozen for ~12 h with no alert.
- **Model:** 1346 calls, median 14.5 s, p90 21 s, ~95k input tokens per call (mostly cached); no Claude usage.
- **The memory map** (`spatial_memory` on) did not stop a 10-minute search over the same ground. The coded frontier
  search (`search_policy`, toy-world tested) is still off.

## 5. Lessons and the general fixes they point to

| Lesson | General fix (no situational rules) |
|---|---|
| Reads after a frozen turn are stale | In lockstep, any read that depends on the crosshair ray waits for one tick after a camera turn: extend `MotorContext._lockstep_read_tick` from "keys held" to "keys held or camera turned since the last tick" |
| Geometry assumed standing | Look-ahead geometry uses the body's actual eye height; no probe while airborne (land first) |
| Actions ignore raised hazard alarms | Every body action takes the perception hazard alarms (lava in view within its margin) as abort conditions, as it does damage |
| Escapes need a known-safe path | A `retrace` action: walk back along the breadcrumb trail that `SpatialMemory` already keeps |
| Waiting out a night is 9+ calls | `wait_ticks` up to a full night, stopping on damage (it already does) or on a hostile alarm |
| A silent operator pause cost 12 h | An operator pause longer than N minutes notifies the user, or ends the attempt with its summary |
| The gate drives the route | The kit list is data. Changes (gold boots, iron armour, less food) go in `phases.yaml` and the plan, not in code |
