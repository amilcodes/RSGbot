Memory track is done. Spatial memory is verified and tuned against saved attempts, and the flag is still OFF. Nothing touched the live game, nothing was committed, and the only shared code I touched was the four spatial files.

**What changed**
- **Smaller MAP section.** Every packet now gets 2–4 lines: where the agent is, how far it has explored in 8 compass directions, the 2 best unexplored directions plus any unsafe ones, the nearest 3 things that matter in the current phase, and one line if a loop was just flagged. On 135 saved attempts it never went over 73 tokens (before: up to 220; on the test fixture, 351 before and 91 now).
- **ASCII map only on demand.** The full view and a 15x15 map (was 21x21) now appear only after a loop, stall or no-progress replan, or when something asks for it with `SpatialHook.request_map()`. It no longer appears at start, phase change, death or respawn. The full view is 673 tokens on the fixture (was 879).
- **Loop detector tuned.**
  - The "stuck in a small area" flag now waits 60 s without progress instead of 90.
  - It now needs only 16 blocks walked instead of 30.
  - The back-and-forth flag is now off while progress is under 30 s old, since collecting wood from nearby trees also moves back and forth.
  - Time windows now include the last position before the window starts. Standing still records no new positions, so windows used to look shorter than they were.
- **Coverage functions for the coded search policy** (not built yet): which 16-block chunks or 432-block Nether regions have been seen, and how much of each direction has been seen within a given radius.
- **New replay tool:** `.venv/bin/python -m rsg.worldmodel.spatial_replay <attempt dirs> --json out`. The memory sees only what the agent saw; oracle traces are used only to label stalls and measure position error.

**Replay results** (135 attempts, 3.13 hours of game time)

| | Before | After |
|---|---|---|
| Moving-but-confined stalls caught | 2/4 | 3/4 |
| False alarms | 0 | 1 (0.32 per game hour) |
| Max MAP tokens | 220 | 73 |

- The one false alarm fired 7 s before the agent finally got its first log (attempt 20261006-075707). The 3 other new warnings fall in a slow no-progress stall that the existing 120 s stall detector also flagged.
- The missed stall (20261006-081720) is mostly standing still, which the existing stall detector already handles.
- Of the 54 no-progress periods in the data, 47 are the agent standing still and 3 are it wandering widely. True back-and-forth loops are rare, so the recall figure rests on only 4 examples.
- The map is built from accurate positions. Against the oracle (20,443 samples), the error is median 0.0, p99 0.86 blocks; agent path / true path is 0.999. I added no filter for bad position reads because nothing showed one was needed.

**Outputs**
- **Marker:** `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/live/markers/spatial_ready`
  - The flag to set is `RSG__COMMANDER__SPATIAL_MEMORY=1` (or `RSG__COMMANDER__JSON='{"spatial_memory": true}'`). It also works with the per-step direct policy, which inherits the same hook.
  - Adoption criteria for the on/off comparison are in the marker.
- **Decision record:** I created `docs/DECISIONS.md` (entry "Spatial memory: compact MAP block + loop detector tuned on saved attempts"). I also created `docs/DEBT.md`. Its main items:
  - No Commander command asks for the map yet.
  - The search policy is not built.
  - The labelled sample is small.
  - The dragon phase could trigger false loop flags.
  - Each repeated warning in a long stall triggers another Opus replan.
- **Replay reports:** `final_tuned.json` and `final_precode.json` (the code before my changes), in `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/spatial_replay/`

**Tests:** 53 passed across the three spatial test files and `test_packet_prompts.py`. Separately, `test_sim_e2e.py`, `test_review_fixes.py` and `test_direct.py` also pass.

Files are in `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent`:
- `rsg/worldmodel/spatial.py`
- `rsg/worldmodel/spatial_replay.py` (new)
- `rsg/commander/spatial_hook.py`
- `tests/worldmodel/test_spatial.py`
- `tests/worldmodel/test_spatial_replay.py` (new)
- `tests/commander/test_spatial_hook.py`
- `docs/DECISIONS.md` (new)
- `docs/DEBT.md` (new)

---

I built the hybrid per-step policy as a mode of the Commander (`--arbiter direct`) and tested it offline: 20 new tests pass, and 15 real calls on saved frames were all valid. It has not run live, and it is off unless that flag is passed. Nothing was committed and the game was not touched.

**How it works**
- Before every move, the model gets the current frame at 1280 px with the a1–h4 grid and marks, plus the Commander's normal packet (F3, vitals, inventory with the exit gate, surroundings, memory, MAP when on).
- It also gets a new DIRECT block: the model's own notes, which it rewrites, and the last 8 actions with what each one changed (moved, facing, targeted block, inventory, health, dimension, IGT).
- It answers 1–3 actions. An action is either an exact primitive or any existing Commander skill (`gather`, `craft`, `goto`, `mine_down`, `build_portal`, `use_skill`, …):
  - The primitives are `look`, `look_at` (pixel, mark, cell or bearing), `move`, `attack`, `mine_target`, `use`, `hotbar`, `inventory`, `click_slot`, `drop`, `wait_ticks` and `craft_item`.
  - Skill actions go through the Commander's compiler, so they keep its budgets, guards, perception-checked postconditions and the failure index.
- **Models:** Sonnet 5.5 decides every routine step. Opus 5.5 decides:
  - at the start, on death, respawn or phase change;
  - after damage, or on a dimension change;
  - after 8 decisions with no progress (it also gets the detailed MAP);
  - at least every 15 decisions, to review and rewrite the notes;
  - when the last answer asked to escalate;
  - to approve or replace any risky skill action Sonnet proposes.
- **Hard gates**, only where they can't be wrong:
  - a move is refused if visible lava, or a known drop deeper than 3 blocks, is in its path; this is re-checked every 5 ticks;
  - any health loss releases all keys;
  - irreplaceable items can't be dropped;
  - unknowns never block a move.
- **Budget** is per attempt rather than per IGT hour: 800 Sonnet calls, 120 Opus calls, $60 shadow. Glances are off because the policy already looks every step.

**Offline results** (Max login, $0 billed)
- **Main eval:** 12 saved S1/T1/W1 frames, the same points as the Commander eval, none from `quarantine_private`.
  - All 12 answers were schema-valid and compiled.
  - Sonnet took 3.4 s at the median (3.0–6.4 s), about $0.018 per call. Opus took 5.0–8.9 s.
  - Sonnet mostly picked `gather` or `craft`. On the underwater frame, Opus chose to move forward and jump to leave the water, then craft.
- **Failure-recovery check:** 3 more calls, each preceded by two made-up `gather` failures. All 3 were valid (3.5–4.0 s), and the model switched to primitives:
  - `look_at` plus `move` toward the oak trunk at g2–g3; I checked the frame and it is there;
  - turning toward a birch trunk on the left;
  - `mine_target` on a spruce log already in reach.
- **Tests:** `.venv/bin/python -m pytest tests/commander/test_direct.py -q` gives 20 passed in about 18 s. They cover the parser, the gate geometry, a full simulated run through the real executive and arbiter, the Opus triggers, Opus approval of risky actions, repair and fallback, and the offline director with `--arbiter direct`.
- `tests/commander` plus `tests/live` gives 191 passed. One existing check fails in `tests/core`: `test_import_boundaries.py::test_dependency_direction`, because `rsg.calculators.eye_subpixel` and `precise_eye` import `rsg.perception`. Those files belong to the Advantages track, not this work.

**Live command** (when the live driver can spare the game; avoids spawn variant 0)
```
RSG__PATHS__CLIENT_JAR_PATH="/Users/AmilAgrawal/Library/Application Support/minecraft/versions/1.16.1/1.16.1.jar" .venv/bin/python -m rsg.live run S1_wood_to_stone --arbiter direct --mode training --background --variant 1 --igt-budget 600
```
Settings can be overridden with `--commander-config '{"direct": {"opus_every_steps": 10, "stuck_steps": 6}}'`. At 4–6 s of wall time per decision, a 600 s IGT S1 attempt may take 15–30 minutes. Each attempt's `commander.jsonl` now also logs every decision and action, `decisions.md` gets `DECIDE`/`STEP`/`ACT` lines, and `summary.json` has a `commander.direct` section.

**Files**

New, all in `rsg-agent` unless noted:
- `rsg/commander/direct.py`: the per-step planner, reusing the Commander's pieces and arbiter.
- `rsg/commander/direct_actions.py`: action list, answer parser, schema and system prompt (passes the rejected-claims lint).
- `rsg/commander/direct_skill.py`: the primitives as one skill, with the hard gates.
- `rsg/commander/direct_replay.py`: offline eval on saved frames.
- `tests/commander/test_direct.py`
- `docs/DIRECT.md`
- `scratchpad/direct/run_direct_eval.py`: the eval driver. Results are in `scratchpad/direct/eval_real1` and `eval_real2` (plus `.log` files).
- `scratchpad/live/markers/direct_ready`: tells the live driver how to smoke it.

Small edits:
- `rsg/commander/config.py`: new `granularity` and `direct` settings, and an env override.
- `rsg/commander/wiring.py`: builds the direct mode when granularity is `step`.
- `rsg/live/__main__.py`: `direct` added as an `--arbiter` choice.
- `rsg/live/agent.py` and `rsg/live/director.py`: commander checks also accept `direct`.
- `docs/DECISIONS.md`: a `[direct]` entry covering why a hybrid, what Astra showed, and how it will be judged.
- `docs/DEBT.md`: a `[direct]` entry; the main item is that the direct planner depends on Commander planner internals.

