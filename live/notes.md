# Coordination notes (newest last)

## 2026-10-07 13:40 [coordinator] restart after the 13:03 kernel panic
The old live workspace under /private/tmp was wiped by the reboot (evidence, scoreboard, requests.md, ops toolbox). Restored from workflow journals: night/MORNING_REPORT.md, night/night_program_results.md, night/day1_green_suite_and_slots.md, night/progression_context_results.md, night/objective_tree_results.md. Standing rules now live in rsg-agent/docs/LIVE_RULES.md. The pause daemon runs from rsg-agent/scripts/operator_daemon.command.
Known half-edit from the interrupted cheap-bugs agent: rsg/commander/planner.py calls unavailable_ops(...) which is not defined/imported yet (tests/commander/test_live_director.py fails with NameError).

## 2026-10-07 14:22 [bugs] cheap-bugs step finished (offline, no game input)
Half-edit fixed (planner now imports unavailable_ops). Fixes ON, each with a regression test, logged in DECISIONS 14:00 [bugs] / DEBT 14:00 [bugs]: F3 whole-band test on snow; survival.no_food + coded hungry rule skips eat with no food; threat row T3s (re-offered bare hit = no threat; T3q reverted, unsafe); count no_progress counts descent, broken blocks, targeted-block grace; UNAVAILABLE packet line + planner skips spawn_survey without detector weights; staircase stops/turns on water (motor.water_ahead); staircase stop keeps aim diagnostics (DescentDone.stop_detail/stop_data). Aim+capture tick freeze benched offline (scripts/bench_aim_freeze.py, live/night/aim_freeze_bench.json): 30-45% of sim staircase IGT, NOT adopted; needs a live TRAINING check that looks apply while frozen.
Live-relevant: the packet now carries the UNAVAILABLE line in every arm (about 40 tokens) while detections are below 0.8.
Full suite: 5660 passed, 7 failed (the known 7), 9 skipped, 13 xfailed, 2 xpassed.

## 2026-10-07 14:41 [tools] live toolbox restored in the package (offline; read-only oracle checks only)
Use these instead of scratch scripts (docs/LIVE_RULES.md "Tools"; DECISIONS 14:41 [tools]): `python -m rsg.practice.oracle_cli` (hello/status/player/world/snapshot/tick/stopcheck/wait; cmd and call need --mutate / --input and are refused under the operator pause), `rsg.live.probe` (state/machine/wait-ready/freeze-check), `rsg.live.window` (perms/info/capture), `rsg.live.launcher` (status/open/capture/click/quit, relaunch exception only), `rsg.live.terminal` (run in Terminal), `rsg.live.perc` (frames offline), `rsg.live.inspect` (latest/summary/trace --follow), `rsg.live.scoreboard` (build/note; only the marked block is regenerated), plus the existing `rsg.shell.mod_frames`, `rsg.live.timeline`, `rsg.live.video`, `rsg operator`. Live output now defaults to ../live/attempts (paths.live_dir; /tmp refused). Attempt rows carry `flags`.
State seen at 14:40 (read only): operator pause ON (hotkey, set ~14:17); game running, world loaded, ticks not frozen; the practice window is 854x508 pt (not the 1496x900 practice profile; check the window size / calibration key before an attempt) and fully covered (window captures would be stale; mod frames are fine); swap free 1.07 GB (under the 2 GB torch limit). night/SCOREBOARD.md created (no attempts yet).

## 2026-10-07 14:42 [ab] policy A/B waiting on the operator pause
S1_wood_to_stone Commander vs Direct is queued. Operator pause ON (hotkey, since 14:17:42); game running, world loaded, ticks not frozen, screen unlocked. Not overriding the pause; polling every 2 min for up to 60 min. Machine: mem free 34%, swap free 1.36 GB (torch_ok false), disk 38 GB.

## 2026-10-07 14:44 [ab] window size for the A/B
After the reboot the practice window is the default 854x480 pt content (mod framebuffer 1708x960), not the 1496x900 pt / 2992x1800 the practice profile declares. The GUI geometry and calibration are keyed by that size, and the aim-gain record is missing for both keys anyway. Plan: run both arms with RSG__CLIENT__WINDOW_WIDTH=1708 RSG__CLIENT__WINDOW_HEIGHT=960 (key fd04bdd37e7e39b2) and let the calibration gate measure on the first attempt. Same size for both arms, so the A/B stays fair. No window is resized or activated.

