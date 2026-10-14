# Known debt

Debt added knowingly, with the reason and the way out. Each track appends its own entries.

## Priority index (refreshed 2026-10-08 [cleanup]; replaces the steward's 07:45 index)

Only what is still open, ranked by how much it blocks the next measurable progress (the S1 -> FULL_to_nether milestone
timeline, docs/ARCHITECTURE.md 0.6). "Prio" names the aligned priority the item serves (1 one advised central
controller, 2 code owns facts and structure, 3 exact fast execution, 4 one clean shared packet, 5 measured adoption,
6 simplicity and low debt). The per-track entries below stay as written; each row names its entry. Closed rows of the
07:45 index are listed after the tables.

**Open: blocks the next measured result**

| # | Debt | Prio | Owner | Entry | Way out |
|---|---|---|---|---|---|
| A-1 | No live A/B has been counted: Commander vs Direct vs Direct v2 (DECISIONS 16:20 [ab], 19:20 [direct2]) and advisory vs guarded (19:40 [advisory]) are built and replayed offline only; live runs paused by the user since 19:23 | 5, 1 | live | 16:20 [ab], 19:40 [advisory] | the A/B commands in docs/ADVISORY_CONTROL.md section 6 on both instances; then decide D-7 (default `direct2`) and D-3 (act-path deletion) |
| P1-5 | The packet does not say a screen is open when skills fail `perception_unknown`; GUI primitives other than `read_full_inventory` unaudited for cancellation | 4, 3 | commander packet, motor | 04:25 [live] | SCREEN line in the packet; audit the GUI primitives' `finally` paths |
| P1-7 | S2 portal blockers: `find_lava` budget inside short steps (open: a sliced find_lava restarts its search); ~~motor lava memory never corrected by a later verified reading~~ and ~~`find_lava` cell count~~ fixed 2026-10-09 [portal-pure] (sim only: F3-verified pool cells, memory forgotten on a verified reading) | 3, 2 | commander compile, motor, portal skills | 05:43 [live]; 2026-10-09 [portal-pure] | time-sliced `find_lava` (advisory slices); live check of the F3 verification |
| P1-8 | S1b descent throughput (~15 s IGT per stair step), cave openings stop the staircase (partly fixed 14:00) | 3 | motor, overworld skills | 14:00 [bugs] | live check of the aim-freeze bench; cave-opening handling |
| P1-9 | The first blind `survival.threat_response` (no mob class) still runs to its 120 s timeout (partly fixed 14:00) | 3, 1 | survival | 14:00 [bugs] | D-5 (time-sliced skills returning status) |
| P1-10 | `commander.survey` frames reach no model (`contact_sheet` has no caller) | 4 | commander | 07:45 [steward] | wire it into the packet or delete the store |

**Open: structure and measurement debt**

| # | Debt | Prio | Owner | Entry | Way out |
|---|---|---|---|---|---|
| P2-1 | Endgame flags (`precise_eye`, `precise_f3c`, `ballistics_v2`) are unreachable live (`SkillContext.extras["endgame_config"]` is never set); env `RSG_SENTINEL` is a second flag mechanism. Commander flags have one home since B-3 (`RSG__COMMANDER__<FIELD>` derived from the fields) | 5, 6 | core / live | 07:45 [steward]; 2026-10-08 [cleanup] | CLEANUP_PLAN D-6: one `--skills-config` JSON; ARCHITECTURE 0.3 lists where each flag lives |
| P2-2 | `Direct2Planner -> DirectPlanner -> CommanderPlanner` reach 11 private base members; three PacketBuilders built | 6, 4 | commander | direct 02:30 | CLEANUP_PLAN D-1 (`PlannerCore` composition) once the A/B picks the default |
| P2-3 | Six no-progress detectors with untuned thresholds (table in ARCHITECTURE 0.4) | 1, 5 | each owner | direct 02:30 | CLEANUP_PLAN D-4 from scoreboard data |
| P2-5 | Hazard-gate coverage in Direct (drops rarely known from pixels); `click_slot` has no slot map; containers close across the pixel think pause | 3 | commander | direct 01:45 / 02:30 | |
| P2-6 | Sentinel: water clutch flaky by tick phase, no "place a block" lava first aid, held alarms not re-dispatched, dragon-phase low-health row | 1 | motor, supervisor | sentinel 02:50 | |
| P2-7 | Perception: lava region treated as one surface; 1-block verified-cell margin | 2 | perception | 05:18 / 05:43 [live] | |
| P2-8 | Spatial memory / search assumptions (sight radii, P(village), region resolution) | 2 | memory | memory 01:40 / 02:15 | |
| C-1 | Legacy strategist + LlmArbiter path kept as the `llm` comparison arm (quarantined in docstrings, not deleted) | 6 | arbiter, strategist, runner | 2026-10-08 [cleanup] | CLEANUP_PLAN D-2 (blast radius in that entry) |
| C-2 | Skill-internal give-ups (`MotorAbort`, refusals, deadlines) are not time-sliced statuses | 3, 1 | skills | 19:40 [advisory] | CLEANUP_PLAN D-5 |
| C-3 | Cleanup leftovers: angle helpers not formula-identical, two nether "fatal" sets, skills import `rsg.motor.primitives.*` directly | 6 | core, nether skills, motor | 23:50 and 2026-10-08 [cleanup] | see those entries |

**Open: later stages / Track B**

| # | Debt | Entry |
|---|---|---|
| P3-1 | Precise eye needs a lattice-sensitivity profile (core), sprite mirror and capture geometry measured live | advantages 02:00 |
| P3-2 | Hazard detector has no real-frame model; TorchScript on 3.14 deprecated; collector untested live | detector 02:50 |
| P3-3 | Ballistics ignore blocks; pie-ray not wired or calibrated | advantages 02:00 |
| P3-4 | Seven deterministic set-piece sims are strict `xfail` with their cause (endgame `test_end_crystals[3]`, `[8]`, `test_perched_dragon[3]`; nether `test_booth_barter_site[2]`, `test_spawner_bunker_site[1]`, `[5]`, `test_warped_forest_hunt_is_safe[1]`); the sim campaign is `run_alone` (load-sensitive) | 10:35 [suite]; 2026-10-08 [cleanup] |
| P3-5 | S1b uses kit `night` + `/give` instead of an `s1_exit` kit (mod rebuild) | live 03:10 |

**Closed since 07:45** (details in the entries): P0-1 one UNKNOWN slot blocks crafts (fixed 11:40 [slots]); P0-2 red
suite (fixed 10:05 [suite]; 0 failed since cleanup A1, docs/CLEANUP_GATE.md); P0-3 n = 1 A/B (superseded by the parallel
two-instance A/B, 16:30 [instances]; the count itself is A-1); P1-1 import boundaries (fixed 10:05); P1-2 default
`--arbiter llm` (fixed 2026-10-08 00:50 [cleanup]: the live CLIs default to `commander`); P1-3 reflex paths and the
operator pause (closed 2026-10-08 [cleanup]: not a defect, see that entry); P1-4 eat with no food (fixed 14:00); P1-6 F3
OCR on snow (fixed 14:00); P2-4 ops tooling in the scratchpad (fixed 14:41 [tools]).

## Entries (per track, in the order written)

## 2026-10-07 01:40 [memory] Spatial memory follow-ups
- **No Commander op asks for the map yet.** `SpatialHook.request_map()` and the `map_request` / `look_at_map` trigger kinds exist, but the DSL (rsg/commander/dsl.py, shared) has no `look_at_map` op, so today the ASCII map appears only on loop / stall / no-progress replans. Way out: the Direct / Commander track adds the op (or the per-step policy calls `request_map()`), measured in the same A/B.
- **The coded search policy is not built.** Coverage APIs (`chunk_coverage`, `covered_chunks`, `sector_coverage`) are in place; the policy (region-aware sweep, never re-search covered chunks, give-up rules) is the next Memory-track build.
- **Small labelled sample.** Loop thresholds rest on 4 confined-stall episodes; the replay tool must be re-run as attempts accumulate (no automated regression on live data yet).
- **Phases with legitimate back-and-forth and no inventory progress** (dragon fight, pillar strafing) could trip `stuck_area` / `oscillating`; no per-phase exemption yet because no such trace exists. Watch the A/B on S6 before enabling there.
- **Repeated warnings in one long stall** (cooldown 90 s) each request an Opus `loop_detected` replan, overlapping the supervisor's stall interrupts. Accepted while Claude usage is not rationed; revisit if the A/B shows replan churn.

## 2026-10-07 01:45 [direct] Hybrid per-step policy (rsg/commander/direct*.py)
- **Subclass coupling.** `DirectPlanner` relies on `CommanderPlanner` internals: `_tick`, `_think`, `_provider_failed`, `_submit`, `_verify_all`, `_phase_card`, and the `plan` property, which it overrides. A planner refactor can break direct mode silently. tests/commander/test_direct.py covers the paths, and the SimBody and director tests run the real loop. Way out: extract a small planner core with an explicit hook API if the Commander changes shape.
- **No critic in direct mode.** Risky skill actions are re-asked to Opus with the same packet instead (`opus_signs_risky`). The Commander's critic preconditions (`eat_first`, `bank_first` ...) are not inserted. Way out: reuse `Critic.review` per risky item if the A/B shows risky actions going wrong.
- **UNKNOWN postconditions are not re-read.** The Commander inserts a `reread`. Direct mode records `UNVERIFIED`, and the next decision sees it. That is cheap in a per-step loop, but untested live.
- **Spatial loop warnings do not replan in direct mode.** `_tick` gates them on `program_no > 0`. Stuck is measured in decisions without progress, and on stuck the detailed MAP is requested via `SpatialHook.request_map()`. **Resolved 02:30 (review):** each decision now counts as a program, so the warnings and the IGT watchdog apply.
- **"World runs only for the action ticks" is approximate.** Between the think pause and the skill's first input, the executive's decision cycle runs unfrozen for a moment, as in the Commander. Measure IGT per decision live.
- **Hazard gate coverage.** Drops are blocked only when perception gives a depth over 3 or a void. Pixel drop depth is rarely known, so the gate seldom fires on drops, and the supervisor's reflexes and alarms remain the main guard. Lava is blocked only when located in the current frame or in recent motor memory.
- **`click_slot` has no slot map in the packet.** The model must know container slot ids. Way out: add the open screen's slot layout to the packet when a GUI is open.
- **Movement speeds in the prompt** (about 4, 5.5 and 1.3 b/s) are approximate prose, not fact-base values. They size `move` ticks only, never a plan number.
- **Wall time.** At about 4-6 s per decision on the CLI, a 600 s IGT S1 attempt may take 15-30 minutes of wall time.

## 2026-10-07 02:00 [advantages] Bot advantages (precise eye, F3+C, ballistics v2, pie-ray)
- **The precise path needs a profile change that core owns.** `mouse_sensitivity` must be 0.058765005. The practice and ruleset profiles in rsg/core/config.py use 0.5. Until a lattice profile exists, `precise_eye` notes "not a lattice sensitivity" and stays on the old path. A new sensitivity also needs a new aim-gain calibration. Way out: the core owner adds a `*_lattice` profile once V-A1 passes.
- **The sprite's mirror orientation was derived, not observed.** "Not mirrored" comes from the renderer's rotations. A wrong sign would bias every precise throw by about 0.1 degree. Way out: V-A3 measures it against the oracle.
- **Capture geometry is assumed.** The frame is taken to be a uniform scaling of the framebuffer, with the crosshair at W/2, H/2. The viewport-centre error is budgeted at 0.25 px but not measured. Way out: V-A3/V-A4 calibrate `CameraCalibration`.
- **The float-exact range of the yaw is unchecked without F3+C.** Exactness holds while the unwrapped |yaw| < 2^17 degrees (about 364 net turns). The ledger only knows the unwrapped yaw after an F3+C read (`float_safe()` returns None otherwise). This is unlikely to matter in a run, but is not guarded.
- **The precise measurement re-anchors per throw.** The routine anchors on every throw (3-4 F3 reads, each a small turn) rather than tracking the yaw across a whole run: the motor's `look_to` does not report counts to a ledger. Way out, only if the reads cost real time: a body-level ledger hook (pixel body owner).
- **`user_active` has no default detector.** HID idle time is reset by our own injected events, so it cannot tell the user from the bot. F3+C stays OFF by default. The operator enables it only when the user is away.
- **Ballistics ignore blocks.** The pillar's top edge, cages and terrain in the path are not modelled. The caller keeps its line-of-sight checks.
- **The pie-ray is not wired and not calibrated.** Its threshold and cave-culling behaviour are unknown live (V-C). Other block entities produce extra intervals; `pie_ray_scan` pairs each enter with the next exit clockwise.
- **Test failures seen while checking (not from this track; every flag is OFF and those code paths are unchanged).**
  - `tests/skills_endgame/test_facts_config.py::test_eyes_and_strongholds` (`portal_room_never_within` is 2, the test expects 5: a fact-data change).
  - `test_scenarios.py::test_end_crystals[3]` and `[8]` (a pillar-5 crystal remains).
  - `test_perched_dragon[3]` (the dragon is perched at boss bar 0.19).
  These are slow sim scenarios. Owner: the endgame / facts maintainers.

