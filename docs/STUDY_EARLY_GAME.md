# Study track: the early game (branch `study/early-game`)

Written 2026-10-08 17:00 [study-early] by the design step. Branch `study/early-game` in the worktree
`../rsg-agent-study`, cut from main `102949c`. Nothing here is adopted: every item ships behind its own
`CommanderConfig` flag, OFF by default, and is judged by the S1 A/B (ARCHITECTURE 0.6).

**Why.** The early game is our bottleneck. Our best stone pickaxe came at 915 s of game time (F2, Direct). The
Mine AI MCP run reached it at about 155 s (docs/research/MINE_AI_MCP.md §2). Part of that gap is hidden
information we will never have (§4 of the study: they read every loaded block). This track takes the part that is
**not** hidden information: how a skill reports, resumes, decides to stop, picks a stance, collects drops,
recognises it is stuck, and how a live failure becomes a test.

| Item | One line | Flag (`commander.<name>`) | Builder |
|---|---|---|---|
| R1 | One coded result shape (receipt) that the model reads | `coded_results` | BUILD-A |
| R2 | Skills resume after a hand-back or preemption instead of restarting | `resumable_skills` | BUILD-A |
| R3 | Gathering stops on progress (count met, N fruitless routes, break budget), not on a 20 s clock | `progress_stop` | BUILD-A (policy, guards) + BUILD-C (wiring into the loop) |
| R4 | One collect loop: dig from any stance within reach 4.5, leaves are ordinary breaks, no tree code | `collect_loop` | BUILD-C |
| R5 | Pending-drop lifecycle confirmed by the inventory delta from our perception | `pending_drops` | BUILD-C |
| R6 | Layered stuck detection that reports named reasons as advisories | `layered_stuck` | BUILD-A |
| F1 | Live failure -> scenario fixture; oracle + completion verdicts; "unexercised" | `incident_capture` (live capture only) | BUILD-F |

Contents: §1 the map of today's code (evidence), §2 shared rules, §3-9 one section per item, §10 interfaces,
§11 pixels-only legality, §12 ownership, §13 build order and the flags-off proof, §14 evaluation.

---

## 1. Where our code stands today (file:line evidence)

All paths are in this worktree (identical to main `102949c`).

### 1.1 Where a skill is preempted, aborted, sliced or timed out

| Mechanism | Where | What happens to the running skill |
|---|---|---|
| Body lease revoked | `rsg/core/skill.py:211-212` | `run_skill_call` cancels the task -> CANCELLED `core.preempted` |
| Cancellation token (supervisor, alarm, operator, Commander interrupt) | `rsg/core/skill.py:213-215`; executive `_cancel_running` `rsg/supervisor/executive.py:257-287`, alarms `:409-416` | CANCELLED with the token's reason (`supervisor.alarm`, `supervisor.preempted`, `supervisor.loop`) |
| Tick budget | `rsg/core/skill.py:216-217` | FAILED `core.timeout` |
| Abort conditions (Commander guards compiled to predicates) | `rsg/core/skill.py:218-223`; guards from `rsg/commander/monitor.py:493` / `:527-538` | CANCELLED `core.aborted` |
| **Override outcome carries nothing** | `rsg/core/skill.py:230-232` | `Outcome(status, reason, detail)`: no evidence, no ticks, no progress. Everything the skill knew is gone |
| Supervisor replan | `rsg/supervisor/supervisor.py:271-280` publishes `ReplanForced`; planner `rsg/commander/planner.py:348`, `:509-519` | Commander: replan trigger; the running step is interrupted (`monitor.interrupt`) |
| Advisory control: time slice | `rsg/commander/config.py:156` (`advisory.slice_s` 20 s); `rsg/commander/direct.py:580-587` | budget of a `watch` op (gather, approach, walk_bearing, mine_down) cut to the slice; the timeout becomes YIELDED (`direct.py:644-656`) |
| Advisory control: severe advisory | `rsg/commander/advisory.py:14-16`, `planner.py:282` | the step is interrupted, YIELDED |
| One automatic reissue after a preempt / cancel | `rsg/commander/direct.py:617-621` | same call re-submitted once: **a fresh skill run** |
| YIELDED hand-back | `rsg/commander/direct.py:667-676` | trigger text "re-issue it to continue" - but re-issuing **restarts** the skill |
| Direct v2 `gather` default budget 20 s | `rsg/commander/direct2_actions.py:97-100`, `:105`, prompt `:246`; `config.py:143` | gather's call budget is 20 s IGT unless the model asks for more |
| Commander count guard `no_progress(20s,1b)` | `rsg/commander/dsl.py:469` (gather), `:471` (mine_down); move ops `no_progress(8s,2b)` `:455` | CANCELLED `core.aborted` (guarded), YIELDED (advisory) |

### 1.2 What state is lost when a skill restarts

`overworld.gather` (`rsg/skills/overworld/kit.py:320-435`) keeps all of this in locals of one call:

* `skip` (cells that could not be reached or broken), `kit.py:354`;
* `dead_cols` (trunks whose approach failed), `:358`;
* `column` (the rest of a trunk above a broken log, probed before any new scan), `:359`;
* `legs` (exploration legs walked), `:353`, `:387-392`;
* `start` / `got` (the count baseline), `:351-352`;
* the scan result itself (`_sources_near`, a camera sweep of several looks), `:366`, `:633-650`.

On restart only the count survives, because the compiler re-asks for `count - have` (`rsg/commander/compile.py:379-383`).
Everything else is rebuilt: a new camera scan, a new trunk choice (often the same leaf-hidden tree that just failed:
the live S1 note at `kit.py:355-357`), new exploration legs. DEBT records it: "A sliced skill restarts, it does not
resume" (`docs/DEBT.md:388-390`). `run.data` (`rsg/skills/survival/base.py:81`, set at `kit.py:771`) and
`SkillFailure.data` (`base.py:55-63`) never reach the planner: `SurvivalRun.failed` (`base.py:168-178`) and
`MotorResult.to_outcome` (`rsg/motor/result.py:70-84`) drop them, because the frozen core `Outcome`
(`rsg/core/outcome.py:120-132`) has no data field, only `detail` (500 chars: the last 4 notes, `base.py:151-154`).

### 1.3 How gather / collect / chop decide to stop today

* **Count met**: `kit.py:361`.
* **Loop bound**: `mine_max_blocks_per_call` (24) iterations, `kit.py:360`, `rsg/skills/overworld/config.py:168`.
* **No cells and explore legs spent** (`explore_legs` 6): `kit.py:387-392`, `config.py:178`.
* **One failed approach per trunk** (`TRUNK_APPROACH_MAX = 1`): `kit.py:438`.
* **Clock**: the call budget (`overworld.gather` 1200 / 4800 ticks, `kit.py:780`), the Direct v2 20 s default, and the
  Commander count guard `no_progress(20s,1b)` (`dsl.py:469`). The guard already carries four exemptions grown from
  live failures (move 1.5 b, any other item gained, descent, a block broken, half a window while the crosshair is on
  a block: `rsg/commander/monitor.py:390-437`). It still cut slow single-block harvests (acacia, stone with a wooden
  pickaxe: `docs/DEBT.md:112`).
