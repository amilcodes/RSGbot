# rsg.live: the live segment harness

Owner paths: `rsg/live/`, `tests/live/`, the `rsg segment` commands in `rsg/cli.py`, this file.

Purpose: prove the agent SYSTEM on real slices of Minecraft 1.16.1. One *segment attempt* sets a
practice scenario up through the rsg-practice oracle, runs the real upper stack of `rsg.runner`
(WorldModel + supervisor in the segment's phase + gates + the configured arbiter + every
registered skill + motor primitives) on the PixelBody in the pause tier, and scores an exit gate
on oracle ground truth.

Tests: `.venv/bin/pytest tests/live -q` (16 tests, ~20 s). The end-to-end tests run the real
stack on a PixelBody over the toy client (`rsg.bodies.pixel.testing.FakeClient`) against a
`FakePracticeServer`.

## Usage

```
rsg segment list
rsg segment run smoke.chop_tree [--arbiter llm|coded|random] [--knowledge phase_cards|none]
                                [--strategist-provider claude_code] [--strategist-model M]
                                [--picker-model M] [--vision on|off] [--variant N] [--igt-budget S]
                                [--out DIR] [--operator-log FILE] [--fix-note TEXT] [--here] [--force]
rsg segment results [--out DIR] [--json]
python -m rsg.live run SEGMENT ...      # the in-process entry (needs the macOS permissions)
```

**Claude is the default top level (2026-10-06).** Defaults: `--arbiter llm` (Claude picks every
skill, seeing the current frame and the vision spotter's targets), the claude_code strategist
(`models.knowledge_mode: phase_cards`, Opus at high effort, thinking with the world paused at
startup, every phase change, deadline, failed skill, once per alarm episode and every 10 decisions; no period
timer in the pause tier since 2026-10-06) and `vision.enabled`.
All three run on the user's Claude Code login (Max plan). The coded comparison arm is
`--arbiter coded --knowledge none --vision off`. The practice VALIDATOR role now holds the
`llm_api` channel; before this, every live model role was silently coded (`--arbiter llm` fell
back on `PrivilegedChannelForbidden`, which is why the overnight S1 attempts made no model calls).
With a strategist that can answer, the segment goal is only the opening plan (it is no longer
resubmitted over the strategist's directives). A plan usage limit trips one shared latch: the
rest of the attempt is coded and the row records `usage_limit`.

`rsg segment run` dispatches `python -m rsg.live run ...` through Terminal.app (which holds
Screen Recording / Accessibility / Input Monitoring) unless this process has them or `--here` is
given; it waits for the job and prints the attempt row. Exit codes: 0 passed, 1 not passed,
2 refused, 3 crashed / game unavailable. After 3 recorded game crashes for a segment, `run`
refuses without `--force`.

Evidence (`--out`, default `<runs_dir>/segments`): `results.json` (every attempt of every
segment: arbiter, outcome, exit-gate evidence, IGT, RTA, pauses, deaths, failure cause, fix
applied, skills, LLM usage) and one folder per attempt: `spec.json`, `hello.json`, `setup.json`,
`oracle.jsonl` (ground truth, 1 Hz), `agent_view.jsonl` (what the agent believed at the same
moments), `events.jsonl` (the agent's bus), `decisions.jsonl` (options, arbiter picks, skill
results, directives, deadlines, alarms), `frames/` (start and the first periodic frames at full
resolution for offline perception replays, then half resolution), `run.log`, `audit.json`,
`summary.json`, `scenario_end.json`, `model_calls.jsonl` (every model call: role, model, trigger,
outcome, latency, tokens, images, decision, rationale) and `decisions.md` (written live, readable:
`THINK` strategist calls, `PICK` skill picks, `LOOK` spotter calls with their rationale, `RUN` / `END`
skills, directives, phases, milestones, alarms, deaths, a usage limit; `tail -f` it during an
attempt). The attempt row adds `models` (which model held each role and whether it could answer),
`model_calls` (calls, outcomes, latency and tokens by role) and `usage_limit`.

## Decisions

1. **Process role VALIDATION / VALIDATOR.** It grants the arena `COMMANDS` and
   `MINEFLAYER_STATE_FULL` (scenario setup, scoring) and the body `FRAME` / `INPUT_OS`, and lets
   the PixelBody use F3+Esc pauses. One ruleset per process, so one attempt per process.
2. **The oracle never feeds the agent, by structure and by audit.** `PracticeArena` is the only
   holder of the oracle client; it is built without a bus and is never passed to the stack. The
   VALIDATION ruleset accepts privileged provenance, so `PixelOnlyAudit` (a PerceptionPump
   check) inspects every observation and extra that reaches the WorldModel: anything not pixel /
   audio / derived halts the attempt as `invalid`.
3. **Declared start kit, not an oracle read.** The scenario's kit is taken from the mod's static
   `kits.json` (what an operator hands a player) and committed with
   `WorldModel.seed_declared_inventory` (new API; PRIVILEGED evidence, refused in ruleset modes)
   as a full inventory read, so partial hotbar reads can commit afterwards. The audit report
   lists it under `declared`.
4. **Supervisor in the segment's phase.** `StackConfig.start_phase` (new) passes `start_phase` to
   the Supervisor. Deadlines then count from the segment start.
5. **The segment goal is a directive.** With `knowledge_mode: none` there is no strategist; the
   director submits the spec's goal through `supervisor.directives.submit` (the same gate a
   strategist directive passes; model id `segment.goal`) and resubmits it whenever the stage
   epoch drops it while the phase is unchanged. With a strategist the goal is only the opening
   directive.
6. **Pause tier with decisions frozen.** `pause_decisions: always` (default) makes the executive
   pause the world for every decision, also for the fast coded scheduler.
7. **Budgets.** The IGT budget uses the oracle's IGT ticks (they do not advance while the world is
   paused); the wall budget defaults to 6 x IGT + 60 s. The exit gate is sampled at 1 Hz; a
   death fails the attempt when `fail_on_death`.