## 2026-10-07 02:00 [sentinel] Danger sentinel (rsg/supervisor/sentinel)
- **The water clutch reflex is flaky by tick phase.** This is a motor/sim issue, not the sentinel's, but it caps the fall row. `reflex.water_bucket_save` alone on SimBody lands hurt when its use comes at a gap of 2.26 or 2.61 blocks (2.41 is fine), and dies above about 1.5 b/tick (30-block falls). Reproducer: scratchpad `dbg_reflex.py`. Way out (Live/motor track): place water when `gap - v_next <= window`, i.e. predict one tick ahead, and check SimBody's same-tick water-landing order against vanilla.
- **No "place a block" step in the lava first aid.** `lava_ledge_guard` stops, sneaks and backs off; it does not wall off the lava. The planner decides on blocks with the world frozen. Way out: a reflex variant that places one block on the lava side after backing off, measured in the A/B.
- **Executive internals.** The hook reads `Executive._running` and `_reflex_run` and calls `_run_skill_reflex`, `_pause_for_alarm` and `_cancel_running` (same package). An executive refactor must keep these or give the sentinel a public seam.
- **The note can be swallowed.** If the Commander is already inside `_plan` with another trigger captured when the note is posted, that plan's trigger text lacks the note. The packet still shows the post-first-aid state, and the note is in `context_extras["sentinel.notes"]`.
- **The freeze is "until the next decision".** The decision step resumes after deciding. With the Commander, the next cycle's think pauses again, so the world runs a few ms between them (same as the existing alarm pause).
- **Hits are held back while a response runs.** They appear in the note as "also ..."; anything still true re-fires from the watchdog after its refire window (3 s).
- **Inventory and structure triggers rest on perception gaps.** 3D block items read `unknown` in the hotbar (requests 1), so a family is only judged on a fully read hotbar. Stone bricks count as a stronghold only below y 56 in the Overworld; ruined portals under y 56 can false-fire once per 180 s.
- **The fall onset thresholds are physics-derived** (a 2-block hop peaks at 0.58 b/tick, below the 0.7 threshold), not tuned on live F3 traces. Re-check on recorded agent_view.jsonl when falls appear in live data.
- **Low-health first aid in the dragon fight** (`seal_and_eat`) died 3 times in the driver campaign. The dragon phase may want its own row (bed or pillar logic); deferred until a live dragon attempt exists.

## 2026-10-07 02:30 [direct] Review follow-ups (what the review did not fix)
- **Subclass coupling, reduced, not removed.** The shared preamble, coded tier and invalid-answer fallback are now explicit `CommanderPlanner` helpers (`_cycle_view`, `_coded_tier`, `_invalid_answer`). `DirectPlanner` still overrides `on_outcome` and `want`, and relies on `_tick`, `_think`, `_submit`, `_verify_all` and `_progress_mark`. A planner refactor must keep these. Way out: unchanged (a small planner core with a hook API).
- **Two loop detectors measure different things.** Direct mode's no-effect streak counts decisions that changed nothing. The Commander's watchdog measures IGT without objective progress. Both are needed: walking in circles changes position but makes no progress, and repeating a failed `mine_target` uses no IGT. The thresholds (3/6 decisions, 120 s IGT) are not tuned on live data. Tune them after the first live attempts, from `direct.loop_takeovers` and the ACT lines.
- **"No effect" ignores what pixels alone show.** A `use` that places a block, or a `click_slot` that moves items, changes nothing in the effect fields until the inventory read updates. A GUI-only decision streak could therefore count as a loop. A run of more than 3 GUI decisions is rare. Watch for it.
- **Containers do not survive a decision boundary on the pixel body.** Its think pause presses Esc and closes container screens. In TRAINING, the mod freeze keeps them open. In competition mode, `inventory open` followed by `click_slot` must happen inside one answer. The prompt does not say this yet, because nothing runs direct mode on the pixel body.
- **Timed primitives still overrun by one capture.** That is one full `poll_aborts` capture plus one `snap_motor`, after the last chunk. Way out, if the measured `held` overrun matters: skip `poll_aborts` on live bodies, where `run_skill_call` already polls aborts every 50 ms.

## 2026-10-07 [live] S1 night (knowingly left)
- **Pitch non-convergence in background mode is not explained.** N2 craft aims stalled ~15 deg off target for 14 steps (camera moved down when asked up, then stopped). aim_at_block now accepts the F3 target, which hides the symptom for block targets; `look_to` callers that need the angle (eye alignment, sweeps) can still hit it. The new detail (refused turns, gains) should identify the layer on the next occurrence.
- **The Commander still plans `spawn_survey` without detector weights.** The survey now fails in ~5 s, but the packet does not say the detection channel is capped; Opus picks it at every spawn. Way out: expose detector availability in the packet or drop the op from the catalog when the channel is structurally below the floor.
- **Count-mode no_progress guard vs slow single-block harvesting.** N3: gather (acacia) and N2: gather (stone, wooden pickaxe) were cut at 20 s with no count change; the 20 s default and the skill's own per-target timing are not reconciled. Not changed tonight (no root cause isolated from the evidence).

## 2026-10-07 02:15 [memory] Coded search policy follow-ups
- **Sight radii are assumptions** (Nether probe 64 for structures / 48 for warped forest, survey 80 village / 40 lava / 16 iron). The slot pitch depends on them. Way out: log the distance at which live probes first saw each structure (StructureSignal distance_est) and set the radii from it; re-run search_bench.
- **The toy worlds rank policies, they do not predict live rates** (made-up biome / pool / ore densities, straight-line travel, no terrain). The biome / resource targets showed no gain over a spiral or greedy frontier in one uninterrupted call; their value is resuming across calls and avoiding re-search. Way out: the live A/B; drop a target if it does not help.
- **P(village per 512 cell) = 0.35 is an assumption**, not a fact (biome-dependent). Way out: a facts_core.yaml entry with a source, or an estimate from the overworld biomes seen.
- **Found = any known instance**, approximate positions included (a bastion bearing from the entity counter is proposed at a default distance). The LLM decides whether to approach; the policy does not refine bearings. `bearing=` hints are LLM-supplied only (StructureSignal bearings are not fed in automatically).
- **Region resolution uses the found position's region** with 24 blocks of slack round the start box; a structure piece far from its start chunk can resolve the wrong region.
- **Phase candidates:** `search.target` has `phases=()`. In runs WITHOUT a phase guide (cards) the option generator would offer it as a phase candidate in every phase (it has a required param, so a coded pick fails validation). Live runs use cards, so it is reachable only through a directive objective (use_skill). Way out if it matters: add it to the relevant cards when adopted.
- **A give-up is a FAILED step**: the Commander's failure index links it to the cell where it ended (two give-ups ending in one cell would mark it a dead end). Reason names avoid the map's outcome flags (no `blocked` suffix).
- **Found in passing, not fixed (Commander track):** `commander.survey` writes its frames into `ctx.extras["commander.survey"]`, which the wiring puts into the stack's `context_extras` after `RunnerExecutive` copied it, so the macro sees no store and the contact sheet never gets the survey frames (same root cause as the spatial-memory bug fixed in wiring.py). Way out: the same one-line write into `ex.context_extras`, or have the executive read the stack dict by reference.

## 2026-10-07 02:50 [sentinel] Review follow-ups (knowingly left)
- **No public pause-reason accessor.** `_operator_in_control` reads `PauseController.reason` or, failing that, `_reason`. Core (frozen, one owner) should expose `PauseController.reason`. Until it does, a rename of `_reason` silently disables the operator-pause check; the lease and halt checks still hold. Test: `test_operator_pause_is_never_resumed_by_a_first_aid`.
- **Same hole in the executive's own alarm path (outside this track).**
  - `Executive._run_reflex` and `_run_skill_reflex` call `_ensure_running` without checking for an operator pause, so the realtime-tier reflexes have the defect fixed here for the sentinel.
  - The Supervisor track should guard `_ensure_running` with the same check.
- **The watchdog's `alarm.falling` has no physics check (outside this track).** The sentinel now drops implausible hits. With the flag off, the executive still pauses and re-plans on a single misread. Way out: move `max_fall_drop` into the watchdog's `_falling`.
- **The water clutch reflex pours on gap 0.** Standing still counts as gap 0. The sentinel no longer fires on misreads, but a planner-chosen `water_bucket_save` while standing still pours water. Way out (motor track): require two descending reads before `use`.
- **Held non-sentinel alarms are named in the note, not re-dispatched.** Their advisory reflex (for example `reflex.breath_avoidance`) is not pushed while a response runs. The gates still offer it from the HUD (request 13 stopgap). Way out: a public executive seam to replay held hits after the freeze.
- **Physics-check slack is not tuned on live F3 traces** (factor 1.25, +2 ticks, +0.5 blocks). It assumes the IGT estimate never under-counts by more than 2 ticks per capture. If it does, a real fall is caught one capture later; it is never missed. Re-check on recorded agent_view.jsonl.

## 2026-10-07 02:50 [detector] Hazard detector (rsg/training/hazard_detector.py, hazard_collect.py)
- **No model trained on real frames.** The collection run is queued (markers/detector_queued) and the memory gate deferred even the synthetic smoke. The detector stays unconfigured, so perception stays classical-only.
- **TorchScript on Python 3.14 is deprecated.** torch 2.14 warns that `torch.jit.trace`/`load` "may break" on 3.14. It works today: the parity error is under 1e-4 in the export test. Way out: install onnx and onnxruntime and export ONNX for `OnnxDetector`, or pin the export test as the canary.
- **`PracticeCollectBackend` and `run_practice_collection` are untested live.** Unverified assumptions:
  - `labels.snapshot` returns the message dict;
  - `world.command` with `as_player=True` resolves `^` local coordinates;
  - fireballs summoned with `power:[0,0,0]` hover;
  - the window capture is the same image as the frozen framebuffer.
  The first live run must check the per-class counts and `skipped`. If `unstable` dominates, captures are not settling after the tick step.
- **Summoned hazards are not natural scenes.** Hovering fireballs and arrows show no motion blur, and mobs stand close together. Mitigation: mobs keep their AI and the world steps 2-12 ticks per shot. Real attempt frames should be added later. The hook already exists: TRAINING attempts plus the label stream, through `label_source.FrameAligner`.
- **Arrow, fire and lava labels depend on the mod's projection.** Lava is labelled per block, so a lava sea at merge `none` gives many boxes. The class map does not merge them. Check the per-image lava box counts after the first collection and consider `labels.merge`.
- **[live 03:10] `survival.threat_response` with no mob class can run to its 120 s timeout three times** before the supervisor's loop detector stops it (I1: 360 s of IGT). The landing-frame fix removes the trigger that was observed; the skill still has no early exit for "nothing seen, no further damage". Wanted: end with `survival.no_threat` after one check-six with no detection, no subtitle and no further damage within a few seconds (survival owner).
- **[live 03:10] S1b_iron_kit uses kit `night` + /give** (a bed and bread the S1 exit would not have; no wooden tools). Replace it with a dedicated `s1_exit` kit at the next mod rebuild.
- **[live 03:35] `overworld.descent_done` / the staircase failure detail drops the motor detail.** "stopped at y 120 (motor.aim_not_converged)" without look_to's error, gains, refused turns or `stale_reads`. I3 had one aim stall on a snowy peak that cannot be diagnosed from the logs. Carry `MotorResult.detail` into the descent's stop reason (skills owner).

## 2026-10-07 04:25 [live] Screens left open by cancelled GUI primitives (from C1)
- Fixed only in `motor.read_full_inventory`. `craft`, `smelt`, `furnace_collect` and `chest_put` / `chest_take` open a screen and close it at the end, and were not audited for the cancellation path.
- The Commander packet does not surface "screen open" when skills fail `perception_unknown`. In C1 the planner looped wait/reread for ~2 min of wall time.
- F3 OCR fails on snow (white text over a white background), giving "dimension unknown (F3)". Perception owner.
- Direct arm: a "gather failed 3x" circuit breaker hands the coded scheduler 3 decisions, and one coded `craft_kit` decision ran ~290 s IGT (D1). Coded takeover decisions have no IGT cap of their own.
- `survival.eat` is offered with no food in the inventory and fails `survival.perception_unknown` in 5-9 ticks. It happened 5x in D1, 3x+ in C1 and 2x+ in C2. Each failure costs a decision and can count toward a "failed 3x" loop replan. The supervisor's INV-E eat offer should check that food is held.
- Direct arm: 14 repair rounds in D2, mostly "actions: at most 3" (Sonnet answers 4+ actions) and `mine_target expect=` with an empty value. Each repair is an extra Sonnet call (~4 s of wall time).

