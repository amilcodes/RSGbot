# M10 motor: implementation notes

Owner paths: `rsg/motor/`, `tests/motor/`, this file. Depends on `rsg.core` and, lazily, on `rsg.knowledge.foods`
(food choice for `items.eat`). It never imports skills, the supervisor, the arbiter, the strategist, the runner or any
body (tests drive it on `rsg.bodies.sim`).

Tests: `.venv/bin/pytest tests/motor -q` (205 passed, about 65 s). `.venv/bin/pytest tests/core -q` stays green (117).

## What is here

| Path | Contents |
|---|---|
| `primitives/aim.py` | `look_to`, `look_at_point`, `aim_at_detection`, `align_on_eye`, `sweep` (+ read functions `entities_rendered`, `bastion_signal`, `pie_slice`) |
| `primitives/blocks.py` | `probe_cell` (`CellState`), `aim_at_block`, `break_target`, `place_on`, `lava_near`, the break/place refusals |
| `primitives/move.py` | `walk_to`, `center`, `staircase_down`, `staircase_up`, `pillar_up`, `sneak_bridge`, `tunnel`, `assess_hazards` |
| `primitives/items.py` | `select`, `use`, `throw`, `eat` |
| `primitives/gui.py` | `read_full_inventory`, `open_block`, `close_screen`, `craft`, `smelt`, `furnace_collect`, `chest_put`, `chest_take` |
| `primitives/settings.py` | `set_fov` |
| `primitives/__init__.py` | `Motor(ctx)`: the primitives grouped as `m.aim`, `m.look`, `m.blocks`, `m.move`, `m.items`, `m.gui`, `m.settings` |
| `skills.py` | 25 `motor.*` skills (typed params, gate tags, budgets, `safe_idle`), `register_motor_skills` |
| `reflexes/` | the 8 `reflex.*` skills of `alarms.yaml`, `ALARM_REFLEXES`, `reflex_for_alarm`, `register_reflexes` |
| `policy/` | Track B: action codec (`actions.py`), `VisuomotorPolicy` protocol, `VptPolicy` placeholder, `ScriptedPolicy`, `PolicySkill`, the action shield (`shield.py`) |
| `context.py` | `MotorContext` (per call: config, facts, risk policy, captures, held keys, pause ownership), `MotorConfig`, `MotorAbort`, `run_primitive` |
| `stepping.py` | `Stepper`: move-pause-check on `PauseController.step_then_pause` |
| `sense.py` | `Snapshot` (typed, confidence-floored accessors; evidence with the reading's own provenance), `FOV_EXTRA_KEY` |
| `result.py` | `MotorResult` and its Outcome mapping |
| `geometry.py` | faces, headings, footprint and underfoot/overhead cells, ray-box with entry face, aim points, sweep peak |
| `facts.py`, `data/motor_facts.yaml` | `MotorFacts` (run FactBase first, then the module table), slot layouts, recipe patterns, block lists |
| `reasons.py` | `motor.*`, `reflex.*`, `policy.*` reason codes |

## Public API

```python
from rsg.motor import Motor, register, MotorConfig, BlockFace, Face, Heading, entities_rendered

registry_names = register(skill_registry)                 # 25 motor.* + 8 reflex.* skills
register(skill_registry, policy=build_policy(settings))   # + motor.policy_run (Track B)

m = Motor(ctx)                                            # inside a skill: ctx is the SkillContext
r = await m.aim.look_to(Facing(-90.0, 10.0), tol_deg=0.5)
r = await m.aim.align_on_eye()                            # r.data: yaw (F3), bearing, error_deg, residual_deg, behaviour, thrown_from, throw_id
r = await m.look.sweep(entities_rendered, step_deg=5)     # r.data: samples, peak_yaw, peak_value (fov="alignment" checks the profile's alignment FOV)
r = await m.blocks.break_target(BlockPos(4, 63, -2), tool="minecraft:iron_pickaxe")   # or a BlockFace
r = await m.blocks.place_on(BlockFace(BlockPos(4, 62, -2), Face.UP), "minecraft:cobblestone")
r = await m.move.walk_to((120.5, -40.5), tol=0.3)
r = await m.move.staircase_down(40, "south")              # stops: opening_found / lava_exposed / unbreakable
r = await m.move.sneak_bridge("west", 40, "minecraft:cobblestone")   # r.data["reached"]: ground | wall | None
r = await m.move.tunnel("north", 30)                      # 2-wide trench; width=1, trench=False = plain 1x2
r = await m.items.eat(); r = await m.items.throw("minecraft:ender_eye")
r = await m.gui.read_full_inventory(); r = await m.gui.craft("minecraft:bucket", station=table_pos)
r = await m.gui.smelt("minecraft:iron_ore", 8, "minecraft:coal", 1)
r = await m.settings.set_fov(30)
outcome = r.to_outcome(ctx.call)                          # SUCCEEDED only with observational evidence
```

* Every primitive returns a `MotorResult` (`ok`, registered `reason`, `evidence`, `detail`, `data`, `deltas`,
  `partial`). `to_outcome` maps ok + non-derived evidence to SUCCEEDED, ok without it to UNVERIFIED, a partial
  failure with evidence to PARTIAL, `core.not_configured` to UNAVAILABLE, anything else to FAILED. The ledger deltas
  are proposals (Outcome.ledger_deltas); the WorldModel commits them on evidence.
* `NotConfigured`, `BodyLockLost`, `WorldPausedError`, `InputDenied` and cancellation propagate to `run_skill_call`.
* Skills that call primitives directly (M12-M15) construct `Motor(ctx)` once per call and combine results
  (`result.evidence`, `result.deltas`).
* Injected services read from `SkillContext.extras`: `"risk_policy"` (RiskPolicy in force; thresholds such as the
  edge margin, lava margin, voluntary drop, creeper retreat distance, confidence floor), `"motor_config"`
  (`MotorConfig`), `"latency"` (`LatencyMonitor`, Track B), `"frame_source"` (`FrameSource`, Track B pixels).

### Skill names and gate tags

`motor.look_to` (`look_at_enderman`), `motor.aim_at_detection`, `motor.align_on_eye`, `motor.sweep`
(`look_at_enderman`), `motor.break_block` (`lava_adjacent`), `motor.place_block`, `motor.walk_to`,
`motor.staircase_down` (`lava_adjacent`), `motor.staircase_up` (`lava_adjacent`, `jump_near_dragon`), `motor.pillar_up`
(`climb_pillar`, `stand_on_pillar`), `motor.sneak_bridge` (`leave_pillar_ring`), `motor.tunnel` (`lava_adjacent`),
`motor.tunnel_1x2` (`tunnel_1x2_plain`, `lava_adjacent`), `motor.select_item`, `motor.use_item`, `motor.eat`,
`motor.throw` (`pearl_throw`), `motor.read_full_inventory`, `motor.open_block` (`open_chest`), `motor.close_screen`,
`motor.craft`, `motor.smelt`, `motor.chest_put` (`open_chest`, `store_irreplaceables`), `motor.chest_take`
(`open_chest`), `motor.set_fov` (needs `can_pause`). Reflexes: `reflex.break_line_of_sight` carries `hide`,
`shelter`. `motor.policy_run` carries every vocabulary tag a shielded raw policy can still produce
(`rsg.motor.policy.shield.POLICY_ACTION_TAGS`, see Track B). All tags are in `rsg.gates.signals.GATE_TAG_VOCABULARY`
(tested against the real set); no `motor.*` or `reflex.*` skill is removed by an everywhere-always-active gate.

Things a primitive *refuses* need no tag, because no param of the skill can unlock them: breaking underfoot or
overhead, digging straight down, swords, beds outside the Overworld (held, or targeted by any right-click), respawn
anchors outside the Nether, flammable blocks near lava (or with the hazard channel unknown), lava buckets
(`place_on` / `use` without `allow_lava`; `PlaceBlockParams` rejects every `*_bucket`), pearls through `motor.use_item`
(only `motor.throw`, tagged `pearl_throw`, throws them), pearls in the End or an unknown dimension, pillars in the End,
bridging next to lava, aiming at endermen, jumping while walking in the End, leaving the End pillar ring outward
(`walk_to`, `tunnel`, staircases; `allow_outside_ring` for the arrival skill), digging into the Nether lava-sea
clearance. Callers that are gate exceptions pass
`allow_*` flags (for example `nether.bridge_chalice` uses `break_target(..., allow_guarded=True)` and declares
`break_gold_block` itself; `endgame.caged_crystal` uses `pillar_up(..., allow_in_end=True)`).

## How the primitives verify

| Primitive | Evidence |
|---|---|
| aim | F3 facing within tolerance; detection centred; eye residual (EYE_TRACK) |
| break | F3 stays readable while attack is held; after the targeted block changes, the cell probes EMPTY/FLUID from F3 (only that post-break reading is evidence) |
| place | F3 targeted block is the new cell with the expected id, and the hotbar count dropped by one |
| move | F3 position (and block for staircases/tunnels) after each step |
| items | HUD selected slot and stack; hotbar counts; HUD hunger rise |
| GUI | screen slot counts in the player and container sections before and after (an unreadable slot is re-read, never counted as 0); smelt cites the read taken after loading |
| set_fov | only `Observation.extras["perception.fov_detected"]`; otherwise UNVERIFIED |

Cell probing (`probe_cell`) looks through visible face centres: F3 targeting the cell means SOLID, a crosshair ray that
enters the cell before the targeted block (or reaches nothing) means EMPTY, a ray stopped by a nearer block means
OCCLUDED. The ray order is computed from the F3 facing and the eye position (feet + standing or sneaking eye height),
which makes the classification exact rather than distance-heuristic.

Move-pause-check (`Stepper`): `PauseController.step_then_pause` resumes, the action runs, the body is captured while
the world still runs (the Esc menu covers F3 until V20 is validated), then the controller pauses with reason
`AIM_CHECK`. The stepper resumes at the end (never after losing the lease).

Pause ownership: `MotorContext.own_pause` is set only while a pause a `Stepper` took is in force. `ensure_running()`
(called by every world-time body call) checks cancellation first, resumes only such an own pause, and otherwise stops
the primitive with `core.world_paused`, leaving an alarm, thinking or operator pause (and its ClockAccountant record)
to its owner. A step refuses to run under a foreign pause, a needed channel that stays unknown under a foreign pause
reports `core.world_paused` (the menu covers the overlay), and `set_fov` uses an existing pause as it is and resumes
only a pause it took. Pausing releases every held key, so
stepping is used only by primitives that hold no keys across steps (aiming, eye alignment, sweeps). The coarse aims
inside staircases, tunnels and bridges do not pause; bridging in particular would lose the sneak key at the edge.

Transient perception gaps: `MotorContext.snap(*channels)` re-captures up to `MotorConfig.capture_retries` times when a
needed channel is UNKNOWN, then hands the caller whatever it got; the caller fails closed. A 30% F3/HUD dropout
still lets the primitives succeed (tests), and a hidden F3 makes every F3 primitive fail with
`motor.f3_unreadable` without moving the body.

## PixelBody notes from the live run (2026-10-06)

The overnight run on the real 1.16.1 client drove every primitive through the PixelBody (look 10/10, walk 5/5,
break 5/5, place 4/5, select 20/20, inventory open/close 5/5, eat 4/4, craft chain 3 x 6/6 via the recipe book). What
motor code (and skills calling it) must assume of a pixel body; the body side is described in
`docs/modules/body_pixel.md`, "Live-run API notes":

* **`body.recipe_book_craft(item, count)`: `count` is result items, on every body.** `craft(item, n)` passes `n`
  straight through. The PixelBody crafts whole batches (a recipe click fills the grid, a shift-click on the output
  takes one batch), so it may make more than `n` when the batch is larger (`n=1` stick yields 4) and it never
  crafts all. `craft` verifies the player-section count rose by at least `n`; the body's `detail` (`clicks`,
  `taken`, `made_seen`, `stop`) is not evidence. A closed recipe book is opened first through
  `inventory.recipe_book_toggle` (a fresh client starts with it closed and the body refuses a closed book with
  `pixel.recipe_book_closed`). The close-and-re-read fallback runs only on the inventory screen, never on a crafting
  table: closing the table loses the 3x3 grid the manual fallback needs.