* **Skill-internal give-ups** (`overworld.unreachable` from `reach_cell`, `rsg/skills/overworld/common.py:614`;
  motor refusals) end the call on their own (`docs/DEBT.md:36`, C-2).

There is no notion of "fruitless routes in a row", no per-target blacklist that outlives one call, and no break
budget. Chopping is tree-specific: `reach_trunk` (`common.py:623-662`, one straight walk to 3 b, then the trunk's
lower logs), `trunk_base` (`kit.py:442-462`), `TRUNK_STAND_BLOCKS = 3.0` (`common.py:619`). Stances come from
`stand_candidates` with a **horizontal 3.2 b** limit (`common.py:505-518`), not the 1.16 eye-to-block reach of 4.5
(`rsg/motor/data/motor_facts.yaml:48-50`, read as `mc.facts.block_reach` in `rsg/motor/primitives/blocks.py:160-161`).
Leaves are cleared only along the crosshair line, at most 3 (`clear_sightline`, `common.py:531-564`).

### 1.4 How drops are picked up and confirmed today

`collect_drop` (`kit.py:465-497`): wait 8 ticks, then walk to the cell and up to 5 points round it, waiting 8 ticks
at each, until `count_items` rises. `count_items` (`kit.py:304-317`) reads **one HUD capture** and takes
`max(hotbar count, ledger count)` per item. There is no pending state: the next target is chosen right away when the
quick collection fails, a missed drop is never retried, and a drop resting on leaves or a lower log is simply lost
(the notes at `kit.py:430-434`, `:445-448`). `pick_up` (`kit.py:224-227`) uses the survival sweep
(`rsg/skills/survival/common.py:337`), which needs item detections the classical detector never makes.

### 1.5 What result the model sees

* **Direct v2**: an EFFECTS block (`rsg/commander/direct2.py:505-510`) of up to 8 lines, each
  `label -> RESULT (reason) [detail] | effects` (`direct2.py:811-820`). `effects` is a code-measured diff of
  position, facing, F3 target, inventory, health, dimension and IGT (`rsg/commander/direct.py:176-244`). The RESULT
  words are OK / PARTIAL / FAILED / CANCELLED / UNVERIFIED / REFUSED / YIELDED / ALREADY / DROPPED. The skill's own
  numbers (logs broken, cells skipped, legs walked) are not there; `detail` is free text.
* **Commander**: a `StepRecord` in MEMORY (`planner.py:1411-1416`) with the outcome word, a 60-char reason and a
  120-char note (`planner.py:1381`).
* **No codes with numbers and a remedy**, no "unconfirmed" marks on counts (the HUD can lag a frame), no "owes".

### 1.6 The no-progress / stuck detectors (ARCHITECTURE 0.4: "four detectors", DEBT P2-3 counts six)

| Detector | Measures | Where | Acts (guarded) | Advisory mode |
|---|---|---|---|---|
| Supervisor stall | phase `stall_seconds` IGT without milestone progress, levels 1-3 | `rsg/supervisor/stall.py:163-190` | fallback skill, route change, terminal STALLED | advisory `supervisor.stall` |
| Supervisor loop | same skill + args failing K = 3; position variance | `stall.py:227-246` | cancels the call (`supervisor.loop`) | advisory, no cancel (`executive.py:276-277`) |
| Commander IGT watchdog | no milestone / exit-gate progress for 120 s or 3 programs | `planner.py:595-617`; `config.py:189-190` | replan, then coded takeover | advisory `watchdog` |
| Direct no-effect streak | decisions in a row that changed nothing | `direct.py:364-387` (Opus at 3, coded at 6); failure 3x -> takeover `direct.py:690-691` | coded takeover | advisory `loop_breaker` |
| Step guard `no_progress` | per-step position / count window | `monitor.py:380-443` | abort the step | YIELDED |
| Spatial `stuck_area` / `oscillating` (flag) | area and path over time | `rsg/worldmodel/spatial.py:1059-1091` | Opus replan | advisory `spatial` |
| Motor `no_progress` | position unchanged over steps | `rsg/motor/primitives/move.py:706`, `:979`, `:1170` | primitive fails | same |

They overlap, have untuned thresholds, and each words its finding differently. None names a layer.

### 1.7 Testing assets we can build on

* SimWorld builders (`rsg/bodies/sim/scenarios.py:65-144`: `_set`, `_fill`, `_place`, `_give`) and
  `make_harness(world)` (`tests/skills_overworld/conftest.py`), with `inventory_mode="observed"`
  (`rsg/bodies/sim/harness.py:72`): the inventory comes from perception, like a real body.
* Live evidence per attempt: `oracle.jsonl` (pos, facing, inventory, health per second; `rsg/live/director.py:841`),
  `setup.json` (`:458`), `scenario_end.json` (`:1031`), `commander.jsonl`, `events.jsonl`, `run.log`.
* Anchor goldens: the audited terrain round each clean anchor (`rsg/live/anchors.py:413-454`).
* The practice mod: scenario overrides in `<gamedir>/config/rsg-practice/scenarios/*.json` with procedure `static`
  (`mods/rsg-practice/DESIGN.md:136-147`), `world.command` and `state.blocks` (`mods/rsg-practice/PROTOCOL.md`
  ops table).
* `rsg/live/motor_smoke.py`: one measured check per motor complaint (the seed of a tagged suite).

---

## 2. Rules every item follows

* **One flag per item**, a top-level `bool` on `CommanderConfig` (`rsg/commander/config.py`), OFF by default, read
  from `--commander-config` or `RSG__COMMANDER__<NAME>` by the existing derived-env mechanism
  (`config.py:260-304`). No new flag mechanism. Tuning numbers go in nested sections of the same config
  (`progress: ProgressConfig`, `resume: ResumeConfig`, `stuck: StuckConfig`), which are settings, not flags.
  `tests/commander/test_config_flags.py` pins all seven new names as OFF; `rsg/live/flags.py` `COMMANDER_FLAGS`
  records them in every result row.
