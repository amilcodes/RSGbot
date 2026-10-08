# Cleanup regression gate

The aligned-priorities cleanup (branch `cleanup/aligned-priorities`, worktree `../rsg-agent-cleanup`,
cut from tag `cleanup-baseline` = main at 2026-10-07 18:55, commit 96a639a) merges into main only
when a wave passes this gate. This file records the baseline and every wave's gate run.

## How the gate is run

- Worktree: `git worktree add -b cleanup/aligned-priorities ../rsg-agent-cleanup cleanup-baseline`.
- Interpreter: the main checkout's venv (`../rsg-agent/.venv/bin/python`, Python 3.14.7, pytest 9.1.1,
  pytest-asyncio 1.4.0; no xdist, no timeout plugin). `rsg` is not pip-installed, so running
  `python -m pytest` from the worktree root resolves `rsg` to the worktree (checked:
  `python -c "import rsg; print(rsg.__file__)"` prints `.../rsg-agent-cleanup/rsg/__init__.py`;
  `tests/conftest.py` also inserts its own repo root first on `sys.path`).
- Gitignored data the tests need is symlinked from the main checkout and treated as read-only
  (never written to from the worktree): `models/`, `calibration/`, `runs/validation/`,
  `data/lessons/L-*.json`, `bridge/mineflayer/node_modules/`. The symlinks are listed in
  `.git/info/exclude` so they never show up in `git status` or get committed.
- Command, from the worktree root, one process per test directory (30 directories):
  `python -m pytest tests/<dir> -q -rfE -p no:cacheprovider`
  - `tests/skills_nether` runs in its own lane. Since wave A1 (HT-02) the nine bunker acceptance
    sweeps (4-5 min each, `xfail(strict=False)`) carry the `acceptance` marker and the default
    `addopts` deselects them (`-m "not acceptance"`): the lane takes under 10 min. The gate runs them
    once per wave with `python -m pytest tests/skills_nether -m acceptance` and records their counts
    separately (they are rate measurements, not regressions).
  - `tests/integration` runs alone after every other lane has finished (its 3 `test_sim_campaign.py`
    tests are flaky under load; DEBT 10:35 [suite]).
  - Other directories run in 3 parallel lanes.
  - 11 directories gate ~93 tests on the user's own 1.16.1 client jar
    (`RSG__PATHS__CLIENT_JAR_PATH="$HOME/Library/Application Support/minecraft/versions/1.16.1/1.16.1.jar"`;
    read-only asset input, not game input). A wave that touches perception, bodies, calculators,
    knowledge, supervisor, worldmodel or skills_survival re-runs those directories with the jar set.
- Since wave B one command runs all of the above: `python scripts/gate_lanes.py --out <dir> [--acceptance]` (lanes,
  then the `run_alone`-marked tests alone, then the acceptance sweeps; writes `<dir>/summary.md` in the table form
  below; keep `<dir>` under `../live/checks/cleanup_gate/`, not in a scratchpad).
- Pass rule for a wave: no failure that is not in the baseline list below, and the sim end-to-end
  runs listed below still pass. No game input, no model calls (the conftest disables them).
- Since wave A1 (HT-01) the 7 baseline failures are `xfail(strict=True)` with their diagnosed cause
  as the reason (`tests/skills_endgame/test_scenarios.py`, `tests/skills_nether/test_scenarios.py`),
  so the comparison becomes **0 failed** and the baseline's 7 move to xfailed. A strict XPASS there
  means a fix landed: remove that seed's mark.

## Sim end-to-end runs (offline SimBody, scripted policies; no model calls)

There is no separate "control mode" switch at the baseline (nothing in `rsg/` or `tests/` names one;
the advisory-control workflow is adding it in main). Until it lands, each policy has one mode and the
gate runs these:

| Policy | Command (from the worktree root) |
| --- | --- |
| commander (CLI) | `python -m rsg commander sim --seed 1 --steps 120` |
| commander (tests) | `python -m pytest tests/commander/test_sim_e2e.py -q` |
| direct (`granularity: step`) | `python -m pytest tests/commander/test_direct.py -q -k "on_the_sim or director_runs"` |
| direct2 (`granularity: direct2`) | `python -m pytest tests/commander/test_direct2.py -q -k "runs_steps or end_to_end_tree or director_runs or crosshair"` |

Baseline results for these are in the baseline section below.

## Baseline (2026-10-07 18:52-19:34, worktree at 96a639a = `cleanup-baseline`)