* **The cursor is parked (`park_cursor`).** After `open_inventory`, on the first capture of a container the client
  opened (`open_block`), and after every `gui_click`, the body moves the cursor to `screen.neutral`, so no slot is
  hidden by the hover highlight or a tooltip. A slot that still reads UNKNOWN is a perception problem: re-read it,
  never count it as 0. `read_full_inventory` includes armour and offhand slots (5-8, 45); with the perception fix of
  2026-10-06 their empty-slot silhouettes read EMPTY, so "N slots unreadable" no longer fires on an empty armour row.
* **Captures happen after the input rendered (`key_settle_s`, `turn_settle_s`).** `ctx.snap()` / `body.capture()`
  right after `select_slot`, `gui_click`, `open_inventory` or a turn waits up to `key_settle_s` (0.1 s) or
  `turn_settle_s` (0.08 s) before grabbing, so the first read after an action already shows its result. Primitives
  need no sleeps of their own for this; they should not add `capture_retries` to work around stale frames.
* **The first turn after any screen is primed (`relock_pending`).** After a pause, resume, inventory or any other
  screen, the body's next turn is preceded by a +1/-1 count pair the client swallows while re-locking the cursor.
  `look_to` and the steppers need no special case; a REL look after a screen may be off by at most one mouse count,
  which the ABS loop corrects.