- **[05:18 perception] Crosshair-lava plane applies to the whole region.** `lava_surface_plane` measures every pixel of the lava region that covers the crosshair to that cell's surface. A blob that joins a pool to higher lava (a lavafall seen in the same region) would read the higher part too far. Way out: split regions at strong vertical gradients, or apply the plane only to pixels at or beyond the crosshair row's depth.
- **[05:43 perception] Verified-cell match margin.** `LAVA_CELL_MARGIN` = 1 block treats lava next to an F3-verified cell as the same surface. Lava one block off at a different height (a step in a cave lava lake) would be measured to the verified surface. Way out: require the region's pixels to lie on the projected surface plane (a homography check), or verify more cells.
- **[05:43 motor] Remembered lava points never get corrected.** `motor.hazards` memory keeps earlier raised-plane lava positions for `hazard_memory_ticks` even after a reading measures the same lava farther away. That keeps `walk_to` refusing `lava_ahead` toward a pool already measured correctly. Way out: replace remembered points that fall within a fresh region whose plane is verified.

## 2026-10-07 06:34 [live] One unknown player slot blocks every count and craft
`count_in` (rsg/motor/primitives/gui.py) returns None when any listed slot is UNKNOWN, and `craft` turns that into `motor.screen_unreadable`. The vocabulary fix (DECISIONS 06:34) covers the early game's incidental pickups. Any item outside `ROUTE_ITEMS` (flowers, rare drops, nether pickups) would still stall crafting for the rest of a run. A better path is to read the hovered tooltip to identify the slot, or to report which slot is unknown so the planner can drop or move it. Neither is done.

## 2026-10-07 07:15 [live] A worn wooden pickaxe's slot reads UNKNOWN
F2 (FULL_to_nether, direct): the wooden pickaxe's hotbar slot read `unknown:` from about IGT 725 s, after about 45 uses. With the all-or-nothing `count_in` (entry 06:34), every craft failed `motor.screen_unreadable` until IGT 915. Suspect: `detect_durability` rejects a low-durability bar, and the icon match fails over the bar pixels. This is not diagnosed: the saved frames are downscaled and dimmed by a menu. No test covers a tool read at low durability against the real jar.

## 2026-10-07 07:45 [steward] Found in the end-of-night coherence review (not fixed: each needs its owner)
- **Core import-boundary test red (P1-1).** `tests/core/test_import_boundaries.py::test_dependency_direction` fails on two edges added tonight:
  - `rsg.calculators.eye_subpixel` and `rsg.calculators.precise_eye` import `rsg.perception.detector.camera` (calculators may not import perception). `camera.py` depends only on `rsg.core.units`, so the clean way out is to move the camera model (`CameraModel`, `camera_basis`, `direction_angles`, `pixel_to_offsets`) to a perception-free home (`rsg.calculators.camera`, re-exported from `rsg.perception.detector.camera` for the existing callers). Alternatively, `eye_subpixel` (a frame reader) belongs in perception and only the bearing math stays in calculators.
  - `rsg.worldmodel.search_bench` imports `rsg.skills.nether.geometry` (worldmodel may not import skills). The bench is an offline tool that simulates the skill's probe pattern; move it next to the other offline evals (`rsg/commander/`, which may import skills) and update `tests/worldmodel/test_search_policy.py` and the `python -m` path in DECISIONS 02:15.
  - Not done by the steward because both are owned files with a documented CLI path, and the core test file is frozen (it must not be loosened).
- **Default mismatch (P1-2).** `rsg.live run --arbiter` and `ModelsConfig.arbiter` default to `llm` (strategist + picker + vision). Every live attempt tonight passed `--arbiter commander` or `--arbiter direct`. A run started without the flag would silently test the legacy policy. Way out (user decision, DECISIONS 07:45): make `commander` the `rsg.live` default, keep `llm` as a named comparison arm.
- **`commander.survey` frames reach no model (P1-10).** `rsg/commander/macros.py` stores the survey frames in `ctx.extras["commander.survey"]`, but `rsg/commander/packet.py::contact_sheet` has no caller outside tests, so even with the extras-copy bug fixed nothing would read them. The op costs a look-round per call and returns only F3 evidence. Way out: either wire `contact_sheet` into the next packet after a survey (the Commander design, COMMANDER.md section 4) or drop the frame store.
- **Endgame flags unreachable live (P2-1).** `EndgameConfig` is read from `SkillContext.extras["endgame_config"]`; neither `rsg.live` nor the runner sets it, so `precise_eye`, `precise_f3c` and `ballistics_v2` can only be switched on in tests. Way out: one `--skills-config` JSON (endgame / nether / survival configs) on `rsg.live run`, recorded in the attempt row like `--commander-config`. Same for the sentinel's env-only switch: add it to the attempt row's flags (today only notes.json records it).
- **Ops toolbox drift (P2-4).** The attempt launcher, recorder, stop check and scoreboard used all night live in `scratchpad/live/night/` (not in the package, not tested). The milestone timeline is now `rsg/live/timeline.py` (tested); `sb.py` should call it. The 2026-10-06 bring-up toolbox `scratchpad/live/ops/` (last used 10-06 16:23) is superseded by `rsg.live` / `rsg.live.bench` and should not be extended.
- **[08:05] Full-suite run (P0-2).** `pytest tests` minus training, policy_vpt and policy_rocket (skipped: the memory gate showed 1.4 GB swap free), in two runs: the decision-layer suites (commander, live, supervisor, worldmodel, arbiter, runner, core boundaries) 1 failed / 1010 passed, and everything else 40 failed / 4098 passed / 94 skipped. That is 40 distinct failures, because the core boundary test ran in both. Failures by cause:
  - 19 portal set pieces (`tests/skills_overworld/test_portal_scenario.py`, `test_portal_failures.py`): `portal.prepare_pool` -> `build_scaffold` -> `Builder.clear` -> `break_target` refused `motor.refused_underfoot`. Traced on seed 1: feet x -28.734 and target x -30. The 0.3-wide hitbox reaches x -29.034, inside block -30, so the walk stopped 0.03 blocks too close to the scaffold cell. Portal files are unchanged since 10-06. The motor movement files changed 10-06 21:26-22:58 (`gait.py`, `move.py`, `hazards.py`) and are the first suspects. The S2 live stage (0/5) used the same skill.
  - `tests/skills_survival/test_threat_sweep.py::test_pause_tier_with_perception_lag`: magma_cube_lava 0/10 (`plug_failed: could not reach the wall (motor.no_progress)`). With tonight's `aim_stale_rereads` set to 0 it still fails, so the 03:10 fix is not the cause.
  - nether sims: `test_booth_barter_site[2]`, `test_spawner_bunker_site[1]`, `[5]` (`motor.f3_unreadable` then death), `test_warped_forest_hunt_is_safe[1]`, `test_gold_boots_from_each_source[ore]`; endgame: `test_end_crystals[3]`, `[8]`, `test_perched_dragon[3]`; integration: 3 sim-campaign tests (one dragon stall in 10 attempts).
  - facts and validation: `data/validation_results/V02...V21.yaml` (14 files written 10-06 05:20-06:32 by live validation runs) are read as shipped overlays. They flip facts to validated and change values, which breaks `tests/knowledge/test_facts.py`, `test_retrieval.py`, `tests/skills_endgame/test_facts_config.py`, `tests/skills_nether/test_facts_config.py` and `tests/validation/test_results_overlays.py::test_shipped_overlay_directory_is_clean`. Whether these overlays should ship is a validation-owner decision. V02 (shield vs bed blast) reports the same HP in both arms, which needs a look before anyone relies on it.
  - boundaries: `tests/core/test_import_boundaries.py` (P1-1) and `tests/practice/test_boundary.py` (`rsg/training/hazard_collect.py` imports `rsg.practice`; the training side may not import the client that adapts to it).


## 2026-10-07 09:30 [video] Attempt video follow-ups (knowingly left)
- The caption's "step" is the last `SkillStarted` skill. Commander and Direct sub-steps (the program line or primitive in flight) are not shown. A hook into the Commander handle would give a richer caption.
- `body.last_frame` is read from the sampler thread without a lock. This is safe while the body replaces the frame object on each capture. A body that mutated `pixels` in place could produce a torn video frame (cosmetic only).
- Retention deletes the PNGs that offline perception replays use (`*_full.png`). Any attempt worth replaying should have its frames copied out within 3 days, or `prune --days` should be raised for that root.
- The automatic prune covers only the director's `out_root`. Older roots (`live/segments`, `live/bench`, `live/overnight`, `live/tour`, `live/cmdr_tour`: 164 attempt folders, 3.8 GB of PNGs as of 10-07 09:30) need `python -m rsg.live.video prune <root>`. Nothing in them is older than 3 days yet; with `--days 1`, 13 attempts and 626 MB would go.

## 2026-10-07 09:45 [progression] Progression context follow-ups (knowingly left)
- **The ladder is the structureless route.** Structure starts (village, shipwreck, ruined portal, buried treasure) appear only through the done conditions (looted items satisfy milestones), not as their own tactics. A structure seen early still gets "logs, then stone" advice next to the card step about it. Way out: structure milestones gated on a CoordinateBook landmark of that kind, ahead of the structureless ones.
- **Time targets are estimates, not measurements.** The research gives 6-12 min to the Nether on a structureless start, and the supervisor deadlines give 8 and 12 min. The per-milestone split is ours. Re-fit it from `rsg.live.timeline` once three or more flagged attempts exist.
- **Spotter-based landmarks trust the spotter's distance.** They are unverified with a radius of at least 4 blocks. `goto` to them is only as good as that estimate.
- **[resolved 10:30 review: only in overworld_kit / no phase] "Fresh world" assumption.** An unread inventory in the first 60 s with no milestones counts as empty. Segment runs seed a declared kit, so it is known. A setup with `declared_kit=None` and a pre-filled inventory would get "logs" advice until the first reread.
- **[resolved 10:30 review: borrowing limited to chop rules in logs_that_burn; it also hit gold items via piglin_loved] `gather_rule` swaps the source for any self-sourced tag sibling.** That includes `crimson_stem` via `minecraft:logs`. The swapped rule keeps the oak rule's `dimension: overworld`, and `overworld.gather` refuses outside the Overworld, so the mismatch is harmless today.
- **Core `ow.dusk` deadline is 12523 ticks** (`rsg/core/data/phases.yaml`). The jar fact-check gives a bed usable from 12541 in clear weather. The ladder's rules use 12542, while the frozen core deadline was not touched (core data owner).
- **Card text still says "iron ore only below Y 64 (mountain faces never show it)"** (`data/cards/overworld_kit.yaml`). The fact-check softens this to "practically none above 64" (a lone block at 64 is possible). The ladder uses the softened wording; the card belongs to its own owner.

## 2026-10-07 10:10 [progression] Replay follow-ups (knowingly left)
- **Mountain descent has no tactic of its own.** At Y 100+ on a slope, walking down to low ground loses Y faster than a hand staircase, but drops above 3 blocks hurt and walk_bearing kept failing in S1b. Way out: a `biome: [*mountains*]` + `y_above: 90` tactic ("walk down the gentle side, never off an edge over 3 blocks, then staircase from the valley floor"). Measure it with the replay harness first (B41 point).
- **click_slot grid recipe is unverified live.** The stone-pickaxe fallback names crafting-table container slots 1-9 and result 0 (vanilla ids). Nobody has checked that the motor's `click_slot` uses those ids for the table screen.
- **One blind grader, two samples per arm.** The replay scores come from a single Opus grader and n=2 per point. Per-point differences of 1-2 points are noise (F65 swung 4 to 2 to 5/8 with unchanged context). Only the totals and the large per-point gaps carry weight.
- **The replay harness lives in the scratchpad** (`progeval/`: build, run, judge, rubric). It rebuilds ON packets from saved `request.json` files, so it covers both policies and keeps the run's real history. `replay_direct` rebuilds from state rows and starts with empty memory. Way out: move build.py into `rsg/commander/` as `replay_saved` (with a CLI) once the live A/B decides the flag.
- **[resolved 10:30 review: `interrupted (...)` reasons are neutral in `note_skill`] Interrupted actions count as failures in the skill record** (`FAILED (lan:supervisor_interrupt)`). They inflate failure counts such as craft_item 2/14. A supervisor interrupt is not the action's fault. Way out: treat interrupted reasons as neutral in `note_actions`, the way CANCELLED already is.