Run as described above: 4 lanes (A: skills_nether alone; B: the other skills directories;
C: body/perception/motor; D: the rest), then `tests/integration` alone once every lane had finished.
Another workflow's pytest run shared the machine (load average 8-14 on 10 cores) throughout.
Without the client jar (the jar-gated tests skip; see the jar run below).

| directory | passed | failed/error | skipped | xfailed | xpassed | wall | exit |
| --- | --- | --- | --- | --- | --- | --- | --- |
| tests/arbiter | 219 | 0 | 1 | 0 | 0 | 0m10s | 0 |
| tests/body_pixel | 348 | 0 | 1 | 0 | 0 | 0m55s | 0 |
| tests/body_sim | 331 | 0 | 1 | 0 | 0 | 3m22s | 0 |
| tests/body_state | 193 | 0 | 1 | 0 | 0 | 0m10s | 0 |
| tests/calculators | 241 | 0 | 7 | 0 | 0 | 0m53s | 0 |
| tests/commander | 191 | 0 | 0 | 0 | 0 | 2m13s | 0 |
| tests/core | 124 | 0 | 0 | 0 | 0 | 0m21s | 0 |
| tests/eval | 204 | 0 | 3 | 0 | 0 | 0m04s | 0 |
| tests/gates | 263 | 0 | 0 | 0 | 0 | 0m04s | 0 |
| tests/integration | 30 | 0 | 0 | 0 | 0 | 5m40s | 0 |
| tests/knowledge | 185 | 0 | 1 | 0 | 0 | 0m12s | 0 |
| tests/live | 202 | 0 | 0 | 0 | 0 | 1m23s | 0 |
| tests/motor | 290 | 0 | 0 | 0 | 0 | 2m39s | 0 |
| tests/perception_detector | 290 | 0 | 59 | 0 | 0 | 0m15s | 0 |
| tests/perception_hud_gui | 302 | 0 | 22 | 0 | 0 | 0m43s | 0 |
| tests/perception_overlay | 192 | 0 | 2 | 0 | 0 | 0m21s | 0 |
| tests/policy_rocket | 28 | 0 | 0 | 0 | 0 | 0m40s | 0 |
| tests/policy_vpt | 55 | 0 | 0 | 0 | 0 | 0m14s | 0 |
| tests/practice | 198 | 0 | 2 | 0 | 0 | 0m08s | 0 |
| tests/runner | 98 | 0 | 0 | 0 | 0 | 0m21s | 0 |
| tests/skills_endgame | 140 | 3 | 0 | 0 | 0 | 12m45s | 1 |
| tests/skills_nether | 137 | 4 | 0 | 13 | 2 | 35m35s | 1 |
| tests/skills_overworld | 182 | 0 | 0 | 0 | 0 | 6m08s | 0 |
| tests/skills_survival | 269 | 0 | 1 | 0 | 0 | 9m14s | 0 |
| tests/strategist | 206 | 0 | 0 | 0 | 0 | 0m11s | 0 |
| tests/supervisor | 319 | 0 | 1 | 0 | 0 | 0m37s | 0 |
| tests/training | 181 | 0 | 0 | 0 | 0 | 0m14s | 0 |
| tests/validation | 143 | 0 | 1 | 0 | 0 | 0m23s | 0 |
| tests/vision_advisor | 30 | 0 | 0 | 0 | 0 | 0m05s | 0 |
| tests/worldmodel | 178 | 0 | 1 | 0 | 0 | 0m16s | 0 |
| **total** | 5769 | 7 | 104 | 13 | 2 | 86m (sum of lanes) | |

**Failures (7, all in the known list of DECISIONS 10:35 [suite] / DEBT P3-4):**
- `tests/skills_endgame/test_scenarios.py::test_end_crystals[8]`
- `tests/skills_endgame/test_scenarios.py::test_end_crystals[3]`
- `tests/skills_endgame/test_scenarios.py::test_perched_dragon[3]`
- `tests/skills_nether/test_scenarios.py::test_booth_barter_site[2]`
- `tests/skills_nether/test_scenarios.py::test_spawner_bunker_site[1]`
- `tests/skills_nether/test_scenarios.py::test_spawner_bunker_site[5]`
- `tests/skills_nether/test_scenarios.py::test_warped_forest_hunt_is_safe[1]`