8. **Clean end, always.** Halt (body preempted at OPERATOR priority, keys released), final
   sample and score, `scenario.stop`, the game left paused at the Game Menu, body stopped. An
   attempt whose final sample passes after a timeout is recorded as `passed` with a note.
9. **Client state before setup.** A world paused by the previous session is resumed, and the F3
   overlay is opened when the reader reports it not visible (the overlay is not saved in
   options.txt; a relaunched client starts without it).

10. **Unowned pauses are resumed; a frozen world ends the attempt.** The director turns the
    PixelBody's `auto_resume_unexpected` on after the body starts (a pause screen while the
    clock runs and no pause request is active is resumed after 0.6 s) and off before it leaves
    the game paused. If the oracle IGT still does not advance for `frozen_limit_s` (90 s wall)
    while the agent's PauseController is not paused, the attempt ends `stuck` (the IGT budget can
    never expire on a frozen world). Live S1 attempt 1: a late move-pause-check pause froze the
    world for minutes behind the controller's back.
11. **Segment S1 (`S1_wood_to_stone`).** `spawn.structureless`, empty inventory, `/time set 1000`;
    the goal directive is `overworld.craft_kit {items: {stone_pickaxe: 1, stone_axe: 1}, gather:
    true}` (priority 9); exit gate: a stone pickaxe AND a stone axe (oracle); 600 s IGT. The
    skill decisions are in docs/modules/skills_overworld.md ("Live segment S1").

## Other changes made for the harness

* `rsg/shell/input.py`: `QuartzFocusProbe.frontmost_pid` turns the main run loop first
  (NSWorkspace's frontmost application is cached without a run loop, so a long-running process
  would never see a focus loss).
* `rsg/skills/overworld/common.py`: `look_for_block` uses `crosshair_scan` (yaw x pitch grid,
  F3 "Targeted Block", canopy refinement for logs) when the detector has no learned block
  classes (no weights: classical CV only), and as the fallback when a learned sweep sees none.
* `tests/skills_overworld/conftest.py`: `full_facts` loads without validation overlays (the
  live V13 overlay broke three tests that pin conservative values).

## Live log

See `results.json` and the operator log for every attempt. Notable findings are in the
"Findings" section below.