## 2026-10-07 10:30 [review] Progression / video review follow-ups (knowingly left)
- **Held-tool misreads.** A worn stone pickaxe can read UNKNOWN (the 07:15 durability-bar defect); after 3 such reads NEXT says "now: stone pickaxe" and suggests a craft. Accepted: the tool is near breaking anyway, and a craft costs 3 cobblestone. Fix with the perception durability bench.
- **Station retirement by count rise.** Crafting a new table or furnace within 6 blocks of a recorded one reads as "picked back up" and retires the landmark. Rare; a reread of the cell restores it.
- **Mined ore landmarks persist.** An iron / gravel landmark is retired only when the F3 reads that exact cell as something else; after mining, the crosshair lands on another cell. Per-kind cap 3 bounds it; no tactic templates iron positions.
- **After a death outside overworld_kit** NEXT shows the rebuild (logs first) beside the death-recovery note; it does not know whether the supervisor's corpse run is under way. The supervisor's directive still decides.
- **NEXT budget is the 3.5 chars/token estimate**, not the provider tokenizer; measured ON-arm inputs in the replay (10,896 vs 10,980 tokens per call) say the block is paid for by the trimmed card.
- **Video concat peak** briefly holds the parts and the joined file (up to ~2 x 150 MB) before the parts are deleted. Inside the 5 GB floor.