- Totals: **5769 passed, 7 failed, 104 skipped, 13 xfailed, 2 xpassed** (the 7 failures are exactly the
  known deterministic set-piece sims from DECISIONS 1062 "5660 passed, 7 failed"; the suite has grown by
  ~110 tests since that run: direct2, anchors, motor-fixes, motor_smoke).
- The 3 flaky `tests/integration/test_sim_campaign.py` tests **passed** when the directory ran alone
  (30 passed, 5m40s). A failure there in a wave run is re-run alone before it counts.
- Longest directories: skills_nether 35m35s (13 xfailed acceptance sweeps), skills_endgame 12m45s,
  skills_survival 9m14s, skills_overworld 6m08s, integration 5m40s, body_sim 3m22s, motor 2m39s.
  Everything else is under 2m15s. Wall clock for the whole baseline: 42 min with 4 lanes.
- Per-directory logs: scratchpad `gate/<dir>.log` of this session (not kept in the repo).

### Sim end-to-end runs at the baseline (all pass)

| Run | Result |
| --- | --- |
| `python -m rsg commander sim --seed 1 --steps 120` | exit 0, outcome `step_limit`, 120 steps, igt 911 s, wall 30 s, phases `portal`, 15 milestones, 39 programs (9 verified, 29 failed), tiers commander 38 / coded takeover 9 / coded rest (budget) 68 / screen 3 |
| `python -m pytest tests/commander/test_sim_e2e.py -q` | 9 passed (11 s) |
| `python -m pytest tests/commander/test_direct.py -q -k "on_the_sim or director_runs"` | 2 passed (17 s): `test_per_step_policy_runs_primitives_and_skills_on_the_sim`, `test_director_runs_a_direct_attempt_and_records_it` |
| `python -m pytest tests/commander/test_direct2.py -q -k "runs_steps or end_to_end_tree or director_runs or crosshair"` | 4 passed (18 s): `test_one_conversation_runs_steps_with_deltas_effects_and_frames`, `test_scripted_end_to_end_tree_loop_on_the_sim`, `test_one_answer_clears_then_mines_the_crosshair_then_the_next_log_up`, `test_director_runs_a_direct2_attempt_and_records_it` |

The commander CLI numbers (verified/failed/tiers) are the policy fake's deterministic trace; a wave
that changes them needs a DECISIONS entry (behaviour change), a pure cleanup must leave them equal.

### Jar-gated directories re-run with the client jar (19:36-19:45, 2 lanes)

Same worktree and command with `RSG__PATHS__CLIENT_JAR_PATH` set; the 11 directories that gate tests on the jar.

| directory | passed | failed/error | skipped | xfailed | xpassed | wall | exit |
| --- | --- | --- | --- | --- | --- | --- | --- |
| tests/body_pixel | 348 | 0 | 1 | 0 | 0 | 0m45s | 0 |
| tests/body_sim | 332 | 0 | 0 | 0 | 0 | 2m38s | 0 |
| tests/calculators | 248 | 0 | 0 | 0 | 0 | 1m07s | 0 |
| tests/core | 124 | 0 | 0 | 0 | 0 | 0m11s | 0 |
| tests/knowledge | 186 | 0 | 0 | 0 | 0 | 0m14s | 0 |
| tests/perception_detector | 348 | 0 | 1 | 0 | 0 | 0m25s | 0 |
| tests/perception_hud_gui | 323 | 0 | 1 | 0 | 0 | 1m22s | 0 |
| tests/perception_overlay | 194 | 0 | 0 | 0 | 0 | 0m12s | 0 |
| tests/skills_survival | 270 | 0 | 0 | 0 | 0 | 7m26s | 0 |
| tests/supervisor | 320 | 0 | 0 | 0 | 0 | 0m27s | 0 |
| tests/worldmodel | 179 | 0 | 0 | 0 | 0 | 0m11s | 0 |
| **total** | 2872 | 0 | 3 | 0 | 0 | 14m (sum of lanes) | |


No failures. +93 passed / -93 skipped against the no-jar run of the same directories; the 3 remaining
skips need other external inputs (a real save, SpeedRunIGT records, an obs-websocket).

**Whole-suite baseline with the jar (no-jar run with these 11 directories replaced): 5862 passed,
7 failed (the known list above), 11 skipped, 13 xfailed, 2 xpassed.** This is the number every wave
is compared against.

## Wave gates

(appended per wave: date, commits, directories re-run, counts, new failures = none, sim e2e results)