* **Flags reach skills through `ctx.extras`**, the way `commander.survey` and the spatial memory already do
  (`rsg/commander/wiring.py:83-84`, `:125-131`: install in both `context_extras` and the executive's copy).
  Skills read `ctx.extras["commander.study_flags"]` (a frozen `StudyFlags` set installed by the planner). Absent key
  = everything off. The skill packages never import `rsg.commander`.
* **The frozen core is not edited.** `Outcome` stays as it is. Measured numbers travel in a side channel (R1's
  receipt sink, keyed by `call_id`), so `run_skill_call`'s override path keeps working unchanged.
* **Flags off is byte-identical.** Before any behaviour change, each builder captures goldens from the unchanged code
  (EFFECTS lines, Commander step records, the `Outcome` sequence and motor call trace of a sim gather) and a test
  asserts them with every study flag off (§13).
* **Root causes, each with a regression test.** DECISIONS / DEBT entries dated `2026-10-08 HH:MM [study-early]`.
* **No game input, no oracle, no mod ports.** SimBody and offline evidence only.

---

## 3. R1: one coded result shape (`commander.coded_results`)

**Design.** Every skill exit produces one **receipt**:
`status` (succeeded | partial | failed | cancelled | yielded) + `[CODE]` + measured numbers + one suggested fix +
short evidence + `unconfirmed` marks + `owes` (what completion still needs). Skills fill a `ReceiptBuilder` as they
work (`run.receipt`); `SurvivalRun.succeeded/failed/unverified` hand the built receipt to the `ReceiptSink`
(`ctx.extras["skills.receipts"]`) with the same `call_id` as the `Outcome`. A cancelled skill (override path in
`run_skill_call`) writes its receipt from an `except asyncio.CancelledError` block in `SurvivalSkill.run` /
`FieldSkill.run` and re-raises, so even a slice timeout or a preemption reports its progress. A skill that builds no
receipt gets one from `Receipt.from_outcome` (code from the reason: `overworld.no_source` -> `NO_SOURCE`).

**The model sees** (Direct v2 EFFECTS, Direct v1 history, Commander StepRecord note), when the flag is on:

```
gather oak_log 4 -> [COUNT_MET] succeeded: gained oak_log 4 (1 unconfirmed); broke 4 target + 3 soft; routes 5 (1 fruitless) | moved 6.2b ...; 31.0s IGT
gather stone 3 -> [FRUITLESS_ROUTES] partial: gained cobblestone 1; routes 5 fruitless in a row; blacklisted 2; fix: mine_down or walk to the hillside west; owes 2 cobblestone | ...
gather oak_log 6 -> [TIME_SLICE] yielded: gained oak_log 2; attempt 1 of request r3 (resumes: 3 known logs, 1 blacklisted); fix: re-issue gather to continue | ...
```

The planner sets `yielded` (`direct.py:_yield_why`) and adds the resume line (R2). The code-measured `effects` diff
stays at the end of the line. Outcome words used by the failure index, the skill record and the tree
(`memory.py:120-121`) are unchanged, so nothing downstream changes meaning.

**Codes.** `register_receipt_codes(namespace, {CODE: (description, default_fix)})`, UPPER_SNAKE, unique. Core
reasons map by default (`core.timeout` -> `TIMEOUT`, `core.preempted` -> `PREEMPTED`, `core.aborted` ->
`GUARD_TRIPPED`, `core.evidence_missing` -> `UNCONFIRMED`). Skill namespaces register their own.

**Files.** New `rsg/skills/receipt.py`. Edited: `rsg/skills/survival/base.py` (`run.receipt`, hand-off, cancel
path), `rsg/skills/overworld/base.py` (`FieldSkill.run` cancel path), `rsg/commander/direct.py` (`_record`,
`_yield_why`), `rsg/commander/direct2.py` (`_record`, EFFECTS header), `rsg/commander/planner.py` (`on_outcome`
note), `rsg/commander/wiring.py` (install the sink and `StudyFlags`), `rsg/commander/prompts.py` or the Direct v2
action docs (two lines on reading receipts, only with the flag), `rsg/commander/config.py`.

**Tests** (`tests/commander/test_study_r1_receipts.py`, `tests/skills_overworld/test_study_r1_receipt_sim.py`):
`Receipt.text` / `row` / `from_row` round trip and width limit; builder unit tests; a sim gather produces a
receipt with `gained.oak_log` confirmed from the HUD; a slice timeout (override path) still delivers the cancelled
receipt with its gains; EFFECTS line shape with the flag on; flags off: EFFECTS and StepRecord text equal the goldens.

---

## 4. R2: resumable skills (`commander.resumable_skills`)

**Design.** Split a long skill into **request state** and **attempts**. A `RequestStore`
(`ctx.extras["skills.requests"]`) holds open requests keyed by skill + identity params
(`overworld.gather item=<id>`; `overworld.walk x z`). When a skill starts, `SurvivalRun` calls
`store.open(call, key, pos, igt, dim)`: an open request with the same key that is **fresh** is resumed (attempt + 1),
otherwise a new one starts. Fresh = same dimension, moved at most `resume.max_move_b` (16 b) from the last
checkpoint, at most `resume.max_age_s` (120 s IGT) since it, and the last attempt ended by a hand-back
(yielded, preempted, cancelled by an alarm, sliced timeout), never by the skill's own decision. A skill decision
(succeeded, a coded failure) closes the request.

What a gather request keeps: the count baseline, the blacklist (cells and trunks), known targets (re-probed with
one F3 probe before use, never trusted blind), the trunk column, explore legs walked, the last scan's IGT and
facing, and the `interruptions` list (why each earlier attempt ended). R4 / R5 store their loop state in
`request.state["collect.*"]` and `request.state["drops.*"]`. The cancel path (§3) checkpoints the state before
re-raising.

The planner side: YIELDED's trigger says "re-issue the same action to continue: it resumes (n known targets,
k blacklisted)"; the automatic reissue after a preempt (`direct.py:617-621`) resumes for free. Nothing new for
the model to learn: the same action continues. A different item or a far move starts fresh.

**Files.** New `rsg/skills/request.py`. Edited: `rsg/skills/survival/base.py` (`run.request`),
`rsg/skills/overworld/base.py`, `rsg/skills/overworld/walk.py` (adopts it: the goal and the last route),
`rsg/commander/direct.py` (YIELDED trigger text), `rsg/commander/wiring.py` (install the store; close all requests
on death / respawn / dimension change), `rsg/commander/config.py` (`resume: ResumeConfig`). The gather loop adopts
it in BUILD-C's files (§6).

**Tests** (`tests/skills_overworld/test_study_r2_resume.py`, `tests/commander/test_study_r2_yield.py`): a sim
gather sliced at 2 s resumes with its blacklist and does not repeat the camera scan (count `look_for_block` calls);
a preempted call reissued once resumes; a stale request (moved 20 b, or 130 s later, or another dimension) restarts;
a coded failure closes the request; flags off: the same motor call trace as the golden.

---

## 5. R3: progress-based stopping (`commander.progress_stop`)