* **Hazards are UNKNOWN on a PixelBody without detector weights.** `walk_to` then sneaks (and sneak-jumps a 1-high
  step confirmed by the F3 ground probe), `place_on` refuses flammable blocks (`motor.hazards_unreadable`) and
  `break_target` reports `lava_exposed=None`. Every `snap(F3, HAZARDS)` re-captures `capture_retries` times waiting
  for the channel; snap only the channels a primitive needs.

## Hard-safety rules enforced inside the primitives

* `gate.dig.never_underfoot_or_overhead`: `break_target` refuses every cell under any footprint column of the player
  (straddling counts both columns) and directly above the head. Staircases and tunnels centre the player first and
  clear only the front (and trench-side) columns. Tests record every block the world removes with the player's
  position at that moment and check the rule on all of them.
* `gate.dig.never_straight_down`: the staircase descends diagonally and checks the next floor before stepping;
  air under the next step stops it (`motor.opening_found`, which is also the stronghold dig's stop signal);
  water in the front column, or flowing into it after a break, stops it with `motor.water_ahead`.
* Staircase up never breaks overhead. Each step clears the destination column's third block (the next jump's
  overhead) from the cell before; a roofed start first cuts one cell forward on the level.
* `gate.edge.sneak_near_edge`: `walk_to` sneaks within the risk policy's edge margin of a drop deeper than the
  voluntary-drop limit or of lava, and never sprints. Edges come from the hazard channel and from an F3 ground probe:
  walking pitched down (30 degrees by default), a targeted block deeper than the limit, or none, means an edge is
  close. Drops, voids and lava straight ahead stop the walk with a typed reason before the step.