### Wave A1 (2026-10-07 21:10-22:50, worktree at `c0da890` + this file)

Commits on `cleanup/aligned-priorities` (each one item, each revertable on its own):

| Commit | Item | What |
| --- | --- | --- |
| `9ecfc4a` | A1-1 HT-01 | the 7 known-red sims are `xfail(strict=True)` with their DEBT 10:35 cause |
| `fbdf3fe` | A1-2 HT-02 | `acceptance` marker on the 9 bunker sweeps; default `addopts` deselects them |
| `6d0d286` | A1-3a PK-1 | 19 dead perception / knowledge / worldmodel symbols deleted (+3 orphaned imports) |
| `1293725` | A1-3b MS-03 | dead motor / skills / sim-body helpers and 2 unused `MotorConfig` fields deleted |
| `b1b5588` | A1-3c | unused exported `table_summary` deleted; `ExecRig` kept (used through `build_executive`) |
| `4112874` | A1-4 MS-02 | 19 never-emitted reason rows and 2 unregistered literals removed |
| `2493b07` | A1-5a SL-01 | `rsg/motor/physics.py`: fall model + pixel-lava light rule, one-wave re-exports |
| `aea183f` | A1-5b SL-01 | alarms, blocks, sentinel and tests read `rsg.motor.physics`; re-exports dropped |
| `c0da890` | A1-6 MS-01 | enderman hunt without an axe -> FAILED `survival.no_weapon` (DECISIONS 21:47 [cleanup]) |

Skipped: `ExecRig` deletion (the audit counted name mentions; `build_executive` returns it and
`tests/supervisor/test_executive.py`, `tests/runner/test_stack_parts.py` use the rig);
`objective_tree.STRUCTURAL`, `CommanderMemory.count_for`, `sound._wrap` (advisory-owned files, B-9).

Per-item tests (run on a snapshot of the committed tree so later edits could not leak in):
A1-1/A1-2 `tests/skills_nether` 137 passed, 9 deselected, 9 xfailed, 1 xpassed in 8m29 (baseline 4
failed, 13 xfailed, 2 xpassed, 35m35), `tests/skills_endgame` 140 passed, 3 xfailed in 7m07 (baseline
3 failed); A1-3 with the jar: core 124, gates 263, knowledge 186, motor 290, perception_detector
348/1 skipped, perception_hud_gui 323/1, perception_overlay 194, supervisor 320, worldmodel 179,
body_sim 332, all equal to the jar baseline; A1-4 `tests/core` + the four `test_registry.py` +
`tests/motor/test_result_sense.py` 167 passed; A1-5 `tests/core/test_import_boundaries.py`,
`tests/supervisor`, `tests/gates`, `tests/motor/test_lava_light.py` 588 passed, 1 skipped (no jar), import
order checked in fresh interpreters (gates-first, sentinel-first, motor-first: no cycle); A1-6 the new
test is `core.exception` on the old code and passes on the new (0.4 s).

**A1-7 (HT-03) evidence, no code change.** `tests/integration/test_sim_campaign.py` run alone twice
with `--durations=0` (another workflow's `pytest tests/commander` and an advisory replay shared the
machine): 8 passed both times; the campaign fixture (20 attempts, 10 workers) took 84.7 s at load
6-15 and 62.0 s at load 9-15 on 10 cores, against `wall_timeout_s=900` (a >10x margin), so the
runner-half limit is not what fails under load (A2-8 is dropped). The flaky verdict "stall level 3 ...
in dragon" comes from `rsg/supervisor/stall.py`, which counts **IGT ticks** (`view.clock.igt_ticks`),
so it is a genuine in-sim stall that appears only when the executive's wall-clock paths lag behind
the simulator's IGT: the `time.monotonic()` respawn throttle (`rsg/supervisor/executive.py:839`,
`deaths.respawn_retry_s`) sits exactly on the dragon phase's death / re-entry path. Fix in B-11
(executive half, advisory-owned file), with a DECISIONS entry if the live throttle changes.

#### Wave A1 gate (2026-10-07 21:56-22:31, worktree at `2df9dff`, every directory with the client jar)

4 lanes (skills_nether alone; the other three as in the baseline), then `tests/integration` alone,
then the acceptance sweeps alone. An offline advisory replay (API-bound) shared the machine; load
average 7-12 on 10 cores.