## Findings

* 2026-10-06 smoke attempt 1 (`smoke.chop_tree`, coded): `timeout`. The F3 overlay was closed,
  so the dimension was unknown and every overworld skill was filtered by `core.in_dimension`;
  the coded scheduler looped `survival.eat` (a no-op SUCCEEDED, runner.md cross-module bug 5)
  115 times. Fixed by decision 9. The harness itself worked end to end: setup, 116 decision
  pauses (F3+Esc), oracle IGT budget, clean end, audit clean (1,101 observations).
* Smoke attempt 2: `timeout`. The crosshair scan ran with move-pause-check (about 2.5 s of
  IGT per look; `overworld.gather` hit its 1,200-tick budget), then every think pause failed
  "pause could not be confirmed" and the F3 overlay kept toggling. `ops/pause_probe.py`
  reproduced it: F3 down / Esc tap / F3 up posted back to back paused the client only while the
  F3 overlay was hidden (V20 was validated that way); with the overlay shown 0/6 pauses. Fixed in
  `rsg/shell/pause.py` (`PauseKeys` holds F3 60 ms before and after the Esc tap: 12/12 with the
  overlay shown, overlay kept; test `tests/body_pixel/test_pause_chord_timing.py`), and the scan
  now turns without pausing (a standing scan is safe with the world running).
* Smoke attempt 3: **passed** at 93 s IGT (122 s RTA, 13 pauses, 0 deaths): the coded scheduler
  chose `overworld.gather` from the goal directive, the crosshair scan found the oak trunk, the
  agent walked to it, broke it and picked the log up; the oracle saw `minecraft:oak_log x1` and the
  director ended the attempt. The agent itself could not verify the log: the hotbar reader reads
  the 3D log icon as `unknown`, so the ledger never committed it (request filed for perception).
* The agent's own IGT estimate ran ahead of the oracle (222 s vs 120 s in attempt 1): it counts
  unpaused wall time from before setup and the pause / resume transitions.

* 2026-10-06 S1 attempt 1 (`20261006-074303-coded`, variant 0): aborted at 162 s IGT. A crosshair scan
  cost ~100 s IGT (three perception passes per look at 250-600 ms each: the host was loaded by
  other test runs), then an aim-check F3+Esc pause took effect after its confirmation gave up and
  the world stayed frozen with the stack believing it running (IGT never advanced, so no budget
  fired). Fixes: decision 10, `scan_turn`, the perception pump never captures back to back
  (`rsg/runner/perception.py`).
* S1 attempt 2 (`20261006-075129-coded`, variant 0): aborted at 252 s IGT. The scan found canopies;
  the nearest oak's trunk was hidden behind leaves at feet level; a log 15 blocks away stood on a
  bank two blocks high and travel_to side-stepped along it until the stall fallbacks fired. The
  unowned-pause auto-resume worked once. Fixes: `clear_leaves`, `approach` digs a step through
  soft walls.
* S1 attempt 3 (`20261006-075707-coded`, v0): timeout with 2 logs. The survival module's drop collection (item
  detection sweeps the weight-less detector never satisfies, then a 25-point grid walk) cost minutes per log. Fixes:
  count-verified `collect_drop`, trunk cells probed in place, F3+B declared off by the director (decision 12 below).
* S1 attempt 4 (`20261006-081720-coded`, v0): aborted; v0's trees were partly chopped by the earlier attempts. Found
  offline: the agent's fact base had no player eye heights, so classical hazard readings carried no distances and the
  motor would refuse the (flammable) crafting table: the PixelBody now hands the detector the motor's cited numbers.
* S1 attempt 5 (`20261006-082640-coded`, v1 snowy mountains): aborted. Over snow the F3 reader dropped the dimension
  line and the F3+Esc "Game paused" label was not classified, so think pauses failed confirmation in a loop. Fixes: the
  WorldModel reaffirms the held dimension on continuous XYZ; the director's IGT-rate watchdog; requests filed.