* `gate.end.camera_down_while_moving`: walking in the End keeps the pitch at `end_walk_pitch_deg` (35) or more;
  reflex retreats turn with the same walk pitch; bridging aims every probe below the eye (the wall probe uses the low
  band of the next cell's near face) and ends pitched down.
* Unknown hazards are not "no hazards": `Snapshot.hazards_known`; `assess_hazards` forces `near_edge` (sneak, sneak-
  speed chunks) when the channel is unknown; `sneak_bridge` and flammable placement refuse with
  `motor.hazards_unreadable`; `break_target` reports `lava_exposed=None` and staircases/tunnels stop on it.
* `gate.end.inside_pillar_ring`: in the End (or an unknown dimension) `walk_to`, `tunnel` and the staircases refuse a
  destination beyond `end.pillars.ring_radius` that is farther from (0, 0) than the start; moving inward from the
  arrival platform stays allowed. `walk_to` never jumps there unless `allow_jump=True`.
* Nether lava sea: `tunnel` (feet or trench floor) and `staircase_down` (target) refuse levels within
  `MotorConfig.lava_sea_clearance_blocks` of `nether.lava_sea_y` (`motor.below_lava_sea`).
* Right-click safety (`blocks.guard_use_target`): before any use press (`items.use`, `eat`, `throw`, `open_block`,
  `place_on`, `pillar_up`, `sneak_bridge`, the reflexes' water and shield) the F3 targeted block in reach must not be
  a bed outside the Overworld, a respawn anchor outside the Nether or a guarded container in the Nether; F3 must be
  readable. `place_on` additionally sneaks for the use (vanilla then skips the block's own use action).
* Enderman look guard: `look_to` (after converging) and `sweep` (at every heading) check the detections for an
  enderman within `enderman_look_cone_deg` of the crosshair (widened by the head's angular height); the camera is
  pitched down off it and the primitive fails `motor.refused_enderman_look`.
* Lava: every break is followed by a lava check (hazards and the targeted fluid within the lava margin); staircases
  and tunnels stop with `motor.lava_exposed` / `motor.lava_ahead`.
* `gate.nether.walled_crossings`: `motor.tunnel` is the 2-wide trench (left floor one lower, per Tutorial:Nether
  survival); the plain 1x2 cut is the separately tagged `motor.tunnel_1x2`.

## Reflexes

The supervisor maps alarms to reflexes with `ALARM_REFLEXES` (all 11 alarms covered) or `reflex_for_alarm(id, tier)`
(`"pause"` in the pause tier). Threats that end up behind the player while it retreats are tracked by dead reckoning:
the reflex estimates the threat's world position from the detection (bearing, pitch offset, distance) and retreats
until the F3 position is far enough from that estimate, then turns back to confirm with perception. Results:

| Reflex | Behaviour | Verified by |
|---|---|---|
| `retreat_and_eat` | back away from the nearest hostile, then eat (golden apple first: `allow_reserved`) | F3 distance moved, HUD hunger |
| `creeper_evade` | retreat to the fuse-cancel distance (max of the `creeper.fuse` fact and the risk policy) plus an unseen-creeper margin, look back; when cornered, switch the main hand to an item with no use action (`motor.inert_use_items`) or an empty slot, then hold use sneaking so the offhand shield rises (UNVERIFIED) | creeper detection distance |
| `break_line_of_sight` | 2-high wall (`motor.reflex_wall_blocks`) toward the shooter, else retreat by dead reckoning on the shooter's estimated position, then look back | no shooter in view toward it |
| `lava_ledge_guard` | stop, sneak away from the remembered lava cells, look back | hazards: lava visible beyond the margin |
| `extinguish` | water at the feet and pick it up (Overworld/End), else drink fire resistance, else step off | HUD fire overlay / effect |
| `water_bucket_save` | water on the landing block as soon as its top is within reach (`block_reach - eye_height`, facts), decided per tick (move-pause-check in the pause tier); never pressed after landing | HUD health unchanged on landing |
| `breath_avoidance` | swim up for air; leave a dragon-breath cloud | HUD air; cloud distance after looking back |
| `enderman_water_or_roof` | look down; water at the feet, else a roof block hung from the block 3 above | F3 targeted fluid / block |

`retreat` (used by every moving reflex) screens each candidate heading on the current capture, turns to it with the
walk pitch, re-assesses on the post-turn capture (lava or an edge behind the camera is only visible then), drops the
heading if a hazard appears, sneaks the first chunk after a turn, and fails `reflex.no_escape` rather than move
blind. `retreat_and_eat` fails when the retreat ends on fire and reports PARTIAL when health kept dropping.

Preemption: a REFLEX lease revokes the running skill (`core.preempted`) and the lock releases every key; tested with
`motor.walk_to` interrupted mid-walk.

## Track B (realtime policy)

* `policy/actions.py` is a copy of `rsg.training.actions` (the codec the policy head is trained with). Agent code may
  not import `rsg.training`; the copy is checked field-for-field and bin-for-bin against training's in
  `tests/motor/test_policy.py`, and is replaced automatically by `rsg.core.actions` once core hosts it (CR-2 below).
* `PolicySkill` captures, asks the policy for a 1-2 tick `ActionChunk`, applies the first action and records
  `MOTOR_INFERENCE` and `MOTOR_E2E` in the `LatencyMonitor`. A step whose end-to-end latency is over the 200 ms alarm
  bound is stale: it is dropped, `safe_idle` runs (release, sneak), and three in a row stop the skill with
  `policy.latency_alarm`. Exact-tick bodies advance one tick per action; wall-clock bodies pace to 50 ms. Success
  needs a caller-supplied `goal` check with observational evidence; otherwise the outcome is UNVERIFIED.
* Action shield (`policy/shield.py`): every action is rewritten against the step's capture before it reaches the
  body: no sword selection; no attack on the block underfoot/overhead, with a sword, on a piglin or an end crystal
  near the crosshair, or with F3 unreadable; no use with a pearl, bed, lava bucket, carved pumpkin or sword in hand,
  a flammable block near lava (or hazards unknown), a dangerous targeted block, or an unreadable hand; in the End (or
  an unknown dimension) the pitch stays at or below the End walk pitch while movement keys are held; movement toward
  lava, a void or a deep drop is dropped; sneak is forced (sprint dropped) near edges and with hazards unknown.
  Vetoes are counted in `PolicySkill.stats["vetoes"]`. The shielded behaviours are `SHIELDED_TAGS`; the skill
  declares the rest of the vocabulary (`POLICY_ACTION_TAGS`), which includes the always-on `shelter_1x1`,
  `tunnel_1x2_plain` and `enter_treasure_room` (composite behaviours no per-action check can rule out), so the
  default `motor.policy_run` is never offered where those gates hold. A caller scoped to a narrower task passes a
  reduced `gate_tags` together with an `action_filter` (required, else `ValueError`); the filter's output is shielded
  again. The skill refuses in the pause tier (`policy.realtime_only`) unless `allow_pause_tier=True`.
* `VptPolicy` is `@placeholder("motor.policy", ...)` and `@untested`: it loads only `models.policy_weights_path` (a
  TorchScript export of the shared codec's head). The OpenAI VPT foundation checkpoint (`models.vpt_weights_path`) is
  a pickled state dict with VPT's joint 8641 x 121 head, not loadable as TorchScript and not this head: configured
  alone it reports NOT_CONFIGURED with a hint to convert and fine-tune it through `rsg.training`. `load()` raises
  `NotConfigured` without the file, without torch (imported lazily), or when `torch.jit.load` fails; `reset`/`act`
  raise `NotConfigured` until loaded. The forward pass is written but never executed here.
  **Experimental native backend (2026-10-06):** when `models.policy_weights_path` is a VPT/STEVE-1 `.weights`
  file or an experiment spec (`models/policy_vpt.yaml`), `VptPolicy` delegates to
  `rsg.policy_vpt.policy.NativeVptPolicy` (original network and joint head, decoded to this codec) and exposes
  `task_skills()` (`policy.chop_tree`, `policy.mine_stone`, `policy.mine_ore`, `policy.explore`), which
  `rsg.motor.register` registers; a policy with `task_skills_only` (the runner sets it in the pause tier) gets no
  `motor.policy_run`. The TorchScript path now resizes with `INTER_LINEAR` (VPT's resize; was `INTER_AREA`).
  See docs/modules/policy_vpt.md.

## Facts (game numbers)

Every game number comes from facts through `MotorFacts`: the run's FactBase first (core facts, knowledge
`data/facts/`, validation overlays; conservative values for untested facts), then `rsg/motor/data/motor_facts.yaml`
for ids nothing else carries yet: `player.eye_height`, `player.sneak_eye_height`, `player.width`, `player.height`,
`player.block_reach`, `player.entity_reach`, `player.step_height`, `player.movement_speeds`,
`player.use_duration_ticks`, `f3.targeted_block_range`, `f3.facing_precision_deg`, `f3.position_precision_blocks`,
`motor.gui.slot_layout` (protocol window ids), `motor.recipe_patterns` (shaped patterns for the manual crafting
fallback, checked against the knowledge module's imported recipe counts and grids), `motor.falling_blocks`,
`motor.flammable_block_patterns`, `motor.piglin_guarded_blocks`, `motor.unbreakable_blocks`,
`motor.explosive_use_blocks`, `motor.piglin_guarded_containers`, `motor.inert_use_items`, `motor.reflex_wall_blocks`,
`player.max_air_bubbles`, `dragon.breath_cloud_radius` (untested; conservative 7), `options.fov_range`, and copies of
the `tag.items.*` facts the patterns reference. Core facts used directly: `creeper.fuse`, `shield.raise_delay_s`,
`smelting.seconds_per_item`, `fall.lethal_distance`, `end.pillars.ring_radius`, `nether.lava_sea_y`,
`enderman.provoke_look`, `enderman.height`, the food facts (through `rsg.knowledge.foods.FoodTable`), and the
knowledge item facts `item.<name>.stack_size` when present (cursor stowing never merges without one).

`MotorConfig` holds controller tuning (tolerances, step limits, chunk sizes, the walking pitch, retry counts, the
enderman look cone, the lava-sea clearance, the bridge overhang fraction, reflex watch windows and extra gaps); these
are control parameters, not game facts.

## Deviations from docs/MODULES.md

* `aim.aim_at_detection` works without `aim_at_screen`: the angular offsets of the detection drive relative looks
  (SimBody and StateBody have no screen). With the capability it uses `aim_at_screen` pixels (tested with doubles).
* `aim.align_on_eye()` takes no `track` argument: it reads the EYE_TRACK channel itself, searches for the eye when it
  is out of view (two pitches, steps of 0.8 x the horizontal FOV), and refuses when a published FOV differs from the
  alignment FOV.
* `blocks.break_target` accepts a block or a `BlockFace`; `blocks.place_on(face, item)` as specified.
* `sneak_bridge` stops early at ground or a wall (`stop_at_ground=True`), which is what the End arrival needs.
* `set_fov` cannot verify the value without a perception reading and says so (UNVERIFIED), rather than inferring
  the FOV from detection geometry (which pixel perception computes from the configured FOV, so it would be circular).
* `craft`: when the recipe book's result does not appear on the open screen, the primitive closes the screen and
  re-reads a fresh inventory screen before falling back to manual crafting (see the body_sim request below).

## Core change requests

* **CR-1: player, F3 and GUI facts in the shared fact base.**
  * What: move the `player.*`, `f3.*` and `motor.*` entries of `rsg/motor/data/motor_facts.yaml` into
    `data/facts/player.yaml` and a new `data/facts/gui.yaml` (knowledge module), with the same ids, and drop the
    duplicated `tag.items.*` entries (the knowledge module already ships them). Optionally have the knowledge
    importer emit `pattern` and `key` for shaped recipes (`recipe.<item>.value.pattern/key`) so
    `motor.recipe_patterns` can be derived instead of curated.
  * Why: one copy of each game number; validation overlays would then apply to them through `load_fact_base`.
  * Code: none in core; `MotorFacts` already prefers the run FactBase, so the move needs no motor change.
* **CR-2: the shared action codec `rsg/core/actions.py`** (seconding training's core change request 1).
  * What: `rsg/core/actions.py` with `PolicyAction`, `ActionChunk`, `CameraQuantizer`, `ActionSpace`, `EncodedAction`,
    `BUTTONS`, `MOVEMENT_KEYS`, `PRESS_KEYS`, `HOTBAR_KEYS`, `NULL_ACTION`, `split_camera`, `chunk_actions` (the
    content of `rsg/training/actions.py`; it depends only on `KeyState` and `MAX_ACTION_CHUNK_TICKS`).
  * Why: the agent-side runtime must decode exactly the head training encodes; `rsg.motor.policy.actions` imports
    `rsg.core.actions` first and keeps its copy only as a fallback.
* **CR-3: `ComposedBody.capture_with_frame()`** (seconding training's core change request 2).
  * What: `async def capture_with_frame(self) -> tuple[Observation, Frame | None]`, the body of `capture()` returning
    the grabbed frame too; `LeasedBody.capture_with_frame` passing through.
  * Why: `PolicySkill` currently grabs pixels from `extras["frame_source"]` separately from the readings, which is two
    captures per 50 ms step and lets the readings and the pixels come from different frames.
* **CR-4: a typed FOV channel or extras key in core.**
  * What: document `"perception.fov_detected"` (float degrees, vertical FOV, provenance PIXEL_GUI or PIXEL_OVERLAY) in
    `rsg.core.observation` as a reserved extras key, and let `ComposedBody.capture` merge extras returned by sources
    (today `Observation.extras` cannot be filled through `ComposedBody`).
  * Why: `set_fov`, `align_on_eye` and `sweep` need the FOV verified; without a producer path they stay UNVERIFIED.
* **CR-5 (optional): `PauseController.paused_by` / reason accessor.**
  * What: a read-only `reason` property.
  * Why: `Stepper.finish` resumes only pauses it took; it tracks that itself today, but the supervisor and a stepper
    cannot tell each other's pauses apart.

## Requests to other modules

* **M09 body_sim (bug):** after `recipe_book_craft` (and `recipe_book.recipe.<id>` widget clicks),
  `RecipeBook.craft_from_inventory` replaces `inv.main` with a new list, but the open `Window`'s slot refs still point
  at the old list. The screen then shows stale slots and later clicks edit a detached list (items vanish). Fix: mutate
  `inv.main` in place (`inv.main[:] = probe.main`). Motor works around it by re-opening the inventory screen.
* **M09 body_sim:** the hazard channel reports drops only for the 8 cells around the feet; perception will see edges
  further away. Motor adds an F3 ground probe, so nothing breaks, but a wider drop scan would make the edge margin
  exact in the sim.
* **M04 perception_hud_gui:** publish `"perception.fov_detected"` from `settings_check` (and `known_widgets()` should
  include `options.fov.<n>` and `options.done`, which `set_fov` clicks).
* **M16 supervisor:** run reflexes with `rsg.core.skill.run_skill_call` under a REFLEX lease using
  `rsg.motor.reflexes.get_reflex(ALARM_REFLEXES[alarm_id])`; pass the risk policy in force as
  `extras["risk_policy"]`.
* **M22 runner:** `rsg.motor.register(registry, policy=build_policy(settings))` only in the realtime tier and only
  when `VptPolicy.availability()` is not NOT_CONFIGURED; inject `extras["latency"]` (the run's LatencyMonitor) and,
  for PixelBody, `extras["frame_source"]`.
* **M12-M15:** use the primitives' `allow_*` flags only where the gate catalog lists the calling skill as an exception,
  and declare the matching gate tag on the calling skill. New flags: `place_on(allow_lava=, allow_guarded=)`,
  `items.use(allow_bed=, allow_lava=, allow_flammable_near_lava=, allow_guarded=)`, `walk_to/tunnel/staircase_*(
  allow_outside_ring=)` (End arrival), `walk_to(allow_jump=True)` to jump in the End.
* **survival skills (`rsg/skills/survival/builder.py`):** `break_target(...).data["lava_exposed"]` is now `True`,
  `False` or `None` (hazard channel unknown); `if r.data.get("lava_exposed")` treats `None` as safe. Stop on `is not
  False` instead (motor's own staircases and tunnels raise `motor.hazards_unreadable`). Code that pauses the world and
  then calls a motor primitive now gets `core.world_paused` instead of a silent resume: resume first.
* **M16 supervisor:** reflexes and skills no longer resume an alarm pause; resume (or run the reflex in the realtime
  tier) before dispatching.

## Review round 2 (fixes)

All critical, major and minor findings were fixed; none was rejected. Two were resolved by enforcement instead of a
tag, which the MODULES.md rule allows ("things the primitive refuses need no tag"):

* `motor.use_item`: instead of tagging `pearl_throw`/`uses_bed`/`place_lava_frame_cell` (which would remove the skill
  in the whole End), `items.use` refuses pearls, beds (unless `allow_bed` in the Overworld), lava buckets, pumpkins,
  swords, flammable blocks near lava and dangerous targets; `UseParams` exposes no `allow_*`.
* `motor.walk_to`: instead of `leave_pillar_ring`/`jump_near_dragon` tags (which would remove walking in the End), the
  primitive refuses outward moves beyond the ring and never jumps in the End by default. `motor.staircase_up` keeps
  its jumps and is tagged `jump_near_dragon`.

API changes (additive except where noted): `MotorContext.own_pause` and `require_not_foreign_pause()`;
`Snapshot.hazards_known`, `slot_known()`; `blocks.guard_use_target`, `LAVA_BUCKET`; `place_on(allow_lava,
allow_guarded)`; `items.use(allow_*)`; `walk_to(allow_jump: bool | None, allow_outside_ring)`; `tunnel`/staircases
`allow_outside_ring`; `staircase_up` data gains `level_moves`; `break_target` evidence is the post-break reading only
and `data["lava_exposed"]` may be `None` (changed); `aim.look_to(enderman_check=True)`; `aim.sweep(fov=None)` default
(was 30; the facade and the skill resolve the profile's alignment FOV); `AlignOnEyeParams`/`SweepParams` FOV and
tolerance default to `None` (profile / config); `SetFovParams` bounds are sanity bounds, the slider range is the
`options.fov_range` fact (`motor.fov_out_of_range`, previously `ValueError`); `PolicySkill(gate_tags=None,
action_filter=None, allow_pause_tier=False)`; `policy.shield` (`ActionShield`, `POLICY_ACTION_TAGS`, `SHIELDED_TAGS`);
`smelt(wait=False)` data gains `loaded_at_tick`; `gui.count_known`. New reasons: `motor.hazards_unreadable`,
`motor.refused_lava_bucket`, `motor.refused_respawn_anchor`, `motor.refused_outside_pillar_ring`,
`motor.refused_pearl`, `motor.below_lava_sea`, `motor.fov_out_of_range`, `policy.realtime_only`.

New tests: `test_pause_ownership.py`, `test_safety_rules.py`, `test_reflex_safety.py`, `test_policy_shield.py`.

Known limits: the sim models fall damage when the player enters the water and lands in the same tick, so a
terminal-velocity fall is saved only for some phases (the test checks the reflex never claims a save it did not see);
`PauseController` has no public reason accessor (CR-5), so a foreign pause taken while a motor step's own pause is in
force cannot be told apart.

## Untested until enabled

* `VptPolicy.load/reset/act` with real weights and torch (`models.policy_weights_path`).
* Everything on a real client: the PixelBody path of every primitive (latency of capture-then-pause, real mouse gain
  drift, F3 parse noise), the `aim_at_screen` pixel path against real frames, `set_fov` clicks on real option widgets,
  the realtime pacing of `PolicySkill` on wall-clock bodies.

## Live S1 fix (2026-10-06)

* `Snapshot.targeted_fluid` returns None for `minecraft:empty`. The 1.16.1 overlay prints "Targeted Fluid: x, y, z
  minecraft:empty" for any block the fluid ray reaches; read as a fluid it made `probe_cell` classify every solid cell
  as FLUID, so `ensure_clear` never broke a staircase step's lower block, the next floor read "occluded"
  (`motor.no_support` in all four headings) and no stone around the feet was ever SOLID (live S1 attempt 6, frames
  0041/0042). Test: `tests/motor/test_result_sense.py::test_an_empty_targeted_fluid_is_no_fluid`.
* Open (seen live, not fixed): on the classical hazard reading (drops not checked) `walk_to` walked off a 4-deep pit
  edge at the v2 spawn several times (S1 attempts 6-8; `alarm.falling` then preempted the skill). `path_supported`
  passed although the pit is deeper than `max_voluntary_drop_blocks`; the floor memory around a narrow pit needs a look.