**How it will be judged:** an A/B on S1 variants 1–3 against the Commander and coded arms, at least 3 attempts per arm per variant. It becomes the default only if its pass rate and furthest milestone are at least as good as the Commander's with no more deaths. Otherwise it stays available as a recovery tool for stuck steps.

**What Astra showed:** press reports of Vals' 141-hour GPT-6 Astra run say it got 6 blaze rods and 3 pearls and found a warped forest. It then lost everything when a creeper destroyed its chest and bed. These sources don't describe its harness, so "direct worked best" is recorded as your reading, not something we measured.

Sources:
- [Beebom: GPT-6 Astra spent hours farming potatoes](https://beebom.com/gpt-6-astra-spent-hours-farming-potatoes-in-minecraft-after-blown-up-by-creeper/)
- [EarlyGame](https://earlygame.com/news/gaming/chatgpt-paranoid-creeper-ruins-minecraft-progress)
- [TechEBlog](https://www.techeblog.com/gpt-6-astra-minecraft-creeper-explode-farmed-potatoes/)

---

I built and tested the danger sentinel offline. It never touched the game, the flag is OFF by default, and nothing was committed. In the simulator it took the water-bucket ledge falls from 0 of 13 landed unhurt to 9 of 13.

**What the existing danger handling does (audit)**
- **Detection:** the alarm watchdog already covers subtitles, health changes, F3 falling (after 4 blocks), lava pixels and detections. It runs on every frame the executive sees, and each check costs about 0.05 ms.
- **What limits reaction speed:** frames arrive slowly. A full perception read takes about 185 ms, and 300–900 ms under load. Evaluation cost is not a factor.
- **Pause tier (every live run so far):** an alarm pauses the game and cancels the running skill. It then only *offers* the reflex to the planner, which costs a 15–24 s Opus call.
- **Falls get no first aid at all** in the pause tier, because the water clutch is on a denylist there.
- **Known loops:** the lava ledge reflex looped (tour finding 7), and one low-air episode caused 4 planner calls (request 12).

**What I built**
- **New package:** `rsg/supervisor/sentinel/`, sitting inside the existing supervisor and executive.
  - It reuses the watchdog's alarm hits (no second subtitle matcher), the eight existing reflex skills, the reflex-priority body lease, the executive's alarm pause and the supervisor's replan reason.
- **Response:** on a trigger it releases movement immediately, runs coded first aid from the reflex table, freezes the world (pause tier only), and gives the planner one line.
  - The line is at most 118 characters, e.g. `DANGER fall: falling 4.1 blocks at 14 b/s, y 82; aid water_bucket_save ok; frozen`.
  - The latest notes are also kept for the direct per-step policy.
- **Danger triggers and first aid:**

| Threat | First aid |
|---|---|
| Fall (detected from F3 Y speed) | Water clutch if a bucket is held and not in the Nether |
| Lava under the feet, in lava, or lava ahead | Lava ledge guard (stop, sneak, back off), then extinguish if burning |
| On fire | Extinguish |
| Ghast/blaze shot or a nearby fireball | Break line of sight |
| Angry piglin or hoglin | Threat response with fighting forbidden, else retreat |
| Low health | Seal in and eat, else retreat |

- **"Need for thought" triggers:** an unknown screen mid-skill, entering a structure the current phase isn't already about, or a key item vanishing mid-skill. These freeze and send a `THINK` line without any reflex.
- **Debounce:** a threat must show on 1–2 frames before it fires, and each episode gets one response. A failed first aid gets one retry. There are cooldowns after an episode ends, the same lava pool is not reported twice within 60 s, and lava-ahead is ignored during portal and lava skills. At most 3 freezes per 30 s; over that, first aid still runs but no freeze or note.
- **Safety rules:** no reflex in the table ever attacks, and the threat response always runs with fighting forbidden in the Nether. No retreat runs while lava is within 4 blocks.
- **Ordering:** a more severe danger cancels a running first aid and goes first. Lava-then-fire is handled in one response with one freeze and one note. Under the live executive, no decision or planner pause can start until the freeze and note are done.
- **Cost:** about 0.03 ms per frame (p99 0.05 ms), against the 5 ms budget.
- **Shared files changed:** three additive hooks in `rsg/supervisor/executive.py`, one config field in `rsg/supervisor/config.py`, and one line in `docs/ARCHITECTURE.md`.
- **Flag:** `RSG_SENTINEL=1`, with a single underscore because `Settings.load` rejects any unknown `RSG__*` variable.

**Results (simulator only)**
- **Tests:** 61 new tests: one per trigger, debounce and hysteresis, escalation, chaining, both tiers, ordering, the safety rules, the note format and the budget. The whole supervisor test directory passes (284 passed, 1 skipped), and so do the Commander tests (107) with the flag on.
- **Injected-threat timeline:** every frame ran through the real watchdog. Six real episodes produced exactly six responses and six notes. Lava pops, far lava and repeated subtitles caused no freezes.
- **Ledge fall A/B:** heights 6–30 blocks, pause tier, holding a water bucket. With the sentinel ON, 9 of 13 landed unhurt; OFF, 0 of 13, with 3 deaths. Keys are released about 0.1 ms after the trigger.
- **8-seed campaign A/B:** both arms completed 8/8, with median time 36.9 vs 37.7 min and identical deaths, so no regression. Its falls and item changes come from the simulator's scripted stand-ins teleporting the player, so they say nothing about real play.

**How to judge it:** a live A/B on the same segment and variants with `RSG_SENTINEL=1` vs unset. Adopt it if deaths and damage per hour go down, and alarm-caused planner calls go down. Pass rate and time must not get worse, and false alarms should stay at or under 1 per hour. The full entry is in `docs/DECISIONS.md` (tagged [sentinel]), the known debt in `docs/DEBT.md`, and a ready-but-not-enabled marker is in `scratchpad/live/markers/sentinel_ready`.

**Problems found outside my track**
1. **The water clutch reflex itself is unreliable**, with or without the sentinel. It lands hurt at some fall timings, e.g. using the bucket at a gap of 2.26 or 2.61 blocks fails while 2.41 works. It also dies on falls faster than about 1.5 blocks per tick, i.e. around 30 blocks. All four sentinel-ON failures in the sweep are this. The repro is `scratchpad/dbg_reflex.py`. A likely fix is to place the water one tick earlier using the fall speed, and to check the simulator's water-landing order against vanilla.
2. **The Commander's `RSG__COMMANDER__*` env overrides would crash `Settings.load`** for the same unknown-key reason, if anyone sets them.
3. **The lava first aid backs off but doesn't place a block.** It is logged as debt.

Files are in `rsg-agent/`:
- `rsg/supervisor/sentinel/__init__.py`
- `rsg/supervisor/sentinel/config.py`
- `rsg/supervisor/sentinel/signals.py`
- `rsg/supervisor/sentinel/sentinel.py`
- `rsg/supervisor/sentinel/table.py`
- `rsg/supervisor/sentinel/hook.py`
- `rsg/supervisor/sentinel/events.py`
- `rsg/supervisor/sentinel/testing.py`
- `rsg/supervisor/executive.py`
- `rsg/supervisor/config.py`
- `tests/supervisor/test_sentinel.py`
- `tests/supervisor/test_sentinel_executive.py`
- `tests/supervisor/test_sentinel_sim.py`
- `docs/DECISIONS.md`
- `docs/DEBT.md`
- `docs/ARCHITECTURE.md`

Evidence is in `scratchpad/`:
- `sentinel_campaign/on2/REPORT.md`
- `sentinel_campaign/off2/REPORT.md`
- `sentinel_campaign/fall_sweep.txt`
- `sentinel_bench.py`
- `dbg_reflex.py`

---

**Verdict:** the per-step policy (`--arbiter direct`) is ready for one live S1 smoke. The review found 8 defects and fixed them all, with tests. It has still not run live, nothing was committed, and the game was not touched.

**Defects fixed:**
1. **Aiming was off when looking up or down (shared with the Commander).** Converting a pixel to a look direction ignored the camera's pitch. Looking 45° down at a block, `look_at` missed by 9.3° of yaw and 7.6° of pitch. The fix is in `rsg/commander/compile.py`, so it also corrects the Commander's mark, cell and pixel targets and the spotter's pixel targets in `packet.py`.
2. **Moves held keys longer than asked.** The screen reads between 5-tick chunks happen with keys still held, so `move ticks=20` could hold 32 ticks. It now counts game ticks, so the overrun is at most one read: 23 ticks in the same test. Each action's log line shows the ticks actually held.
3. **Damage could go unnoticed.** Health was compared with the reading at the start of the action, so a hit after regenerating a heart passed. It is now compared with the previous reading, and checked after every primitive, not just moves. Health lost during a skill action now also sends the next decision to Opus.
4. **Risky actions could run unreviewed.** When Opus failed or was out of budget, Sonnet's risky action ran anyway. The risky action and everything after it are now cut. The safe actions before it still run, and the next decision is told why.
5. **Nothing stopped a loop.**
   - Direct mode never counted decisions as programs, so the Commander's no-progress watchdog and the spatial-memory loop replans never fired. They now apply unchanged.
   - New breaker: 3 decisions in a row that change nothing go to Opus once (`loop_decisions`), and at 6 the coded scheduler takes 3 decisions.
   - The progress check now uses the Commander's definition plus the inventory, so there is one definition instead of two.
   - The Commander's verified and failed step counters now count only skill steps. Before, every primitive counted as a verified step, which kept the watchdog from ever firing and made the A/B counters incomparable.
6. **Duplicated code with the Commander.** Four pieces copied from `planner.py` are now shared helpers in it (`_cycle_view`, `_coded_tier`, `_invalid_answer`, `NO_VERIFY_OPS`). The Commander's behaviour is unchanged.
7. **The lava and drop check looked too short a distance ahead.** It now uses sprint-jump speed (7.2 b/s) when those keys are held, plus a 1.5-block stopping margin.
8. **`drop` with an unread held slot was allowed.** It is now refused, since the item could be a pearl or an eye.

**Tests:** all three runs pass. The direct tests (`test_direct.py`) now number 27 (7 new); `tests/commander` gives 100 and `tests/live` 91. The import-boundary test still fails, now on files from other tracks (for example `rsg/worldmodel/search_bench`), none in `rsg/commander`.

**Cost per game minute** is now recorded in `summary.json` under `commander.direct.cost`. The offline estimate is about $0.4–1.0 shadow and 1.5–3 wall minutes per IGT minute, before Opus calls.

**Not fixed, logged in DEBT.md:**
- There is still no Commander critic in direct mode; the Opus sign-off replaces it.
- Outside training mode, the think pause closes an open inventory, so opening it and clicking a slot must happen in the same answer.
- The loop thresholds (3/6 decisions, 120 s IGT) are not tuned on live data yet.
- A run of inventory-only decisions could count as a loop.
- A move can still overrun by one screen read after its last chunk.

**Live command** (written to `markers/direct_ready` with each flag explained; run from `rsg-agent`):
```
RSG__PATHS__CLIENT_JAR_PATH="/Users/AmilAgrawal/Library/Application Support/minecraft/versions/1.16.1/1.16.1.jar" .venv/bin/python -m rsg.live run S1_wood_to_stone --arbiter direct --mode training --background --variant 1 --igt-budget 600
```
Optional overrides: `--commander-config '{"direct": {"opus_every_steps": 10, "stuck_steps": 6, "loop_decisions": 3, "chunk_ticks": 5}}'`. Run variants 2–3 next for the A/B against `--arbiter commander`, at least 3 attempts per arm per variant. Stop and report if there are any pause leaks, if keys stay down after the attempt, or if there are more than 2 loop takeovers in one attempt.

Files are in `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/`.

Changed:
- `rsg/commander/direct.py`
- `rsg/commander/direct_skill.py`
- `rsg/commander/planner.py`
- `rsg/commander/compile.py`
- `rsg/commander/config.py`
- `tests/commander/test_direct.py`

Docs:
- `docs/DECISIONS.md` (new "[direct] Adversarial review" entry)
- `docs/DEBT.md` (new follow-ups section; the spatial-loop item is marked resolved)
- `docs/DIRECT.md`

Scratchpad (`/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/`):
- `live/markers/direct_ready`
- `live/requests.md` (new "[direct 02:30]" note)
- Backups from before the review: `planner.py.bak`, `compile.py.bak`, `direct.py.bak`

---

I built all three top items as offline modules behind flags that are OFF by default. In simulation, two precise eye throws 30 blocks apart find the exact stronghold chunk from 1000 blocks in 100% of runs, against 82.5% for today's method after a 300-block walk. None of this has been tried in the live game. The precise eye path also cannot run until the client profile's mouse sensitivity is changed from 0.5 to 0.058765005, which is core config's file.

The 26 new tests pass. The full calculators + endgame run (382 tests) had 4 failures. I believe none are caused by this work, because every flag is OFF and those code paths are unchanged:
- **One deselected:** `test_facts_config.py::test_eyes_and_strongholds` (a fact value is 2, the test expects 5). It failed before any of my changes.
- **Three crystal/dragon sim scenarios:** `test_end_crystals[3]`, `test_end_crystals[8]` and `test_perched_dragon[3]`. They also failed in the earlier run, before the crystals change existed, so whether they predate my other edits is not checked.

**1. Stronghold location**
- **Exact yaw** (`rsg/calculators/yaw_ledger.py`): at sensitivity 0.058765005 every mouse count turns exactly 1/64°. The yaw is then known exactly from counts sent plus F3 text, in 3–4 F3 reads from a cold start (1000 simulated starts). Your calibration file at sensitivity 0.5 already shows one injected count equals one game unit.
- **Sub-pixel eye** (`rsg/calculators/eye_subpixel.py`): on synthetic frames with the real jar texture, bearing error is about 0.002°, and the reported uncertainty is honest (z-score RMS 1.12).
- **F3+C** (`rsg/calculators/f3c.py`, `rsg/skills/endgame/f3c_reader.py`): tap only (refuses taps over 0.25 s; the debug crash needs 10 s held). The whole clipboard is saved and restored, and the reader switches itself off if the input policy denies the chord. It has no detector for the user being at the Mac, so it is a separate flag, `precise_f3c`.
- **Wiring:** `rsg/skills/endgame/precise_eye.py` plus flag-guarded hooks in `eyes.py`, `triangulate.py` and `config.py` (flag `precise_eye`). The old F3 alignment still runs and is logged as a cross-check.

| From 1000 blocks (200 runs each) | Right chunk | Median / p99 error |
|---|---|---|
| Current, 2 throws, 300-block walk | 82.5% | 0 / 23 blocks |
| Precise, 2 throws, 30-block sidestep | 100% | 0 / 0 |
| Precise, same, ledger off by one count in 5% of throws | 99% | 0 / 0 |
| Precise, 1 throw | 57.5% | 0 / 1040 |

One throw is not enough even at 0.005° accuracy. The full table, including Nether-exit and spawn cases, is in `docs/BOT_ADVANTAGES.md`.

**Side finding:** today's alignment centres the crosshair on the visible eye sprite, which sits half a texel right of the eye itself. That is a systematic +0.075 to +0.22° bias on every throw. The direction comes from reading the renderer code, not from observation; validation step V-A3 checks it. The fix is cheap, but the perception/motor code belongs to the Live track.

**2. Pie-ray** (`rsg/calculators/pie_ray.py`, `rsg/skills/endgame/pie_ray.py`): finds a spawner or chest's 16-block section from where it enters and leaves the view, at two stations. It works in tests but is not wired into any skill. The on/off threshold needs live calibration, and terrain culling may hide some sections.

**3. Crystal ballistics** (`rsg/calculators/ballistics.py`, flag `ballistics_v2` in `crystals.solve_shot`): models the arrow spread and snaps the crystal height to the known spike heights. Snapping and pillar matching raise the hit chance per shot by up to 0.44. Beyond about 75 blocks, a crystal 45 blocks up is out of bow range, so stations must be closer. It does not model blocks in the arrow's path.

**What's needed live:**
- Core config adds a profile with the new sensitivity, then re-run `rsg selftest --calibrate-aim`; expect 64 counts per degree, and stop if it isn't a whole multiple.
- Check the half-texel direction, and the capture-geometry assumptions, against the practice mod's true eye target (step V-A3).
- A/B on S5a (`exit.eye_triangulation`) and S6c (`end.crystals_intact`). Adopt only if the gate is reached at least as often with lower median IGT, and no confident-but-wrong stronghold estimate appears.

The step-by-step plan with pass criteria is in the `advantages_ready` marker. I appended three `[advantages]` entries to `docs/DECISIONS.md` and one to `docs/DEBT.md`. No Ninjabrain formulas were used, per `docs/LICENSING.md`. Nothing was committed.

Files are in `rsg-agent/`:
- `docs/BOT_ADVANTAGES.md`
- `rsg/calculators/yaw_ledger.py`
- `rsg/calculators/eye_subpixel.py`
- `rsg/calculators/precise_eye.py`
- `rsg/calculators/f3c.py`
- `rsg/calculators/ballistics.py`
- `rsg/calculators/pie_ray.py`
- `rsg/skills/endgame/precise_eye.py`
- `rsg/skills/endgame/f3c_reader.py`
- `rsg/skills/endgame/pie_ray.py`
- `tests/calculators/test_bot_advantages.py`
- `tests/skills_endgame/test_bot_advantages_skills.py`

The marker file is at /private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/live/markers/advantages_ready

---

I built the coded search policy, the `search.target` skill that runs it, an offline benchmark and tests, and wrote the marker and DECISIONS/DEBT entries. The flag is off by default and needs `spatial_memory` on too. I didn't touch the live game or commit anything. On the offline toy worlds it clearly beats today's search for bastions, fortresses and villages, but gains little or nothing for warped forest, lava and surface iron.

I also found and fixed a bug in the spatial memory's hookup: skills never actually received the memory. The executive copies the shared settings dict when it is built, and the memory was added to it later. So the frontier advice for explore legs and `nether.search_step_out` has never been active in a full run. It's fixed in `rsg/commander/wiring.py`, so any run with `spatial_memory=1` will now behave differently on explore legs. Whoever runs that A/B should know.

**How it works**
- The LLM calls it with `use_skill skill=search.target target=<bastion|fortress|nether_structure|warped_forest|village|lava|surface_iron>`, optionally with `max_legs` (default 6), `bearing`, `new_only` or `max_radius`. It works the same for the program Commander and the per-step policy.
- The code picks each leg from the spatial memory:
  - It searches only where a structure can start (the start areas of Nether regions and village grid cells), and skips a region once a structure has been found there.
  - It never re-searches ground already walked or probed.
  - It avoids directions marked unsafe and directions where a leg already failed.
- It reuses existing skills: `nether.travel` or `overworld.walk_to` for travel, and `nether.structure_search` (one point) or `commander.survey` (8 views) for probes.
- **Outcomes:** found → success; leg cap reached → partial, and the next call carries on where it stopped; giving up → `search.exhausted`, `budget_spent`, `legs_failing` or `wrong_dimension`, with a suggestion of what to try instead.
- When the flag is on, the MAP block gets one SEARCH line saying how to call it and showing the latest search.

**Offline results** (toy worlds built from the same placement rules, tuned on seeds 1–40 and reported on seeds 101–200, every policy given the same budget). The table shows success rate against the best baseline, with the search called the way the LLM would (4 probes per call, other activity in between):

| Target | Coded | Best baseline |
|---|---|---|
| Bastion | 0.57 | 0.47 |
| Fortress | 0.53 | 0.28 |
| Any Nether structure | 0.87 | 0.60 |
| Village | 0.61 | 0.35 |
| Warped forest | 0.65 | 0.60 |
| Lava | 0.53 | 0.53 |
| Surface iron | 0.54 | 0.49 |

- In one uninterrupted call, the structure targets still gain 13–21 points and village 7. Warped forest, lava and iron do slightly worse than a plain spiral or frontier walk.
- The coded policy never re-probes the same spot. When today's `nether.structure_search` is called again it restarts from scratch and re-probes about 69% of its points.
- On the simulated game body, a scripted `use_skill skill=search.target target=lava` runs end to end and returns a partial result with evidence.
- These numbers compare policies; they are not live success rates. The sight distances are guesses until we can measure them live.

**Tests:** 13 policy tests and 9 skill tests pass, including a simulated-body run that checks the skill is registered only when both flags are on. All the spatial-memory tests and the commander tests I ran still pass (`test_sim_e2e`, `test_direct`, `test_review_fixes`, `test_compile`, `test_dsl`, `test_packet_prompts`).

**Still to do (recorded in `docs/DEBT.md`):**
- Measure the sight distances from live probe logs.
- The chance of a village per grid cell (0.35) is an assumption, not a fact.
- With no phase cards loaded, the skill would be offered in every phase.
- A second bug with the same cause, which I left for the Commander track: survey frames never reach the contact sheet.

**To turn it on:** `RSG__COMMANDER__SPATIAL_MEMORY=1 RSG__COMMANDER__SEARCH_POLICY=1`. Adopt only if, with spatial memory on in both arms, median in-game time from entering the Nether to the first bastion or fortress is lower, success within the segment budget is not lower, and there are no extra deaths on search legs. These criteria are in the marker and in `docs/DECISIONS.md`.

Files are in `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent`:
- New:
  - `rsg/worldmodel/search_policy.py`
  - `rsg/worldmodel/search_bench.py` (run with `.venv/bin/python -m rsg.worldmodel.search_bench --worlds 100 --seed0 101 [--interrupt 4] --json out`)
  - `rsg/commander/search_skill.py`
  - `tests/worldmodel/test_search_policy.py`
  - `tests/commander/test_search_skill.py`
- Edited:
  - `rsg/worldmodel/spatial.py` (probe records, saved search state)
  - `rsg/commander/spatial_hook.py` (SEARCH line in MAP, search state in the summary)
  - `rsg/commander/config.py` (the `search_policy` flag and its env var)
  - `rsg/commander/wiring.py` (registers the skill, plus the bug fix)
  - `docs/DECISIONS.md`
  - `docs/DEBT.md`

Benchmark reports are in `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/search_bench/`:
- `heldout_101_200.txt` / `.json`
- `heldout_101_200_interrupt4.txt` / `.json`
- `tuning_1_40.txt` / `.json`

The marker is at `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/live/markers/search_ready`. I also added a `[search 02:15]` note to `live/requests.md` in the same scratchpad.

---

Stage 1 missed its target: none of the 4 scored S1 attempts passed (N2–N5), so I'm well short of 3 passes in the last 5. Every attempt hit the 600 s IGT limit without making the stone tools. Wood and the wooden pickaxe are now fast. Getting stone is the blocker: when the camera has to aim steeply down, it never settles on the target, so digging stalls.

Stop state at 02:47: no attempt running, none of my processes left, world loaded. The game reported itself unpaused at the end; I didn't separately check that ticks are unfrozen.

**Scoreboard rows** (milestones are the first IGT second the oracle shows each item; all attempts used the Commander, mostly Opus replans):

| attempt | variant | result | milestones (IGT s) | IGT / wall | Claude calls | root cause | fix |
|---|---|---|---|---|---|---|---|
| N1 (01:15) | v1 | interrupted | – | – | – | the workflow restart at 01:18 killed it, not the agent | – |
| N2 012044 | v2 | FAIL, timeout | log 48, table 120, wpick 267, cobble 370 | 600 / 828 | 29 | craft at the table failed 5 times with the crosshair already on the table; spawn survey wasted 12 s; gather and staircase cut at 3 cobblestone | aim fix; survey fails fast |
| N3 015230 | v3 | FAIL, timeout | none | 600 / 798 | 20 | lava-alarm loop at spawn, camera stuck while chopping acacia, fell into a stone pit | place a held table instead of walking back |
| N4 021002 | v4 | FAIL, timeout | log 35, table 83, wpick 98, cobble 459 | 600 / 881 | 28 | staircase and gather cut at 20 s while digging dirt (3 dirt, 0 stone) | progress guard counts any item collected |
| N5 022931 | v4 | FAIL, timeout | log 22, table 75, wpick 90, cobble 516 | 601 / 1054 | 51 | every stone try (staircase ×5, tunnel ×4) failed on the steep aim; a red poppy read as lava | open |

The wooden pickaxe went from 267 s (N2) to 90–98 s (N4, N5).

**Fixes made.** Each has a regression test that fails without the fix and passes with it, and the related test suites pass. Each has an entry in `docs/DECISIONS.md`.
1. `rsg/motor/primitives/blocks.py`, `aim_at_block`: if the precise aim doesn't settle, the block still counts when F3 shows the crosshair on it.
2. `rsg/motor/primitives/aim.py`, `look_to`: aim failures now report turns the body refused and the adapted gains. Diagnostics only; behaviour is unchanged.
3. `rsg/skills/overworld/survey.py` and `config.py`: the spawn survey stops after 3 unreadable captures (it can't succeed without detector weights). It now fails in 2–5 s instead of 12.
4. `rsg/skills/overworld/kit.py`, `ensure_station`: when a table is in the inventory, it places that one instead of walking back to a remembered table it can't target.
5. `rsg/commander/monitor.py`: the "no progress" guard on gather/mine steps now counts any item collected, so digging dirt before the first stone isn't cut off.

**Open failures:**
- **Steep-pitch aim stall (the main blocker).** `look_to` ends with yaw converged and pitch 2–15° off after 14 steps. The body refused no turns and the gain stays near 1.0. This happens in all of N2–N5. Opus in N5 concluded the camera can't reach steep pitch and left to look for exposed stone. I didn't find the root cause. In order of likelihood:
  - the facing read lags the turn by one step, so the loop over-corrects;
  - the mod drops look events around the tick-freeze pause;
  - F3 text misreads at steep pitch.

  I filed it in `requests.md` (02:38) with a short bench that would tell these apart.
- **Hazard false positive:** a red poppy was read as lava, which tripped the lava-ledge reflex and stopped a walk (N5).
- **Lava-alarm loop at spawn:** an earlier loop at spawn (N3), already listed as tour request 7.
- **Opus still plans the spawn survey first every time.** It now costs only 2–5 s, but nothing tells the planner the detector is unavailable (in `docs/DEBT.md`).
- **Short 20 s progress window:** the first log gather in N4 was cut about 1 s before its first log (in `docs/DEBT.md`).

Files are in `.../scratchpad/live/night/`:
- `SCOREBOARD.md`
- `notes.json`
- `sb.py`
- `watch.py`
- `attempts/S1_wood_to_stone/`

Project files:
- `rsg-agent/docs/DECISIONS.md` (entries 02:20 and 02:30)
- `rsg-agent/docs/DEBT.md`
- `.../scratchpad/live/requests.md` (the 02:38 request)
- `.../scratchpad/live/operator_log.md` (`[night]` lines)

---

I did both parts offline: the danger sentinel review found and fixed 7 defects, and the hazard detector pipeline is built and tested. Nothing has been trained on real frames: the memory gate was closed the whole session (swap free fell from 1.6 GB to 917 MB, against the 2 GB rule), so even the tiny synthetic smoke run is deferred. The game was not touched, the sentinel flag is still OFF, and nothing was committed.

**Sentinel review**

Every fix has a regression test in the new `test_sentinel_review.py`. With the fixes reverted, 5 of the first 10 of those tests fail and the operator test hangs.

1. **One bad F3 reading could fire a fall response.** A single wrong digit (64 read as 61), or a pearl landing lower, counted as a fall. The water-bucket reflex then poured water at the feet of a player standing still. I added a physics check: a drop faster than a real fall could manage from the known speed is ignored. The watchdog's own fall alarm is ignored on that frame too. A real fall that gets misjudged is caught one capture later; real falls still fire at capture intervals of 1 to 12 ticks.
2. **It could fight the operator.** With the operator holding the body (kill switch or halt), the first aid still ran, resumed an operator pause, and then waited forever for the body. Now it stands down in that case: no keys, no first aid, no resume, no freeze. The threat is answered once the operator lets go.
3. **A worse danger could wait behind a smaller one.** If a fall started while a lava response was still waiting to begin, the lava back-off ran first. The most severe danger now goes first.
4. **It interrupted a skill that was already handling the threat.** For example, low health while `seal_and_eat` was running cancelled it, re-ran it, then froze and called the planner. That no longer happens.
5. **The direct per-step policy and the Commander's item ops raised false notes.** Deliberate item use (placing a bed, throwing the last eye) raised "item vanished" freezes with an Opus call. Walking up to lava on purpose triggered the back-off loop from tour finding 7. Both are exempt now; lava under the feet and standing in lava still fire.
6. **False alarms still froze the world and called the planner.** When every first aid reports "no threat", the note is now kept for the planner's context only, with no freeze and no 15–24 s Opus call.
7. **Over the freeze limit, other alarms could be lost.** A held alarm that would have paused the game with the flag off now forces the note anyway.

I also raised the wait for a fresh frame after first aid from 0.25 s to 1 s, since the old value was shorter than the live capture interval under load.

On latency, nothing changed: keys are released 0.03–0.08 ms after the trigger. Reaction time is limited by frame capture (185 ms, 300–900 ms under load), not by the sentinel.

**Results:** the supervisor tests pass (299 passed, 1 skipped, 15 of them new), and the Commander tests pass with `RSG_SENTINEL=1` (117). The ledge-fall comparison is unchanged: 9 of 13 landed unhurt with the sentinel on, 0 of 13 with it off.

**Detector pipeline**

- **Model:** a small plain-torch detector (117k parameters, no downloads) for 15 classes: ghast, fireball, blaze, small fireball, piglin, zombified piglin, hoglin, magma cube, wither skeleton, enderman, creeper, skeleton, arrow, lava and fire. The class names are the same ones the sentinel and the reflexes already read.
  - It exports in the format the existing learned-detector runtime loads, so enabling it later is only config.
  - At 512×288, one frame takes 10.6 ms on CPU (2 threads) or 3.7 ms on MPS.
  - Training checks the memory gate at the start and every 50 steps, and stops with a checkpoint if it closes.
- **Collector:** it runs a practice scenario, makes the player damage-proof, summons hazards in front of the camera and freezes the world. It then keeps a frame only if label snapshots taken before and after the capture agree within 2 px, so the labels match the pixels exactly. The default plan is 1,080 shots over 10 scenarios. It has never run against the live game.
- **Tests:** 20 new tests pass. They cover the class map, the memory gate, network shapes, targets, the loss falling, train → eval → export → runtime decode, and the collector against a fake backend.
- **Queued in `markers/detector_queued`, nothing run:**
  1. Collection: needs the game free for about 40–70 min, between attempts.
  2. Dataset build: offline.
  3. Train, eval, export: only when the gate passes.
  4. Adoption bar: held-out accuracy (AP@0.5) of at least 0.6 on fireball, small fireball, ghast, blaze and lava, and at most 1 false positive per 100 frames with no hazard. Then a live A/B on S3/S4.
- **Python 3.14 risk:** torch warns that its export and load functions may break on 3.14. They work today (the export test checks this); the fallback is an ONNX export, which would need onnx installed.

**Problems outside my files**

- The executive's own realtime reflexes have the same operator-pause bug as fix 2.
- The watchdog's fall alarm has no physics check, so with the flag off one bad reading still pauses the game and calls the planner.
- The water-bucket reflex uses the bucket when the player is standing still.
- Core has no public way to read the current pause reason; the sentinel reads a private field and falls back safely.
- Two tests were already failing:
  - `test_dependency_direction`: the worldmodel and calculators packages import across boundaries.
  - `test_sync_stepping_is_minted_only_in_training_mode`: two `rsg/live` modules (`bench.py`, `arena.py`) mint the tick-stepping token.

The A/B recipe for the sentinel (S1 first, `RSG_SENTINEL=1` against unset, at least 3 attempts per arm per variant) is in `markers/sentinel_ready`, along with the metrics to compare. Both queue notes are also appended to `requests.md`; the full write-ups are in `docs/DECISIONS.md` (tagged [sentinel] and [detector]), with known debt in `docs/DEBT.md`.

Files are in `rsg-agent/`:
- `rsg/supervisor/sentinel/signals.py`
- `rsg/supervisor/sentinel/sentinel.py`
- `rsg/supervisor/sentinel/hook.py`
- `rsg/supervisor/sentinel/config.py`
- `rsg/supervisor/sentinel/events.py`
- `tests/supervisor/test_sentinel_review.py`
- `rsg/training/hazard_detector.py`
- `rsg/training/hazard_collect.py`
- `tests/training/test_hazard_detector.py`
- `tests/training/test_hazard_collect.py`
- `docs/DECISIONS.md`, `docs/DEBT.md`, `docs/ARCHITECTURE.md`

Markers and the fall-sweep rerun are in the scratchpad (`/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/`):
- `live/markers/sentinel_ready`
- `live/markers/detector_queued`
- `live/requests.md`
- `sentinel_campaign/fall_sweep_review.txt`

---

Stage 2 missed its target: none of the 3 scored S1b_iron_kit attempts passed (target was 2 of the last 4), and none got any iron ore. I stopped at 03:45 because a fourth attempt (12–20 min of wall time each) would have run past 04:00.

**What improved:**
- **Steep-pitch aim stall (the main S1 blocker): fixed.** After each turn, the camera loop read the facing from one step earlier, so it kept re-sending the same correction and swung back and forth without settling. That matches the live signature in N2–N5 and I1: gains 1.0/1.0, no refused turns, pitch 4–15° off after 14 steps.
  - `look_to` now re-reads after a turn until the change shows (at most 4 re-reads, 0.05 s apart).
  - I2 had no aim failures across about 10 staircase, tunnel and gather runs; before, most stone steps failed this way. I3 had one, on a snowy peak, which I can't diagnose because the staircase result drops the aim details (logged in DEBT.md).
- **Fall damage read as a mob attack: fixed.** In I1 a 6-block fall set off the "hit taken" alarm, and the threat response then timed out 3 times at 120 s each, which is 360 of the 600 s budget. Damage on the landing frame of a fall over 3 blocks is now put down to the fall.

Both fixes have regression tests that fail without the fix and pass with it. The motor, supervisor, commander and live harness suites pass (709 tests). One existing test fails about 7% of the time either way (it simulates 30% perception dropout); I checked over 60 seeds that the fix doesn't change that rate.

**Scoreboard:**

| attempt | variant | result | milestones (IGT s) | IGT / wall | Claude calls | root cause | fix |
|---|---|---|---|---|---|---|---|
| I1 025031 | v2 | FAIL, timeout | gravel 574 | 600 / 696 s | 11 | threat response burned 360 s after fall damage; staircase about 15 s IGT per step; no ore seen | aim re-read; fall damage explained |
| I2 030623 | v2 | FAIL, timeout | none | 600 / 1181 s | 63 | no aim failures, but only got from Y 72 to 57; last ~300 s stuck in a flooded channel at Y 57 | goal-text band corrected |
| I3 032631 | v1 | FAIL, timeout | none | 600 / 996 s | 48 | spawned on a peak at Y 120, reached only Y 90; one aim stall; walk off the peak stopped by a drop | none in time |

In I2 and I3 the fallback crafting step also failed 7 times because it couldn't read inventory slots.

**One mistake of mine:** I wrote "staircase to Y 16–40" into the S1b goal text, and Opus aimed for that band in I1 and I2. Iron spawns anywhere from Y 0 to 63, and the phase table's fallback is Y 40–50. I corrected the text before I3, and Opus then targeted Y 40–50 in 18 of its 19 staircase steps.

**Open blockers** (in `requests.md` at 03:30 and in `DEBT.md`):
1. **Descent speed:** each staircase step costs about 15 s of IGT. Only 4 tick-frozen aim pauses happened in all of I2, so aiming and probing run with the game ticking and every screen capture uses up IGT. My untested guess: in training, doing the turn and capture while ticks are frozen would make aiming almost free in IGT. That would speed up every stage, but it needs a bench test before changing the clock.
2. **Water trap:** the staircase stops for lava and open air but not for flowing water, so it can dig into a flooded channel and get stuck.
3. **Threat response:** with no mob found, it still runs to its 120 s timeout; it needs an early "no threat" exit.
4. **Missing diagnostics:** staircase stops don't carry the aim failure details.

**Stop state, checked through the oracle at 03:44:** no attempt or process of mine running, ticks unfrozen (20 tps), client not paused, no screen open, world loaded. I committed nothing.

The S1b_iron_kit stage is defined in `rsg/live/spec.py`. Its kit is the `night` kit (stone axe, stone pickaxe, 32 cobblestone, bed, bread) plus a crafting table and 4 oak logs given by command, standing in for the S1 exit kit. To pass, the oracle must see a bucket and flint and steel within 600 s IGT. Decisions are in `DECISIONS.md` and the scoreboard in `night/SCOREBOARD.md`; `night/sb.py` now builds a Stage 2 table.

Files changed in the project (`.../scratch-2026-10-02-00aea5/rsg-agent/`):
- `rsg/live/spec.py`
- `rsg/motor/primitives/aim.py`
- `rsg/motor/context.py`
- `rsg/supervisor/alarms.py`
- `rsg/supervisor/threats.py`
- `tests/motor/test_aim.py`
- `tests/supervisor/test_threat_alarms.py`
- `docs/DECISIONS.md`
- `docs/DEBT.md`

Live files (`/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/live/`):
- `night/SCOREBOARD.md`
- `night/sb.py`
- `night/notes.json`
- `night/stopcheck.py`
- `night/attempts/S1b_iron_kit/`
- `requests.md`
- `operator_log.md`

---

A/B checkpoint (03:46–05:10): neither architecture passed or reached a gate milestone on either stage, so the decision rule can't pick a winner and I'm not switching architectures. The Commander stays the default; the hybrid Direct policy stays a candidate on equal terms.

I fit 4 attempts in the window (12–21 min of wall time each), not 3 per arm per stage, so each stage has one valid run per arm. All runs used spawn variant 1 (the snowy peak at y 120), training mode with mod input, the same Claude login and no strategist.

| stage | architecture | attempt | result | gate milestones | other progress | IGT / wall (s) | Claude calls |
|---|---|---|---|---|---|---|---|
| S1 | Direct | D1 034826 | FAIL (timeout) | none | 0 logs, 9 dirt; y 120→63; 78 blocks from spawn | 600 / 720 | 27 (Sonnet 13, Opus 2, vision 12) |
| S1 | Commander | C1 040335 | STOPPED (stuck) | none | 0 logs | 282 / 828 | 52 |
| S1 | Commander | C2 043851 | FAIL (timeout) | none | 0 logs; y 120→71; 33 blocks from spawn | 600 / 1157 | 59 (Opus 20, Sonnet 25, vision 11, Haiku 3) |
| S1b | Direct | D2 041752 | FAIL (timeout) | no iron ore | y 120→71 (49 blocks down); 5 coal | 601 / 1236 | 111 (Sonnet 90, Opus 21) |
| S1b | Commander | I3 032631 (run earlier tonight) | FAIL (timeout) | no iron ore | y 120→90 (30 blocks down) | 600 / 996 | 48 |

I stopped C1 myself: the inventory screen was left open and every skill failed behind it, so it could never use up its game time.

**Decision per stage** (entry in `docs/DECISIONS.md`):
- **S1: no switch.** Direct was cheaper (720 vs 1157 s wall, 27 vs 59 calls) and moved further, but neither arm got a single log. What blocked both is below the decision policy:
  - fall alarms and repeated "eat" attempts with no food interrupted log gathering;
  - the on-screen debug text (F3) is unreadable over snow;
  - a 20-second no-progress guard cut gathers short.
- **S1b: no switch.** Direct dug 49 blocks down against the Commander's 30, toward the iron depth band (Y 40–50). It cost 24% more wall time and 2.3x the calls. That's the only signal tonight favouring Direct, and it's a progress measure, not a milestone, from a single run.
- **Feature-flag A/B (spatial_memory): not run.** No time was left; it's deferred to the next window, on S1b.

**Fixes made from what failed** (each has a regression test that fails without the fix and passes with it; the commander and motor test suites pass):
1. `rsg/commander/direct_actions.py`: an action with exactly one required argument now accepts the value without its name. In D1, Sonnet wrote `look_at bearing:114` instead of `target=bearing:114`; the parser rejected it twice and handed those decisions to the coded fallback. Test: `tests/commander/test_direct.py::test_single_required_argument_may_be_given_bare`.
2. `rsg/motor/primitives/gui.py`: the full-inventory read now closes the inventory if it is interrupted. In C1, a re-read was cancelled mid-read, the inventory stayed open, and every later skill failed until I stopped the run. Test: `tests/motor/test_items_gui.py::test_read_full_inventory_closes_the_screen_it_opened_when_cancelled`.

**Problems for other owners** (logged in `docs/DEBT.md` and `requests.md`):
- The debug text (F3) misreads over snow.
- Craft, smelt and chest actions have the same open-screen-on-interrupt risk and weren't checked.
- The supervisor offers "eat" with no food in the inventory.
- The coded fallback has no game-time cap: in D1 one fallback crafting step used about 290 s of the 600 s budget.
- Direct needed 14 retries in D2, mostly from answering with more than 3 actions.

**Stop state at 04:59:** no attempt running and none of my processes left, ticks unfrozen (20 tps), no screen open, world loaded.

I extended `night/cmdr.py` to launch the direct arm and pass feature flags, added `night/record.py` to log an attempt whose launcher was stopped, and made the scoreboard script label each row's architecture.

Files are in `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent`:
- `docs/DECISIONS.md`
- `docs/DEBT.md`

and in `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/live`:
- `night/SCOREBOARD.md`
- `night/results.jsonl`
- `night/notes.json`
- `operator_log.md`
- `requests.md`

---

Stage 3 missed its target: none of the 5 valid S2_portal attempts passed (target was 2 of the last 3), and none reached a portal milestone. That means no frame cast, no light, and no Nether entry. I ran the Commander, since the A/B didn't pick a winner, on `portal.lava_pool_cast` v0 with a 300 s IGT budget. I stopped at 05:54 because a 7th attempt (about 10 min of wall time) would have run past 06:10.

The oracle confirms a clean stop: none of my attempts or processes running, ticks unfrozen at 20 tps, client not paused, no screen open, world "New World" loaded.

| attempt | flags | result | IGT / wall (s) | Claude calls | what went wrong | fix |
|---|---|---|---|---|---|---|
| P1 050036 | defaults | INVALID, I stopped it | stopped early | 2 Opus plans | A lit portal from an earlier run was still at the pool; Opus planned to just walk into it, which would have passed without casting | Setup now clears old portal blocks around the pool (removed 1 portal block and 14 obsidian before P2) |
| P2 050818 | + site clear | FAIL, timeout | 300.6 / 550 | 39 | The player never moved. The pool 7.5 blocks ahead read as 1.5–1.6 blocks away, so the lava alarm cancelled `find_lava` and every walk toward the pool was refused (`motor.lava_ahead`) | Lava distance now uses the exact lava cell from the F3 screen when the crosshair is on it |
| P3 051827 | + crosshair version | STOPPED (no progress) | stopped early | n/a | Same as P2: the crosshair only lands on the pool at certain camera angles, so the fix rarely applied | Generalized: the body remembers every lava cell confirmed on F3 and uses its surface height for any lava region containing it |
| P4 052402 | + remembered cells | FAIL, timeout | 300.3 / 521 | 31 | First movement toward the pool; `find_lava` recorded some lava cells but not the 10 needed (`pool_too_small`); still cancelled 3x by the lava alarm | a diagnostic log line |
| P5 053300 | same + diagnostic log | FAIL, timeout | 300.8 / 606 | 55 | The log showed the fix fails when looking steeply down, because the confirmed cell is hidden behind the F3 text | Also accept a match 1 block around a confirmed cell |
| P6 054323 | + that, `RSG_SENTINEL=1` | FAIL, timeout | 300.4 / 596 | 41 | The lava alarm stopped cancelling `find_lava`, but it timed out 3x within the 20–40 s budgets Opus gave it. Walks were still refused because old wrong lava positions stay in motor memory. Opus decided the 20-source pool had "only 2 cells" and left it | none in time |

P6 used the sentinel safety module (`RSG_SENTINEL=1`, off by default). I recorded it as a separate flagged run, not as adopting the flag, since it's a single attempt.

**What the fixes changed:** in P2 and P3 the agent never left the start. In P4–P6 it recorded lava cells and moved about 3 blocks toward the pool. Each fix has regression tests; the perception and body test suites pass (616 passed, 57 skipped).

**Still blocking a pass** (filed in `requests.md`, section `[night 05:55]`):
- **Step time budgets:** Opus gives `find_lava` 20–40 s, but it needs about 60 s. That caused 6 timeouts across P4–P6. A minimum budget per step type, set when the Commander compiles the plan, would fix it.
- **Motor lava memory:** earlier wrong lava positions are never replaced by correct readings, so walking toward the pool stays refused.
- **`find_lava` cell count:** it reports "pool too small" on a 20-source pool. That misled Opus into giving up on the pool.

Code changed tonight, all small additions:
- `rsg/live/{spec,arena}.py`: the site clearing, switched on only for S2_portal.
- `rsg/perception/vision/hints.py`, `rsg/bodies/pixel/view.py`, `rsg/perception/detector/sources.py`: the lava-distance fix, plus a log line printed at most every 5 s.
- New tests: `tests/live/test_site_residue.py`, `tests/perception_detector/test_targeted_lava_plane.py`, and one added to `tests/body_pixel/test_view.py`.

`DECISIONS.md` has entries at 05:05, 05:18, 05:43 and 05:55; `DEBT.md` has three new items.

Files are in `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/live/`:
- `night/SCOREBOARD.md` (Stage 3 section)
- `operator_log.md`
- `requests.md`
- `night/attempts/S2_portal/`

Decision log, in `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/`:
- `docs/DECISIONS.md`
- `docs/DEBT.md`

---

Stage 4 failed: neither from-spawn attempt reached the Nether, and neither got iron. The best result is the night's first stone pickaxe, crafted by the Direct hybrid at 915 s of in-game time (IGT). Both attempts were held back by the same perception bug: one unreadable inventory slot makes every craft fail.

Stop state at 07:14, checked through the oracle: no attempt or process of mine running, ticks unfrozen at 20 tps, game not paused, no screen open, overworld "New World" loaded.

**Attempt timelines** (spawn variant 4, sentinel on in both; milestones are the first IGT second the oracle shows each item):

| attempt | architecture | result | milestones (IGT s) | IGT / wall (s) | Claude calls |
|---|---|---|---|---|---|
| F1 (060220) | Commander | I stopped it | log 30, table 107, wooden pickaxe 124, cobblestone 169 | 1107 / about 1950 | 84 (Opus 45) |
| F2 (063525) | Direct hybrid | wall budget ran out | log 29, table 83, wooden pickaxe 103, cobblestone 425, coal 656, **stone pickaxe 915** | 1188 / 2269 | 169 (Sonnet 123, Opus 36, vision 10) |

No deaths in either run. F1's 169 s is the fastest first cobblestone tonight; earlier runs took 370–516 s.

**What I changed before and between the attempts:**
- **New segment and option.** `FULL_from_spawn` only passes on killing the dragon and has a 4-hour wall budget, so I added `FULL_to_nether`: same setup, passes on entering the Nether. I also added a `--wall-budget` option to `rsg.live run` so each attempt ends itself before the deadline. New test file `tests/live/test_full_to_nether.py`; 36 live tests pass.
- **Root cause found in F1.** Granite, diorite and andesite get picked up by every staircase and tunnel dig, but they weren't in the icon list the slot reader recognises. Their slots read as unknown, and one unknown slot fails every craft. F1 held 24 cobblestone at y 50 and still failed to craft 5 times. Opus spent 20+ plans on wrong theories ("granite pocket", "a menu still open").
- **The fix.** I added the stone variants, saplings, seeds, sandstone, red sand, clay and lapis to the icon list, with matching rows in the real-jar hotbar test (100 tests pass, plus 8 jar tests). F1 couldn't craft anything more, so I stopped my own process early to free the time for F2.
- **F2 confirms it.** Andesite and granite now read correctly.

**Blockers, in priority order:**
1. **A worn wooden pickaxe reads as unknown (not fixed).** In F2 its hotbar slot became unreadable from about 725 s IGT, after roughly 45 uses. Crafts then failed 19+ times until one finally went through at 915. My guess is the low-durability bar under the icon, but I couldn't confirm it: the saved frames are downscaled and dimmed by an open menu. A real-jar test that renders tools at low durability would settle it.
2. **One unknown slot blocks all crafting (not fixed).** The inventory count gives up if any slot is unreadable, even for an unrelated item. Reading the slot's tooltip, or naming the unknown slots so the planner can move or drop them, would stop the next unrecognised pickup from stalling a whole run.
3. **The earlier blockers are still open.** Iron throughput (about 15 s IGT per staircase step), and in the portal stage the `find_lava` time budget and the stale lava-position memory. Both runs ended before reaching them.

**Architecture:** no switch. With one run per arm and the same bug limiting both, it isn't a verdict. The Commander reached stone faster; the Direct hybrid was the only one to craft a stone tool.

All of this is logged in `docs/DECISIONS.md` (06:02, 06:34, 07:15), `docs/DEBT.md` (06:34, 07:15), `requests.md` (07:15) and `operator_log.md`. Re-running `sb.py` would wipe the hand-written Stage 3 and Stage 4 sections of SCOREBOARD.md, so don't regenerate it.

Files are in `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent`:
- `rsg/live/spec.py`
- `rsg/live/director.py`
- `rsg/live/__main__.py`
- `rsg/perception/hud/icons.py`
- `tests/live/test_full_to_nether.py`
- `tests/perception_hud_gui/test_block_icons.py`
- `docs/DECISIONS.md`
- `docs/DEBT.md`

Live files are in `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/live`:
- `night/SCOREBOARD.md`
- `night/timeline.py`
- `night/cmdr.py` (now takes `--wall-budget`)
- `night/attempts/FULL_to_nether/20261007-060220-commander`
- `night/attempts/FULL_to_nether/20261007-063525-direct`
- `requests.md`
- `operator_log.md`

---

The review found no duplicated mechanisms among tonight's work, but the full test suite is red: 40 distinct tests fail. The two A/B arms couldn't be compared (n = 1 each), and every arm was held back by defects below the decision layer. I made only behaviour-preserving cleanups. Nothing was committed and the game wasn't touched.

**Coherence**
- **Direct mode** reuses the Commander's packet, memory, model clients, caller, meter, step compiler, failure index and call log, as a planner subclass.
- **Spatial memory and the search policy** plug in through `SpatialHook` and a registered skill.
- **The sentinel** reuses the watchdog's alarm hits, the reflex skills, the body lease and the executive's alarm pause.
- **The advantages work** is calculators plus flag-guarded hooks in three endgame skills.
- **The one older parallel path is the `llm` policy** (strategist + skill picker + vision spotter). I kept it as a comparison arm rather than delete a working arm before any arm passes a stage. It is still the CLI default of `rsg.live` and `models.arbiter`, while every live run tonight passed `--arbiter commander` or `--arbiter direct`. A run without the flag would silently test the old policy. I left the default alone; switching it to `commander` is your call (DEBT P1-2).
- **Overlapping danger and loop handling is layered, not duplicated.** There is one alarm watchdog, three movement-hazard checks at different granularities, and four no-progress detectors that measure different things. Their thresholds are untuned on live data (DEBT P2-3).

**Test state.** Tracks ran only their own suites, so these went unseen. Training, policy_vpt and policy_rocket tests were skipped because swap free was 1.4 GB. Breakdown:
- **19 portal set-piece sims** fail in `portal.prepare_pool` with `motor.refused_underfoot`. I traced one: the walk stops 0.03 blocks too close, so the block to be cleared sits under the player's hitbox edge. The portal files are unchanged since 10-06; the first suspects are the motor movement files changed 10-06 21:26–22:58 (`gait.py`, `move.py`, `hazards.py`). The live S2 portal stage (0 of 5) used this same skill.
- **Threat sweep with perception lag:** the magma_cube_lava scenario fails 10 of 10. Tonight's `look_to` stale-read fix is not the cause; I checked by turning it off temporarily (file restored byte-for-byte).
- **Fact and validation tests:** 14 real validation overlays written to `data/validation_results/` on 10-06 now change shipped fact values (for example `portal_room_never_within` is 2 where the tests expect 5). V02 reports the same HP in both arms and needs a look before anyone relies on it.
- **Two boundary tests**, both from tonight: calculators import `rsg.perception.detector.camera`, `rsg.worldmodel.search_bench` imports a skills module, and `rsg/training/hazard_collect.py` imports `rsg.practice`. I didn't move the owned files or loosen the frozen core test; the fixes are in DEBT P1-1.
- **The rest** are nether, endgame and sim-campaign scenarios.

**Other findings (in DEBT)**
- `precise_eye`, `precise_f3c` and `ballistics_v2` can't be switched on in a live run: nothing fills the config the endgame skills read (P2-1).
- The `commander.survey` frames reach no model, because `contact_sheet` has no caller (P1-10).
- The milestone timeline, scoreboard and attempt launcher lived only in the scratchpad; the 10-06 `ops/` toolbox there is stale (P2-4).

**Cleanups (all behaviour-preserving)**
- Removed 10 unused imports in `rsg/commander/{monitor,compile,arbiter,packet,testing}.py` and `rsg/live/{spec,director}.py`.
- Corrected the `rsg.live` usage docstring (it was missing `commander`, `direct`, `--commander-config` and `--wall-budget`).
- Added `rsg/live/timeline.py` with `tests/live/test_timeline.py`: `python -m rsg.live.timeline EVIDENCE_DIR` gives the first IGT second of each milestone (log through nether). It matches the night's script on all 10 S1/FULL attempts, and it doesn't credit kit items.
- The decision-layer suites gave 1010 passed and 1 failed (the boundary test, red before my edits).

**Docs**
- `docs/ARCHITECTURE.md` has a new section 0, the as-built map: the pipeline and its one policy seam, a policy table with status and live evidence, a component map showing what is on by default and what is flagged and why, who acts on danger and loops, what tonight showed, and the adoption rule. Layer rows 1, 3, 4 and 5 are corrected.
- `docs/DECISIONS.md` has a status index at the top and a 07:45 steward entry (options, choice, evidence, how it will be judged).
- `docs/DEBT.md` has a P0–P3 priority index with owners and ways out, plus a steward entry. The per-track entries are kept as written.

**Recommended order**
1. Fix the unknown-inventory-slot craft blocker (P0-1) and bisect the portal regression (P0-2a).
2. Run S1 with Commander and Direct alternated, at least 3 attempts per arm, the sentinel on in both, scored with `rsg.live.timeline`.
3. Then A/B spatial memory alone.
4. Make a full-suite run part of every track's done-check.

Files are in `rsg-agent/`:
- docs/ARCHITECTURE.md
- docs/DECISIONS.md
- docs/DEBT.md
- rsg/live/timeline.py
- tests/live/test_timeline.py

Test outputs and pre-edit doc backups are in `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/steward/`:
- baseline.txt
- after.txt
- rest.txt
- *.before.md

---

# Morning report: night of 2026-10-07

Saved to `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/live/night/MORNING_REPORT.md`

**Summary:** No stage passed last night, and the agent never reached the Nether. 20 live attempts ran across 4 stages, with 0 passes. The best run (F2, the hybrid Direct agent) made a stone pickaxe at 915 s of game time, starting from a fresh spawn. That was the first stone tool all night.

The hybrid Direct agent you asked for is built and ran live 3 times. With one run per agent per stage, the Commander vs Direct comparison can't pick a winner yet. Both agents failed on the same low-level bugs, mainly in perception and movement, not in their decision-making.

Times below are in-game seconds ("IGT", measured by the game). The game was paused while Claude was thinking, so real-world time was 1.2 to 2 times longer.

## 1. Stage scoreboard

| Stage | Passes / attempts | Agent design used | Typical game time | Main remaining failure |
|---|---|---|---|---|
| **S1: spawn to stone tools** (target: 3 of the last 5) | **0 / 7** (N2–N5, C1, C2: Commander; D1: Direct) | Commander 6, Direct 1 | All hit the 600 s limit (C1 was stopped at 282 s). Typical first wooden pickaxe: 98 s (best 90). Typical first cobblestone: 459 s | Early on: the camera wouldn't settle at steep downward angles. That was fixed at 03:10. Later: on the snowy-peak spawn, both agents got 0 logs, because the game's on-screen debug text (called F3) is unreadable on snow, fall alarms interrupted the agent, and a "no progress" guard cut wood-gathering short |
| **S1b: stone tools to an iron kit** (target: 2 of 4) | **0 / 4** (I1–I3: Commander; D2: Direct) | Commander 3, Direct 1 | All hit the 600 s limit | No iron ore was ever found. Digging down is too slow, at about 15 s per stair step. Cave openings stop the staircase, and the agent gets trapped in flooded channels. The best descent was 49 blocks (D2, Direct) |
| **S2: lava pool to Nether portal** (target: 2 of 3) | **0 / 5 valid** (P2–P6; P1 invalid: an old portal was left at the site; P3 stopped) | Commander only | All hit the 300 s limit | At first the lava looked 1.5 blocks away when it was really 7.5. Perception fixes got the agent moving toward the pool (P4–P6), but the lava-finding step still runs out of time. A test regression in the portal code was found later (section 5) and may be involved |
| **S4: fresh spawn to Nether** (new stage, added at 06:02) | **0 / 2** (F1: Commander + sentinel; F2: Direct + sentinel) | 1 each | F1 stopped at 1107 s. F2 hit the 2250 s real-time limit at 1188 s of game time | **One unreadable inventory slot blocks every craft.** First cause: granite, diorite and andesite weren't in the icon list (fixed). Second cause: a worn wooden pickaxe reads as unknown (not fixed) |

## 2. Commander vs hybrid Direct: the comparison

**Verdict: no winner, and neither was adopted. Each agent had one run per stage, both scored zero passes everywhere, and the same low-level bugs held both back.** Here are the hints in each direction.

| Stage | Commander | Direct | What it suggests |
|---|---|---|---|
| S1, snowy-peak spawn | C2: 0 logs, 33 blocks travelled, 1157 s real time, 59 Claude calls (C1 was stopped by an open-inventory bug, since fixed) | D1: 0 logs, 78 blocks travelled, 720 s real time, 27 calls | Direct was cheaper and moved further. Neither got wood |
| S1b, snowy-peak spawn | I3: descended from y 120 to y 90 (30 blocks), 996 s real time, 48 calls | D2: descended from y 120 to y 71 (49 blocks), 1236 s real time, 111 calls (about $3.60 at API prices; nothing billed on the Max login) | Direct dug about 60% further, at 2.3 times the calls |
| S4, fresh spawn to Nether | F1: log 30, table 107, wooden pickaxe 124, **cobblestone 169** (fastest of the night), then 900 s lost to the granite icon bug | F2: log 29, table 83, wooden pickaxe 103, cobblestone 425, coal 656, **stone pickaxe 915** (the only stone tool of the night) | Commander got to stone faster. Direct got further. F1 ran into a bug that was fixed before F2 ran, so this is not a fair head-to-head |

The evidence leans slightly toward Direct: it moved and dug further, and it made the only stone tool. That is direction, not proof. **The rule for the next comparison:**
- Fix the shared bugs first.
- Run S1 alternating the two agents, at least 3 runs each.
- Adopt Direct if it passes more often, or reaches the milestones sooner when passes are equal.

How Direct works: Sonnet chooses every step from the current screenshot plus all the Commander's memory and context, and can call any existing skill. Opus steps in at the start, when the agent is stuck, every 15 decisions, and to approve risky actions. It is switched on with `--arbiter direct`.

## 3. Best timeline from spawn toward the Nether

Best single run, F2 (Direct + sentinel, from a fresh spawn):

| log | crafting table | wooden pickaxe | cobblestone | coal | stone pickaxe | iron ore | bucket | flint & steel | obsidian | Nether |
|---|---|---|---|---|---|---|---|---|---|---|
| 29 s | 83 s | 103 s | 425 s | 656 s | **915 s** | – | – | – | – | – |

Best time for each milestone across all runs: log 22 s (N5), table 75 s (N5), wooden pickaxe 90 s (N5), cobblestone 169 s (F1), stone pickaxe 915 s (F2). Nothing beyond the stone pickaxe was reached in any run. Iron was never reached, so the portal stage was only tried from a ready-made setup.

## 4. The other development tracks

All of these were built tonight with their switches off by default. Each one plugs into the existing system rather than duplicating it, which an end-of-night code review confirmed.

| Track | Ready? | Compared live (A/B)? | Adopted? | Key numbers |
|---|---|---|---|---|
| **Hybrid Direct agent** | Yes: 20 tests pass, 15 offline calls all valid; 1 parser bug found live and fixed | Partly: 3 live runs (D1, D2, F2), one per stage, so no conclusion | No, but it now stands equal with the Commander | Sonnet takes about 3.4 s per decision. See section 2 |
| **Danger sentinel** (instant first aid, then freeze the game, then a one-line note to the planner) | Yes | Run as a test arm in P6, F1 and F2. The proper comparison is still pending | No. It's the strongest candidate: the only feature with a positive live signal (in P6 the lava-finding step was no longer interrupted by false lava alarms) | In simulation, water-bucket saves from ledge falls went from 0/13 to 9/13 |
| **Spatial memory** (a compact map in the planner's context, plus a loop detector) | Yes; tuned on 135 saved attempts | No (never run live) | No | Map section went from up to 220 tokens down to at most 73. Real "stuck" episodes caught went from 2/4 to 3/4, with 1 false alarm |
| **Coded long-range search** (a coded search for structures and areas) | Yes, but tested only in toy worlds | No | No | Fortress found 53% vs 28%, village 61% vs 35% (it relies on spatial memory) |
| **Precise stronghold finder** ("advantages": exact camera angle plus sub-pixel eye-of-ender tracking) | Code yes, live no | No | No | In simulation, two throws pinned the exact stronghold chunk 100% of the time, vs 82.5% today. **It can't run live** until the game's mouse sensitivity is changed (0.5 to 0.058765005) and its on/off switch is connected to live runs |
| **Hazard detector** (a small vision model for fireballs and lava) | Code and tests yes. No trained model | No | No | Training was blocked all night because the computer was low on memory while the game ran |
| **Legacy "llm" policy** (the original strategist + skill-picker design) | Kept as a comparison arm | – | – | Still the default when the `rsg.live` command is run without `--arbiter`. Every live run tonight set `--arbiter` explicitly |

## 5. Things you should know (honest list)

- **The full test suite is failing: 40 tests.** Each track ran only its own tests, so nobody noticed until the 07:45 review. The two biggest groups:
  - 19 portal simulation tests now fail in the pool-preparation step. The likely cause is movement-code changes from the evening of 10-06, and this could be part of why S2 went 0 for 5.
  - 14 tests fail because of files written on 10-06 that changed shipped game-fact values.
  - Two of tonight's own changes broke a rule about which modules may depend on which (this rule's test is called the "boundary" test).
- **One of my mistakes:** I gave the S1b goal the wrong depth band for iron (Y 16–40). Opus dug toward it in I1 and I2. It was corrected to Y 40–50 before I3.
- **Wasted effort that's still there:** Opus starts every spawn with a terrain survey that can't succeed without detector weights. It now fails within 2–5 s, but nothing tells the planner the survey is unavailable.
- Nothing was committed to git. Every fix has a test that fails without it and passes with it, and every fix is logged in `docs/DECISIONS.md`.

## 6. Decisions made overnight

1. **Fixes from failures seen live, all switched on.**
   - The camera re-reads its facing after each turn. That was the real cause of the steep-angle aiming stall.
   - Fall damage is no longer treated as a mob attack.
   - Aiming accepts a block when the debug text confirms the crosshair is on it.
   - The terrain survey gives up fast, and the agent places a crafting table it's already carrying.
   - The "no progress" guard counts any item collected.
   - The inventory screen is always closed when a read is cancelled.
   - Lava distance is measured from tiles the game has confirmed as lava.
   - Leftover portals are cleared from a reused test site.
   - Granite, diorite and andesite (and other early pickups) were added to the icon list.
2. **Kept the Commander as the default** (05:00 and 07:15), with Direct as an equal candidate, because the comparison was undecided.
3. **Ran the sentinel as a recorded test arm,** not as an adoption.
4. **Added the S4 "fresh spawn to Nether" stage** with a real-time limit, so every run ends cleanly before the deadline.
5. **Stopped S2 at 0/5** rather than start a run that couldn't finish before the deadline.
6. **The 07:45 review made only safe cleanups.**
   - Removed unused imports and corrected the command help.
   - Moved the milestone timeline into the repo as `rsg/live/timeline.py`, with tests.
   - Added priority rankings to `docs/DEBT.md` (P0 = fix first) and an index to `docs/DECISIONS.md`.
   - Did not change the default agent design or move code between tracks; those are left for you.

## 7. Plan for today, in order

1. **Fix the unreadable-slot problem (P0-1).** Crafting should name the unreadable slot and count the rest, and the worn-tool icon needs a test bench. This alone cost F1 about 900 s and F2 about 190 s.
2. **Get the test suite passing again (P0-2).** Bisect the portal regression against the 10-06 movement changes. Decide whether to keep the 10-06 fact files or move them out. Fix the two dependency-rule failures. From now on, every track runs the full suite before calling itself done.
3. **Fix the cheap, high-impact bugs.**
   - F3 debug text unreadable on snow.
   - The agent tries to "eat" with no food.
   - The threat response runs its full 120 s with no mob around.
   - The "no progress" guard cuts wood-gathering about 1 s before the first log arrives.
4. **The real Commander vs Direct comparison on S1:** alternate the two agents on spawn variants 1–3, at least 3 runs each, sentinel on in both, scored with `python -m rsg.live.timeline`.
5. **Then compare one switch at a time:** spatial memory on vs off (S1b), then S1b digging speed, then the S2 lava-finding time budget.
6. **Your calls:**
   - Should `--arbiter commander` become the default (with the old `llm` design kept as a named option)?
   - May I change the game's mouse sensitivity to 0.058765005? The precise stronghold finder needs it.

## Where things are

- Scoreboard (every attempt with its cause and fix): `scratchpad/live/night/SCOREBOARD.md`
- Decisions and status index: `rsg-agent/docs/DECISIONS.md`
- Ranked known issues (P0–P3): `rsg-agent/docs/DEBT.md`
- Architecture as built: `rsg-agent/docs/ARCHITECTURE.md`, section 0