| directory | passed | failed/error | skipped | xfailed | xpassed | deselected | wall |
| --- | --- | --- | --- | --- | --- | --- | --- |
| tests/arbiter | 219 | 0 | 1 | 0 | 0 | 0 | 7s |
| tests/body_pixel | 348 | 0 | 1 | 0 | 0 | 0 | 48s |
| tests/body_sim | 332 | 0 | 0 | 0 | 0 | 0 | 132s |
| tests/body_state | 193 | 0 | 1 | 0 | 0 | 0 | 9s |
| tests/calculators | 248 | 0 | 0 | 0 | 0 | 0 | 56s |
| tests/commander | 191 | 0 | 0 | 0 | 0 | 0 | 89s |
| tests/core | 124 | 0 | 0 | 0 | 0 | 0 | 10s |
| tests/eval | 204 | 0 | 3 | 0 | 0 | 0 | 3s |
| tests/gates | 263 | 0 | 0 | 0 | 0 | 0 | 3s |
| tests/integration (alone) | 30 | 0 | 0 | 0 | 0 | 0 | 178s |
| tests/knowledge | 186 | 0 | 0 | 0 | 0 | 0 | 10s |
| tests/live | 202 | 0 | 0 | 0 | 0 | 0 | 73s |
| tests/motor | 290 | 0 | 0 | 0 | 0 | 0 | 99s |
| tests/perception_detector | 348 | 0 | 1 | 0 | 0 | 0 | 18s |
| tests/perception_hud_gui | 323 | 0 | 1 | 0 | 0 | 0 | 62s |
| tests/perception_overlay | 194 | 0 | 0 | 0 | 0 | 0 | 9s |
| tests/policy_rocket | 28 | 0 | 0 | 0 | 0 | 0 | 18s |
| tests/policy_vpt | 55 | 0 | 0 | 0 | 0 | 0 | 8s |
| tests/practice | 198 | 0 | 2 | 0 | 0 | 0 | 6s |
| tests/runner | 98 | 0 | 0 | 0 | 0 | 0 | 16s |
| tests/skills_endgame | 140 | 0 | 0 | 3 | 0 | 0 | 519s |
| tests/skills_nether | 138 | 0 | 0 | 9 | 1 | 9 | 595s |
| tests/skills_overworld | 182 | 0 | 0 | 0 | 0 | 0 | 348s |
| tests/skills_survival | 270 | 0 | 0 | 0 | 0 | 0 | 370s |
| tests/strategist | 206 | 0 | 0 | 0 | 0 | 0 | 7s |
| tests/supervisor | 320 | 0 | 0 | 0 | 0 | 0 | 25s |
| tests/training | 181 | 0 | 0 | 0 | 0 | 0 | 11s |
| tests/validation | 143 | 0 | 1 | 0 | 0 | 0 | 13s |
| tests/vision_advisor | 30 | 0 | 0 | 0 | 0 | 0 | 3s |
| tests/worldmodel | 179 | 0 | 0 | 0 | 0 | 0 | 11s |
| **total** | **5863** | **0** | 11 | 12 | 1 | 9 | 35 min wall |
| `tests/skills_nether -m acceptance` (alone) | 0 | 0 | 0 | 8 | 1 | 148 | 905s |

- Against the jar baseline (5862 passed, 7 failed, 11 skipped, 13 xfailed, 2 xpassed): +1 passed (the
  new A1-6 precondition test), the 7 known failures are now strict xfails, **0 failed, no new
  failure**. Every xfail/xpass of the baseline is accounted for: nether 4 failed + 13 xfailed + 2
  xpassed = 4 strict xfails + 5 xfailed + 1 xpassed (default lane) + 8 xfailed + 1 xpassed (acceptance).
- `tests/skills_nether` default lane: 35m35 -> 9m55 (HT-02).
- Sim end-to-end: `tests/commander` 191 passed includes `test_sim_e2e.py` (9), the two Direct runs and
  the four Direct v2 runs listed above. `python -m rsg commander sim --seed 1 --steps 120`: exit 0,
  `step_limit`, 120 steps, 40 programs, 10 verified, 28 failed, tiers commander 37 / coded takeover 6 /
  coded rest (budget) 62 / screen 12 / gate_blocked 1. **The recorded baseline trace (39/9/29, igt 911)
  is not reproducible**: the CLI's coded-rest budget depends on wall time, so the trace varies with
  machine load. Measured side by side at 21:55 under the same load, a `git archive cleanup-baseline`
  copy (same symlinked data) gave 40/10/28 with igt 1045 and 1070; this branch gave 40/10/28 with igt
  1045, 1065 and 1070. Equal distributions: no behaviour change. Later waves compare against a
  side-by-side baseline run, not the recorded numbers.