**Design.** A `ProgressPolicy` (new `rsg/skills/progress.py`) decides when a gathering loop stops:

* **count met** -> `COUNT_MET` (succeeded);
* **`progress.fruitless_max` (5) fruitless routes in a row** -> `FRUITLESS_ROUTES` (partial or failed). A route is
  one attempt at one target: approach + break + pickup. It is fruitless when nothing wanted was gained and the
  target was not broken. A fruitless route blacklists **the failing target** (not the nearest);
* **break budget** = count + `progress.break_slack` (4) breaks of the wanted block -> `BREAK_BUDGET`
  (soft blocks such as leaves never count against it);
* **no targets after the explore legs** -> `NO_TARGET_IN_VIEW`.

No wall-clock limit on a productive route. With the flag on, in the Commander layer:

* gather and mine_down lose the `no_progress(20s,1b)` default guard (`dsl.py:469`, `:471`). They keep a hang
  net, `no_progress(60s,1b)`, with the existing exemptions (`monitor.py:390-437`). A skill that is still breaking or
  moving is never cut by it;
* Direct v2's gather default budget becomes the op's own maximum (`direct2_actions.py:97-100`; the prompt line `:246`
  changes with the flag);
* in advisory control `advisory.slice_s` stays the hand-back boundary only; with R2 the next attempt resumes.

The policy's counters live in `request.state["progress"]` when R2 is on, so a resumed attempt keeps its fruitless
count and break budget.

**Files.** New `rsg/skills/progress.py` (BUILD-A). Edited (BUILD-A): `rsg/commander/dsl.py` (flag-dependent default
guards), `rsg/commander/compile.py` (if the guard is attached there), `rsg/commander/direct2_actions.py` and
`rsg/commander/direct2.py` (the default budget), `rsg/commander/config.py` (`progress: ProgressConfig`). Wiring into
the existing `gather_item` loop and into R4's loop: BUILD-C (`rsg/skills/overworld/kit.py`).

**Tests** (`tests/skills_survival/test_study_r3_policy.py` A; `tests/commander/test_study_r3_guards.py` A;
`tests/skills_overworld/test_study_r3_gather.py` C): the policy truth table (5 fruitless, budget, count met,
blacklist of the failing target, soft breaks ignored); a sim slow harvest (stone with a wooden pickaxe) is not cut at
20 s with the flag; the compiled guards and the Direct v2 parse equal the goldens with the flag off.

---

## 6. R4: one any-stance collect loop (`commander.collect_loop`)

**Design.** A new `collect_loop` (new `rsg/skills/overworld/collect.py`) replaces the per-target body of
`gather_item` (`kit.py:360-434`) when the flag is on. It has no tree-specific code:

1. **Targets.** Known cells of the wanted blocks: the column above / below a broken block, the request's targets,
   an optional pointed seed (`gather ... at=x,y,z`, resolved by the planner from the model's pixel / mark), and the
   camera scan only when none are left. Blacklisted cells are skipped. While a drop is pending (R5) only drops are
   targeted.
2. **Stance.** For a target cell, candidate feet cells round it are priced: walk distance + 1 per expected soft
   break on the line of sight + 2 per block of climb or drop. A stance is valid when the eye
   (feet + `player.eye_height`) is within `mc.facts.block_reach` (4.5 in 1.16.1, never a literal) of the nearest
   point of the target's box; it is not under or on the target column (the motor refuses overhead / underfoot,
   `blocks.py:143-150`); the way down is at most 3 blocks (`rsg/motor/physics.py` `fall_is_harmless`); and one
   block of pillar (`pillar_up`, `move.py:1121`) is allowed when no ground stance reaches. From the ground beside a
   trunk this reaches logs up to about feet + 5, so most 1.16 oaks and birches need no pillar.