## 2026-10-07 10:35 [suite] Full-suite status after the P0-2 / P1-1 repair (DECISIONS 10:05 [suite])
Fixed with regression tests: the 21 portal set pieces (step-off tolerance), the threat sweep under perception lag (walk poll across two clocks), `nether.gold_boots` from ore (sim inventory list replaced under an open window), the 5 fact tests (overlays are validated facts), the core, practice and training-minter boundaries, the iron-axe fact drift. Still red, all deterministic, all failing on the 10-06 20:51 snapshot too (so not caused by the 10-06 21:26-22:58 movement edits or by tonight's work); each is a set piece whose timing or geometry the 10-06 afternoon gait rewrite changed:
- **`skills_endgame` `test_perched_dragon[3]`.** A breath escape (`dragon._walk_out`, never jumps) now steps down a 1-block ledge (the new gait sneaks only for a reason, and the sim's hazard channel reports drops of 2+ only), leaving the player at y 63 within 20 blocks of the perch; every stance walk back is `motor.blocked` because `gate.dragon.never_jump_near` forbids the step up, for all remaining perches. Way out: a walk option that refuses any step down (needs 1-block steps in the hazard reading or the F3 floor memory in the trusted path), used by breath escapes; or climb back in `_melee` while the dragon is away. Owner: endgame + motor.
- **`test_end_crystals[3]`, `[8]`.** The descent fix (column_fit_tol) moved seed 8 from "not back on the ground" to later failures (`bridge back: motor.place_unverified`, then "out of blocks after climbing 22"); seed 3 is knocked off a climb at y 75 and `_descend` walks off toward a water cell 7 blocks away (death). Way out: `_descend` must refuse a water cell that is not beside the current column (fall back to digging down or re-placing water). Owner: endgame.
- **`skills_nether` `test_booth_barter_site[2]`** (the group wanders off during a slower booth build: "3 batches without a piglin picking up"; the skill's own comment records this seed as build-time sensitive), **`test_spawner_bunker_site[1]`** ("5/7 rods after 32 observed kills": rods not collected), **`[5]`** (`motor.f3_unreadable` then death), **`test_warped_forest_hunt_is_safe[1]`** (`survival.cell_unplaceable`: every build attempt refused `motor.refused_enderman_look`). Owner: nether skills.
- **Flaky: `tests/integration/test_sim_campaign.py`** (3 tests share one 10-seed campaign): failed 2 of 6 runs today (steward 08:05; final lane 10:0x while the nether lane ran in parallel: seed 1 "stall level 3 ... in dragon"), passed 4 (baseline 08:35 and 3 repeats in isolation at 10:2x). Load-dependent (wall-clock timing in the campaign driver), not code-dependent. Way out: find the wall-clock dependency in the dragon phase driver.
- **Suite duration.** `tests/skills_nether` takes 26-50 min: ten `xfail` `test_spawner_bunker_acceptance_sweep` cases take 4-5 min each and `test_spawner_bunker_site[1]` over 4 min. A 30 min per-directory timeout reads as a hang. Run it alone, or move the acceptance sweeps behind the `slow` marker.

## 2026-10-07 10:45 [tree] Objective tree design: left open on purpose (docs/OBJECTIVE_TREE.md)
- **Commander strategy slot vs OR routes.** In v1 the Opus-only `strategy` (route, sub-goals) stays beside the tree's `choose`. Two places now hold a route choice. Way out: after the A/B, make `strategy.subgoals` tree node ids and drop the free route string.
- **Direct `notes` vs node notes.** The free scratchpad stays, so per-objective findings can still drift into it. Way out: if the A/B adopts the tree, cap the scratchpad and point REFLECT at node notes.
- **Structure-route alternatives are not templated** (village and shipwreck kits for overworld_kit). Only phases.yaml fallbacks and playbook branches become OR routes. The tree cannot offer a route that has no milestones.
- **Procedure steps need new `When` keys** (`screen`, `holding`, `moved_at_least`). The screen reading caps at `low_confidence` on uncalibrated layouts (requests.md 2), so a `screen` step may never read done and will go stuck. Accepted: code steering moves on after 2 more decisions.

## 2026-10-07 11:25 [tree] Objective tree build: knowingly left (DECISIONS 11:25 [tree])
- **Not run live; no offline model replay yet.** The build is tested on unit cases, fuzzed trees and the SimBody with scripted answers. The gate in docs/OBJECTIVE_TREE.md 10 (three-arm replay of the 20 points, op validity of 80% or more, longest same-failure streak of 5 or fewer) still has to run: `direct_replay` has the TREE arm (`objective_tree: true`).
- **Direct actions carry no node.** Every Direct result is charged to the active leaf. In the night replay the model was still gathering logs while the tree's active milestone was the first cobblestone, so cobblestone was flagged stuck at decision 8. Way out if the A/B shows false stuck flags: let a Direct answer name `serves` like a Commander step, or raise the per-milestone `budget.attempts` in progression.yaml.
- **Stuck is frequent with the attempt budget of 4.** The counterfactual replay of the best run (the model never saw the tree) flagged 6 stuck nodes and 4 code steers in 72 decisions, 13 and 11 over 143. Watch the false-stuck rate in the A/B before tuning.
- **Screen evidence takes low-confidence screen types.** The night run read `crafting_table` 519 times at `low_confidence` (uncalibrated layout), which is what lets `open_table` complete. A misread screen can complete such a step falsely; the next step's evidence (the milestone's own done) still gates the milestone.
- **Deadline locks last the whole attempt.** A route the supervisor switched away from is never offered again, even in a later phase. Fine for the 5 v1 routes; revisit if routes are added with repeating deadlines.
- **The trim keeps the skill record over `next` and siblings** (the design's fixed order). At decision #76 the two skill-record lines push out `next`, `blocked` and `siblings`. If the replay shows the model missing ready siblings, swap the order.
- **Flaky under load:** `tests/integration/test_sim_campaign.py` failed 3 tests once in a combined run while another workflow was editing skills; it passed 8/8 on its own (247 s). Not caused by this build (no tree code runs in the coded campaign), but not proven either.

## 2026-10-07 11:40 [slots] Unreadable slots and icon coverage: knowingly left (DECISIONS 11:40 [slots])
- **Bed, chest and shield have no template.** They are `builtin/entity` items, which the reader recognises only from captured templates, and this machine has none. They read UNKNOWN in every kit frame (bench: white_bed 0/8, chest 0/4). After the 11:40 fix an UNKNOWN slot no longer blocks crafting or smelting, but the planner cannot see a bed or chest it holds. Way out: capture them through the calibration flow from a practice-mod known inventory (`rsg.perception.hud.calibration`), or render the entity models from the jar's entity textures.
- **Chest transfers stay all-or-nothing.** `chest_put` / `chest_take` still fail on any unreadable player slot, because the transfer may need the unknown stack. Banking with a worn tool or an unknown pickup in the inventory fails by name. Way out: the same set-aside rule as craft, applied when the item being moved is certainly in readable slots.
- **`read_full_inventory` still fails on a partial read.** It now names the slot ids, but survival and nether skills that `require` it stop on one unknown slot. Way out: return the counts as lower bounds with `complete: False` and let each caller decide.
- **Hotbar limits that stay fail-closed:**
  - a dark icon over a dark scene is capped at 0.5 (below the slot floor);
  - black wool is indistinguishable from a dark world through the translucent slot (bench: 21%);
  - 7 block items under a leftover hover highlight at GUI scale 2 read UNKNOWN 3/72 times.
  None of these is a wrong read.
- **The real-frame set is small.** It has 30 frames: 13 inventory or crafting screens from the 10-06 primitive bench and practice, 10 kit hotbars from the night, and 7 of F2's 0.5x evidence frames, flat icons only. No full-resolution frame shows a worn tool other than F2's (0.5x). Way out: save one full-resolution frame per inventory read in the evidence (`save_frame(scale=1)` when a screen is open) and add the frames to the labels. The labels in `data/perception/icon_bench_labels.json` were made by eye and checked against the oracle where one exists.
- **HUD read cost over noisy scenes.** A translucent empty slot with dark pixels now runs the full match: about +30 ms per HUD read on synthetic noise, and no change on gradient, bright or dark scenes. Measure on live frames (the `ms` field in the read logs) in the next runs.
- **The synthetic bench shares the reader's block model.** Its 3-D block results are optimistic about the projection, so real frames are the check for blocks (all 100% where labelled).


## 2026-10-07 11:55 [tree] Three-arm replay follow-ups (knowingly left; DECISIONS 11:55 [tree])
- **Ties, not gains, at single decisions.** With n = 2 per arm and point, a 1-point difference is noise. The B41 / H6 wins and the C32 / H7 losses happened with the same advice lines in both arms. A larger replay (n >= 4) or the live A/B is needed to tell the arms apart.
- **Code steering can choose cave lava next to a pool in view.** The pool counts only once it is a verified landmark. In 4 of the 6 S2 runs, code switches `lava_found` to `cave_lava` after about 5 lava_ahead / no_lava failures, before the supervisor's 3-minute deadline. At H1 both TREE samples chose `surface_lava` back. A model `choose` followed by a new stuck flag could ping-pong with code. Way out if the A/B shows it: do not code-switch away from a route whose own tactic holds on seen evidence (lava in view); block instead.
- **No procedure records an unverified pool.** The real S2 problem was the lava-ahead guard plus `find_lava` timeouts, and no split template addresses it. Way out: a `record_pool` procedure (look_at the lava until F3 targets it -> landmark verified).
- **Counterfactual cascade.** In the replays, the live model never steered, so code ran through every procedure (S1b: four splits and a route switch for iron_ore). Live, the model sees the tree and steers earlier. The stuck rate (58 episodes over 23 attempts) needs re-measuring in the A/B.
- **Schema validity:** TREE 46/56, NEXT 50/56, OFF 52/56. The extra TREE failures are ordinary action-argument errors (`mine_ores:false`, an empty `expect=`), not tree fields. Watch the invalid-answer rate in the A/B.
- **Replay cost is not live cost.** The TREE arm's shadow $ (2.59 against 1.70) includes cache writes for its new system prefix on every call. Live, that prefix is cached once per attempt. Compare cache-read tokens in the A/B.

## 2026-10-07 12:10 [tree] Adversarial review leftovers (knowingly left; DECISIONS 12:10 [tree])
- **Model `order` can still unblock a node code blocked** after repeated stuck episodes, once per 60 s IGT, which halves code's 120 s retry. This was kept because F94 (stone pickaxe back) was graded a good use. If the A/B shows a loop, gate the unblock on `stuck_n < STUCK_EPISODES` unless the progress key changed.
- **A blocked milestone with nothing else ready stays the active one** until `UNBLOCK_S`. This is pre-existing; the block shows "blocked" with its retry time.
- **The same-reason streak stat counts across unblock retries.** With no alternative work, a node can pass 5 over a long attempt. That is expected; read `stuck` and `code_steers` alongside it.
- **Procedure steps complete from a low-confidence screen read** (`open_table` / `open_furnace`). This is advice-level only and never a milestone, but a misread skips a step. Watch the A/B for crafts right after a false "open".
- **`opus_stuck` is once per node per attempt,** not once per episode as the docstring says. That is cheaper, but a node stuck again later gets no Opus call.
- **`expand` is limited to 1 per answer with no rate limit.** A model that expands every answer adds about 600 tokens per call. Rate-limit it if the A/B shows this.
- **`apply_rows` replays code `choose` rows as model ops** (`by` becomes model). This is resume fidelity only.


## 2026-10-07 14:00 [bugs] Cheap high-impact bugs: knowingly left (DECISIONS 14:00 [bugs])
- **The first response to an unexplained hit is unchanged.** With detections unknown, T3 seals blind; with too few blocks for a box it holds the shield until the budget ends. Only a re-offered cue (T3s, 30 s or older, nothing lost or heard since) ends at once, which saves the repeats (240 of I1's 360 s), not the first 120 s. The quick still-listen (T3q) was tried and reverted because it got the player killed in a tunnel with a zombie. Way out: once a seal or shield wall has taken no damage for `blind_settle_s` and the box cannot close for lack of blocks, end "unresolved, no damage" instead of holding to the budget; it needs its own sweep in `tests/skills_survival/test_threat_sweep.py`.
- **An unknown inventory still eats.** `food_held` says False only with a known inventory ledger (the hotbar alone cannot rule out food in the main inventory), and the supervisor's INV-E forces `survival.eat` with an unknown inventory. Fail-closed on purpose; the eat then fails on its own checks.
- **The block-broken signal is a heuristic.** A block that changes under a still crosshair counts as broken: a falling gravel refill does not, but water or a mob changing the targeted block would hold the guard off for one window. The step budget still caps it.
- **Water flowing in from the side after the floor look is not seen.** In the sim a turned staircase running beside a 3-wide flooded pocket broke a cell next to the water, the water flowed into the column after the look, and the step down failed `motor.no_progress` in the water. Way out: on `motor.water_ahead` turn away from the side the water was on (or back off one step) instead of the fixed right-then-opposite order.
- **Only `detections` is a declared need,** and only `spawn_survey` declares it. Other ops that lean on the detector (structure search, spotting) are not tagged; add `needs` as each is seen failing live.
- **The UNAVAILABLE line is in every live packet** until detector weights exist (about 40 tokens). It changes the packet text compared with the night's attempts, for every arm alike.
- **Aim + capture tick freeze is unproven live.** Bench `scripts/bench_aim_freeze.py`: 30-45% of a staircase step's sim IGT is spent aiming, but if the mod drops look events while ticks are frozen, aiming fails outright. Needs the live TRAINING micro-bench in DECISIONS 14:00 before any flag.



## 2026-10-07 14:41 [tools] Live toolbox port: knowingly left (DECISIONS 14:41 [tools])
- **The OS halves are untested.** Window listing, window images, launcher activation and the launcher click (Quartz mouse events) run only on the Mac with Terminal's grants. Their gates (`click_refusal`, `game_report`, `topmost_pid_at`, the pixel to point mapping) are tested; the event posting is not. The first relaunch that uses `rsg.live.launcher click` should be watched (capture before and after).
- **`window info` / `launcher status` open a Terminal job window** for a moment when the calling process lacks Screen Recording (`open -g`, no focus steal, the job closes its window). `--here` skips the relay.
- **Perception on evidence frames is lossy.** Attempt frames are saved at half size; `rsg.live.perc` upscales them (nearest) and says so. For exact reads use `rsg.shell.mod_frames grab` frames.
- **Flags recorded are the Commander A/B flags and the sentinel only.** The endgame config flags stay unreachable live (P2-1). Attempts before 14:41 have no `flags` field; the scoreboard shows `?` for them.
- **The scoreboard has no per-stage target lines** (the night's "Stage 1 target: >= 3 passes in the last 5 ..."). Write them by hand outside the generated block.

## 2026-10-07 16:30 [instances] Two practice instances: knowingly left (DECISIONS 16:30 [instances])
- **The footprint model has one calibration point** (instance 1, practice, render distance 12). The chunk terms (malloc and graphics per chunk column) are guesses until `rsg instances measure` has a lean instance; refit the constants in `rsg.live.instances` from the jsonl.
- **The legacy background path still looks the OS window up by title** (no `--instance`), so a window on another desktop refuses an attempt there and two windows are ambiguous. It is left unchanged because the day1 A/B is running on it. Way out: make `--instance 1` the default of `rsg.live run --background` and `rsg commander run` once that A/B ends.
- **Both instances share one token** (copied unchanged, as asked). After the port fix a misrouted client is impossible by configuration, but not by authentication. Way out: a fresh token for instance N in `make_instance` (`--new-token`), once nothing else reads instance 1's token for instance 2.
- **The world copy is a snapshot of a world being played.** Files are compared after the copy and re-copied until identical, but a chunk the game holds in memory and saves later is the older one. Refresh with `make_instance.py --n 2 --force` while instance 2 is closed (it re-copies the world only).
- **The memory guard's swap criterion is weak on macOS.** Swap grows by adding files (total 12.3 GB -> 15.4 GB this afternoon), so "swap free" can rise while pressure worsens. Kept as the requested rule, next to `memory_pressure` free %. Consider the compressor size or swap-in rate as a third signal.
- **No per-instance window title tag.** Both windows read `Minecraft* 1.16.1 ... | RSG PRACTICE`; lookups select by java pid. Way out: a mod config `window_tag` appended to the title (needs a mod build).
- **`rsg commander run` builds escalation from `--escalation opus` by default**, which overrides the 14:40 Fable default for that CLI. `rsg segment ab` defaults to `--escalation fable`. Align `rsg commander run` (not changed here: another track owns it).
- **An odd `--n` is unbalanced** (one arm gets an extra round on one instance); the record says `balanced: false`.
- **A window on another desktop has not been tested live.** PRACTICE_MOD.md asks for a corner of the window to stay visible because App Nap can throttle a hidden client. ModGameWindow reports `on_screen` always, so the mod's fps (`ModInputGuard`: under 20 fps for `low_fps_s`) is the only guard left. At the 30 fps lean cap there is little headroom. Check: `rsg instances status` fps with instance 2 on another desktop. If it is under 20, keep a corner visible.
- **Starting instance 2 on instance 1's desktop breaks legacy runs.** Without `--instance`, the next attempt's `WindowFinder.find()` raises `AmbiguousWindow`, a refused attempt in the day1 A/B. Attempts already running keep their window id and are not affected. The setup doc says to start it on another desktop. Way out as above (`--instance 1` default).
- **Two A/B slots on `practice_lean` both run `derive_render_variant` within the 5 s stagger.** The copies are the same, so the race is harmless unless a save is not atomic. Way out: derive once in the A/B preflight.
- **The lean "same look" is not pixel-identical.** Render distance 8 brings fog and the terrain edge closer: 128 blocks instead of 192. Minimal particles remove block-break and eye trails. HUD and GUI geometry are unchanged. The vision prompts do not depend on distant terrain in S1/S1b. Revisit for exploration and eye stages.

## 2026-10-07 16:20 [ab] Day-1 policy A/B: knowingly left (DECISIONS 16:20 [ab])
- **Aim-gain gate right after F3 opens.** Attempt 20261007-153722-commander was refused with a 38 deg residual: the director had pressed F3 about 1 s before the sweep. An isolated rerun of the same sweep (`scripts/diag_aim_calibration.py --gate`) and the next attempt both measured 6.667 counts/deg with residual 0. The likely cause is a stale or partly drawn facing read on the first frames after F3 opens. It was not reproduced, so nothing changed. Way out: run `scripts/diag_aim_calibration.py --full-gate ../live/checks/calib_diag` with F3 closed first. If it reproduces, confirm the start facing by two consecutive equal reads.
- **Commander budget default.** The parity budget is passed per run (`--commander-config`). The default still rations the Commander ($5 per IGT hour), unlike Direct ($60 per attempt).
- **`scripts/diag_aim_calibration.py`** sends camera turns (live driver only, pause off). Keep it out of automated runs.

## 2026-10-07 17:00 [direct2] Direct v2 design: knowingly left (DECISIONS 17:00 [direct2]; docs/DIRECT_V2.md)
- **Design only.** Nothing in `rsg/` changed. The probe is a scratch script over saved packets (no game input). The build plan is DIRECT_V2.md section 5.
- **`scan` and fast `look` depend on the motor-fixes workflow** (instant frozen sweep, aim speed). Until they land, `scan` compiles to `commander.survey` (100-tick timeouts live), so an A/B before then measures the motor, not the policy.
- **No resume after a CLI crash.** `--no-session-persistence` keeps transcripts off disk, so recovery is a SEED restart from the code-held summary and the last K steps. Anything the model held only in context since the last summary is lost.
- **Thinking text is not visible** through the CLI stream (only `thinking_tokens` estimates). Auditing why a step was taken relies on the answer's `reasoning` / `plan`.
- **Effort is fixed per session** (no per-turn effort control in the SDK). A different effort for reflection turns would need a rotation or `set_model` tricks; not designed.
- **Max plan usage.** With Fable on every step, an attempt reads about 10M cached tokens. The usage latch falls back to the coded scheduler; a usage-limit hit mid-A/B ends the round (runner already stops on it).
- **The `ClaudeSDKClient` task-group constraint** (one async context) is handled by a SessionActor task. A planner call from another loop or thread would deadlock; the tests must cover it.

## 2026-10-07 17:25 [anchors] Spawn anchors: knowingly left (DECISIONS 17:25 [anchors]; docs/ANCHORS.md)
- **Instance 1 has no goldens yet.** It takes them at its first S1 attempt per anchor, or run `python -m rsg.live.anchors prepare --instance 1 --mutate` while it is free. Then run `python -m rsg.live.anchors goldens` to confirm both copies generated the same terrain (worldgen from one seed is expected to match; it has not been measured on a freshly generated region).
- **The site restore covers radius 32, y -8..+24 around the anchor.** An attempt that wanders further leaves chopped trees and crafting tables outside it. Anchors are 250+ blocks apart and the audit (radius 64) reports such leftovers at the next setup, but nothing removes them. Way out: a larger box, or a golden per visited chunk.
- **Block entities and entities are not restored.** Chest contents, signs, mobs and dropped items beyond 64 are untouched. None are expected at the clean anchors.
- **Natural drift.** Grass spreading, leaves and saplings show up as a few changed blocks and get reverted. That is harmless, but a golden taken during rain or snow could freeze snow layers into it; the clean anchors are temperate.
- **The bench still samples around raw structureless variants 0-7**, including v0 on the lava pool and v1 on the peak (`rsg bench run --anchors`). It has its own per-trial restore and spot checks. Way out: point `BenchTask.spec` at `anchor_set="s1_clean"`, measured against the current bench baseline first.
- **`spawn.structureless` itself is unchanged in the mod.** It only refuses a fluid directly underfoot. A spot next to lava (v0) or on a peak (v1) still passes, so use the anchor sets for fresh starts.
- **There is no full world reset.** A pristine world needs the game closed and `saves/New World` replaced from a backup; no backup was taken before today's scenarios.
- **The staging step** puts the player at structureless v2 (spawn chunks, near 4 old crafting tables) for under a second before the teleport.
- **`anchors survey/scan` judge the ground from the highest non-plant block.** Over water they report the water as ground. They no longer put the player there (the 17:07 drowning), but the candidate rows still need reading with that in mind.

## 2026-10-07 17:40 [direct2] Direct v2 build: knowingly left (DECISIONS 17:40 [direct2]; docs/DIRECT_V2.md section 7)
- **`scan` rides on motor-fixes' `instant_sweep`** (landed 18:20, `rsg/motor/sweep.py`). Whether look events apply while ticks are frozen is not verified live yet; the sweep falls back to unfrozen turns by itself. `direct.scan` keeps a `motor.look_to` sweep only for when the import fails.
- **Not yet run live.** Untested live: the session inside the TRAINING think pause, the director's session close, and the sound watcher on real frames.
- **The SOUND ring trusts the subtitle reader's fade age.** One sound replayed within 1 s of its last report is merged with it.
- **`clear_path_to` walks 5-tick steps with one jump retry.** It has no pathing: a 2-high wall, water or a hole edge ends it with `direct.blocked` / a hazard refusal, and the model must re-plan.
- **Tool choice is a rough name table** (`tool_kind`). It picks only from the hotbar and never opens the inventory.
- **The flags cell of a results row does not list v2's implied flags** (progression context, sound, clean inventory). The arbiter name `direct2` implies them.
- **The SDK actor must be used from the loop that opened it.** A call from another thread or loop is not supported and not tested.
- **The offline gate is 1.5 of 2.** 033 did not `clear_path_to` the far trunk (it dug stairs toward it instead). Watch for this on the A/B.

## 2026-10-07 18:15 [motor-fixes] Motor fixes: knowingly left (DECISIONS 18:15 [motor-fixes])
- **Looks while ticks are frozen are not verified live.** The mod applies look events in `MinecraftClient#render` (not a tick), so they should apply while frozen; offline only. The sweep checks every frozen view's F3 facing and runs later sweeps unfrozen if they disagree (`port.freeze_ok`). First live TRAINING attempt: check the "vision ring: N views in X ms (frozen)" trace and the run.log for "instant sweep: ... later sweeps run unfrozen".
- **The live timing is modelled, not measured.** The 135 / 267 ms figures come from a fake client with the live frame latency. Measure on the first live sweep (the trace line above).
- **The two frame counters are not used.** `input.status` counts frames at the render head, frame headers carry `LabelComponent.currentFrame()`; the sweep orders by wall clock instead (`wall_ms >= ack + 1.25 render periods`). A mod op that returns the frame counter after queueing input would make it exact.
- **Deep drops need the F3 probe to have looked at the landing.** On a complete (simulator / state) reading the walk does not glance down, so 4-5 block drops are only taken where the probe already saw the landing; mountains are otherwise descended 3 blocks at a time.
- **The flower veto is colour only.** A red-mushroom block, red wool or a redstone block next to real lava could veto a small lava region; the block-light check still covers the walk / alarm side but not a far sighting.
- **Block-light refutation trusts the F3 light line.** A misread "0 block" next to real pixel-only lava would hide it within 2 blocks; the targeted-fluid line still stops a walk at the edge.
- **`reach_trunk` tries at most 4 logs below the seen one** and only straight down the column (a leaning acacia / dark-oak trunk falls back to `reach_cell`).
- **Not done:** an aim-to-confirm step for pixel-only lava (look at it, read the fluid line) in the walker; a per-call cap on re-approaching the same spotter target across separate skill calls (the cap is per gather call).

## 2026-10-07 18:45 [motor-fixes] Review fixes: knowingly left (DECISIONS 18:45 [motor-fixes])
- **The fall carry is modelled at walking speed (0.22 b/t), capped at 3 blocks.** A sprint (not used by `walk_to`) or a knockback carries further. 1-2 block steps are not carried: they can still overshoot about 1.5 blocks into an unseen hole, as before 18:15.
- **More glances at deep edges.** A 3+ block step down now waits until the probe has seen where the fall lands. Where that is hidden (under an overhang), the walk sneaks at the rim and ends `motor.blocked`, not in a blind drop. Watch `gait.edge_probes` / `glances` on mountain descents.
- **A harmless-fall sample is judged on the drop so far.** A long fall is HOLD until its measured drop passes about 5 blocks, then PRESENT on the next sample. The water clutch starts about one sample later than when 3.3 blocks counted as a fall.
- **Client light can lag right after a teleport or a chunk load.** A freshly loaded chunk can read "0 block" next to real lava for a moment, and the light gate would then drop a pixel-only sighting within 2 blocks. The targeted-fluid line and the sentinel's LAVA_IN still apply.
- **The sweep still orders frames by wall clock.** `ack + 1.25 render periods` assumes a steady fps. A frame that renders slower than that can show the old facing. It is labelled with its own F3 facing, so it is still correct, and only half or more mismatching views turn the freeze off.

## 2026-10-07 19:00 [direct2-replay] Sequence replay: knowingly left (DECISIONS 19:00 [direct2-replay]; docs/DIRECT_V2.md section 8)
- **No craft-loop sequence.** No saved Direct calls reach crafting. The night's FULL_to_nether files are gone. Rebuild one from the first direct2 / direct live attempt that crafts.
- **The replay feeds recorded outcomes.** When v2's own plan differs, the turn says the recorded actions ran. v2's context then carries plans that never executed, a handicap live does not have. The scores are decision quality, not pass rates.
- **The replay packets have no NEXT block.** Live v2 has it on, and the recorded packets predate it. They also have v1's INVENTORY, not the clean one, and no scan thumbnails (a scan's outcome is the recorded one).
- **Grader noise is about ±0.4 overall.** Absolute numbers shift between gradings (v1s 2.8-3.3). Compare arms only within one grading.
- **tuned2 leans on `approach`.** It is used in 24 of 41 steps. Watch its record on the live A/B.

## 2026-10-07 19:20 [direct2] Adversarial review: knowingly left (DECISIONS 19:20 [direct2]; docs/DIRECT_V2.md section 9)
- **API image limits not confirmed for Fable through the CLI.** The caps (80 images, 20 MB of base64 per session) are
  conservative guesses. Read `summary.json` commander.direct2 (`chapters`, `lean_seeds`, `restart_reasons`) after the
  first live attempts.
- **The director closes the session after `_record`.** If writing the record raised, the CLI process would live until
  the Python process exits. Move `handle.aclose()` into a `finally` when the director is next touched; it belongs to the
  cleanup workflow's area.
- **One empty temp dir per attempt** (`ClaudeSessionProvider.workdir`, `mkdtemp`). Harmless; never removed.
- **The world freezes while a step is re-asked.** The worst case is about 6 min wall per step (90 s timeouts across
  restarts) at no IGT cost.
- **`max_turns=4` per session option.** The 5-turn real check passed, so the CLI counts it per query. Re-check if the
  CLI changes.
- **The SOUND front cone is fixed at 60 degrees** (cos 0.5, as the state body's fact). It ignores pitch: a sound far
  above or below can get an arrow while it is "ahead" in yaw.

## 2026-10-07 19:25 [restart] Motor restart smoke: knowingly left (DECISIONS 19:25 [restart])
- **Not run live yet.** At 17:49:48 and 17:49:52 both games were saved and quit to the title screen by hand, and they are still there at 19:21. The first attempt (20261007-182135-coded-i2) died at setup with "no world is loaded" and is marked invalid (infra). As a result, none of the motor-fixes 18:20 items is verified live: the frozen instant sweep in TRAINING, the leaf-blocked approach, 3-5 block drops, harmless-fall sentinel, and the lava rejection on snow.
- **Leaves site is natural, not built.** The `leaves` check relies on short oaks at `s1_clean[4]`, chosen offline. If `overworld.gather` picks a trunk without low leaves, the check passes without exercising the fix. Read `crosshair_scans` and the gather trace.
- **Fall meter samples at 10 Hz.** `FallMeter` sees landings at about 10 Hz from `on_ground`, so it can merge two quick drops into one.
- **Uses executive internals.** The probe calls `Executive._execute` / `_monitor_loop` / `_context` directly, so a rename there breaks the tool.


## 2026-10-07 19:40 [advisory] Advisory control: knowingly left (DECISIONS 19:40 [advisory]; docs/ADVISORY_CONTROL.md)
- **Not run live.** Every number in ADVISORY_CONTROL.md section 6 is still to be measured. First check in run.log /
  summary.json:
  - ADVISE lines;
  - `commander.advisory` (`yields`, `checks`, `insisted`, `interlocks`);
  - YIELDED rows.
- **A sliced skill restarts, it does not resume.** `gather` / `walk_to` lose their internal state (scan results, the
  path) at each 20 s slice. If live shows re-scans eating the gain, add a resumable skill protocol, or a per-op slice
  (`slice_s` per watch op).
- **The Commander program loop** keeps FAILED for guard trips and has no time slices: only Direct has YIELDED. Port
  `_yield_why` to `CommanderPlanner.on_outcome` if the Commander arm is kept.
- **A false `lava_in_view` still costs a model turn.** The pause-tier alarm still freezes and stops the skill; only the
  substitution is gone. If false alarms dominate, demote `alarm.lava_in_view` to `warn` without a freeze (alarms.yaml
  owner).
- **`use_skill reflex.*` works only while the reflex is on offer** (forced, situational or alarm). Otherwise the gates
  remove it as `filter.excluded_namespace` and the step is REFUSED with that reason.
- **Skill-internal give-ups are not audited:** timeouts, "no stand", refusals inside `rsg/skills/**`, and the motor's
  drop / hazard refusals. They return reasons and are class B in spirit. A per-skill pass should decide which become
  "report and continue".
- **The CHECK turn trusts any repeated answer.** It does not compare the second answer with the first: any answer
  after a CHECK runs its soft findings. Fine for a strong model; compare actions if live shows blind repeats.
- **Interlock conditions are coarse.** `lava` uses the HUD lava overlay or fire, and `fall` trusts the sentinel. A void
  fall in the End has no interlock: the gate `gate.end.never_pearl_over_void` and the motor drop rule are the only
  protection.
- **The executive's realtime-tier reflex paths are unchanged** (class C in realtime); advisory control is designed for
  the pause tier.

## 2026-10-07 21:50 [advisory-replay] Offline replay: knowingly left (DECISIONS 21:50 [advisory-replay]; docs/ADVISORY_CONTROL.md section 7)
- **The replay cannot show the yields.** Every step is fed the recorded outcome; YIELDED, CHECK turns and 20 s slices
  are framing only. The live A/B is the only measure of what advisory control gains in play.
- **One grader, one grading.** Identical sessions differ by about 1.25 points per step; differences under that are
  noise. A second grading run (different seed) would tighten it if the live A/B is inconclusive.
- **The advisory arm does less per turn in places** (D/005-006 approach-then-replan, D/004 and D/008 single looks)
  and repeated a failed `mine_down` at E/014. If live shows the same, the ADVISORY_RULES text should say that a
  yield is not a reason to shorten the plan.
- **A/007: one advisory session walked back down a cliff at health 13** with the fall and sentinel advisories shown
  as refreshed "(now)" lines. Refreshed advisories render with "x2" / "x3" and no new trigger; if live repeats this,
  make a refreshed HIGH advisory re-trigger a YIELD line, not just a count.
- **Plan usage limits stop long offline runs mid-way.** The 20:39 run lost 6 answers and all grades to a 429; the
  tool now resumes with `--reuse`, but the answers of an interrupted session cannot resume (one persistent session
  per sequence), so a hit mid-sequence costs the whole sequence.

## 2026-10-07 22:30 [advisory-replay-opus] Knowingly left (DECISIONS 22:30 [advisory-replay-opus]; docs/ADVISORY_CONTROL.md section 7b)
- **Stale danger in the SUBSYSTEMS line.** `planner._subsystems` quotes the sentinel's last note with no age and no
  expiry, so a false "DANGER lava_ahead" stays on the line for the rest of the attempt (seen at E/026 while the model
  was drowning). Suggested fix, advisory-only so guarded stays byte-identical: show the note's age and fall back to
  "quiet since Ns" after `advisory.expiry_s`. Not changed now so the replay runs stay comparable; do it before the
  live A/B if possible.
- **Old WARN/HIGH lines may cost action_fit with Opus.** With Opus, advisory lost on step wins 14 / 27, mostly
  rescans instead of moves (B/015-020). A shorter expiry for WARN, or rendering only "(now)" lines in full and older
  ones as one count line, is the next thing to try if the live A/B shows the same.
- **Grader context.** The grader sees only fresh detector reports, so it called references to an 11 s old advisory
  "made-up" (B/015). Small bias against the advisory arm; add the advisory block to the grader's view in a rerun.

## 2026-10-07 22:35 [advisory-review] Knowingly left after the review (DECISIONS 22:35 [advisory-review])
- **Fixed, remove from 22:30:** the stale sentinel quote in SUBSYSTEMS (now aged, "quiet for Ns" after expiry).
- **The sentinel note's age is when the planner first saw it,** not when the sentinel wrote it (notes carry no IGT).
  The next decision follows a freeze at once, so the error is small; add an IGT to `SentinelHook.notes` if it matters.
- **Class D coded picks still act in advisory control** (provider error, backoff). They are reported now, not removed.
  If live shows coded picks during backoff hurting, make the backoff a NO_OPTION wait in the frozen world instead.
- **Yield thrash is possible in principle:** each new advisory key at WARN+ yields the running action. Keys are
  stable per finding (dedupe), but `classify_reason`'s catch-all key is `replan:<first 40 chars>`, so varying reason
  texts could yield repeatedly. Watch `advisory.yields` per IGT minute in the live A/B.

## 2026-10-07 23:50 [cleanup] Wave A2: knowingly left (docs/CLEANUP_PLAN.md A2; docs/CLEANUP_GATE.md "Wave A2")
- **Angle helpers not merged (A2-2, PK-2).** `rsg.worldmodel.spatial.wrap`, `rsg.calculators.pie_ray._wrap` and
  `rsg.runner.calibration_gate._wrap` compute `(a + 180) % 360 - 180`, range [-180, 180); `rsg.core.units.wrap_degrees`
  uses `fmod`, range (-180, 180]. They differ at exactly +-180 and in the last bit for ordinary inputs
  (`wrap(0.1) == 0.09999999999999432`), so swapping one for the other is not a pure change. The xz bearing is written
  four times (`spatial.bearing`, `ballistics.bearing`, `pie_ray._yaw_to`, `skills/endgame/geometry.bearing_to` =
  `wrap_degrees(bearing)`); pointing calculators, endgame and the runner at `rsg.worldmodel` for a one-line function
  would add a package dependency they do not have. Way out: the core owner adds `bearing_xz(fx, fz, tx, tz)` and
  `wrap_signed(a)` ([-180, 180), the `%` formula) to `rsg/core/units.py`; then each copy becomes an import with
  identical maths.
- **Different "fatal" sets in the nether (A2-7).** `skills/nether/endermen.py` `FATAL = {core.death,
  motor.f3_unreadable}` and `skills/nether/travel.py` `FATAL = {core.death, motor.fell, motor.f3_unreadable}` leave out
  `motor.took_damage`, unlike `DEADLY`. Probably deliberate (a hunt or a long walk tolerates a hit), but nothing says
  so; the nether skills owner should confirm and either name them or use `DEADLY_OR_BLIND`.
- **One-wave aliases to delete in wave B (B-9):** `rsg.perception.hud.context.FrameGeometry` (= `HudFrame`, also in
  the hud package's lazy exports); the re-exports of `nearest`, `bearing_of`, `estimate_position`, `horizontal_gap`,
  `cell_gap` from `rsg.motor.reflexes.skills` (now in `rsg.motor.geometry`).
- **`GameFrameKeeper` / `spotter_targets` / `_get` stay in `rsg.arbiter.vision_input` (A2-4 step 2).** The packet
  imports the private `_get`; moving them is part of B-2 with the direct2 encoder half.

## 2026-10-08 01:45 [cleanup] Wave B: knowingly left (docs/CLEANUP_PLAN.md B; docs/CLEANUP_GATE.md "Wave B")
- **P1-3 closed as not a defect.** `Executive._run_reflex` / `_run_skill_reflex` run only in the realtime tier, where
  `PauseController.pause` raises (`RulesetViolation`) and `resume` is a no-op, so no PauseController operator pause can
  exist for them to lift; the realtime operator stop is the OPERATOR body-lock lease, which a REFLEX lease cannot
  preempt. A test written for the fix could not even set up the pause. What remains is core's: `PauseController` has
  no public `reason` (the sentinel hook reads `_reason`); ask the core owner for the accessor.
- **Legacy path deletion blast radius (CLEANUP_PLAN D-2), for when an arm passes a stage.** Modules:
  `rsg/arbiter/{llm_arbiter,text_state,wire}.py` (+ the parked `jev`, `openjev`, `decision_model`, `random_arbiter`
  if the ablation slots go too), `rsg/arbiter/vision_input.py` (`encode_frame`, `targets_text`; `GameFrameKeeper` and
  the target readers moved to `rsg/vision_advisor` in B-2b), `rsg/strategist/*` (about 5,600 lines with the arbiter
  modules). Callers to cut: `rsg/runner/stack.py` (the `is_llm_kind` branch and the strategist loop), `rsg/runner/
  executive.py`, `rsg/runner/sim_campaign.py` (`scripted_llm` arm), `rsg/commander/simrun.py`, `rsg/core/{config,
  registry,guards}.py` and `rsg/core/data/rejected_claims.yaml` (frozen core: its owner), `rsg/supervisor/supervisor.py`,
  `rsg/calculators/tools.py`, `rsg/llm/{calllog,openai_client}.py`, `rsg/cli.py`, `rsg/live/{__main__,bench}.py`,
  `rsg/__init__.py`. Tests: `tests/arbiter`, `tests/strategist` (its client tests cover `rsg.llm` and must move, not
  go), `tests/integration/test_sim_campaign.py` (re-home on a commander scripted arm first), `tests/core/{test_config_
  assets,test_guards,test_import_boundaries}.py`, `tests/eval/{test_process,test_verify_run}.py`, `tests/live/{test_
  bench,test_segment_harness}.py`, `tests/runner/test_stack_parts.py`.
- **B-10 not done (skills-facing motor surface).** Skills import 18 names from `rsg.motor.primitives.{blocks,move,aim,
  gui}` in 40 lines (`CellState` x19, `probe_cell`, `aim_at_block`, `lava_near`, `assess_hazards`, `guard_use_target`,
  `pie_slice`, `screen_size`, `vertical_fov` ...; two import whole modules to monkeypatch in tests). Re-exporting them
  from `rsg.motor` would add a second import path for each without removing a dependency; the real step (skills go
  through the `Motor` facade) is a design change for the motor owner.
- **B-11 not done (sim-campaign flake).** A1-7 suspected the wall-clock respawn throttle (`executive.py` `_respawn`,
  `deaths.respawn_retry_s` 2.0 s). The sim advances IGT per executive cycle (pull pump), and under load a cycle is
  slower, so fewer ticks pass per throttled wall second: that weakens the hypothesis, and the flake has not reproduced
  since (8/8 alone, twice in A1-7), so no executive change was made without evidence. Instead
  the campaign tests carry `@pytest.mark.run_alone` and `scripts/gate_lanes.py` runs them with nothing else running.
  Way out if it recurs: record the seed's stall trace (IGT ticks of the death screen vs executive cycles).
- **B-5 scope.** One fact rule per hazard is in place at the reading level (ARCHITECTURE 0.4 table): lava via
  `rsg.motor.physics` in all four layers (the gates since B-4), health from `WorldView.hud`, falls via
  `rsg.motor.physics`. Not done: a computed-once `HazardFacts` / `Vitals` object (it would be a second mechanism next
  to the WorldView readings; revisit only if the readings diverge), unifying the no-progress *signal* into the packet
  (it changes guarded prompts, which must stay byte-identical for the advisory A/B), any threshold change (D-4).
- **B-12 not done (calibration attic).** `calibration/` is shared data in main; moving records needs a re-derived
  orphan list and the jar-gated suites run in main inside a merge window. Low value against the risk of moving a
  record a loader still reads by glob; left for a quiet window with the calibration owner.
- **Packet assembly across policies.** The packet is already one class (`PacketBuilder`) with one encoder; what differs
  is the planners' inheritance chain (P2-2 / D-1), deferred until the A/B picks the default policy.

## 2026-10-08 17:35 [study-early] F1 incident fixtures (BUILD-F)
- **Synthetic terrain in all four seed fixtures.** The v1 snowy peak (instance 1) has no golden and no capture. The
  stand-ins are hand-built from the evidence and the user's words. Way out: one live attempt per site with
  `commander.incident_capture` on, then `from-attempt` again.
- **The rose-bush fixture cannot fail in the sim.** The lava false alarm is a pixel-detector reading; the sim renders
  no flowers (`rose_bush` and `poppy` compile to grass). Way out: a frame-replay runner over the saved frames
  (0067-0076), or a live run.
- **Completion in run-sim comes from the skill Outcome**, not from R1 receipts: the runner installs no `ReceiptSink`
  (F1 must not import `rsg.skills`). Required receipt codes (`completion.code`) can only be judged on live rows for
  now. Way out (Evaluate step): install the sink through the planner wiring's extras key and read
  `sink.take(call_id).row()` as JSON.
- **Not built.** The optional incident table in `rsg/live/scoreboard.py` (`report` prints it instead), and the
  design's seeds N4, T1, N2 / N3 and the v1 scan (their attempts are not in `../live/attempts`).
- **The live trace has no broken-block list.** `broke` and `gain_within_broken` are *unknown* on live oracle rows.
- **The crouch fixture judges one call, not the loop.** The model's repeated choice needs a Direct replay
  (`live/checks/advisory_replay`).
- **Overrides are read at mod init.** Using `compile-practice` output needs a game start after the files are copied.
  `/tp @p` assumes a single-player world.

## 2026-10-08 17:36 [study-early] BUILD-A (R1, R2, R3, R6) knowingly-added debt
- **R6 thresholds are starting values.** The census has 11 attempts (5 with firings) and no spatial-memory run, so L2
  and the L1 dig allowance (160 ticks) are not evidence-set; re-run `rsg.commander.stuck_census` after the S1 A/B and
  re-set `commander.stuck.*`.
- **R2: only overworld.walk_to adopts requests in BUILD-A.** The gather loop (kit.py `gather_item`) adopts it in
  BUILD-C; until then a re-issued gather still rescans (its receipt says attempt 1).
- **R1: gather reports its gain only at its end.** `run.data` (item, gained) is absorbed when the call returns; a cut
  gather's receipt has no `gained.*` until BUILD-C writes `run.receipt.gained(...)` after each count in kit.py.
  The model still sees the inventory diff in the EFFECTS / history effects.
- **R1 receipts for non-SurvivalRun skills** (commander.*, direct.*, nether / endgame skills with their own bases) come
  from `Receipt.from_outcome` (code + reason, no numbers).
- **R3 IGT cap per request** (`progress.igt_cap_s` 600 s) is checked only by loops that call
  `run.progress.stop(have, now_s)` (BUILD-C wiring).

## 2026-10-08 18:31 [study-early] BUILD-C (R3 wiring, R4, R5) knowingly-added debt
- **The gather `at` seed is skill-level only.** `GatherParams.at` reaches the collect loop, but the DSL / Direct v2
  `gather ... at=` argument is not wired: adding it to `OPS["gather"]` changes the rendered system prompts (BUILD-A's
  prompt goldens) and needs `compile.py` (BUILD-A's) to forward it. Way out (Merge / Evaluate): add `at` to the gather
  OpSpec, render it only with `collect_loop` (as the planner already rewrites the gather budget line for R3), and
  forward it in `StepCompiler` for `overworld.gather`.
- **Soft breaks on the walk to a drop are not counted** (`walk_through` in drops.py passes no `broke` list); the
  receipt's `broken.soft` undercounts leaves broken while collecting.
- **Drop stand points still cost ~25 ticks per blocked walk** (motor `no_progress`) when the landing cell lies under
  the rest of a column; R4+R5 is not faster than R4 alone on the leaf fixture (43.8 vs 44.7 s). The wins are the
  confirmation, the fall line and the receipt numbers, not time. Measure on the live A/B before tuning.
- **Stance floor probes are capped** (`collect_stance_probes` 8 per target): a non-level stance is never walked
  unprobed, so on a hillside with many candidates the cheapest stances can be skipped for lack of probes.
- **R3's break budget across R2 attempts** compares the request's cumulative wanted breaks with the *current* call's
  count + slack (BUILD-A's policy); a re-issued gather asking for the remainder gets a smaller budget. (Closed
  2026-10-08 19:18 [study-early], review fix 1: the budget counts this attempt's breaks.)
- **The seed fixtures other than leaf_blocked_tree_loop are not gather tasks** (walk, sneak, lava alarm): R4 / R5 do not
  apply to them. Their terrain is still a synthetic stand-in (DEBT 17:35 [study-early]).
- **Pillar material** is the first held of `collect_pillar_items` (dirt, cobblestone, netherrack, stone...); the pillar
  block stays in the world.

## 2026-10-08 19:18 [study-early] Review A fixes: knowingly left
- **R6 is a fifth stuck detector beside the four it is meant to replace.** The supervisor stall / loop, the Commander
  IGT watchdog, the Direct no-effect streak + loop breaker (`DirectPlanner.noeffect_streak`), motor `no_progress` and
  the spatial warnings all keep their own counters and still act in guarded control; `StuckLayers` is fed beside them
  (monitor `begin_step` / `observe`, planner cycle and `_take_receipt`, Direct `on_decision`) and in advisory control
  only re-keys their advisories to its layers (`layer_of_advisory`). The same evidence is counted twice (a no-effect
  decision by `noeffect_streak` AND `StuckLayers.on_decision`; a failure by the failure index AND L3). Exit: when the
  A/B adopts `commander.layered_stuck`, each old detector is either deleted or rerouted to emit through `StuckLayers`
  (one counter per signal), detector by detector, under CLEANUP_PLAN D-3; until then the census
  (`rsg.commander.stuck_census`) is the way to compare them.
- **R1 codes and fixes exist only for the gathering loops.** Of the 292 registered reason codes, 283 map
  (`receipt.code_for`) to a receipt code with no registered description or default fix; only gather emits `owes`. A
  walk refused at a ledge gives `[DROP_AHEAD] failed: ...` with no remedy line (likewise craft, smelt and portal
  skills). The review finding was truncated in the hand-off, so its proposed fix is unknown. Way out: register codes
  with a one-line remedy for the early-game reasons the S1 attempts actually hit (start from `failure_events` over the
  2026-10-07 attempts), and give count-shaped skills (`mine_down`, `craft`, `smelt`) an `owes` from their params;
  measure what the model does with them on the A/B, not by inspection.
- **The L1 step deadline covers movement ops only** (`goto`, `approach`, `walk_bearing`) at the measured live
  1.5 b/s; `tunnel`, `find_lava` and the search ops have no estimate and no deadline.
- **A carried unconfirmed drop whose start-of-attempt inventory read fails** stays out of that attempt's gain even
  after a later read shows it (conservative: the request's earlier receipt reported it); the request total in the
  receipt still counts it.


## 2026-10-08 20:45 [study-early] Found by the offline evaluation (docs/STUDY_EARLY_GAME_EVAL.md)
- **R2 resumes to stale targets after it has moved down.** A resumed stone gather probes and walks to cells from attempt
  1's surface scan, recorded before the staircase went 5 b down. In 7 of 23 resumed 20 s slices it broke nothing.
  Way out: when `reverify` has `moved`, drop or rank down targets more than 2 b above the feet and dig the stone round
  the feet first. Or let `advisory.slice_s` not apply to count skills while `progress_stop` is on; R3 already bounds
  them.
- **R3 has no effect in advisory control.** `advisory.slice_s` (20 s) still hands every count skill back, whatever
  budget R3 sets.
- **R1 wrong numbers.**
  - craft_kit's receipt does not carry its inner gathers' breaks, routes and drops ("broke 0 target; routes 0").
  - The stone staircase (`dig_for_stone`) does not count its breaks.
  - A craft that made the item but ran past its budget reads `[TIMEOUT] failed` with "re-issue with a larger budget_s".
- **Not study items (same in both arms), for main:**
  - **craft_kit runs past its budget after the craft.** 56 of 88 Direct v2 crafts ended `FAILED core.timeout`; 42 of
    them had made the item.
  - **The repeat-failure rule refuses a re-issue that only raises `budget_s`.** Fixed 2026-10-08 [early-fixes]
    FIX-2 (DECISIONS 21:11).
  - **The coded fallback mines 80+ cobblestone and wears out the only pickaxe.** No detector, old or R6, called this
    stuck, because mining counted as progress.
- **Never exercised offline:**
  - R3: FRUITLESS_ROUTES, BREAK_BUDGET, IGT_CAP.
  - R4: NO_STANCE_IN_REACH.
  - R5: DROP_UNCONFIRMED, DROP_ABANDONED.
  - R6: L2 NO_NEARER.

  The live A/B is their first real test.

## 2026-10-08 21:11 [early-fixes] FIX-2 leftovers (failure index, budget-only retries)
- **The Commander's re-read path loses the timeout.** A step that ran out of budget with an UNKNOWN postcondition
  goes through the one re-read ([R4]); if the re-read says FAILED, `_fail` records reason class `verify`, not
  `timeout` (planner.py, the `verify_pending` branch). Seen on the sim: a 1 s gather with an unread inventory ->
  "AVOID overworld.gather at -: verify x1". So two such failures block a retry with more budget (verify is not a
  budget class), and they do not merge with the step's plain timeouts. Left as is: changing the class changes which
  failures merge into one key, so it changes when the `count >= 3` coded takeover fires in the Commander baseline.
  Exit: carry the step's own failure reason through `verify_pending` when the step itself failed.
- **The supervisor's LoopDetector keys on (skill, params) without the budget.** A third failure of the same call
  with an escalated budget is a "loop" (replan + cooldown of that call), so after two budget failures the budget
  escalation gets one real retry. Intended as the outer anti-loop; revisit only if live shows a third, larger retry
  would have paid. (Review 23:24: guarded only; the failure index itself now allows one escalated retry per key,
  `BUDGET_RETRIES`, in both control modes.)
- **1.5x is a judgement call** (`BUDGET_RETRY_FACTOR`), not measured: no live evidence of a retry between 1x and 1.5x.

## 2026-10-08 21:35 [early-fixes] FIX-1 leftovers (craft_kit timeout, receipts)
- **A cut call still reads `core.timeout` whatever it made.** The core's override path cannot know a skill's
  postcondition, and nothing above it reconciles: Direct's planner reports a craft that timed out as failed without
  reading the inventory for the asked items. FIX-1 removes the cause seen (the slow pick-up), not the reporting gap.
  Exit: on `core.timeout` of a craft (or any skill with a has_item expectation), Direct / Commander run the step's
  verify (one inventory read) and report the item as made.
- **`station_pickup_reserve_s` = 8 s is a judgement** from the sim (break by hand ~3.9 s + count-verified pickup
  ~1.3 s); live may break slower. A table left standing is used by the next craft call (station memory), but a
  later walk away from it leaves it behind for good. (Review 23:24: from farther than `station_walk_back_b` /
  `_dy` the next craft makes a new table from held wood instead of failing `no_station`; see below.)
- **`broken.staircase` counts every block the staircase broke**, dirt included, and one broken just before a
  hazard stop; it is not a stone count (`gained.cobblestone` is).

## 2026-10-08 21:49 [early-fixes] FIX-3 leftovers (coded fallback, pickaxe wear)
- **Live has no tool damage reading, so the pickaxe floor is inert live.** The pixel HUD reader detects the
  durability bar (`rsg/perception/hud/slots.py`, `Durability.remaining`) but `SlotReading.of` drops it, so
  `ItemStack.damage` is always None live; the sim fills it. Exit (perception owner): pass the bar through as damage
  (remaining fraction x fact `tool.durability`, about 1/13 resolution: 4-5 uses on a wooden pickaxe, under the floor
  of 8). A wear ledger counted by the skills was rejected: Direct's primitives break blocks outside the skills, so
  it is wrong both ways and a false stop cannot be overridden.
- **Unguarded wear.** Walking (an explore leg, `approach`) clears blocks with whatever tool the motor picks, ore mined
  by `mine_ores_in_view` (at most 6 a call) and Direct v2's own `mine_at` primitives are not checked against the
  floor. The model sees `tool_worn` only from the gather / staircase / kit skills.
- **The covering goal is the directive's.** Without a fresh directive (coded_rest after the planner stopped
  submitting, a stale epoch) the bound falls back to the next tool of the ladder, and past the stone pickaxe a kit
  call stays the exit-gate kit (budget capped). The legacy LLM picker's coded fallback (`rsg/arbiter/llm_arbiter.py`)
  does not use `decide_covering`.
- **A no-effect takeover re-runs the model's own action.** Direct's "N decisions changed nothing" takeover hands the
  coded scheduler a directive whose objective is the last action, so it re-issues it (the flags-off golden: a
  `direct.prims wait_ticks` takeover). Now reported to the model; whether that takeover should pick something else
  is a separate decision.
- **`cover_margin` 2, `cover_max_tick_budget` 2400 and `pickaxe_floor_uses` 8 are judgements**, not measured live.

## 2026-10-08 23:20 [early-fixes] FIX-4 leftovers (R2 resume re-check)
- **R4 hides the lower cell behind the upper one (the dominant advisory cost, both R2 arms).** collect.py
  `_lowest_in_reach` swaps a target for the lowest wanted cell of its column in reach without checking the eye can
  see it; for a block at the feet level behind one at head level `clear_sightline` fails and `take_stance` walks up
  to `collect_stance_tries` stances (`motor.blocked`, ~3 s each), often up a staircase step. Direct v2 @ advisory,
  pre-FIX-4: all flags off reaches the stone pickaxe 24 s sooner (median, 9 of 9 seeds) than R1 + R3-R6. Repro: the
  staircase case of tests/skills_overworld/test_fix4_r2_revalidate.py (25 s IGT for 2 adjacent cobblestone; its
  climb bound is 73, not 71, for this). Exit (R4 owner): break the occluding wanted block first, or swap only when
  the lower cell is on the line of sight.
- **R3 counters on a resumed receipt are the request's, not the attempt's** ("broke 4 target; routes 3" on a slice that
  gained nothing). The model may read them as this slice's work.
- **The rules are judgements:** `target_max_age_s` 45 s (two 20 s slices), `descent_b` 2 b and the stone ring (the
  first ring of `_sources_near`) are not tuned; ores and logs have no distance rule (a camera sweep is the expensive
  scan R2 saves). Live has no measurement of a resume at all.
- **Sim noise is the size of the effect.** Re-running identical code moved one seed by 56 s; a single A/B of 9 tree
  seeds cannot resolve a few seconds either way.

## 2026-10-08 23:24 [early-fixes] Review-fix leftovers (far stations, cover cap, escalations)
- **"Near" is geometric, not a reach test.** `station_near` is 16 b horizontally and 2 b up or down of the feet; a
  table on the level behind a wall or across a ravine still counts (craft_kit then walks or fails as before), and one
  3 b up a cliff does not. A camera `can_target` per wear check would cost a look before every mining action.
  Exit: use the motor's path cost when one exists.
- **A far table is left behind for good.** Nothing goes back for it; the station memory keeps it (a hint, probed
  before use), and a later craft away from it makes a new one when wood is held. One extra table costs 4 planks.
- **Discounting is judged on extra gathering only.** A far table with wood held is replaced even when the walk back
  would be quicker than the 4 planks are worth later (wood is cheap early; not measured).
- **`BUDGET_RETRIES` = 1 is a judgement**, matching the guarded LoopDetector's third-failure threshold. Each failure
  class counts on its own key, so a step that alternates `timeout` and `budget` failures at one target gets one
  escalation per class.
- **Endgame and Nether covering picks run at their full default budget** (triangulate 1200 s, booth_barter 600 s).
  Bounded by their own skill logic only; the covering report tells the model what ran.

## 2026-10-09 04:50 [portal-pure] Portal path leftovers (phase clock, perception model, Commander re-issue)
- **The phase clock never leaves `overworld_kit` in a model-led run.** Its exit gate wants a shield, a stone axe, a
  boat, a bed, 64 cobblestone and 245 food points; the ladder made shield / boat / bed optional (05e0054) and live
  FULL_to_nether attempts 005111 and 014042 ended in that phase. Skill outcomes now credit their milestones in any
  phase and `portal.entered_nether` credits from the F3 line in any phase, but the portal phase's deadline
  (`portal.surface_lava` -> the cave fallback) never arms, and every later phase's state checks (nether.*, pearls.*,
  fortress.*) still wait for a phase the run never reaches. Exit (phase-clock owner): a model-led arm advances the
  phase when a later phase's milestone is credited, or the exit gate drops what the ladder calls optional.
- **The sim's live-like hazard reading is an approximation.** `tests/skills_overworld/test_portal_pixel_hazards.py`
  (and `live/checks/portal_pure/tools/chain.py --view-limited f3r`) reports each visible lava cell with a coverage of
  about 30 % of the frame, confidence 0.5 and its position on the raised plane until an F3-verified cell lies within
  6 blocks. The live detector reports one observation per region (its nearest point) and matches verified cells by a
  1-block margin (P2-7). A first live run with the vision spotter off would show whether the seeds suffice.
- **`verify_lava` spends looks on the rim.** It grows the pool through neighbours of verified cells, interior first,
  but each non-lava rim cell costs one look (24 per sweep in find_lava, 48 in prepare_pool). A pool larger than that
  is read in part; the cast learns more cells as it scoops and re-records them. Looks are cheap in the pause tier
  (move-pause-check), unmeasured live.
- **The pool size rule counts surface cells.** A pool two blocks deep with fewer than 10 surface cells is
  `portal.pool_too_small` although it holds enough sources (pre-existing; the cast never scoops a lower layer).
- **Only Direct judges a cut step by its postconditions.** `CommanderPlanner.on_outcome` (the Commander arm) still
  re-issues a preempted `enter_portal` after the dimension change; its milestone / landmark verdicts are fixed by the
  same `_ledgers_now`.
- **Untargeted `enter_portal` trusts the record.** It walks to the nearest OW_PORTAL / NETHER_PORTAL record of the
  dimension (`attrs.lit` not false); a portal broken since is walked into and reported `portal_not_entered` with its
  coordinates.
- **A pool past the F3 line's reach.** find_lava walks toward a pixel sighting it could not read on F3 (a cue at the
  20 b reach along its bearing), but a raised-plane estimate a few blocks out does not move the walk far enough when
  the pool is 20+ b away: the far-pool sim reached the Nether 1/3 with the live-like reading (2/2 with the SimBody
  reading). Exit: walk the bearing until the F3 line reads lava, or the vision spotter's distance.
- **Frame sites on a slope cost walks.** prepare_pool walks to each candidate's pillar stand before probing it; on the
  S2 bank shape candidates on the bank side fail `motor.blocked` / "not solid" one by one (one canonical-order seed
  spent 78 s on a `portal.no_site` before its retry worked). Exit: probe a site's cells from where the player stands
  before walking, and order candidates by the floor height the pool sits at.
- **The walker's F3 glance is capped at 3 per walk.** Under minimal safety, pixel lava the F3 line has not read yet
  gets one look along its ray; a walk past several unread pools could still stop `motor.lava_ahead` on a raised-plane
  estimate after the third.