### Wave A2 (2026-10-07 22:56 - 2026-10-08 00:20, worktree at `d77c100`)

Starting point: main after the wave-1 merge (`79569c1`, which brought the advisory-control and Direct v2 snapshot
into the branch: +36 tests in `tests/commander`). Commits:

| Commit | Item | What |
| --- | --- | --- |
| `3e3535d` | A2-1 PK-4 | one `auto_gui_scale` (ink); the widgets' strided view is `gui_grid_view` |
| `9576208` | A2-3 PK-3 | hud `FrameGeometry` -> `HudFrame`, one-wave alias |
| `99cc4fd` | A2-4 DL-03 | one frame downscale / encoder in `rsg/llm/images.py` (byte-identical; new test) |
| `eedaaa2` | A2-5 DL-02 | lazy exports in `rsg/arbiter/__init__.py`; `rsg.llm` docstring |
| `72d2af4` | A2-6 MS-05 | detection geometry from the reflex module into `rsg/motor/geometry.py` |
| `a026a55` | A2-7 MS-04 | one `DEADLY` / `DEADLY_OR_BLIND` in `rsg.skills.survival.base` |
| `d77c100` | notes | DEBT 23:50 [cleanup]; plan status |

Not done: A2-2 (the `%`-based `wrap` copies are not formula-identical to `wrap_degrees`: DEBT 23:50 [cleanup]);
A2-8 (dropped by A1-7). Per-item tests are in each commit message.

#### Wave A2 gate (2026-10-07 23:52 - 2026-10-08 00:20, every directory with the client jar)

Same procedure as A1 (4 lanes, then `tests/integration` alone, then the acceptance sweeps alone). Load 5-10.

| directory | passed | failed/error | skipped | xfailed | xpassed | deselected | wall |
| --- | --- | --- | --- | --- | --- | --- | --- |
| tests/arbiter | 222 | 0 | 1 | 0 | 0 | 0 | 7s |
| tests/body_pixel | 348 | 0 | 1 | 0 | 0 | 0 | 45s |
| tests/body_sim | 332 | 0 | 0 | 0 | 0 | 0 | 128s |
| tests/body_state | 193 | 0 | 1 | 0 | 0 | 0 | 9s |
| tests/calculators | 248 | 0 | 0 | 0 | 0 | 0 | 49s |
| tests/commander | 227 | 0 | 0 | 0 | 0 | 0 | 96s |
| tests/core | 124 | 0 | 0 | 0 | 0 | 0 | 8s |
| tests/eval | 204 | 0 | 3 | 0 | 0 | 0 | 2s |
| tests/gates | 263 | 0 | 0 | 0 | 0 | 0 | 2s |
| tests/integration (alone) | 30 | 0 | 0 | 0 | 0 | 0 | 146s |
| tests/knowledge | 186 | 0 | 0 | 0 | 0 | 0 | 10s |
| tests/live | 202 | 0 | 0 | 0 | 0 | 0 | 73s |
| tests/motor | 290 | 0 | 0 | 0 | 0 | 0 | 95s |
| tests/perception_detector | 348 | 0 | 1 | 0 | 0 | 0 | 17s |
| tests/perception_hud_gui | 323 | 0 | 1 | 0 | 0 | 0 | 55s |
| tests/perception_overlay | 194 | 0 | 0 | 0 | 0 | 0 | 8s |
| tests/policy_rocket | 28 | 0 | 0 | 0 | 0 | 0 | 18s |
| tests/policy_vpt | 55 | 0 | 0 | 0 | 0 | 0 | 12s |
| tests/practice | 198 | 0 | 2 | 0 | 0 | 0 | 6s |
| tests/runner | 98 | 0 | 0 | 0 | 0 | 0 | 17s |
| tests/skills_endgame | 140 | 0 | 0 | 3 | 0 | 0 | 480s |
| tests/skills_nether | 138 | 0 | 0 | 9 | 1 | 9 | 553s |
| tests/skills_overworld | 182 | 0 | 0 | 0 | 0 | 0 | 317s |
| tests/skills_survival | 270 | 0 | 0 | 0 | 0 | 0 | 348s |
| tests/strategist | 206 | 0 | 0 | 0 | 0 | 0 | 8s |
| tests/supervisor | 320 | 0 | 0 | 0 | 0 | 0 | 24s |
| tests/training | 181 | 0 | 0 | 0 | 0 | 0 | 9s |
| tests/validation | 143 | 0 | 1 | 0 | 0 | 0 | 13s |
| tests/vision_advisor | 30 | 0 | 0 | 0 | 0 | 0 | 3s |
| tests/worldmodel | 179 | 0 | 0 | 0 | 0 | 0 | 10s |
| **total** | **5902** | **0** | 11 | 12 | 1 | 9 | |
| `tests/skills_nether -m acceptance` (alone) | 0 | 0 | 0 | 8 | 1 | 148 | 888s |