* S1 attempt 6 (`20261006-083416-coded`, v2 birch forest): timeout at 600 s, the furthest so far: 3 logs by 135 s,
  planks, table, sticks through the recipe book in 25 s, the table placed (eye-height fix), a wooden pickaxe at 191 s.
  No cobblestone: the motor read F3's "Targeted Fluid ... minecraft:empty" as a fluid, so every solid cell probed FLUID
  (no staircase step cleared, no stone found). Fixed in `rsg/motor/sense.py`.
* S1 attempt 7 (`20261006-084550-coded`, v2): aborted; falls into the pit beside the spawn and a drop resting on a
  lower log. Fixes: bottom log first, no slow fallback collection.
12. **F3+B declared off.** After the F3 check the director captures once; when the detection source saw no hitbox line
    pattern it sets the body's `view.hitboxes_on = False`, which skips the classical hitbox extractor (~120 ms of
    ~250 ms per 2880x1744 capture).
* S1 attempt 8 (`20261006-085101-coded`, v2): timeout at 601 s. Wooden pickaxe at 264 s; with the fluid fix the
  staircase broke blocks (3 dirt) but each step stopped `motor.hazards_unreadable` (the opened cell outside the
  verified view), about 2 min per step. Fix: `dig_for_stone` re-runs the step (`stone_dig_rechecks`).
* S1 attempt 9 (`20261006-090238-coded`, v3 savanna river): `stuck` (the new watchdog) at 0.65 s IGT: animated water
  behind the F3+Esc screen failed every pause confirmation. Fixed in `rsg/shell/pause.py` (see body_pixel.md).
* S1 attempt 10 (`20261006-090843-coded`, v2): timeout, the furthest: wooden pickaxe at 212 s, the staircase reached
  stone, 6 cobblestone at 495 s; the stone tools were not crafted in time (~100 s climbing back to the table, then
  `motor.f3_unreadable` / `screen_not_open`). Fix: the table is carried to the gather site (`carry_stations`).
* S1 attempt 11 (`20261006-092104-coded`, v2): failed at 470 s on the environment: the Claude desktop app became
  frontmost and the capture saw a 574 x 302 window, so every channel went UNAVAILABLE (the table had been carried).
  The director could not leave the game at the Game Menu without focus; the world was frozen with the oracle
  (`tick.freeze`, no input) instead. **Run `python -m rsg.practice.oracle_cli stopcheck --unfreeze` before the next live session.**
* S1 status: 11 coded attempts, 0 passes. Every stage of the chain has now run live (logs, recipe-book planks,
  table, sticks, table placement, wooden pickaxe at the table, staircase to stone, 6 cobblestone) but never all
  within 600 s IGT; the last three fixes (table carried, animated-water pause confirmation, staircase re-runs) are
  not yet proven to the gate. Remaining time sinks: the 72-point crosshair scan (~30 s per scan), staircase steps
  (~20-60 s each with per-cell probes), recurring 4-block falls at the v2 spawn (motor, open), and full-run
  supervisor deadlines firing inside the segment (requests.md 7).

13. **The IGT-rate watchdog judges only the time the agent did not pause (2026-10-06).** Attempt
    20261006-123000-llm ended `stuck` ("IGT advanced 29.6 s in 150 s wall") while six Opus thinks of
    15-24 s held the world paused through the agent's own PauseController: the old check excused the
    window only when >= 90 % of its 1 Hz samples saw the controller paused. Now the rate is IGT per
    wall second NOT owned by the controller (its accountant's exact paused seconds; without an
    accountant, intervals whose both samples saw it paused) and is judged only once the window holds
    `slow_min_running_s` (45 s) of unowned time. A pause/resume loop behind the controller's back
    (unconfirmed pauses never enter the accountant) is still caught. Tests:
    `tests/live/test_frozen_watchdog.py::test_strategist_think_pauses_are_not_a_pause_resume_loop`,
    `::test_mostly_owned_window_with_little_running_time_is_not_judged`.

## Micro-bench (`rsg.live.bench`, 2026-10-06)

Small tasks measured in batches of 10, so a part that works well can become the pattern for the
others. One trial = one segment attempt (`BenchDirector`, a `SegmentDirector` that also feeds a
`TrialScorer`) on a sampled spot:

* **Setup (oracle only, `BenchArena`):** `scenario.start spawn.structureless` on an anchor variant
  (player reset, Easy, clear weather), wait for the chunks, sample a spot from `state.blocks`
  (tree tasks: a natural trunk and a safe standing spot 3-8 blocks away within one block of its
  height; flat tasks: a safe spot within 20 blocks), then `/tp` (random yaw, or `facing` the
  second log with a clear line of sight), `/clear`, `/effect clear`, `/time set 1000`, hostiles and
  dropped items killed within 48 blocks, the task kit `/give`n (declared to the agent as hotbar
  slots), and a non-air snapshot of the box around spot and target. Safe = ground block under the
  feet, headroom, no fluid / hurting block within 3, no drop of more than 2 within 2.
* **Run:** the real stack on the PixelBody in the pause tier, coded scheduler, the task's skill as
  the goal directive (`--executor scripted`), or `policy_rocket.interact` on the crosshair target
  (`--executor rocket`, `facing` variants; the RocketPolicy joins the registry through the new
  `DirectorOptions.skill_policy`). Oracle sampled at 4 Hz.
* **Score (oracle only):** success = the exit gate; IGT from oracle ticks; wall; falls (landing
  more than 2 blocks below the last ground height, swimming excluded); water / lava entries and
  seconds; damage by source and deaths (the mod's `events` stream); stuck events (watchdog
  `stuck`, `stall_detected` / `loop_detected`, skill results with `stuck`); model calls by role.
* **Restore:** the box is diffed and put back with `/setblock` (bottom-up, block states kept), and
  dropped items are killed, so later trials see the same trees.
* **Evidence (`--out`):** `results.jsonl`, `dashboard.md` (a table per task: version, executor,
  variant, vision, n, success, median / p90 IGT over successes, median wall, falls, water, damage,
  deaths, stuck, model calls per trial, top failure causes), `trials/bench.<task>/<attempt>/` (the
  segment evidence plus `bench.json`).

```
rsg bench list
rsg bench run T1 --n 10 [--executor scripted|rocket] [--variant random|facing] [--version LABEL]
                        [--fix-note TEXT] [--anchors 0,2,4] [--seed S] [--vision on|off] [--out DIR]
rsg bench report [--out DIR]
```

Tasks: T1 one log (120 s), T2 four logs (240 s), T3 wooden pickaxe from 3 logs (120 s), T4 three
cobblestone with a wooden pickaxe (180 s), T5 stone pickaxe + stone axe from a kit (120 s).
Tests: `tests/live/test_bench.py` (geometry, scorer, dashboard, catalogue, and one offline trial
end to end over the toy client and a FakePracticeServer, including the restore).


### Bench options and guards added during T1 (2026-10-06 afternoon)

* `--dist DMIN-DMAX` (tree tasks: the target trunk's distance band, e.g. `6-15`) and `--woods oak,birch,...`
  (only trunks of these woods). Rows record `dist` / `woods`; the dashboard's version label shows them.
  Oracle block listings are split into x-slabs under the 4096-block limit (`box_tiles`), so 15-block
  spots sample and snapshot fully.
* Every trial's `run.log` carries one `rsg.motor.trace` line per primitive (arguments, result, wall
  and IGT-estimate time, walk gait counts). The logger is off by default and turned on by the bench.
* `DirectorOptions.verify_fov` (on in `rsg bench run` and `rsg segment run`): the client's vertical FOV
  is measured from two frames 6 degrees of pitch apart (`rsg.perception.calibration.fov_probe`, once per
  process and profile) and an attempt is refused when it differs from the declared `client.fov_normal`.
  Found live: the profile declared 110 while the practice client rendered 70; every spotter aim landed
  about twice as far off-centre as the target.
* `DirectorOptions.check_screen_lock` (on in both CLIs): an attempt is refused while the Mac screen is
  locked and a running one ends `game_unavailable` (the batch stops) instead of stalling.
* `PixelBody.keep_f3_open` (on in live attempts): an F3 overlay that reads closed in game for 0.25 s is
  re-opened with one F3 tap (at most one per 3 s).