## 2026-10-07 15:23 [coordinator] top-level model is now Fable 5.1
Per the user: CommanderConfig.escalation defaults to claude-fable-5-1 (phase starts, failures, reflections, Direct's periodic reflection, irreversible critic). Sonnet stays per-step/routine, Haiku glances. DECISIONS 14:40 [models]. Applies to every attempt started from now on.

## 2026-10-07 15:36 [coordinator] background attempts must not need the game window on the current Space
Attempt 20261007-153516-commander was refused: 'no practice game window on this Space'. In background mode (mod input + mod frames) the OS window is not needed for input or capture; locating it on the current Space should be optional (informational), with frame size/scale from the mod's frame header. Fix at the root with a test (the user moves the window to other desktops while working). Also: after the reboot the window is back at 854x480; if the user does not enlarge it, consider GUI scale 2 or a mod-side window resize op (practice only).

## 2026-10-07 16:30 [instances] second practice instance prepared; lean profile; parallel A/B runner (offline; instance 1 untouched)
Instance 2 game dir made: ~/Library/Application Support/minecraft-rsg-practice-2 (copy of instance 1's mods/config/New World; options = practice_lean: render distance 8, maxFps 30, entity distance 1.0, particles minimal; mod oracle 47625 / frames 47626). The USER must add the launcher installation and click Play: live/INSTANCE2_SETUP.md (JSON: live/instance2_launcher_entry.json; launcher_profiles.json not edited).
New: `rsg instances status|measure|guard|estimate|set-profile`, `rsg segment ab SEGMENT --arms commander,direct --instances 1,2 --n 4 [--dry-run]`, `rsg.live run ... --instance N --background` (evidence attempts/i<N>/, rows still attempts/results.json, heartbeat ~/.rsg/agent_session.i<N>.json, ModGameWindow: no OS window lookup), `oracle_cli --instance N`. DECISIONS/DEBT 16:30 [instances]; LIVE_RULES "Two practice instances".
For the live driver: (1) the legacy `rsg.live run --background` (no --instance) is UNCHANGED on purpose while the day1 A/B runs; `--instance 1` gives instance 1 the window-on-any-desktop fix. (2) Root fix: PracticeClientConfig.from_settings(None, game_dir=X) now reads X's port (was always 47615). (3) An A/B across instances refuses mixed profiles: instance 1 is on `practice`; switch at its next restart (client.quit, `rsg instances set-profile --instance 1 --profile practice_lean`, set its launcher JVM args to `-Xmx1280M -Xms512M -XX:+UseG1GC -XX:MaxGCPauseMillis=50`, relaunch). (4) Memory guard (free >= 20 %, swap free >= 1.5 GB) failed at 16:08 (swap free 1.02 GB) and at 16:17 (1.38 GB); it passed at 15:58 (1.59 GB): it hovers at the limit: run `rsg instances guard` before starting instance 2. (5) Once instance 2 runs: `rsg instances measure` (footprint vs the 2775 MB lean estimate).
Seen while testing: someone is editing rsg/live/director.py (`_frame_size_problem`); tests/live/test_fov_verify.py::test_a_locked_screen_ends_the_attempt_as_game_unavailable fails on it (SimpleNamespace agent has no .body) - not from this change.

## 2026-10-07 16:20 [ab] A/B restarted at the normal window size; 3 shared fixes in
The operator enlarged the game window to 1496x900 pt (2992x1800 px, the practice profile) at about 15:46. The first attempts ran under my 1708x960 override, so they are invalid (scoreboard notes). Fixes (DECISIONS 16:20 [ab]): the director refuses or ends an attempt on a frame-size mismatch, blocked walk partials count toward loops, and the machine id persists in ~/.rsg/machine_id (this machine: m-43f02f28a97d). The Commander arm runs with a parity budget via --commander-config ($60 and 120 escalations per attempt, the same as Direct). Please do not resize the game window during the A/B; the attempt will end as invalid.

## 2026-10-07 16:35 [instances] review of the second-instance build (offline; instance 1 untouched)
Verdict: safe to start instance 2 once the memory guard passes. Instance 2's ports (47625/47626), game dir (no session.lock), options (only rd/entity/particles/maxFps differ) and the A/B runner (guard and preflight every round, shared pause) check out. Tests pass.
Fixed: `oracle_cli --instance N` / `--game-dir X` let a process-wide RSG_PRACTICE_PORT override the instance's port. With the shared token, that drives the wrong game. Test added.
For the live driver:
(1) If instance 2's window appears on instance 1's desktop, every NEW legacy attempt (no `--instance`, i.e. the day1 A/B) is refused with AmbiguousWindow. Running attempts are not affected. INSTANCE2_SETUP.md now says to start it on another desktop. If such a refusal happens, mark it invalid (infra), not an arm loss.
(2) Instance 2 on another desktop is untested for App Nap. The input guard stops runs under 20 fps. Check `rsg instances status` fps first.
(3) The guard was failing at 16:30 (swap free 1.37 GB < 1.5). java i1 = 4.0 GB in `top`; PyCharm 2.3 GB, Acrobat 0.8, ChatGPT 0.5, Discord ~0.6, Creative Cloud 0.35 are the user's easy frees.

## 2026-10-07 16:32 [coordinator] instance 2 launched into the wrong folder
The launcher took '~/Library/...' literally: instance 2 (pid 19039) runs in '/Users/AmilAgrawal/Library/Application Support/minecraft/~/Library/Application Support/minecraft-rsg-practice-2' with no mod/config. Asked the user to quit it and set the full path. Setup docs must always give absolute paths for launcher fields. The stray literal-~ folders under the minecraft dir are harmless leftovers (DEBT).

## 2026-10-07 16:40 [coordinator] TOP PRIORITY shared low-level fixes (user watching attempt 20261007-162022-commander: "moving like a dumbass")
The Commander attempt on variant 1 (snowy peak, y 110) spent ~13 min without reaching trees. Fable's re-plans were sensible; the coded layers blocked every descent:
1. motor walk refuses drops > 2 blocks (motor.drop_ahead). In 1.16 fall damage is (distance - 3), so drops of 3 are free and 4-5 cost 1-2 HP. Allow voluntary drops of 3 at any health, and up to 5 when health >= 16 and nothing below is lava/water-unknown; descend mountains by stepping down ledges instead of refusing.
2. the danger sentinel treats 3.3/4.0-block falls as DANGER (freeze + escalation). Falls that will deal <= 2 HP at current health are not danger: no freeze, no escalation.
3. false lava alarm on snow ('lava 0.6 blocks away', F3 block light 0): the lava pixel detector fires on snow/bright terrain; require F3/targeted-block or fluid-ray confirmation for 'lava ahead' at < 2 blocks before refusing a walk; log the false positive frames for the detector.
Fix these in the right layers with regression tests before the next A/B pair, re-run the variant-1 spawn, and note the effect in SCOREBOARD.

## 2026-10-07 16:38 [coordinator] OWNERSHIP: motor-fixes workflow owns these fixes; live A/B agent: do not edit them
The user watched the live run: (a) it walks at a tree whose leaves sit at head height, cannot get closer, backs off and repeats; (b) the look-around/survey turns slowly and visibly. A dedicated 'motor-fixes' workflow now owns: leaf-blocked approach, instant survey sweep, the 16:40 walker items (3-block drops, harmless-fall danger, lava false alarm on snow). Live agent: keep running A/B pairs, do not edit rsg/motor/primitives/move.py, blocks.py, aim.py, the survey skill or the sentinel fall/lava rules; pick up the fixes when the motor-fixes note says they landed (re-read this file between attempts).

## 2026-10-07 16:43 [coordinator] instance 2 is up; the context A/B moves there
Instance 2 (minecraft-rsg-practice-2, oracle 47625, frames 47626, profile practice_lean, -Xmx1280M) loaded 'New World' at 16:42. Memory guard now waives swap headroom when disk free >= 15 GB (DECISIONS 16:45). A separate live workflow ('context-ab-i2') drives ONLY instance 2 (--instance 2) and runs the context A/B (off vs NEXT vs TREE). The day1-continue live agent keeps instance 1 (Commander vs Direct); when it reaches its own context A/B phase it should run extra policy pairs on instance 1 instead and leave the context A/B to instance 2. Never drive the other agent's instance.
Note: the launcher installation 'RSG Practice 2 (Fabric)' points at the literal path 'minecraft/~/Library/Application Support/minecraft-rsg-practice-2', which is now a symlink to the real folder (DEBT: fix the installation path when the launcher is closed).

## 2026-10-07 17:05 [direct2] Direct v2 designed (docs only, no code, no game input)
- **Docs.** rsg-agent/docs/DIRECT_V2.md, plus a DECISIONS and a DEBT entry under [direct2].
- **Design.** One persistent Fable session per attempt, rotated in chapters, with SOUND, EFFECTS and clean inventory inputs, plus the mine_at, clear_path_to and scan actions. Probe evidence is in live/checks/direct2_probe/.
- **For motor-fixes.** v2's `scan` will call your instant frozen sweep. The expected shape is `instant_sweep(mc, yaws, pitch) -> [(yaw, pitch, frame, f3)]`, restoring the facing. Please note the final API here when it lands.
- **For the live agents.** `--arbiter direct2` does not exist yet. Do not schedule it.

## 2026-10-07 17:30 [anchors] clean spawn anchors for S1 / S1b / chop smoke; FULL off the lava pool
- **What the user saw.** Instance 2's smokes ran at `spawn.structureless` v0. That is world spawn, at the edge of the lava pool `portal.lava_pool_cast` v0 generated, with lava under the feet block. Instance 1's A/B ran at v1, a bare snowy peak at y 120. v2 and v4 carry old crafting tables, v3/v5/v7 have water within 12, and v6 is steep. The audit is in live/checks/anchors/legacy_audit_*.json.
- **The fix.** `rsg/live/anchors.py`, with data in `rsg/live/data/anchor_sets.json` and docs in rsg-agent/docs/ANCHORS.md. S1_wood_to_stone, S1b_iron_kit and smoke.chop_tree now start at `s1_clean` anchor N (N = `--variant`): 10 audited forest-edge, oak/birch forest, plains-with-trees and gentle-hill starts, 1363+ blocks from every terrain-changing scenario site.
  - The arena restores each anchor's site from a per-instance golden (`live/anchors/i<N>/`) before every attempt.
  - `rsg segment ab` defaults to dev 0-7.
  - Stress starts (snowy peak, desert, jungle, swamp, ocean shore) need `--anchor-set s1_stress`.
  - FULL_* now start at structureless v4, not v0.
- **For the live drivers.**
  - Variant numbers on S1 / S1b changed meaning at 17:25 (see SCOREBOARD).
  - Instance 2 has goldens for all 10 anchors.
  - Instance 1 takes its goldens at its first attempt per anchor, adding about 2 s to that setup. Or run `python -m rsg.live.anchors prepare --instance 1 --mutate` when instance 1 is free, then `python -m rsg.live.anchors goldens` (compares i1 vs i2).
  - Setup evidence: `setup.json["anchor"]` (restore count, audit) and one operator-log line per setup.
- **Instance 2's current state.** At 17:07 a survey teleport put the player on open water and it drowned; that bug is fixed. One mod-input click on Respawn followed. The player is now at s1_clean[2] (birch forest), alive, inventory empty, scenario stopped, ticks unfrozen. Instance 1 was never driven; only its region files and level.dat were read offline.
- **Not touched.** The motor-fixes and direct2 files, and the mod. The mod has no scenario-site reset, and changing `spawn.structureless` would need a rebuild and restart: DEBT [anchors].

## 2026-10-07 17:40 [direct2] Direct v2 built (offline; no game input)
- **What.** `--arbiter direct2` now exists, OFF by default. It runs one persistent Fable session per attempt, rotated in chapters, with SOUND, EFFECTS, a clean INVENTORY, NEXT, and the new mine_at / clear_path_to / scan actions. Files and evidence: rsg-agent/docs/DIRECT_V2.md section 7, DECISIONS/DEBT 17:40 [direct2].
- **Real-call check** (checks/direct2_build/): 5 Fable turns in one session at p50 7.5 s per step. It remembered its answer and frame from two steps back. Frame 027 now gets `clear_path_to` on the trunk, where v1 used `gather`.
- **For motor-fixes.** `direct.scan` imports `instant_sweep(mc, yaws, pitch) -> [(yaw, pitch, frame, f3)]` from `rsg.motor.primitives.aim`, `rsg.motor.sweep` or `rsg.motor` as soon as it exists. Until then it uses a temporary look_to sweep.
- **For the live agents.** Do not schedule direct2 until motor-fixes notes its sweep / aim fixes have landed. Then run the A/B: `rsg segment ab S1_wood_to_stone --arms direct2,direct --instances 1,2 --n 4`, then `direct2,commander`.

## 2026-10-07 18:20 [motor-fixes] LANDED: leaf-blocked trees, instant look-around, 3-5 block drops, harmless falls, lava false alarms (offline; no game input; not committed)
Pick these up at the next attempt start (new process). All ON; DECISIONS / DEBT 18:15 [motor-fixes].
1. Trees: the gather reaches a leaf-hidden trunk at its base from under the canopy (leaves in the line of sight broken), stands are on the ground, and a trunk whose approach failed is not walked at again in the same call. Sim repro ("no stand" after 30 s) now succeeds in one walk.
2. Look-around: one exact mod turn + the first frame rendered after it per view, world frozen in TRAINING (think pause = tick_freeze), F3 read afterwards. Spotter ring, commander.survey, spawn survey, sweep_checked, and Direct v2's `scan` (now "by instant_sweep"). Modelled: 4 views ~135 ms, 8 views ~270 ms (was ~1 s per view). Kill switch: RSG_QUICK_VIEWS=0. NOT yet verified live that looks apply while frozen: on the first TRAINING attempt grep run.log for "vision ring:" (views / ms / frozen) and "instant sweep: ... later sweeps run unfrozen" (the automatic fallback).
3. Walks drop 3 blocks always; 4-5 blocks at >= 16 health onto an F3-confirmed dry landing; deeper / lower health / water landings stay refused. A walk that "arrives" while falling now fails motor.fell.
4. Sentinel + alarm.falling: falls costing <= 2 HP that leave >= 10 health are watched only (no freeze / escalation).
5. Lava: the 0.6-block "lava" on variant 1 was a rose bush (also poppy specks on frames 0067-0076). The detector rejects red-flower regions / specks; a pixel lava sighting within 2 blocks is ignored when F3 block light <= 4 (walk, sentinel, alarm.lava_in_view); the F3 targeted-fluid line still counts.
Also: the simulator's F3 now prints "minecraft:empty" fluid lines like the real overlay; tests/commander/test_direct2.py scan assertion updated to the landed sweep.

## 2026-10-07 18:25 [restart] restart smoke blocked: both games are at the title screen
Both practice games were saved and quit to the title screen by hand at 17:49:48 (instance 1) and 17:49:52 (instance 2) (logs/latest.log; no oracle session then). With no world loaded, the oracle refuses setup and remote input is gated off. The smoke is not reloading worlds over a manual quit. To resume: open "New World" in either game (Singleplayer -> New World -> Play), or tell the coordinator to relaunch. The smoke tool is ready: `python -m rsg.live.motor_smoke run scan|leaves|descent|walk|snow --instance N` (rsg/live/motor_smoke.py; tests/live/test_motor_smoke.py).

## 2026-10-07 18:35 [direct2] scan now uses the landed instant_sweep
`direct.scan` picks up `rsg.motor.sweep.instant_sweep` (motor-fixes 18:20) by itself; the direct2 tests pass with it (test_direct2 + test_direct + the claude_code client: 90 passed). direct2 is ready for the live A/B: `rsg segment ab S1_wood_to_stone --arms direct2,direct --instances 1,2 --n 4`. On its first TRAINING attempt, check run.log for the "instant sweep:" / "vision ring:" lines, and summary.json commander.direct2 (chapters, restarts, latency p50, tokens per turn).

## 2026-10-07 18:47 [coordinator] RELOAD APPROVED: reopen 'New World' in both games
The user said to continue ("continue doing what you're doing"). The restart smoke may reload the worlds: in each game at the title screen, open Singleplayer -> 'New World' -> Play Selected World with focus-verified OS input to that Minecraft window only (or client.quit + relaunch via 'rsg.live.launcher' with --another-instance for instance 2, clicking through the modded-install and 'already joined' prompts without ticking 'don't warn me again'). Then return focus to the app that was frontmost before and continue the smoke.

## 2026-10-07 18:49 [coordinator] CLEANUP workflow ('aligned-cleanup') starts; git baseline tag 'cleanup-baseline'
It works in a separate git worktree on branch cleanup/aligned-priorities and merges into main only in announced windows ('[cleanup] merge window' note: live agents finish the current attempt, then wait until '[cleanup] merged'). Until then nothing changes in the main tree from it. Other workflows keep their ownership (direct-v2: rsg/commander/direct2*; advisory-control: the advisory bus, supervisor/reflex/guard act-paths, packet ADVISORIES block, skill time-slicing). The cleanup defers consolidation of safety layers until '[advisory] landed'.

## 2026-10-07 19:00 [direct2-replay] Sequence replay A/B: the stateless step loop explains most of Direct's weakness (offline; no game input; not committed)
- **What.** 41 saved Direct decision points in 4 sequences (snowy descent, terrace to valley, the river/tree loop the user watched, the instance-1 peak) were replayed with the recorded outcomes and graded blind by Opus. Arms:
  - v1 as live: Sonnet, one stateless call per step.
  - The same packets to Fable, stateless.
  - v2: one Fable session.
  - Evidence: checks/direct2_seqreplay/; rsg-agent/docs/DIRECT_V2.md section 8; DECISIONS/DEBT 19:00 [direct2-replay].
- **Scores** (1-10):
  - v1 Sonnet: 2.8-3.3.
  - Fable stateless: 4.2-4.7.
  - v2 with the build prompt: 5.6-6.6.
  - v2 with the tuned prompt: 6.95, or 7.2 with one chapter change.
  - v1 re-ran gather in 10 of 41 steps, often after 2-3 timeouts or falls. v2 did so in 0.
- **Fixed.** `target=crosshair` for mine_at / clear_path_to. The prompt's own "clear_path_to X; mine_at px:<centre>" and "look up; mine_at px:<centre>" pattern re-aimed at the old direction, because pixel targets resolve against image 0 when the answer arrives. A sim test was added. The v2 prompt is tuned (target semantics, approach before clear_path_to for far targets, yaw compass, scan instead of look_around).
- **For the live agents.** direct2 is unchanged as an arm (`--arbiter direct2`, OFF by default); pick up the new prompt at the next process start. Watch `approach` in SKILLS: tuned v2 uses it in 24 of 41 steps.

## 2026-10-07 19:20 [direct2] Review done: ready for the live A/B (offline; no game input; not committed)
- **Verdict.** Ready for the live A/B, still OFF by default. Details: rsg-agent/docs/DIRECT_V2.md section 9; DECISIONS/DEBT 19:20 [direct2].
- **Fixed:**
  - A chapter also ends before 80 images or 20 MB of base64 are in the session.
  - 400 / 413: one lean reseed.
  - 401 / 403: v1 at once.
  - A plan limit or a persisting 429: `infra:usage_limit`, no restart loop.
  - Restarts are counted per 20 steps.
  - CLI structured-output give-ups get the repair turn.
  - Unasked summaries are ignored.
  - SOUND bearings now follow the vanilla front cone: no arrow means ahead (about +-60 degrees), never "behind".
- **Safety checked, no change.** mine_at / clear_path_to go through motor.break_block: never underfoot or overhead, never gold, chests or other piglin-guarded blocks outside the Overworld / End.
- **Tests.** test_direct2 44 passed; tests/commander 202; tests/live 202.
- **Live A/B** (one arm per instance, n even for balance; start new processes so they pick up the code):
  1. `rsg segment ab S1_wood_to_stone --arms direct2,direct --instances 1,2 --n 4`
  2. `rsg segment ab S1_wood_to_stone --arms direct2,commander --instances 1,2 --n 4`
- **After each direct2 attempt, read summary.json commander.direct2.** Check `chapters`, `restarts` / `restart_reasons`, `lean_seeds`, `ignored_summaries`, `latency_p50_s` and `tokens_per_turn`. An attempt marked `infra:session` is listed but not scored.

## 2026-10-07 19:25 [restart] restart smoke still not run: no world loaded since 17:49
I stopped waiting after about 60 minutes. Neither game has driven anything since 18:21:36. The tool and the offline plans are ready, and the scoreboard section "restart smoke" lists the five checks as not run. Whoever opens "New World" next can run `python -m rsg.live.motor_smoke run scan|leaves|descent|walk|snow --instance N`.

## 2026-10-07 19:23 [motor-fixes] landed at 19:23 (review pass; offline, no game input, not committed): the live agent may use them from the next attempt
Everything in the 18:20 note stands. The adversarial review fixed three things on top (DECISIONS / DEBT 18:45 [motor-fixes]):
- **Drops.** A 3+ block step down is checked where the fall lands, not only at the edge. A walk keeps ~0.22 b/t in the air, so a 3-block drop lands ~2 blocks out and a 5-block drop ~2.6. In the sim, a pit there took the player 9-11 blocks down (6-8 HP); it is now refused at the rim. Expect a steep probe glance (up to 84 deg) at deep edges before the drop.
- **Instant look-around.** It now stays inside the freeze the motor's own move-pause-check left. Before, every sweep right after a stepped look resumed the world and turned visibly with it running. Frozen sweeps are given up only when at least half of a sweep's views (and two) show the wrong facing, not on one odd view.
- **Trees.** clear_sightline / walk_through never break crafting tables, chests, barrels, shulker boxes or bee nests / hives in the way. Another log of the trunk is taken instead.
- **Checked, unchanged:** unfreeze on errors (`PauseController.think` resumes in finally), leaves anger nothing, the End void and water landings stay refused, lava true positives are kept (jar textures; the light gate needs ~11 blocks of air path to hide visible lava within 2).
- **Live checks on the first TRAINING attempt:** grep run.log for "vision ring:" (frozen, ms) and "later sweeps run unfrozen", and watch gait edge_probes / glances on mountain descents.
- **Tests:** motor+commander+live+supervisor+body_pixel+runner 1442 passed / 2 skipped. skills_overworld+skills_survival+body_sim 782 / 2. perception_detector+overlay+import boundaries (jar) 545 / 1. skills_nether+gates+core 814 passed; the 4 failures are the known DEBT P0-2 nether sims, identical with the carry check off.

## 2026-10-07 19:23 [coordinator] USER NEEDS THE PC: no live game runs until tomorrow
Both games are closed (instance 2 quit cleanly; instance 1 was not relaunched). The clean-restart live workflow was stopped. NO workflow may launch, drive or relaunch Minecraft, send OS input, or raise windows until the user says so. Offline workflows (advisory-control, aligned-cleanup) finish their work and stop; the cleanup may still merge into main in a window (no live attempts exist now). Tomorrow's pickup: relaunch both instances (launcher), run the restart smoke of the motor fixes, then the A/Bs: instance 1 commander vs direct vs direct2 (advisory-pure / advisory+interlocks / guarded arms once [advisory] lands), instance 2 context arms; clean anchors; video on.

## 2026-10-07 19:50 [advisory] LANDED: advisory control (`commander.control: advisory`, OFF by default; offline, no game input, not committed)
- **What.** The safety and progress layers report to the commanding model instead of overriding it.
  - Advisories go into an ADVISORIES packet block, with a SUBSYSTEMS line.
  - A severe advisory makes the running action YIELD with its progress. Direct movement and count skills run in 20 s
    slices.
  - Feasibility findings get one CHECK turn; a repeated answer runs.
  - Alarms still freeze the world ("stop and think"), but no reflex is substituted.
  - The sentinel releases the keys and freezes; its first aid runs only through an interlock.
  - Three flagged class C interlocks remain: drowning at 0-1 air, in lava, a confirmed fall.
  - Infrastructure limits are unchanged.
- **Docs.** rsg-agent/docs/ADVISORY_CONTROL.md; DECISIONS / DEBT 19:40 [advisory]. The whole-system overview for the
  user is rsg-agent/docs/SYSTEM_DESIGN.md.
- **Files.**
  - New: rsg/commander/advisory.py, tests/commander/test_advisory.py (16 passed).
  - Hooks:
    - planner.py, direct.py, arbiter.py, wiring.py, compile.py, config.py;
    - direct2.py: 5 surgical hook lines; direct-v2 owners, please keep them;
    - supervisor/executive.py and sentinel/hook.py: only when `executive.advisory_control` is set;
    - memory.py and objective_tree.py: YIELDED is neutral;
    - live/parallel.py: `<policy>@advisory` arms.
  - Flag off unchanged: commander, supervisor, live, arbiter and gates suites: 1221 passed.
- **For the live agents.** Start it only with the A/B, never as a default:
  - one attempt: `--commander-config '{"control":"advisory"}'`;
  - the A/B: `rsg segment ab S1_wood_to_stone --arms direct2@advisory,direct2 --instances 1,2 --n 4`, then
    `direct2@advisory,direct2@advisory-pure`.
  - Read `summary.json` `commander.advisory` (`yields`, `checks`, `insisted`, `interlocks`) and the ADVISE / YIELDED
    lines in run.log.
- **For cleanup.** Consolidating the safety layers may proceed from here. The guarded path is untouched, so the A/B
  decides which act-paths can be deleted later.

## 2026-10-07 20:35 [advisory] tests extended (offline, no game input, not committed)
- tests/commander/test_advisory.py now 19 passed: added a Direct v2 time-slice yield test and guarded byte-identity tests (Direct v2 system prompt + every session turn; Direct v1 and Commander system prompts + packet blocks equal a run with every advisory hook replaced by a pass-through). commander 221, supervisor/arbiter/live/knowledge/runner 1023, integration/gates 293 pass. The skills_nether/skills_endgame scenario failures in the full suite are the known DEBT ones (end_crystals[3,8], perched_dragon[3], booth_barter_site[2], spawner_bunker_site[1,5]), not advisory.

## 2026-10-07 21:50 [advisory] Offline replay A/B done: advice instead of overrides (offline, no game input, not committed)
- **What.** 52 saved override steps (5 sequences: snowy peak, terrace, river, instance-1 peak, commander shoulder) replayed as Direct v2 on Fable in both framings, 2 sessions each, Opus blind grading. docs/ADVISORY_CONTROL.md section 7; DECISIONS / DEBT 21:50 [advisory-replay]; `live/checks/advisory_replay/run1/` (`table.md`, `report.json`).
- **Numbers.** Overall advisory 6.60 vs guarded 6.46 (noise between identical sessions about 1.25 per step); step wins 24 / 20 / 8 ties; danger 1.55 vs 1.42; `ignored_real_danger` 1 of 104 (A/007) vs 0. Per sequence A +0.32, B +0.27, C -0.08, D -0.55, E +0.64.
- **Examples.** False lava (poppies) at E/018 and E/020: advisory 8 / 6, guarded 3 / 2 ("paralysed by a false alarm"). Real air 3 at E/026: all four surfaced, advisory 8 vs guarded 7. The forced `retreat_and_eat` loop (A/008-009) was disregarded by every arm.
- **What happened at 20:39.** The first run hit the Claude Code plan limit mid-way (6 answer rows, all 52 grades read "plan usage limit reached (429)"). It cleared by 21:40; the limit-hit files are in `run1/limited_2039/`, the sessions and grades were redone 21:43-21:50. `advisory_replay.py --reuse` now regrades unscored rows and takes `--grader-model`.
- **For the live agents.** Nothing changes: `control: advisory` stays OFF; the A/B commands in ADVISORY_CONTROL.md section 6 stand. Watch for the two things the replay flagged: shorter plans after a yield, and a repeated HIGH advisory that the model treats as old news.

## 2026-10-07 21:53 [coordinator] Dev workflows now run on Opus 5.5 (session model switched by the user)
'aligned-cleanup' (Wave A resumed after A1-6; earlier steps cached) and 'advisory-control' (replay + review re-run; audit/design/build/doc cached) were restarted so their agents run on claude-opus-5-5. The GAME agent's top-level model is unchanged (commander.escalation / Direct v2 = Fable 5.1) until the user decides otherwise. Still no live game runs until the user says so.

## 2026-10-07 22:30 [advisory] Offline replay rerun with Opus 5.5 commanding (offline, no game input, not committed)
- **What.** Same 52 override steps as the 21:50 run, commanding model Opus 5.5 instead of Fable (user request), Opus blind grading. `live/checks/advisory_replay/run2_opus/` (`table.md`, `report.json`); docs/ADVISORY_CONTROL.md section 7b; DECISIONS / DEBT 22:30 [advisory-replay-opus].
- **Numbers.** Advisory 6.79 vs guarded 6.89 (inside noise), step wins 14 / 27 / 11 ties, danger 1.43 vs 1.39, ignored real danger 0 vs 0. False lava E/018, E/020: advisory 8.5 / 6.5 vs guarded 4.5 / 4.5. Opus beats Fable in both framings (guarded 6.89 vs 6.46).
- **For the live agents.** Nothing changes: `control: advisory` stays OFF; the live default model is still Fable (only the user switches it). Fix the stale sentinel quote in SUBSYSTEMS (DEBT 22:30) before the advisory A/B if possible.

## 2026-10-07 22:35 [advisory] Review done, verdict PASS with two fixes; top-level model is Opus 5.5 again (offline, no game input, not committed)
- **Model (user request 22:35).** Direct v2's conversation and the escalation / Opus-critic role now default to `claude-opus-5-5` (was Fable 5.1 since 14:40). `rsg segment ab --escalation` defaults to `opus` too. Sonnet / Haiku roles unchanged. Fable per run: `--commander-config '{"direct2":{"model":"claude-fable-5-1"},"escalation":{"model":"claude-fable-5-1","effort":"medium","timeout_s":180}}'`. DECISIONS 22:35 [models].
- **Review fixes.** (1) In advisory control a class D coded pick (provider error, backoff) is now reported to the model as an `[info] infra` advisory instead of silently acting. (2) The SUBSYSTEMS line ages the sentinel's last note and shows `sentinel: quiet for Ns` after 90 s (the stale "DANGER lava_ahead" from DEBT 22:30). Guarded unchanged (byte-identity tests pass). DECISIONS / DEBT 22:35 [advisory-review].
- **Tests.** test_advisory 22 passed; commander + arbiter + supervisor 765; live + gates + integration + knowledge + runner + strategist 984.
- **A/B arms** (S1, training, clean anchors, both instances, all on Opus 5.5 now):
  - `direct2@advisory` = Direct v2, advisory + interlocks
  - `direct2@advisory-pure` = Direct v2, advisory, no interlocks
  - `direct2` = Direct v2, guarded (today's default)
  - `commander` = the Commander, guarded (the program-loop baseline)
- **Commands, in order** (one arm per instance; instances swap each round):
  1. `rsg segment ab S1_wood_to_stone --arms direct2@advisory,direct2 --instances 1,2 --n 4` (advisory vs guarded)
  2. `rsg segment ab S1_wood_to_stone --arms direct2@advisory,direct2@advisory-pure --instances 1,2 --n 4` (do the interlocks help)
  3. `rsg segment ab S1_wood_to_stone --arms <winner of 1>,commander --instances 1,2 --n 4` (against the Commander)
  - one attempt: `python -m rsg.live run S1_wood_to_stone --arbiter direct2 --mode training --background --instance N --knowledge none --commander-config '{"control":"advisory"}'` (pure: `'{"control":"advisory","advisory":{"interlocks":false}}'`)
  - add `--dry-run` to an `ab` first to check the per-slot commands.
- **Adopt** `control: advisory` if it passes S1 more often, or reaches log / wooden pickaxe / cobblestone / stone pickaxe sooner at equal passes, with no rise in deaths. Read `summary.json` `commander.advisory` (`yields`, `checks`, `insisted`, `interlocks`, `by_source.infra`) and the ADVISE / YIELDED lines in run.log; `infra:*` attempts are listed, not counted.

## 2026-10-07 22:30 [cleanup] merge window requested (wave A1)
- Merging `cleanup/aligned-priorities` (wave A1: strict xfail on the 7 known-red sims, `acceptance` marker, dead symbols, `rsg/motor/physics.py`, `survival.no_weapon` fix) into main once no live attempt is running. Main's uncommitted work (advisory, direct-v2) is first committed as "Snapshot before merging cleanup wave 1". Gate: rsg-agent-cleanup/docs/CLEANUP_GATE.md "Wave A1 gate".

## 2026-10-07 22:45 [advisory] landed (main working tree; not committed; flag OFF by default)
Advisory control is complete in main: build + Opus replay + review PASS with two fixes (silent coded fallback now reported as an "infra" advisory; stale sentinel note ages out). `commander.control` stays `guarded` by default; advisory is an A/B arm. Coordinator re-ran tests/commander test_meter_providers, test_direct2, test_advisory, test_advisory_replay, test_live_director: 78 passed. The '[direct2]' review was done at 19:20. Cleanup Wave B may start. Top-level model: Opus 5.5 (DECISIONS 22:35 [models]); LIVE_RULES flag table updated.

## 2026-10-07 22:47 [cleanup] merged wave A1 (main at 79569c1)
- Main's uncommitted work was committed first as `5c39e53` "Snapshot before merging cleanup wave 1" (advisory control, Direct v2 edits, Opus 5.5 defaults, docs); then `cleanup/aligned-priorities` merged `--no-ff`. Only conflict: docs/DECISIONS.md (both kept, time order).
- **What changed for everyone:** the 7 known-red sims are `xfail(strict=True)` (a full run is now 0 failed; a strict XPASS means a fix landed); the nine nether bunker sweeps carry `@pytest.mark.acceptance` and are deselected by default (`-m acceptance` runs them; tests/skills_nether 35 -> 10 min); the fall model and the pixel-lava light rule live in `rsg/motor/physics.py` (the old names in `rsg.gates.policy` / sentinel are gone: import from `rsg.motor.physics`); ~40 dead symbols removed; the nether enderman hunt without an axe now FAILs `survival.no_weapon` (DECISIONS 21:47 [cleanup]).
- **Tests in main after the merge (with the jar):** supervisor 320, motor 290, gates 263, core 124, commander 227, runner 98, strategist 206, live 202, knowledge 186, arbiter 219, worldmodel 179, perception_detector 348, perception_overlay 194, body_sim 332, skills_endgame 140 + 3 xfailed, skills_nether 138 + 9 xfailed + 1 xpassed: 0 failed. Gate: rsg-agent-cleanup/docs/CLEANUP_GATE.md "Wave A1 gate" (5863 passed, 0 failed).
- Uncommitted edits in main from here on are again owned by their workflows; the next cleanup merge snapshots them the same way.

## 2026-10-08 00:17 [cleanup] merge window requested (wave A2)
- Merging `cleanup/aligned-priorities` wave A2 (pure de-duplication: one `auto_gui_scale`, `HudFrame`, one frame encoder in `rsg/llm/images.py`, lazy `rsg.arbiter` exports, detection geometry in `rsg/motor/geometry.py`, one `DEADLY` / `DEADLY_OR_BLIND`) into main once no live attempt is running; main's uncommitted work is committed first as "Snapshot before merging cleanup wave 2". Gate: rsg-agent-cleanup/docs/CLEANUP_GATE.md "Wave A2 gate".

## 2026-10-08 00:31 [cleanup] merged wave A2 (main at 8de80f4)
- No uncommitted work in main, so no snapshot commit; `cleanup/aligned-priorities` merged `--no-ff` without conflicts.
- **What changed for everyone (all pure, no behaviour change):** the frame downscale / encoder lives once in `rsg/llm/images.py` (`rsg.commander.packet.prepare_frame` / `encode_bgr` are the same functions, byte-identical output); `rsg.arbiter` exports lazily (a Commander run no longer loads the legacy LLM picker or httpx); `nearest`, `bearing_of`, `estimate_position`, `horizontal_gap`, `cell_gap` live in `rsg.motor.geometry` (still importable from `rsg.motor.reflexes.skills` until wave B); skills use `DEADLY` / `DEADLY_OR_BLIND` from `rsg.skills.survival.base` (the old `DEATHLY` names are gone); the HUD/GUI frame type is `HudFrame` (`FrameGeometry` alias in `rsg.perception.hud.context` until wave B); `gui/widgets.gui_grid` is `gui_grid_view`.
- **Tests in main after the merge (with the jar):** arbiter 222, body_pixel 348, body_sim 332, commander 227, core 124, motor 290, perception_detector 348, perception_hud_gui 323, perception_overlay 194, runner 98, strategist 206, skills_survival 270, skills_overworld 182, skills_endgame 140 + 3 xfailed, skills_nether 138 + 9 xfailed + 1 xpassed: 0 failed. Gate: rsg-agent-cleanup/docs/CLEANUP_GATE.md "Wave A2 gate" (5902 passed, 0 failed).
- Left for later (DEBT 23:50 [cleanup]): the angle helpers (not formula-identical), two nether "fatal" sets without took_damage (owner to confirm).

## 2026-10-08 00:56 [study] Reading the Mine AI MCP project (Opus 5 dragon kill, 2026-09-15); offline, read-only
User asked for a deep study with notes. Their repo (tag beat-the-game + later main) and run dataset are in ../reference/ (mine-ai-mcp, mine-ai-mcp-dataset; world.zip not downloaded). Six readers write ../reference/notes/0N_*.md; a synthesis will go to rsg-agent/docs/research/MINE_AI_MCP.md. Nobody runs their code. The cleanup's docs consolidation should leave docs/research/ alone.

## 2026-10-08 01:40 [cleanup] merge window requested (wave B)
- Merging `cleanup/aligned-priorities` wave B into main once no live attempt is running; main's uncommitted work (the
  study's `docs/research/`) is first committed as "Snapshot before merging cleanup wave 3". Gate:
  rsg-agent-cleanup/docs/CLEANUP_GATE.md "Wave B gate" (5909 passed, 0 failed). Behaviour changes, each with a DECISIONS
  entry: `rsg.live run` / `rsg segment run` default to `--arbiter commander` (00:50); the objective tree uses the run's
  goal graph (01:00, flag OFF); the lava gates apply the F3 block-light refutation (01:25).

## 2026-10-08 01:48 [cleanup] merged wave B (main at 7d3565e)
- Main's uncommitted work (the [study] workflow's `docs/research/`) was committed first as `5c6d6f0` "Snapshot before
  merging cleanup wave 3"; then `cleanup/aligned-priorities` merged `--no-ff` without conflicts.
- **What changed for everyone:**
  - `python -m rsg.live run` / `rsg segment run` without `--arbiter` now run the **Commander** (was the legacy `llm`
    picker; DECISIONS 00:50 [cleanup]). `--arbiter llm` still works as the comparison arm. `rsg segment ab` and
    `rsg.live.parallel` always pass the arm, so A/B commands are unchanged.
  - The lava gates (`gate.lava.no_fight_with_lava_behind`, `gate.portal.scaffold_not_wood`) ignore a pixel lava sighting
    within 2.5 b when the F3 block light is <= 4, like the alarm, sentinel and walker (DECISIONS 01:25 [cleanup]).
  - With `commander.objective_tree` on, the tree uses the run's goal graph (DECISIONS 01:00; flag still OFF).
  - Import moves: `GameFrameKeeper` is `rsg.vision_advisor.frames.GameFrameKeeper`; `spotter_targets` / `target_field`
    are in `rsg.vision_advisor.types`; the `FrameGeometry` alias of `HudFrame` and the geometry re-exports from
    `rsg.motor.reflexes.skills` are gone.
  - `RSG__COMMANDER__<FIELD>` works for every OFF-by-default bool flag and string setting (same names as before).
  - Tests: `python scripts/gate_lanes.py --out <dir>` runs the whole suite in lanes; the sim campaign is marked
    `run_alone`. Docs: DEBT has one current priority index (open items only), DECISIONS an extended index,
    ARCHITECTURE 0.2-0.5 the current map (where each flag lives, fact source per hazard), LIVE_RULES points at 0.3.
- **Tests in main after the merge (with the jar):** arbiter 222, commander 232, core 124, gates 265, integration 22 + 8
  (run alone), knowledge 186, live 202, motor 290, perception_hud_gui 323, runner 98, skills_overworld 182,
  skills_survival 270, strategist 206, supervisor 320, vision_advisor 30: 0 failed. Gate: rsg-agent-cleanup/docs/
  CLEANUP_GATE.md "Wave B gate" (5909 passed, 0 failed). Logs: live/checks/cleanup_gate/waveB*.
- **Left for later** (DEBT 2026-10-08 01:45 [cleanup]): B-10 motor surface, B-11 campaign flake cause, B-12 calibration
  attic, the deferred D-1..D-8 (need the live A/B). P1-3 closed as not a defect.

## 2026-10-08 17:08 [study-early] design
- Worktree `../rsg-agent-study`, branch `study/early-game` from main `adbe2ed`; design committed as `c9b36b7`.
  Same read-only symlinks as the cleanup worktree (models/, calibration/, runs/validation/, data/lessons/L-*.json,
  bridge/mineflayer/node_modules/), listed in `.git/info/exclude`. Interpreter: `../rsg-agent/.venv/bin/python`
  (`rsg` resolves into the worktree; `tests/commander/test_direct2.py` 44 passed there).
- Design: `rsg-agent-study/docs/STUDY_EARLY_GAME.md`. Seven items, one `CommanderConfig` flag each, all OFF:
  R1 `coded_results` (receipts), R2 `resumable_skills`, R3 `progress_stop`, R4 `collect_loop` (reach 4.5, leaves as
  breaks), R5 `pending_drops`, R6 `layered_stuck`, F1 `incident_capture` (live capture only; the rest is offline tooling).
- Builders: BUILD-A (R1, R2, R3 policy/guards, R6; owns `rsg/commander/config.py` and adds ALL seven flags in its
  first commit), BUILD-F (F1, in parallel; rsg/live incident/verdict, director capture hook, flags.py), BUILD-C (R3
  wiring, R4, R5; starts after BUILD-A's last commit). File table: doc §12. Commit with explicit paths only.
- No game input, no oracle, no mod ports: sim and offline evidence only. Logs: `live/checks/study_early/`.

## 2026-10-08 17:10 [study-early] BUILD-A started; commit 1 landed
- `rsg/commander/config.py` now has all seven study flags (OFF) incl. `incident_capture` (BUILD-F can run its flag
  test), `STUDY_FLAGS`, `CommanderConfig.study_flags()`, and `progress` / `resume` / `stuck` nested settings.
- Flags-off goldens: `tests/commander/test_study_flags_off.py` (+ `tests/commander/data/study_flags_off/goldens.json`).

## 2026-10-08 17:38 [study-early] BUILD-F: F1 incident fixtures landed (offline; no game input)
- **Commits** on `study/early-game`: `9d9717d` through `208bde8`, then docs `a62f89b`. Tests: 76 pass in
  `tests/live/test_study_f1_*.py` and `tests/body_sim/test_study_f1_world.py`. The existing
  `test_segment_harness.py` and `test_live_toolbox.py` stay green.
- **Tool.** `python -m rsg.live.incident events|from-attempt|show|compile-sim|compile-practice|run-sim|report` (alias
  `rsg.live.fixture`). docs/INCIDENTS.md has the workflow; LIVE_RULES has a tools row and the rule "physical failures
  first become incident fixtures".
- **Verdicts.** `passed` needs the oracle goal and guards *and* the agent's own claim. The other verdicts are
  `failed`, `unexercised` (the hazard never happened), `unclaimed` and `false_claim`. Each run's plan and code
  identity (HEAD + source-tree hash) is appended before its results. Nothing is retried.
- **Capture.** `commander.incident_capture` (OFF) makes one `state.blocks` read plus the oracle's slots and durability
  at the first failure-class event, written to `<attempt>/incident_blocks.jsonl`.
- **Seed library.** `rsg-agent-study/rsg/live/data/incidents/`, built by `checks/study_early/seed_fixtures.py`.
  Flags-off sim smoke results are in `checks/study_early/incidents/<id>/`:

  | Fixture | Verdicts (n = 2) | Notes |
  |---|---|---|
  | `leaf_blocked_tree_loop` | failed 2/2 | |
  | `snowy_peak_descent_falls` | failed 2/2 | the walk refused the 8-deep ravine instead of the stairs |
  | `crouch_noop_loop` | false_claim 2/2 | sneak `succeeded` without moving |
  | `rose_bush_lava_false_alarm` | passed 2/2 | not faithful: no flower pixels in the sim |

  The first runs of the rose / snowy fixtures were made on pre-review versions (a goal radius that was too tight, a
  hazard that was too narrow). They stay in the log under their own fixture sha.
- **Needs a live run.**
  * All four need terrain: one attempt per site with `commander.incident_capture` on, then `from-attempt` again.
  * The rose bush needs the pixel detector: a live run or a replay of frames 0067-0076.
  * The crouch decision loop needs a Direct replay.
  * The design's N4 / T1 / N2 / N3 / v1-scan seeds are not in `attempts/`.
- **For BUILD-C.** `rsg.bodies.sim.incident.world_from_fixture(path_or_doc, seed)` gives the seed worlds, and
  `run-sim --flags '{"collect_loop": true, "pending_drops": true}' --arm r4r5` gives the A/B arm.
- **For Evaluate.**
  * `run-sim` completion comes from the skill Outcome; receipts are parsed as JSON but no sink is installed in the
    sim runner (DEBT 17:35).
  * Run the seeds 20x per arm with `run-sim ID --arm NAME --flags ...`.

## 2026-10-08 18:40 [study-early] BUILD-A done (R1, R2, R3, R6 on study/early-game; all flags OFF)
- Commits: 6944eab flags + goldens, 0255d16 R1 receipts, 7512cb9 R3 policy + guards, 2d5154d R2 requests,
  5f58d71 R6 census, 541b829 R6 layers. Flags-off goldens: tests/commander/test_study_flags_off.py (+ walk.json).
- **For BUILD-C (interfaces as in STUDY_EARLY_GAME §10, with these specifics):**
  - `run.receipt` (rsg/skills/receipt.py `ReceiptBuilder`) is a builder whenever ANY study flag is on, None when all off:
    guard writes with `if run.receipt is not None`. Codes COUNT_MET, FRUITLESS_ROUTES, BREAK_BUDGET, IGT_CAP are already
    registered (namespace "progress"): do NOT register them again under "overworld" (that raises); register only
    NO_TARGET_IN_VIEW, NO_STANCE_IN_REACH, DROP_ABANDONED, DROP_UNCONFIRMED.
  - `run.data` numbers are absorbed into the receipt; `item`+`gained` becomes `gained.<item>` (confirmed). For a cut call
    to report its gain, call `run.receipt.gained(item, n, confirmed=...)` after each count in gather_item.
  - R3: `run.start_progress(want)` -> `ProgressPolicy` (None unless progress_stop or collect_loop); it sets `run.progress`
    and keeps its counters / blacklist in the open request when R2 is on; the run base writes its counters to the
    receipt on every exit. `stop(have, now_s=run.now_tick()/20)` for the IGT cap. `owes(have, item)` for exit(owes=).
  - R2: `req = await run.open_request(item=...)` (None unless resumable_skills); `req.set_baseline(counts)` on attempt 1,
    `req.rebase(counts)` when `req.resumed`; `req.targets`, `req.blacklist`, `req.remember_scan(...)`, `req.scan_cells()`,
    `req.state["gather.legs"]`, `req.state["collect.*"]`, `req.state["drops.*"]`; `req.reverify` ({"moved", "scan",
    "inventory"}); every known target needs one F3 probe before use. The base checkpoints / closes it on every exit.
  - Settings in ctx.extras: "commander.progress", "commander.resume" (dicts) and "commander.study_flags" (frozenset).

## 2026-10-08 18:31 [study-early] BUILD-C done (R3 wiring, R4, R5 on study/early-game; all flags OFF)
- Commits: ebc8e27 gather goldens (flags off), c37189e R3 wiring + R2 in overworld.gather, e4ceacf R5 pending drops,
  9a3fc41 R4 collect loop, 02875a1 R4 in-column stances / overhead-line pricing, 13f075a R4/R5 straddle + drop stands,
  then the DECISIONS / DEBT commit. Flags-off: tests/skills_overworld/test_study_flags_off_gather.py (outcome, motor
  trace, world trace of 4 sim gathers) + BUILD-A's goldens still pass. tests/skills_overworld: 234 passed (before the
  last two R4/R5 fixes; the touched files re-run after them: 48 passed).
- Sim on F1's leaf_blocked_tree_loop, n = 10 per arm (results.jsonl, arms buildc2_off / buildc3_*): off 1/10,
  R3 1/10, R5 1/10, R4 10/10 (median 44.7 s IGT), R4+R5 10/10 (43.8 s), R1-R5 10/10 (43.8 s).
- Not done: the DSL / Direct v2 `gather ... at=` argument (GatherParams.at exists; wiring needs BUILD-A's prompts /
  compile.py, DEBT 18:31). Debug helper: live/checks/study_early/buildc/trace_gather.py (SimBody only).
- Final check at HEAD 39165d6: tests/skills_overworld 207 passed (one pytest, -x); BUILD-A's flags-off goldens and survival study tests 53 passed.

## 2026-10-08 19:40 [study-early] Review A fix step done (study/early-game, all flags still OFF by default)
- Commits: e06c54e (1) R3 break budget per attempt; 4311f21 (2) R5 unconfirmed drops per attempt + inventory read
  before a resumed attempt's start count; 0a9e5bc (3) no SUCCEEDED on unconfirmed drops (UNVERIFIED, [DROP_UNCONFIRMED]);
  806bfcb (4) empty goal.oracle never passes / non-draft fixtures need one; 4d52177 (5) hazard_at_start + hazard_blocks
  (rose-bush is unexercised in the sim; crouch / snowy declare hazard_at_start; fixture shas changed); 27745a6 (6)
  resolve_advice clears stuck:L5 on progress; f22df12 (7) L3 skips hand-backs and gaining partials; 1b49b26 (8) no
  explore leg after the dug stone count; 02d0408 (9) L1 deadline for movement steps, note_failure removed; cccb9fd (10)
  DEBT / DECISIONS 19:18. Finding 11 (R1 codes for non-gather skills; truncated in the hand-off) deferred: DEBT 19:18.
- Tests (one pytest at a time, logs in live/checks/study_early/review_a_fix/): commander 159 passed, skills_overworld +
  survival study 233 passed, R2 resume + F1 + director 133 passed. Reviewer repro file: 3 pass; the other 4 call the
  internals the fixes route around (judge without substituted=, bus.resolve instead of resolve_advice, a hand-computed
  got, load of an oracle-less non-draft doc, which is now refused) and are covered by the committed regression tests.
- seed_fixtures.py updated to declare hazard_at_start / hazard_blocks and the 1.0 rose-bush radius (not re-run).

## 2026-10-08 20:47 [study-early] Evaluate done (study/early-game; all flags still OFF by default)
- Commits: 6e8801c gate fix (a director built without __init__ has F1's disabled capture hook; it was an AttributeError
  in tests/live/test_fov_verify.py); f6b2b94 docs/STUDY_EARLY_GAME_EVAL.md + DECISIONS / DEBT 20:45.
- Gate (gate_lanes.py --lanes 1, so two pytest processes, jar set): 6090 passed, 1 failed (the director). After the
  fix: tests/live 280 passed and the other files that import the director 110 passed, so 6092 passed, 0 failed
  (5909 + 183 new). Logs: live/checks/study_early/eval/gate/.
- Verdicts:
  - **Adopt for the live A/B:** R3; R4 + R5.
  - **Report-only:** R6.
  - **Needs work:** R1 (wrong numbers from craft_kit and the staircase, `[TIMEOUT]` on a craft that worked); R2
    (resumes to stale targets, +31.5 s median in Direct v2 @ advisory).
  - Do not bundle all flags in advisory control.
- Harness: live/checks/study_early/eval/
  - `ab_skill.py`: skill level.
  - `ab_stack.py` + `run_stack.sh`: stack level.
  - `analyze.py`, `summary_stack.py`: the tables.
  - The F1 arms are `eval_off` and `eval_r1r5` in incidents/*/results.jsonl.

## 2026-10-08 20:44 [study-early] merge window
- Merging study/early-game (HEAD f6b2b94) into main (adbe2ed) with --no-ff. Gate at f6b2b94: 6092 passed, 0 failed.
- Checked: no rsg.live run / rsg segment / rsg commander run process, no java process, main working tree clean
  (no snapshot needed). Do not start live attempts from main until the '[study-early] landed' note.

## 2026-10-08 21:02 [study-early] landed
- main: c5cd404 merge (--no-ff) of study/early-game f6b2b94; 2463da8 DECISIONS + ARCHITECTURE 0.3 row + LIVE_RULES
  pointer; 4859cee docs/research/STUDY_EARLY_GAME_REPORT.md. All seven study flags OFF by default.
- Tests in main (one pytest, -x): tests/body_sim, commander, live, skills_overworld, skills_survival: 1399 passed,
  2 skipped (jar not set), 0 failed. Log: live/checks/study_early/merge/main_targeted.log.
- Live attempts from main are fine again. Next live A/B (guarded): A {} vs B progress_stop + collect_loop +
  pending_drops + layered_stuck; incident_capture on in both arms; R1 / R2 off; no all-flags bundle in advisory.

## 2026-10-08 21:06 [early-fixes] FIX-2 (failure index: budget-only retry)
- Owns rsg/commander/compile.py (feasibility / failure index), rsg/commander/memory.py, their tests.
- Also touching ONE kwarg at each note_failure call: rsg/commander/planner.py (_fail, _end_step_failed) and
  rsg/commander/direct.py (skill failure path, ~line 700): `budget_ticks=plan.budget_ticks`. Other FIX agents
  editing those files: please leave these kwargs; I commit those hunks only (git add -p style, explicit paths).

## 2026-10-08 21:09 [early-fixes] FIX-1 started (worktree rsg-agent-study, branch study/early-fixes from main 4859cee)
- Created the branch (git checkout -B study/early-fixes main). FIX-1 owns rsg/skills/receipt.py, the craft_kit / craft /
  stone-staircase (kit.dig_for_stone, descend.staircase_down) receipt + outcome code and their tests. Also touching
  rsg/motor/primitives/move.py additively (ensure_clear returns whether it broke; staircase_down data gets "broken").
- (b) root cause found: craft_kit makes the item in ~1.5 s IGT, then the station pick-up uses the survival item sweep
  (collect_items: scan + grid walk, ~18-40 s, never count-verified) and the 40 s craft budget cuts it -> core.timeout.
- Scratch: live/checks/early_fixes/fix1/.

## 2026-10-08 21:20 [early-fixes] FIX-3 started (coded fallback + pickaxe wear)
- Root cause (sim repro, Direct v2 @ guarded off seed 0; live/checks/early_fixes/fix3/before_seed0.log): ONE coded pick
  ("invalid answer after repair"; the gather objective was on failure cool-down) fell to phase_default
  overworld.craft_kit {items: null} = the whole Overworld exit-gate kit (64 cobblestone, 12000-tick budget): ~500 s IGT,
  99 cobblestone, wooden pickaxe worn out. The model never heard of it in guarded control.
- FIX-3 owns rsg/arbiter/coded.py, rsg/commander/arbiter.py (the coded branch only), a new
  rsg/skills/overworld/wear.py, a tool-durability fact in rsg/skills/overworld/data/field_facts.yaml (+ an accessor in
  facts.py), and the pickaxe-floor stop checks in kit.gather_item / kit.dig_for_stone / descend._staircase_down.
  Small additive hooks in planner.py / direct.py / direct2.py (report the coded call's result to the model).
  FIX-1: I touch only the stop checks in dig_for_stone / _staircase_down (a wear check before each motor step), not
  receipts / outcome codes; I commit my hunks only.
- 21:13 FIX-2 committed 3f7bc89 on study/early-fixes (compile.py, memory.py, one kwarg each in planner.py /
  direct.py, tests test_compile.py + test_direct2.py, DECISIONS / DEBT 21:11). tests/commander: 271 passed.
  Logs/probes: live/checks/early_fixes/fix2/.

## 2026-10-08 21:37 [early-fixes] FIX-1 committed 88f0815 on study/early-fixes
- (b) craft_kit `core.timeout` after making the item: kit.pick_up now uses the count-verified collect_drop (18-40 s ->
  ~1.3 s) and a station is picked up only with >= station_pickup_reserve_s (8 s) of budget left. Direct v2 @ guarded
  seeds 0/3, off and on: every craft OK. (a) receipts: craft_kit says "crafted ...; gained ...; staircase ...", the
  stone staircase "staircase 6 steps, 6b down to y 59, broke 16"; no "broke 0 target; routes 0" there.
- Committed only my hunks of kit.py / descend.py / config.py (staged from a HEAD+FIX-1 copy); FIX-3's wear hunks are
  still in the working tree, untouched. move.py: ensure_clear(broken=[n]) counter, staircase_down data["broken"].
- FYI FIX-3 / whoever edits direct.py / arbiter: with the current shared working tree,
  tests/commander/test_study_flags_off.py::test_scripted_sim_runs_equal_the_goldens FAILED (direct history: the "#1
  look ..." entry is missing) while HEAD and HEAD + FIX-1 alone pass it; goldens.json is also modified in the tree.
- Logs: live/checks/early_fixes/fix1/ (old_code_tests.log, targeted_mine_only.log: 311 passed; runs/, repro_craft.py).

## 2026-10-08 21:52 [early-fixes] FIX-3 done (a4984e5 on study/early-fixes)
- Coded picks in the model's place go through CodedScheduler.decide_covering: bounded to the directive's item goal
  (+2), an unbounded craft_kit to the goal or the next tool (never the 64-cobblestone exit-gate kit), budget <= 2400
  ticks; reported to the model as "CODED in your place (...)" (Direct v2 EFFECTS / v1 history / Commander MEMORY).
- New rsg/skills/overworld/wear.py: the only pickaxe is not mined below 8 uses left without a craftable replacement
  -> overworld.tool_worn. Needs a damage reading: sim yes, live NO (perception drops the bar; DEBT 21:49).
- Flags-off golden direct_history updated by one CODED line (only change). Tests: arbiter + skills_overworld +
  commander + live + related all pass; 9 of 15 new tests fail with the fix off. Logs: live/checks/early_fixes/fix3/.

## 2026-10-08 22:05 [early-fixes] FIX-4 started (R2 resumable_skills rework)
- Owns rsg/skills/request.py, the R2 resume path in skills/overworld/kit.py (gather_item's resumed scan, _resume_counts,
  _still_there), collect.py's request seeding, survival/base.py open_request receipt line, their tests
  (tests/skills_overworld/test_study_r2_resume.py + a new FIX-4 test file). Builds on FIX-1's receipt changes (88f0815).
- Eval harness + rows: live/checks/early_fixes/fix4/ (sim only; baseline runs from a git-archive snapshot of a4984e5).

## 2026-10-08 22:24 [coordinator] LIVE: user said go (2 games). A/B S1_wood_to_stone direct2@early vs commander@early, n=4, instances 1,2 (both practice_lean now), guarded control, Opus 5.5 top-level, early flags (progress_stop, collect_loop, pending_drops, layered_stuck) + incident_capture on both arms
Live driver: rsg segment ab (one process). Nobody else sends game input. The early-fixes workflow is offline only; its merge must wait for a quiet window between rounds (check pgrep -f 'rsg.live run' first).
- 22:50 FIX-4 commits e779d29 + f41300d on study/early-fixes (request.py revalidate, kit.resume_check, collect.py marks,
  receipt.py `resumed` field, config ResumeConfig.target_max_age_s / descent_b). A/B (seeds 0-9, scripted S1 policy)
  running: rows in live/checks/early_fixes/fix4/rows_{base,fix,fix2}.jsonl.
- FYI (R4 owner): the dominant stone-phase cost in advisory is NOT R2: collect.py `_lowest_in_reach` swaps a target for the
  lower cell of its column that the eye cannot see past the upper one, clear_sightline fails, and take_stance walks
  up to 5-7 stances (motor.blocked, ~3 s each), often climbing. D2 @ advisory pre-FIX-4: all-off beats R1+R3-R6 by
  -24 s median to the stone pickaxe (9/9 seeds faster). Repro: tests/skills_overworld/test_fix4_r2_revalidate.py
  staircase case (25 s IGT for 2 adjacent cobblestone).

## 2026-10-08 23:30 [early-fixes] FIX-4 done (e779d29, f41300d, docs ba69df5 on study/early-fixes)
- R2 resume re-check: stale (45 s) / above-the-descent / outside the stone ring targets dropped, full first scan when
  the last scan was elsewhere; receipt "resumed (n targets kept, m dropped: why)". 9 new tests, all fail on a4984e5.
- A/B D2 @ advisory (R2 on - off, R1 R3-R6 on), median s to the stone pickaxe: +12.0 before -> +0.5 after (noise of an
  identical re-run: median 0.0, mean +6.6). R2 alone vs off: 8/10 -> 9/10 S1, median 0.0. Commander: identical.
  Verdict: keep resumable_skills OFF (no gain). Tables: live/checks/early_fixes/fix4/tables.md.

## 2026-10-08 23:26 [early-fixes] Review findings applied on study/early-fixes (7d54ea9, 002ed64, 86fa0df, 5f95319, docs 41cb4b9)
- All 4 findings re-verified and fixed (none rejected). Far remembered station: craft_kit plans a new table from held
  wood instead of walking back (pit repro 52.3 s FAILED -> 6.75 s OK); the wear floor ignores far tables (new config
  station_walk_back_b 16 / _dy 2). Cover cap 2400 ticks now only for gather / craft_kit. FIX-2: BUDGET_RETRIES = 1
  (20, 20, 30 then refused; was 8 attempts / 663 s), both control modes.
- 7 new tests, 5 fail on the pre-fix code. skills_overworld 243, arbiter 232, commander 277, eval+supervisor 523 pass.
  Full gate not run. Logs: live/checks/early_fixes/review_apply/.

## 2026-10-08 23:26 [early-fixes] FINAL step started (offline only)
- Merged main (c8e4515, 92ac401; no overlapping files) into study/early-fixes so the gate runs on the combined tree.
- Re-running the eval's R1 check + stack A/B on study/early-fixes, then the full gate (2 lanes). Logs:
  live/checks/early_fixes/final/. A live A/B is running (pid 53128): the merge into main waits for a quiet window.

## 2026-10-09 00:55 [early-fixes] FINAL: gate clean, NOT merged (live busy); study/early-fixes at 8ea82e7 is ready
- Not merged because a live attempt is running (FULL_to_nether, direct2@pure, pid 71714, the overnight loop) and the
  Minecraft java process (pid 52826) is up. The merge rule needs neither. Nothing in rsg-agent was touched.
- Gate (2 lanes) on 60b6b48 (study/early-fixes + main to 92ac401): 6144 passed, 0 failed. Then main a890cc8 (lava
  gate) was merged in (5c6926f; the DECISIONS append conflict was resolved by keeping both entries). tests/motor,
  skills_overworld and gates: 800 passed. a87c738 (pure arm, rsg/live/parallel.py only) is not in the branch yet.
  It merges cleanly.
- Sim re-check (live/checks/early_fixes/final/): 0 of 144 Direct v2 crafts end core.timeout (was 56 of 88). R1
  receipts have no wrong numbers. Direct v2 @ guarded with flags off is 9/10 with 0 capped (was 6/10 with 3 capped).
  R2 on minus off is +0.5 s median (neutral).
- WARNING for the pure arm: advisory control + R4 (collect_loop) is slower in the sim. R1+R3-R6 vs off @ advisory
  is +30 s median to the stone pickaxe, and all 9 seeds are slower (R4 `_lowest_in_reach`, DEBT 23:20).
- To land in a quiet window (no `rsg.live run`, no java):
  git -C rsg-agent merge --no-ff study/early-fixes
  Then run tests/arbiter tests/commander tests/skills_overworld tests/motor in main and append '[early-fixes] landed'.
  The docs (EVAL section 8 and the REPORT's live A/B) are already on the branch (8ea82e7).

## 2026-10-16 [fable-nether] Iterations: NETHER_to_pearls, direct2@pure-fable, goal 13 pearls or 7 rods

| Run | Attempt | World | Lived (IGT) | How it ended | Fix after |
|---|---|---|---|---|---|
| 1 | 20261016-01xx | PieTest-3 | ~3 min | stepped off a ledge uncrouched | start the Nether crouched; IN THE AIR note after a fall |
| 2 | — | PieTest-3 | ~4 min | sprinted off a cliff | ground look-ahead probe on forward moves |
| 3 | 20261016-015003 | PieTest-3 | 578 s | forward+jump off a shelf | probe covers jump moves |
| 4 | 20261016-023935 | PieTest-4 | 56 s | sprint-jump over a rise into a drop | each stretch is capped at the verified ground distance |
| 5 | 20261016-024543 | PieTest-4 | 569 s | walked into a lavafall's flow; the move yielded and it stood in lava | lava/fire contact: back + jump 12 ticks (eaf0c4e) |
| 6 | 20261016-033354 | PieTest-4 | 434 s, alive | stopped by me at 33 min wall: walled in by netherrack, it dug a 16-block shaft and tunnels by hand (~2 blocks per decision), ~35 blocks from the portal | travel standing in long probed sprints (78db4ff); `tunnel n=` action (c32af88) |
| 7 | 20261016-040742 | PieTest-4 | 297 s, alive | first live `tunnel`: 11 blocks in one call (49 s IGT), then stopped at 1-deep floor holes; it pillared a shaft up to y100 onto an open plain, then looped on DROP stops it did not trust; stopped by me | frozen look-ahead reads, BLOCKED stop, tunnel fills 1-deep holes (add70c4); the DROP stop measures the ground edge (03cb160); NETHER_continue (4e2bfcc) |
| 7b | NETHER_continue/20261016-042847 | PieTest-4 (in place) | ~12 min wall, alive | every forward move stopped as GAP AHEAD on a 3-block step down; Fable worked around the guard with unchecked back moves and fell 101 -> ~85 (health 20 -> 7), then went on down to y77; stopped by me | near-ground profile: safe step-downs are walked, only real drops stop (d371aa7); contract: back/side moves unchecked (72a8512) |
| 7c | NETHER_continue/20261016-044652 | PieTest-4 (in place) | died, ~8.5 min wall | the profile walked step-downs (moves of 4.8 and 3.7 b down 2 and 1); bridge n=12 crossed a void (timed out on its budget after ~12 blocks) and bridge n=6 more; then, crouched at the bridge end and with the crouch off, tunnel's first centring walked into the floorless cell: 45-block fall to y29, dead | tunnel checks the floor under its own cell and starts from the cell behind; bridge budget 640 -> 1600 |
| 8 | 20261016-051553 | PieTest-4 | 341 s, died | sprinted into the hill (BLOCKED), then tunnel n=16: 3.8 blocks in 120 s IGT, digging with dirt held after a hole fill, so it gave the action up; dug by hand east, then straight up a 1x1 shaft with dirt pillars; mining y92 opened a lava pocket that poured down the shaft: dead | tunnel always digs with the best pickaxe (74585a4); `stairs dy=` action (b6070a7); never dig straight up in the Nether (70e3cd0) |
| 9 | 20261016-053613 | PieTest-4 | 757 s, died | best yet: tunnel 16 E, 16 N, 14 E (~4.4 s IGT a block, ~19 s wall); the iron pickaxe broke mid-cut (item_missing); a stairs call at yaw -135 rounded to north toward a lava lake (backed off); reached (111, 67, -92), ~90 blocks from the bastion; retreating from a lava gully it sprinted into netherrack fires, 20 -> 4, dead. The fire back-out never fired (a HUD property called as a method) | pickaxe wear guidance (7050097); axis actions refuse a diagonal facing (6c9eb8d); HUD fix + probed moves stop before seen fire/lava (271d98e) |
| 10 | 20261016-063202 | PieTest-4 | 519 s, alive | sprint 23 b + tunnel 16 b E (66 s IGT, ~7 min wall); climbed to y85 at (59, 85, -67), ~135 blocks from the bastion; with "chests loaded within ~110 blocks" from two spots 107 apart it put the structure north-west and turned away from the (correct) north-east mob counts; stopped by me | pie_scan range text ~175 blocks (5dbedbb); cuts dig with the cheapest pickaxe (2bf08bc) |
| 10b | NETHER_continue/20261016-070455 | PieTest-4 (in place) | 472 s, alive | crafted spare stone pickaxes; REACHED THE BASTION (polished blackstone bricks at ~113, 70, -142); mined 5 nether gold ore for nuggets; stopped by me to load the bastion guide | route guide: gold blocks need the iron pickaxe, crafting, bartering with use / drop (f856135) |
| 10c | NETHER_continue/20261016-073656 | PieTest-4 (in place) | running | continues 10b at the bastion (carry note live/carry/run10b_carry.txt) | |
| 10c | NETHER_continue/20261016-073656 | PieTest-4 (in place) | 266 s, died | tunnel 6 + 8 blocks into the bastion rampart (filled a 2-deep decorative pit itself), stairs +3 into a polished blackstone hall at (144, 48, -163); piglins already angry (gilded blackstone broken by the cut?); one 30-tick move walked on while hit 20 -> 4: dead | a new hit ends a move also with no safety; guide: gilded blackstone angers piglins, retreat and block the tunnel (269f59a) |
| S4a-1 | S4a_bastion_gold_barter/20261016-080005 | barter booth set piece | 687 s, alive | practice only. Bartering works mechanically (drop one ingot at a time to calm piglins, wait ~8 s, reread): 10 pearls from ~38 ingots. Then ~100 decisions went on blind inventory clicks: no frame while a screen is open, and reread gave counts but not slots. Stopped by me | reread lists every stack's slot id; the lean tunnel/stairs no longer shadow the v1 tunnel routine (lean-only table) |
| 11 | 20261016-084530 | PieTest-4 | ~95 min wall, alive | tunnels and stairs east/north through a cave maze to (85, 66, -62); three pickaxes worn out by the 2-wide trench (item_missing x3), crafting more stalled in a lagging GUI (clicks unacknowledged at 16 fps), then dug netherrack by hand; stopped by me | screen frames served to the model (ec5291d); reread slot ids (c9683e6); lean tunnel = plain 1x2 cut with lava sealing, 2.5x less wear (3588990) |
| 11b | NETHER_continue/20261016-101937 | PieTest-4 (in place) | running | continues 11 on the new code (carry note live/carry/run11_carry.txt) | |
| 11b | NETHER_continue/20261016-101937 | PieTest-4 (in place) | 494 s, alive | burned to 10 hp near a fire patch, recovered in its tunnel; then the game thrashed (swap 27/28 GB, "42 ticks behind" x26 after 8 h up): GUI clicks timed out and a block did not break in 600 ticks; stopped by me, game saved, quit and relaunched (gamelaunch) | game relaunch for memory; continue as 11c |

### From run 12: rods first, fresh worlds (the user 2026-10-16)
Rods-N are fresh seeds screened offline for a fortress start 125-160 blocks from the Nether origin. One world per run. From run 13 the game rules are vanilla (Easy); the template had doMobSpawning and doDaylightCycle off, as in every run above.

| Run | Attempt | World | Lived (IGT) | How it ended | Fix after |
|---|---|---|---|---|---|
| 12 | NETHER_to_rods/20261016-110736 | Rods-1 | stopped at once | arrived in a basalt delta at (-42, 39, -34), spawners ~125/150 b SSW; stopped: mob spawning was off (false world) | vanilla game rules in new worlds (dac8a29) |
| 13 | NETHER_to_rods/20261016-112724 | Rods-2 (vanilla, Easy) | 69 s, died | pie_scan listed a spawner at once; tunnel 12 north into a crimson cave with 4+ hoglins, backed into the cut, then tunnel 16 east broke into open ground and walked into a lava flow: 20 -> 3 during the call, dead | tunnel/stairs stop on a hit or lava contact and back out (d210b08) |
| 14 | NETHER_to_rods/20261016-114524 | Rods-3 (vanilla, Easy) | 63 s, died | soul sand valley arrival: stepped off magma, a lava flow cut the way east, then a skeleton's arrows and a ghast's fireball; no sword; a 40-tick shielded move used 337 ticks of game time (nested look_to in the look-ahead), 12 -> 3, dead | look-ahead turns directly; sword first in the segment text |
| 15 | NETHER_to_rods/20261016-120353 | Rods-4 (vanilla, Easy) | 602 s, died | longest legal-world life: tunnels, a 7-block bridge over a crevasse, stairs down into a big cavern; then a forward move fell 10 blocks (the 15-degree look hit the cut's far wall and read it as ground), and at the bottom 13 -> 3 near magma during a scan: dead | look-ahead checks the path block by block with exact top-face hits; sim sweep 11/40 unsafe -> 0/40, 0/60 (ebfd8e1, 0a03835); pie_scan frozen reads (a658176) |
| 16 | NETHER_to_rods/20261016-130842 | Rods-5 (vanilla, Easy) | 737 s, died | bridged out over the lava sea toward an island; at the bridge end it stepped off the west edge (crouch not on) and fell ~28 blocks into lava | (overnight 10-17: the two set-piece tracks below) |

### Overnight 2026-10-17: set-piece tracks (the user, full permission)
Pearls: WARPED_to_pearls (pearls.warped_enderman_cell, natural endermen only, kit + 2 oak boats), Fable, instance 1.
Rods: FORTRESS_to_rods (fortress.blaze_bunker, no fire resistance), Opus, instance 2. Fresh vanilla Easy world each run.

| Run | Attempt | World | Lived (IGT) | How it ended | Fix after |
|---|---|---|---|---|---|
| P1 | WARPED_to_pearls/20261017-014225 | Warped-1 | 1432 s, died | started in a pocket under a lavafall; 1-wide netherrack corridors (4 boat placements failed: a boat needs ~1.5 blocks); dug a 2-high cell, provoked an enderman and killed it with the axe, but the knockback put it in a lava lake (no pearl); later a ghast fireball blew it off a bridge into lava | open_floor start: the most open nylium within 32 b, 10+ from lava (650af84) |
| R1 | FORTRESS_to_rods/20261017-015246 | Fort-1 | 28 s, died | walked 24 b of open bridge under a ghast and blazes | approach 10 (8f76e72) |
| R2 | FORTRESS_to_rods/20261017-020933 | Fort-2 | 57 s, died | "walking with the shield up didn't stop the hits": three blazes down the corridor | shelter action (f9eb9cc) |
| R3 | FORTRESS_to_rods/20261017-022952 | Fort-3 | 18 s, died | scanned and walked first; shelter via motor.place_block took 227 ticks under fire, knocked 4 blocks down off the platform | shield held through moves (the brake let go of use at every read: it never blocked) and between hits; shelter by direct aim, ~55 ticks (adae6cc) |
| R4 | FORTRESS_to_rods/20261017-030212 | Fort-4 | 10 s, died | on fire at health 16 before its first decision (10 b from an active spawner); fireball knockback moved it 3 b off its cell mid-build, 3 blocks placed | approach 20, outside the spawner's 16-block range; walk in with the shield up (650af84) |
| P2 | WARPED_to_pearls/20261017-032431 | Warped-2 | 46 s, stopped by me | the open-floor pick found nothing (346 nylium in the 65x17x65 slab: the mod's spot was a netherrack patch); started on the mod's spot, stopped after 3 decisions | two-stage pick: densest nylium within 48 b, then the most open spot there (d84202e) |
| R5 | FORTRESS_to_rods/20261017-032432 | Fort-5 | 15 s, ended "stuck" | the stall watchdog: 14 s IGT in 71 s of running wall (0.2, the limit) while the look-ahead froze/resumed the world ~20 times a move and instance 1 generated a world | watchdog 0.15 over 300 s (8e53c49) |
| P3 | WARPED_to_pearls/20261017-034138 | Warped-3 | 619 s, died, **1 pearl** | open-floor start (98% walkable, lava 13 b): three endermen in view at the first scan. FIRST PEARL FROM THE BOAT TRAP at 532 s IGT: provoked one, boat at its feet when it came within 3 b (one earlier try aimed at ground 5 b off and did not place), it sat in the boat, axe hits from 1-2 b, pearl picked up. Then it provoked a second one and ran an 8-view scan and a 30-tick wait while it hit from behind: 20 -> 14 -> 3, dead | a hit ends a wait (also with no safety); plan: no scan after provoking, short waits, boat at its feet when it appears, distance from F3, offhand-boat option (960eba2) |
| R6 | FORTRESS_to_rods/20261017-035230 | Fort-6 | 26 s, died | walked the corridor toward the spawner without the shield (keys=forward), fireball 20 -> 16; shelter's 3-tick centring step ran ~20 ticks in the lag and carried it 1.85 b into the next cell, 2 blocks placed in 284 ticks, 16 -> 7 | checked 1-tick centring nudges, the cell recomputed after (5c00dfa) |
| R7 | FORTRESS_to_rods/20261017-040836 | Fort-7 | 62 s, died | 6-block shelter built 11-14 b from the spawner (438 server ticks: reads with the world running between round trips); three blazes shot through the window, none came within reach; "use ticks=40" (shield) overran its budget on the wall-time clock and the shield came down, 17 -> 10, burned to death after sealing the window | read-free shelter sweep (3e5908a); plain shield hold; clock from the oracle's server ticks (09887b2); plan: shelter beside the spawner (4b088ea) |
| P4 | WARPED_to_pearls/20261017-043039 | Warped-4 | ~460 s, stopped by me | open-floor start, three endermen around; one hit 20 -> 14 -> 1 before the boat was down, but the boat caught it; it sheltered (5 blocks), ate to 20, opened the wall and killed the trapped enderman from 2.3 b: no pearl dropped (0-1). Frame "lava" on orange plants stopped sprint after sprint. Then it left for a fortress across a lava lake ("blaze rods are a required milestone"); stopped | frame lava on ray-verified ground dropped (c1b5046); plan: pearls only (0e300b4), trap a calm enderman before provoking (1308d7d) |
| P5 | WARPED_to_pearls/20261017-050745 | Warped-5 | 603 s, died | open-floor start; endermen sparse in view (29 within 96 b per the oracle, behind walls and terraces); boats aimed 6+ b off placed nothing twice; an "eat" right-click entered its own boat; a hostile enderman reached it before the boat was down: 1 axe hit landed, dead | boat beyond its 5-b ray refused with the distance (30b1c85); spawn ranked by endermen within 24 b (f54ca5d) after a 45 s spawn wait (84d1caa) |
| P6 | WARPED_to_pearls/20261017-060050 | Warped-6 | 146 s, died | the spawn pick saw 0 endermen (a fresh world has none yet); provoked a calm enderman from 12 b; it teleported in and hit 20 -> 16 -> 14 -> 10 while each look+use took ~4 s IGT; the boat aimed at its legs hit the entity and placed nothing; dead | plan: never provoke, boat on the ground beside its feet, scan slightly down (90921f0 +); ground plants are not walls to the look-ahead (771a4ce); 45 s spawn wait (84d1caa) |
| R8 | FORTRESS_to_rods/20261017-044523 | Fort-8 | 32 s, died | walked 10.7 b up the corridor without the shield (Opus, third run running), a fireball 20 -> 16; shelter placed all 7 blocks (the sweep works) but each block cost ~31 server ticks (four ~0.2 s round trips with the world going) and the build ran 217 ticks under fire: 16 -> 3 | sweep holds use (the game repeats it every 4 ticks): one turn + 4-tick wait a block (f119608); Fable pilots rods from R9 |
| R9 | FORTRESS_to_rods/20261017-050244 (Fable) | Fort-9 | 75 s, died | careful corridor navigation (scans, no hits for a minute); then a blaze at its head-height window was in reach (F3 targeted entity: blaze) and it walled it out instead of hitting; a blaze hovering above the open top under the corridor ceiling shot down: 13 -> 7 -> dead | plan: hit a blaze F3 names in reach; face a hovering blaze's bearing (shield blocks by horizontal bearing); coarse-first look-ahead (9abcb23) |
| R10 | FORTRESS_to_rods/20261017-052923 (Fable) | Fort-10 | 80 s, died | a blaze in view at the start; it sheltered at once (6 blocks), the blaze stayed ~15 b off by the spawner; then it could not get out of its own cell (a brick step at feet level ahead, only the head window open) and burned through its window | start 6 b from the spawner and test the bunker fight (cfc565a) |
| R11 | FORTRESS_to_rods/20261017-054641 (Fable) | Fort-11 | ~30 s, died | 6-block start, but the spawner was not in view and two blazes stood ~12 b south on a walkway; shelter (5 blocks) under fire 20 -> 15, burning; then use ticks=40 (shield) 15 -> 4: "the shield did not stop the damage" (the oracle: offhand shield at 0 damage, it never blocked) | samples record blocking / on_fire / offhand damage (6b25a44); plan: stamp out a fire at your feet (60ed806) |
| R12 | FORTRESS_to_rods/20261017-060050 (Fable) | Fort-12 | 18 s, died | spawner 6 b south and 2 below in view, a blaze already up; a shot during the shelter knocked it 5 b down into a lower corridor (oracle: the shield does go up, blocking True, when held) | the shelter sweep crouches: knockback stops at a ledge (this commit) |
| R13 | FORTRESS_to_rods/20261017-061503 (Fable) | Fort-13 | 51 s, died | crouched shelter held (no knockback fall); one axe hit on a blaze at the window, then hit 17 -> 12; blazes hovered over the open top and shot down ("open roof lets them shoot in"); fire blocks inside; 6 -> 1 -> dead | shelter roof: a jump places a third block on the back wall, the roof goes on its inner face (2916a2e) |
| P7 | WARPED_to_pearls | Warped-7 | running | spawn pick after a 45 s wait: 12 endermen seen, 3 within 24 b of the start | |
| R14 | FORTRESS_to_rods/20261017-063400 (Fable) | Fort-14 | 37 s, died | first run with the roof: it scanned twice and fought two blazes 2-3 b away in the open (2 axe hits landed, 20 -> 12 -> 10), sheltered only then (roof=True, 4 blocks) and died 10 -> 3 | rods paused for the night: 14 runs, all dead within 90 s; instance 2 runs pearls too (the priority track) |
| P7 | WARPED_to_pearls/20261017-062156 | Warped-7 | 23 s, died | 45 s spawn wait: 12 endermen seen, 3 within 24 b; it provoked one on purpose at 10 b (the route guide still said "provoke it"), the enderman teleported in, 20 -> 6 -> dead | route guide: never provoke (dd49757) |
| P8 | WARPED_to_pearls/20261017-064927-i1 (Fable) | Warped-8 | 126 s, died | THE CALM TRAP WORKS: walked up to a calm enderman, boat on the ground in front, it boarded; killed it from ~1-2 b ("Enderman dies", "Item plops": a drop) but never walked over the drop; kept hitting "a second enderman in the boat", the hits broke the boat, the freed angry enderman hit 20 -> 9 -> 1 -> dead | plan + guide: walk onto the kill spot first; hit at the chest above the boat; stand ~2.5 b off (dcad3ec) |
| P9 | WARPED_to_pearls/20261017-064927-i2 (Opus) | WarpedB-1 | 38 s, died | spawn pick: 17 endermen seen, 2 within 24 b; scan at pitch 10, then a 60-tick walk west at pitch 0 took 34 s IGT and 20 -> 3 (an enderman, likely angered by the level view); the hit check came only after each walking stretch | a hit during the look-ahead ends a move; a probed move leaves the view >= 10 degrees down (15c8f09) |
| - | WARPED_to_pearls (Fable, Opus) | Warped-9, WarpedB-2 | not started | first launch: a SyntaxError in spec.py from a plan edit (fixed 75a57fc); relaunched: refused, "screen loading" (gamelaunch now returns as soon as the server has the world, before the client leaves its loading screen) | next_run.sh waits for the in-game screen |
| P10 | WARPED_to_pearls/20261017-073108-i1 (Fable) | Warped-10 | ~260 s, stopped by me | alive at 20 hp, 0 pearls; moves blocked at 0 ticks by the move gate on frame "lava" (orange-tipped warped fungus) and a 1-deep hollow | the gate checks a frame lava reading with one F3 look (614d0de) |
| P11 | WARPED_to_pearls/20261017-073116-i2 (Opus) | WarpedB-3 | ~320 s, stopped by me | alive at 20 hp, 0 pearls; "the false lava alarm (an orange warped fungus) stops every move at once" | same |
| P12 | WARPED_to_pearls/20261017-075039-i1 (Fable) | Warped-11 | 133 s, died | two endermen 5-6 b off; aimed the boat at a ledge top beside one standing 2 blocks up: the boat landed 1.5+ b off and it never boarded; the look up passed its eyes and angered it; shelter under its hits 20 -> 10, dead | boat one block from its feet on your side (no overlap; the 0.2-block grab), never aim up at one above you (7e47ccf) |
| P14 | WARPED_to_pearls/20261017-080353-i1 (Fable) | Warped-12 | 1800 s, ALIVE (budget) | **2 PEARLS, the night's best, no damage taken**: a calm enderman boated and killed (its pearl picked up later), then an angry second one trapped with the spare boat one block from its feet and killed; both pearls and the boat collected; later boats would not place on narrow ledges; alive at the IGT budget | |
| P13 | WARPED_to_pearls/20261017-075107-i2 (Opus) | WarpedB-4 | 1754 s, died | few endermen seen in 29 min IGT; boats failed with the crosshair on warped roots; one boat lost in a 1-wide gap; died near the end | |

### 2026-10-17 day: bartering in the nether wastes (WASTES_to_pearls, the user's ask)
Fresh vanilla worlds; the warped scenario gives the kit + 64 gold ingots; BiomeStart moves the player onto open netherrack in the nearest nether wastes (/locatebiome, force-loaded, biome checked at the floor). Natural piglins only. Fable.

| Run | Attempt | World | Lived (IGT) | How it ended | Fix after |
|---|---|---|---|---|---|
| W1 | WASTES_to_pearls/20261017-111440-i2 | WastesB-1 | 7 s, died | teleported into netherrack: the force-loaded chunks were read before generation finished | wait until the block count stops growing; check the body cells (a617039) |
| W2 | 20261017-111823-i1 | Wastes-1 | stopped | no open floor at the located point (a lava cavern open from y 34 to 94); played on in the warped forest | whole height, several located areas, biome checked at the floor (a617039) |
| W3 | 20261017-112906-i1 | Wastes-2 | stopped | a /locatebiome exceeded 5 s; warped forest again | 30 s per locate (366db37) |
| W4 | 20261017-112912-i2 | WastesB-2 | 1800 s, ALIVE (time limit) | **6 PEARLS** from 25 ingots (+ magma cream, nether brick, gravel, quartz, string, leather, obsidian, iron boots ...), no fire resistance; one ingot then a ~6 s wait per trade; 39 ingots left | drop n= and the group throw (40d3532) |
| W5 | 20261017-113551-i1 | Wastes-3 | stopped | the window kept gaining focus (the user at the Mac): the mod suspended remote input, the camera never moved | - |
| W6 | 20261017-140357-i1 | Wastes-4 | stopped | a biome-start command exceeded 5 s; warped forest again | every biome command 30 s; a failed start ends the attempt (c2e2b95) |
| W7 | 20261017-141758-i1 | Wastes-5 | ~232 s, stopped | 1 ingot used; stuck ~10 min wall on a ledge (walk, jump, mine, bridge all failed) | start beside a piglin group after a 45 s spawn wait (83f3e51) |
| W8 | 20261017-142430-i2 | WastesB-3 | 842 s, died | 0 trades; headed for a crimson forest; a ghast hit it, shelter on a slope placed 1 block, dead | plan: dig in from ghasts, shelter only on flat ground (72c1ec9) |
| W9 | 20261017-144148-i1 | Wastes-6 | 1434 s, died | **4 pearls + 1 FIRE RESISTANCE potion** from 23 ingots; started beside 2 piglins; piglins kept retreating from zombified ones; a magma cube killed it while it backed off crouched | plan: fight or outrun magma cubes; forward,jump over steps (6cca584) |
| W10 | 20261017-151245-i2 | WastesB-4 | ~1190 s, stopped | started beside 2 piglins; 3 ingots then lost them; wandered toward a bastion and the lava sea, 0 pearls | step-up look-ahead (a jump onto a seen one-block step) |
| **W11** | 20261017-160230-i1 | Wastes-7 | **271 s, PASSED** | **15 ENDER PEARLS + 2 SPLASH POTIONS OF FIRE RESISTANCE from 48 ingots, no deaths**: started beside 2 piglins (45 s spawn wait), traded steadily (7 pearls by 100 s IGT); exit gate >= 12 pearls held | first passed pearls segment |
| W12 | 20261017-163209-i2 | WastesB-5 | 139 s, stopped | no trades yet; switched to the gold-mining segment | |
| W13 | 20261017-163622-i1 | Wastes-8 | 13 s, stopped | hit to 10 hp at once; switched to the gold-mining segment | |

The user (16:40): no gold in the kit: "safely and successfully mine for gold, and be able to defend itself with its shield and sword/axe if it does accidentally anger someone". WASTES_gold_to_pearls: same wastes start (no piglin-group placement), a crafting table instead of 64 ingots, 3600 s IGT.

| Run | Attempt | World | Lived (IGT) | How it ended | Fix after |
|---|---|---|---|---|---|
| G1 | WASTES_gold_to_pearls/20261017-164354-i1 | Wastes-9 | ~6 min, stopped | the model saw only 300 characters of the plan; skipped nether gold ore, looked for a bastion; 0 gold | plan reaches the model whole (84376c3) |
| G2 | 20261017-164357-i2 | WastesB-6 | 10 s, died | | |
| G3 | 20261017-165827-i2 | WastesB-7 | crashed at import | an operator edit left a syntax error in packet.py for a few seconds | never edit while a run launches |
| G4 | 20261017-172428-i1 | Wastes-10 | setup failed | no roofed floor within 6 blocks | roof preferred, not required (542c6a9) |
| G5 | 20261017-172429-i2 | WastesB-8 | 2306 s, ALIVE (stopped) | mined 9+ nether gold ore, 4 ingots (3 left + 37 nuggets), 0 pearls; drifted to a fortress; iron pickaxe broke | audit fixes (cccf134) |
| G6 | 20261017-173346-i1 | Wastes-10 | 431 s, died | ghast fireballs at an open start while cutting warped stems for a boat; 0 gold | |


## 2026-10-18 [lockstep-fight] FULL_rsg_lives with Astra, lockstep game time, the fight action — PAUSED 22:40

Full record, results and the resume recipe: rsg-agent/docs/LOCKSTEP_AND_FIGHT.md.

| Item | Attempt / file | Result |
|---|---|---|
| FULL game 1 | FULL_rsg_lives/20261018-014401-i1 (RSG-1) | timeout_cap at 5392 s IGT (supervisor's 90-min cap); 3 deaths; overworld kit, no portal |
| FULL game 2 | FULL_rsg_lives/20261018-014357-i2 (RSGB-1) | timeout_cap at 5390 s IGT; 3 deaths; ocean spawn, almost empty inventory |
| Videos | videos/rsg_astra_2026-10-18/ | two timelapses, 5 real-speed fight clips (no damage dealt in any) |
| Lockstep bench | bench/lockstep_bench.png; bench_action_mix --report | look 0 ticks, wait N = N, attack 1, move 20 = 20, 3 hits gap 12 = 25 |
| Scripted fights | bench/fight_series.jsonl; attempts/i1/BENCH_fight_* | zombie mostly killed (55-160 ticks); skeleton ~3/7; spider poor |
| Piloted fight (Astra) | attempts/i1/BENCH_fight_zombie/20261018-223428-direct2-i1; bench/pilot_zombie1_contact.jpg | box right; track lost at point-blank, locked onto leaves, aimed at the sky; stopped at the pause |
| Detector data (paused) | datasets/mobs_test (12), datasets/mobs_v1 (91) | collector output; MobNet never trained |

Next on resume: the fight aim band (no climbing into leaves/sky) and the arena overhang, then the piloted zombie/skeleton/spider benches, then BENCH_night_survival.