- Against wave A1 (5863) + the advisory / Direct v2 snapshot (+36 in `tests/commander`): 5899 expected, **5902
  passed** (+3: `tests/arbiter/test_frame_images.py`), **0 failed**, skips / xfails / xpasses / deselections
  unchanged, acceptance sweeps unchanged (8 xfailed, 1 xpassed).
- Sim end-to-end, both control modes (`RSG__COMMANDER__CONTROL=guarded|advisory`): `tests/commander/test_sim_e2e.py` +
  the two Direct runs 11 passed, the four Direct v2 runs 4 passed, in each mode; `tests/commander/test_advisory.py`
  (in the 227) exercises the advisory hooks of all three policies. `python -m rsg commander sim --seed 1 --steps 120`,
  twice per mode: `step_limit`, 120 steps, 40 programs, 10 verified, 28 failed, tiers 37 / 6 / 62 / 12 / 1, igt 1045
  (the side-by-side run at `79569c1` before the wave: the same, igt 1045 / 1070). No behaviour change.


### Wave B (2026-10-08 00:35-01:40, worktree at `b781a90`)

Starting point: main after the wave-A2 merge (`8de80f4`; the advisory-control and Direct v2 work was already in it via
the wave-1 snapshot; `[advisory] landed` 22:45, `[direct2]` review 19:20). Commits:

| Commit | Item | What |
| --- | --- | --- |
| `6c4c9ce` | B-9 | one-wave aliases (`FrameGeometry`, the reflex-module geometry re-exports) and dead `STRUCTURAL` / `count_for` removed |
| `90b9e05` | B-3 DL-05 | `RSG__COMMANDER__*` env names derived from the config fields (equal to the old hand list); flags-OFF test |
| `c740eb5` | B-1 DL-01 | live CLIs default to `--arbiter commander` (DECISIONS 2026-10-08 00:50 [cleanup]) |
| `135184c` | B-8 PK-5 | the objective tree expands over the run's goal graph (DECISIONS 01:00; flag OFF) |
| `8013361` | B-2a DL-03 | one SKILLS line / image block / SOUND line in the direct2 trio (old vs new equal on 3000 records and 4 widths) |
| `2f656ba` | B-2b DL-03 | `GameFrameKeeper` and the spotter-target readers move to `rsg/vision_advisor` |
| `a17404a` | HT | `scripts/gate_lanes.py` lane runner; `run_alone` marker on the sim campaign |
| `ff91e51` | B-4 SL-02 | the lava gates apply the F3 block-light refutation (DECISIONS 01:25) |
| `c6760f4` | B-6 DL-02 | legacy picker / strategist marked as the comparison arm (docstrings) |
| `b781a90` | B-7 + B-5 docs | DEBT index refreshed, DECISIONS index extended, ARCHITECTURE 0.2-0.5, LIVE_RULES pointer |

Not done (DEBT 2026-10-08 01:45 [cleanup]): B-10, B-11, B-12, the computed-once hazard object of B-5; P1-3 closed as
not a defect.

#### Wave B gate (2026-10-08 01:13-01:37, every directory with the client jar)

Run with the new runner: `python scripts/gate_lanes.py --out ../live/checks/cleanup_gate/waveB --lanes 3 --acceptance`
(skills_nether in its own lane, three more lanes, then the `run_alone` tests with nothing else running, then the
acceptance sweeps). Logs in `../live/checks/cleanup_gate/waveB/` (the session scratchpad was wiped at 01:11 by something
outside this workflow, killing the first attempt: gate logs now live in the persistent live workspace). Load 4-6.
`tests/integration` appears as two rows: its 22 ordinary tests in a lane, its 8 sim-campaign tests in `run_alone`.