3. **Leaves are ordinary breaks.** Any soft block on the crosshair line before the target (leaves, dirt, grass,
   snow: `common.CANOPY_SUFFIX` / `common.SOFT_TOOL_KINDS`; skills never import `rsg.commander`, so Direct v2's `is_soft` list is only the reference) is broken by the same break call, priced, and not
   counted against the break budget. It does count as progress for R6.
4. **Break, then the drop** (R5), then `run.progress.note_route(...)`, then the next target by cost.
5. **Stop** by `run.progress.stop(have)` (R3).

`reach_trunk`, `trunk_base`, `TRUNK_APPROACH_MAX` and the 3.2 b `stand_candidates` stay for the flags-off path.

**Files** (BUILD-C). New `rsg/skills/overworld/collect.py`. Edited: `rsg/skills/overworld/kit.py` (branch in
`gather_item`, `GatherParams.at` optional), `rsg/skills/overworld/common.py` (a reach-based stance helper next to
`stand_candidates`), `rsg/skills/overworld/reasons.py` (codes), `rsg/skills/overworld/config.py` (stance pricing
knobs), `rsg/motor/geometry.py` (only if a helper beyond the existing `distance_to_block`, `geometry.py:298`, is needed), and after BUILD-A's last commit
`rsg/commander/dsl.py` (the `at` argument of gather only).

**Tests** (`tests/skills_overworld/test_study_r4_collect.py`): a sim oak with logs up to feet + 5 and leaves at head
height: 4 logs gathered, every break from a stance whose eye-to-box distance is at most 4.5 and at least one beyond the
old 3.2 b horizontal limit, leaves broken on the way, `reach_trunk` / `trunk_base` never called; a log at feet + 6
uses one pillar block; a 4-block drop stance is never chosen; stone gathering through the same loop; flags off: the
existing tree tests (`test_leaf_blocked_trunk.py`, `test_trunk_base_first.py`, `test_drop_beside_trunk.py`,
`test_gather_any_log.py`) pass unchanged and the golden trace holds.

---

## 7. R5: pending-drop lifecycle (`commander.pending_drops`)

**Design.** New `rsg/skills/overworld/drops.py`. After each break the loop records a `PendingDrop` (cell, counted
item ids, count before, break tick) and resolves it before the next break:

| State | Timing (their ms -> our ticks) | What happens |
|---|---|---|
| anticipated | 5 ticks (250 ms) | the item is in the air or settling; a broken log high on a trunk waits up to 20 ticks for the fall |
| settling | up to 30 ticks (1.5 s) | stand within pickup range of the landing cell (the cell, or the first solid cell below it in the opened column); read the count from one HUD capture |
| confirmed | - | the inventory count rose: `drops.confirmed` + 1, `gained.<item>` confirmed |
| abandoned | 60 ticks (3 s) standing in it without gain | the landing cell is blacklisted for drops; `DROP_ABANDONED`; a drop on top of leaves usually ends here |

Confirmation is **only** the inventory delta from our perception (`count_items`: HUD hotbar, ledger). When the item is
not on the hotbar (a full hotbar, or a stack in the main inventory) the gain is recorded `confirmed=False` and listed in
the receipt's `unconfirmed`; at the end of the request one inventory-screen read confirms all unconfirmed counts
(legal: it is what a player does). Up to 2 drops may be pending at once when both landing cells lie within pickup
range of the current stance (a trunk dug from one stance), otherwise a drop is resolved before the next break.
Timings are `OverworldConfig` knobs. R5 also replaces `collect_drop` in the flags-off-R4 `gather_item` path, so it can
be A/B'd alone.

**Files** (BUILD-C). New `rsg/skills/overworld/drops.py`. Edited: `rsg/skills/overworld/kit.py` (call sites),
`rsg/skills/overworld/collect.py`, `rsg/skills/overworld/config.py`, `rsg/skills/overworld/reasons.py`.

**Tests** (`tests/skills_overworld/test_study_r5_drops.py`, all with `inventory_mode="observed"`): a drop confirmed by
the HUD delta; a log broken at feet + 4 waits for the fall and is collected from the ground; a drop resting on leaves is
abandoned after 60 ticks and its cell blacklisted; a non-hotbar gain is `unconfirmed` until the inventory read; no
break happens while a drop is pending; flags off: `collect_drop` trace unchanged.

---

## 8. R6: layered stuck detection (`commander.layered_stuck`)

**Design.** First count, then layer. Step 0 is an offline census (`python -m rsg.commander.stuck_census
../live/attempts --out ../live/checks/study_early/stuck_census.json`): for every attempt, which of today's detectors
(§1.6) fired first, how often, and what the next decision did. The thresholds below start from their numbers and are
re-set from the census.

New `rsg/commander/stuck.py`: `StuckLayers` observes each view, each receipt and each decision, and emits at most one
`StuckReport(layer, code, what, numbers, evidence, options)` per layer per episode:

| Layer | Code | Fires when (pixel-legal signals only) | Today's detector it absorbs |
|---|---|---|---|
| L1 step | `STEP_STALLED` | a call held keys for 10 ticks with no change in position, facing, F3 target, inventory or breaks; or ran past its expected ticks + 100 | motor `no_progress`, step guard |
| L2 route | `NO_NEARER` | 3 routes in a row (from `Receipt.routes`) that ended no nearer their goal than they started (- 1 b) | spatial `oscillating` |
| L3 repeat | `REPEATED_FAILURE` / `REPEATED_TARGET` | the same (op, cell, code) failure twice, or the same target chosen twice after it failed | supervisor loop, failure-index count 3 |
| L4 anchor | `ANCHOR_STALL` | 20 s IGT without a 1-block move from an anchor and without any gain or break | supervisor stall level 1, spatial `stuck_area` |
| L5 goal | `NO_MILESTONE` / `NO_EFFECT_DECISIONS` | the watchdog's 120 s, the Direct no-effect streak | IGT watchdog, loop breaker |

Every report names its layer and code, says what it measured, and never acts. In advisory control it is posted on the
`AdvisoryBus` (source `stuck`, key = code, severity warn for L1-L4 so a running action yields, info for L5 repeats), and
the advisories that the old detectors post are keyed to their layer, so the model sees one line per layer instead of
four overlapping ones. In guarded control the old act-paths are unchanged (removing them is the advisory A/B's call,
CLEANUP_PLAN D-3); the reports go into the running receipt's `stuck` field and `commander.jsonl`.

**Files** (BUILD-A). New `rsg/commander/stuck.py`, `rsg/commander/stuck_census.py`. Edited: `rsg/commander/advisory.py`
(source `stuck`, layer keys), `rsg/commander/monitor.py` (feed L1 / L4 from the StepWatch history),
`rsg/commander/planner.py` and `rsg/commander/direct.py` (feed decisions, receipts; key the old advisories),
`rsg/commander/config.py` (`stuck: StuckConfig`).

**Tests** (`tests/commander/test_study_r6_stuck.py`): synthetic view / receipt sequences trip each layer exactly once
with its code; a productive gather (breaks every few seconds, no move) trips nothing; in advisory control one advisory
per layer and the old detectors' advisories merged under it; in guarded control the packet equals the golden; the census
runs on a small copied evidence fixture.

---

## 9. F1: live failure -> scenario fixture (`commander.incident_capture` for the live capture only)

**Design.** Their rule: every live failure becomes a reproducible fixture before it is fixed, judged from outside the
agent. Ours:

1. **Incident fixture** (YAML, `rsg/live/data/incidents/<id>.yaml`): `id`, `incident` (dated text: attempt id, IGT,
   what went wrong), `source` (attempt evidence dir, git head), `site` (anchor set + anchor id + instance, or scenario
   id + variant), `start` (pos, yaw, pitch, health, food, day time, inventory slot by slot), `terrain` (block list
   relative to the start, from the incident capture or empty = the anchor golden as is), `task` (the action to run, e.g.
   `gather oak_log 4`, with the flags of the arm), `hazard` (a predicate over oracle samples that must become true for
   the trial to count, e.g. "a log at y >= feet + 3 was broken", "player within 2 b of a 4-deep drop"), `goal`
   (`all: [oracle predicates..., completion: {status: succeeded|partial, code?}]`), `guards` (anti-false-pass, e.g.
   "needs all 4 logs", "no item from outside the fixture"), `plan` (`n`, `pass_min`, declared before any run).
2. **From an attempt** (offline): `python -m rsg.live.incident from-attempt ATTEMPT_DIR [--at IGT | --event N]` picks
   the failure moment (first failed / abandoned receipt, `StallDetected`, a death, or `--at`), takes position, facing
   and inventory from `oracle.jsonl` at that second, the site from `setup.json` / `spec.json`, and the terrain from
   `incident_blocks.jsonl` when the attempt captured it, otherwise the anchor golden (and says so in the header:
   "terrain as at attempt start").
3. **Incident capture** (live, flag `commander.incident_capture`, OFF): the director, on the first failure-class event
   of an attempt, reads `state.blocks` (radius 8) once and appends it to `incident_blocks.jsonl`. Privileged, judge-only
   evidence like `oracle.jsonl`: never in a WorldView, packet or skill context.
4. **Compile** (offline): `compile-sim FIXTURE` -> a `SimWorld` (new `rsg/bodies/sim/incident.py`, using the scenario
   helpers) that the skill tests and the runner can use; `compile-practice FIXTURE` -> a `static` scenario override JSON
   plus the `world.command` list (`tp`, `setblock`, `give`, `effect`) for a later live run. Nothing is sent now.
5. **Run in the simulator**: `python -m rsg.live.incident run-sim FIXTURE --n 20 --flags '{...}'` runs the task on
   SimBody (`inventory_mode="observed"`), n times with declared seeds, and writes `results.jsonl` (append-only) under
   `../live/checks/study_early/incidents/<id>/`.
6. **Verdict** (new `rsg/live/verdict.py`, pure): per trial,

   | Oracle goal | Agent completion (receipt) | Hazard happened | Verdict |
   |---|---|---|---|
   | any | any | no | `unexercised` (not a pass, not a failure; reported separately) |
   | yes | succeeded / partial as required | yes | `passed` |
   | yes | not claimed | yes | `unclaimed` (counts as a failure) |
   | no | claimed | yes | `false_claim` (a failure, flagged) |
   | no | not claimed | yes | `failed` |

   A fixture qualifies when `passed >= pass_min` out of the declared `n` exercised trials. A later pass never erases an
   earlier failure (the report lists every run with its source identity: head and dirty-file hashes). No retry to green.
7. **Seed fixtures** from the evidence we have (S1, 2026-10-06/07): the leaf-hidden trunk walked round (attempt 162022),
   the gather cut 1 s before its first log (N4), a drop resting on a lower log (T1 trial 01), the slow acacia / stone
   harvest (N2 / N3), the snowy-peak scan (v1). Each with its incident header; terrain from the goldens.

**Files** (BUILD-F). New: `rsg/live/incident.py` (fixture model, from-attempt, compile, run-sim CLI),
`rsg/live/verdict.py`, `rsg/bodies/sim/incident.py`, `rsg/practice/incident_setup.py` (practice override + command
list), `rsg/live/data/incidents/*.yaml`, `docs/INCIDENTS.md`. Edited: `rsg/live/director.py` (capture hook),
`rsg/live/flags.py` (all seven study flags in `COMMANDER_FLAGS`), `rsg/live/scoreboard.py` (optional incident table),
`docs/LIVE_RULES.md` (the "Fixes" rule: a physical failure needs an incident fixture first; the tools row).

**Tests** (`tests/live/test_study_f1_incident.py`, `tests/live/test_study_f1_verdict.py`,
`tests/body_sim/test_study_f1_world.py`): from-attempt on a small copied evidence fixture (in `tests/live/data/`);
the verdict truth table including `unexercised`, `unclaimed` and `false_claim`; the plan must exist before results;
compile-sim places the blocks and inventory slot by slot; compile-practice emits only validated tokens (the
`rsg/practice/scenarios.py` validators); capture off by default: a fake oracle client sees no `state.blocks` call.

### 9.1 F1 as built (BUILD-F, 2026-10-08 17:35 [study-early]; docs/INCIDENTS.md)

* **Commits.** `32cfe29`: flags. `872afc6`: verdict. `1f57130`: model. `7151b85`: from-attempt and source identity.
  `45fb36e`: compile-sim. `1a545aa`: run-sim and CLI. `fa43a61`: compile-practice. `c011cdd`: capture hook.
  `f0f2ebb`: `direct.prims` tasks and absolute targets. `a852a7b`: seed fixtures. `446f5bc`: R1 interface test.
* **CLI.** `python -m rsg.live.incident` (alias `python -m rsg.live.fixture`), with the subcommands `events`,
  `from-attempt`, `show`, `compile-sim`, `compile-practice`, `run-sim` and `report`.
* **Departures from the text above.**
  * Predicates are a fixed vocabulary in `rsg/live/verdict.py` (12 kinds). A predicate the trace cannot decide is
    *unknown* and never passes.
  * `from-attempt` writes `draft: true`, and `run-sim` refuses drafts until a reviewer declares the hazard.
  * The start state is the oracle sample at the *start* of the failing skill. For an event that is not a skill, it
    is 5 s before the event.
  * The incident capture also records the oracle's full player state, so slots and durability are recorded at the
    failure. `oracle.jsonl` keeps only counts, and that format is unchanged.
  * `run-sim` judges completion from the skill `Outcome` (the R1 status mapping). R1's receipts are parsed as JSON
    (`parse_receipt_row`; interface test), but the sim runner does not install a receipt sink yet (DEBT).
  * `run --n N` scales `pass_min` up proportionally, and the run's plan is declared before its first trial.
  * Task targets (`x` / `z`) are absolute and move with the scene. The sim puts the terrain origin at x = z = 0.
  * Blocks the simulator does not model are substituted, and the compile report lists them.
* **Seed library.** These are the four failures the user saw on 2026-10-07. The terrain is a synthetic stand-in in
  all four. In the flags-off sim smoke (n = 2):
  * leaf-blocked tree: `failed`;
  * snowy descent: `failed` (the walk refused the 8-deep ravine instead of taking the stairs);
  * crouch no-op: `false_claim` (`succeeded` without moving);
  * rose bush: `passed`, but not faithful, because the sim renders no flower pixels.

  The design's N4 / T1 / N2 / N3 / v1-scan seeds are not in the saved evidence: each needs a live capture.

---

## 10. Interfaces between the items

### 10.1 R1's receipt interface (R4 and R5 must use exactly this)

New module `rsg/skills/receipt.py` (BUILD-A). R4 / R5 import it and touch only the `run.receipt` builder; they never
build a `Receipt` themselves and never format text.

```python
ReceiptStatus = Literal["succeeded", "partial", "failed", "cancelled", "yielded"]
RECEIPTS_EXTRAS_KEY = "skills.receipts"     # ctx.extras -> ReceiptSink (installed by the planner when a study flag needs it)
STUDY_FLAGS_EXTRAS_KEY = "commander.study_flags"  # ctx.extras -> StudyFlags (frozenset of the flag names that are on)

def register_receipt_codes(namespace: str, codes: Mapping[str, tuple[str, str]]) -> None:
    """{CODE: (description, default fix)}; CODE is UPPER_SNAKE and unique across namespaces (idempotent)."""
def code_for(reason: str) -> str:
    """Default CODE for a registered core reason: 'overworld.no_source' -> 'NO_SOURCE', 'core.timeout' -> 'TIMEOUT'."""

@dataclass(frozen=True)
class Measure:
    name: str               # dotted: "gained.oak_log", "broken.target", "broken.soft", "routes", "routes.fruitless",
                            # "blacklisted", "drops.confirmed", "drops.abandoned", "drops.unconfirmed", "legs"
    value: float
    unit: str = ""          # "items" | "blocks" | "routes" | "ticks" | "s" | "b"
    confirmed: bool = True  # False: our perception has not confirmed it yet (HUD not settled, item not on the hotbar)

@dataclass(frozen=True)
class Route:
    goal: tuple[float, float, float]   # the target cell centre or walk goal
    start_d: float                     # eye-to-goal distance when the route began
    end_d: float                       # ... when it ended
    ok: bool                           # the route's purpose was met (target broken / goal reached)
    why: str = ""                      # the motor / skill reason when not ok

@dataclass(frozen=True)
class Receipt:
    call_id: str
    skill: str
    status: ReceiptStatus
    code: str                          # "[CODE]" without brackets
    reason: str                        # the registered reason the Outcome carries
    measures: tuple[Measure, ...] = ()
    fix: str = ""                      # one remedy in the model's action vocabulary, <= 160 chars
    evidence: tuple[str, ...] = ()     # <= 6 short observations ("F3 targets oak_log at 12,70,-3", "hotbar oak_log 3->4")
    unconfirmed: tuple[str, ...] = ()  # measure names / claims perception has not confirmed
    owes: str = ""                     # what completion still needs ("2 more oak_log")
    routes: tuple[Route, ...] = ()     # R6 layer L2 reads these
    request_id: str | None = None      # R2
    attempt: int = 1                   # R2: attempt number within the request
    interruptions: tuple[str, ...] = ()  # R2: why earlier attempts ended
    stuck: tuple[str, ...] = ()        # R6: codes raised while the call ran
    igt_s: float | None = None         # IGT the call used

    def measure(self, name: str) -> Measure | None: ...
    def text(self, width: int = 320) -> str: ...          # the one rendering the model sees
    def row(self) -> dict[str, Any]: ...                  # {"kind": "receipt", "v": 1, ...all fields}; commander.jsonl
    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Receipt": ...
    @classmethod
    def from_outcome(cls, outcome: Outcome, *, status: ReceiptStatus | None = None) -> "Receipt": ...

class ReceiptBuilder:                      # run.receipt (None when no study flag needs receipts)
    def count(self, name: str, delta: float = 1, unit: str = "") -> None: ...    # accumulate a counter
    def set(self, name: str, value: float, unit: str = "", *, confirmed: bool = True) -> None: ...
    def gained(self, item: str, n: int, *, confirmed: bool) -> None: ...         # set("gained.<item>", n, "items", ...)
    def route(self, goal: Vec3, start_d: float, end_d: float, ok: bool, why: str = "") -> None: ...
    def evidence(self, text: str) -> None: ...                                   # keeps the last 6, 120 chars each
    def unconfirmed(self, claim: str) -> None: ...
    def exit(self, code: str, *, fix: str = "", owes: str = "") -> None: ...     # how this call ends (last call wins)
    def build(self, outcome: Outcome) -> Receipt: ...                            # SurvivalRun calls this, not skills

class ReceiptSink:                         # ctx.extras[RECEIPTS_EXTRAS_KEY]
    def put(self, r: Receipt) -> None: ...
    def take(self, call_id: str) -> Receipt | None: ...
```

Status from the outcome: SUCCEEDED -> succeeded; PARTIAL -> partial; FAILED -> failed; CANCELLED -> cancelled;
UNVERIFIED -> partial when any confirmed gain else failed, with `"result"` in `unconfirmed`; UNAVAILABLE -> failed.
`yielded` is set only by the planner.

**Codes R4 / R5 register** (namespace `overworld`): `COUNT_MET`, `FRUITLESS_ROUTES`, `BREAK_BUDGET`,
`NO_TARGET_IN_VIEW`, `NO_STANCE_IN_REACH`, `DROP_ABANDONED`, `DROP_UNCONFIRMED`. R3 registers the first three's
descriptions in `rsg/skills/progress.py`; R4 / R5 call `run.receipt.exit(code, fix=..., owes=...)`.

### 10.2 R2 -> R4 / R5: the request

```python
REQUESTS_EXTRAS_KEY = "skills.requests"    # ctx.extras -> RequestStore
@dataclass
class RequestState:
    request_id: str; skill: str; key: str; attempt: int
    baseline: dict[str, int]               # counted item -> count at attempt 1
    blacklist: set[tuple[int, int, int]]   # cells never chosen again (targets and drop landing cells)
    targets: list[tuple[int, int, int]]    # known, not yet broken; re-probed before use
    state: dict[str, Any]                  # namespaced: "collect.*" (R4), "drops.*" (R5), "progress" (R3), "walk.*"
    interruptions: list[str]
    def checkpoint(self, pos: Vec3 | None, igt: float) -> None: ...
```

`run.request` is None when `resumable_skills` is off; R4 / R5 then keep the same fields in a local `RequestState`
that is simply not stored (one code path).

### 10.3 R3 -> R4: the policy

```python
class ProgressPolicy:                       # run.progress (None when progress_stop and collect_loop are both off)
    def __init__(self, want: int, cfg: ProgressConfig, state: dict | None = None, blacklist: set | None = None): ...
    def note_route(self, target: tuple[int, int, int], *, gained: int, broke: bool) -> None: ...
    def note_break(self, *, wanted: bool) -> None: ...   # soft breaks: wanted=False (never against the budget)
    def blacklist(self, target: tuple[int, int, int]) -> None: ...
    def blacklisted(self, target: tuple[int, int, int]) -> bool: ...
    def stop(self, have: int) -> str | None: ...         # None | "COUNT_MET" | "FRUITLESS_ROUTES" | "BREAK_BUDGET"
```

R4 always uses the policy (it is R4's stop rule). `progress_stop` additionally applies it to the old `gather_item`
loop and changes the Commander-side guards and budgets (§5).

### 10.4 R6 <- R1, and F1 <- R1

R6 reads `Receipt.routes`, `measures` (`broken.*`, `gained.*`) and `code` from the sink rows the planner logs. F1 reads
receipts **only as JSON** (`{"kind": "receipt", "v": 1, ...}` rows in `commander.jsonl`), never by importing
`rsg.skills`; the Evaluate step adds one test that `Receipt.row()` keys match F1's parser.

### 10.5 F1 -> BUILD-C

`rsg/bodies/sim/incident.py` `world_from_fixture(path_or_doc, seed) -> SimWorld` lets C's tree / drop tests run on
recorded incidents once both exist. Until then C builds its sim worlds in its own test files.

---

## 11. What stays pixels-only legal

* **No hidden information.** We never read loaded chunks or entities. Targets come from the F3 crosshair reads,
  the camera scan and the model's pointing; the stance search prices only cells we have probed or can probe with one
  F3 look; unknown cells are unknown (the motor's walk checks verify them on the way). There is no "re-scan every
  250 ms of every block within 64": a re-scan is a real camera sweep (frozen in the pause tier).
* **Counts from our perception.** Every gain is the inventory delta from the HUD hotbar reader or the inventory
  screen, marked `confirmed=False` until it settles. Drops are never seen as entities: their landing cell is
  inferred from the broken cell and the probed column below it.
* **Reach 4.5** is the 1.16.1 survival reach fact (`player.block_reach`), measured eye to the targeted point.
* **Stuck signals** are position, facing and target from F3, inventory from the HUD, breaks from our own receipts, and
  IGT. Nothing from the oracle.
* **The oracle stays a judge.** F1's capture, compile-practice output and verdicts are privileged evaluation data:
  never in a WorldView, the packet, the skill context or a model prompt. Practice-mod setup (`world.command`,
  scenario overrides) only arranges the start of a trial, as the anchors do today.
* **The pause tier.** Resuming instead of restarting saves re-scans and re-walks in game time; it never uses paused
  time to act.

---

## 12. Ownership for the parallel build

BUILD-A and BUILD-F run in parallel; BUILD-C starts after BUILD-A's last commit. Everyone works in this worktree,
commits with explicit paths (`git commit -m ... -- <paths>`; never `git add -A` or `git commit -a`: another agent's
half-done file must not ride along), retries once on an `index.lock` collision, and runs at most one pytest process.

| File or area | Owner | Notes |
|---|---|---|
| `rsg/commander/config.py` | **BUILD-A** (shared) | A's **first commit** adds all seven flags and the nested `ProgressConfig`, `ResumeConfig`, `StuckConfig`. C and F never edit it; they ask in `live/notes.md` |
| `tests/commander/test_config_flags.py` | BUILD-A | the seven names in `LEGACY_BOOL` |
| `rsg/skills/receipt.py`, `rsg/skills/request.py`, `rsg/skills/progress.py` (new) | BUILD-A | R1, R2, R3 |
| `rsg/skills/survival/base.py`, `rsg/skills/overworld/base.py`, `rsg/skills/overworld/walk.py` | BUILD-A | run.receipt / request / progress, cancel path, walk resume |
| `rsg/commander/direct.py`, `direct2.py`, `planner.py`, `wiring.py`, `monitor.py`, `advisory.py`, `memory.py`, `packet.py`, `prompts.py`, `compile.py` | BUILD-A | |
| `rsg/commander/dsl.py`, `rsg/commander/direct2_actions.py` | BUILD-A, then BUILD-C | C may edit only after A's last commit, and only the gather `at` argument and its doc line |
| `rsg/commander/stuck.py`, `rsg/commander/stuck_census.py` (new) | BUILD-A | R6 |
| `tests/commander/test_study_*`, `tests/skills_survival/test_study_*`, goldens in `tests/commander/data/study_flags_off/` | BUILD-A | |
| `rsg/skills/overworld/kit.py`, `common.py`, `config.py`, `reasons.py`; `collect.py`, `drops.py` (new) | BUILD-C | R3 wiring, R4, R5 |
| `rsg/motor/geometry.py` (eye-to-box helper only) | BUILD-C | no other motor file |
| `tests/skills_overworld/test_study_*`, goldens in `tests/skills_overworld/data/study_flags_off/` | BUILD-C | |
| `rsg/live/incident.py`, `rsg/live/verdict.py`, `rsg/bodies/sim/incident.py`, `rsg/practice/incident_setup.py`, `rsg/live/data/incidents/` (new) | BUILD-F | F1 |
| `rsg/live/director.py`, `rsg/live/flags.py`, `rsg/live/scoreboard.py` | BUILD-F | `flags.py` lists all seven study flags |
| `docs/INCIDENTS.md` (new), `docs/LIVE_RULES.md` | BUILD-F | |
| `tests/live/test_study_*`, `tests/body_sim/test_study_*`, `tests/live/data/study_*` | BUILD-F | |
| `docs/DECISIONS.md`, `docs/DEBT.md` | **shared, append-only** | each builder appends its own dated `[study-early]` entries at the end and commits them with its code; never edits another entry |
| `../live/notes.md` | shared, append-only | `[study-early]` notes, newest last |
| `docs/STUDY_EARLY_GAME.md` | design / Evaluate | builders report status in `live/notes.md`; Evaluate updates the doc |
| `docs/ARCHITECTURE.md` 0.3, `docs/SYSTEM_OVERVIEW.md` | Merge phase only | flag rows added when merged |
| `rsg/core/**`, `rsg/supervisor/**`, `rsg/bodies/sim/scenarios.py`, every `conftest.py` | nobody | frozen core; shared test infrastructure |

BUILD-A and BUILD-F share **no** file except the append-only DECISIONS / DEBT and `live/notes.md`. F needs one thing
from A: the flag name `incident_capture` in `config.py`, which A's first commit provides; F codes against the name
before that and runs its flag test after it.

---

## 13. Build order and the flags-off proof

**BUILD-A** (commits, one item each):
1. Flags + nested configs + `test_config_flags.py`; goldens of today's EFFECTS, StepRecord, compiled guards and
   Direct v2 parse, recorded from the unchanged code (`tests/commander/test_study_flags_off.py`).
2. R1 receipt module + builder + sink; 3. R1 wiring into the runs and the planners;
4. R3 policy; 5. R3 guards and budgets;
6. R2 request store; 7. R2 cancel-path checkpoint and the YIELDED / reissue resume; 8. walk adopts R2;
9. R6 census (run it once on `../live/attempts`, log to `../live/checks/study_early/`); 10. R6 layers; 11. R6 advisory keying.

**BUILD-F** (in parallel): fixture model -> verdict -> from-attempt -> compile-sim -> run-sim -> compile-practice ->
capture hook (after A's commit 1) -> seed fixtures -> docs and LIVE_RULES.

**BUILD-C** (after A): goldens of today's gather traces on the existing tree / drop sims -> R3 wiring into
`gather_item` -> R5 drops (old loop) -> R4 collect loop -> R4 seed `at` -> run F's seed fixtures in the sim.

**Flags-off proof.** One test file per builder asserts, with every study flag off, that: the Direct v2 EFFECTS block,
Direct v1 history lines and the Commander StepRecord notes of a scripted sim run; the compiled guards of every op; the
Direct v2 action parse; and the `Outcome` sequence plus motor call trace of a sim gather (logs, stone) are equal to the
goldens captured before the first behaviour commit. The existing suites of the touched directories stay green
(targeted files, `-x`, one pytest at a time).

---

## 14. Evaluation (after the build)

* Offline: the touched test directories with at most 2 lanes; F1's seed fixtures run in the sim 20x per arm (all
  study flags off vs R1-R5 on), verdicts by F1 (passed / unexercised / false_claim), plus per-attempt re-scan time per
  hand-back from the receipts (the study's open question: does resumption pay under tick freeze?).
* Live (later, when the games are back and the user allows it): the S1 A/B on the scoreboard, `direct2@advisory`
  with R1-R5 vs without, then single-flag ablations; adopt by ARCHITECTURE 0.6. R6 is judged by the census numbers
  (first-fired detector, decisions after it) before and after.