| run | passed | failed/error | skipped | xfailed | xpassed | deselected | wall | exit |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| arbiter | 222 | 0 | 1 | 0 | 0 | 0 | 7s | 0 |
| body_pixel | 348 | 0 | 1 | 0 | 0 | 0 | 44s | 0 |
| body_sim | 332 | 0 | 0 | 0 | 0 | 0 | 131s | 0 |
| body_state | 193 | 0 | 1 | 0 | 0 | 0 | 9s | 0 |
| calculators | 248 | 0 | 0 | 0 | 0 | 0 | 50s | 0 |
| commander | 232 | 0 | 0 | 0 | 0 | 0 | 86s | 0 |
| core | 124 | 0 | 0 | 0 | 0 | 0 | 7s | 0 |
| eval | 204 | 0 | 3 | 0 | 0 | 0 | 2s | 0 |
| gates | 265 | 0 | 0 | 0 | 0 | 0 | 3s | 0 |
| integration | 22 | 0 | 0 | 0 | 0 | 8 | 92s | 0 |
| knowledge | 186 | 0 | 0 | 0 | 0 | 0 | 11s | 0 |
| live | 202 | 0 | 0 | 0 | 0 | 0 | 73s | 0 |
| motor | 290 | 0 | 0 | 0 | 0 | 0 | 99s | 0 |
| perception_detector | 348 | 0 | 1 | 0 | 0 | 0 | 16s | 0 |
| perception_hud_gui | 323 | 0 | 1 | 0 | 0 | 0 | 57s | 0 |
| perception_overlay | 194 | 0 | 0 | 0 | 0 | 0 | 8s | 0 |
| policy_rocket | 28 | 0 | 0 | 0 | 0 | 0 | 20s | 0 |
| policy_vpt | 55 | 0 | 0 | 0 | 0 | 0 | 12s | 0 |
| practice | 198 | 0 | 2 | 0 | 0 | 0 | 7s | 0 |
| runner | 98 | 0 | 0 | 0 | 0 | 0 | 14s | 0 |
| skills_endgame | 140 | 0 | 0 | 3 | 0 | 0 | 568s | 0 |
| skills_nether | 138 | 0 | 0 | 9 | 1 | 9 | 647s | 0 |
| skills_overworld | 182 | 0 | 0 | 0 | 0 | 0 | 394s | 0 |
| skills_survival | 270 | 0 | 0 | 0 | 0 | 0 | 387s | 0 |
| strategist | 206 | 0 | 0 | 0 | 0 | 0 | 7s | 0 |
| supervisor | 320 | 0 | 0 | 0 | 0 | 0 | 23s | 0 |
| training | 181 | 0 | 0 | 0 | 0 | 0 | 7s | 0 |
| validation | 143 | 0 | 1 | 0 | 0 | 0 | 12s | 0 |
| vision_advisor | 30 | 0 | 0 | 0 | 0 | 0 | 2s | 0 |
| worldmodel | 179 | 0 | 0 | 0 | 0 | 0 | 10s | 0 |
| acceptance | 0 | 0 | 0 | 8 | 1 | 5933 | 826s | 0 |
| run_alone | 8 | 0 | 0 | 0 | 0 | 5934 | 74s | 0 |
| **total** (without acceptance) | **5909** | **0** | 11 | 12 | 1 | 9 | | |

- Against wave A2 (5902): **5909 passed** (+7 new tests: `test_config_flags.py` 3, the tree's run-graph test, the shared
  SKILLS line, the two lava-light gate tests), **0 failed**; skips, xfails, xpasses and the default deselections
  unchanged; acceptance sweeps unchanged (8 xfailed, 1 xpassed).
- Sim end-to-end, both control modes (`RSG__COMMANDER__CONTROL=guarded|advisory`): `test_sim_e2e.py` + the two Direct runs
  11 passed, the four Direct v2 runs 4 passed, in each mode. `python -m rsg commander sim --seed 1 --steps 120`, this branch
  and main (`8de80f4`) side by side, each mode: `step_limit`, 120 steps, igt 1045, 40 programs, 10 verified, 28 failed,
  tiers commander 37 / coded takeover 6 / screen 12 / gate_blocked 1 / coded rest (budget) 62 in all four runs. B-1 does
  not touch this CLI (it changes `rsg.live run` / `rsg segment run` defaults only); B-4 and B-8 do not apply in the sim
  (SIM-provenance hazards; tree flag OFF).
