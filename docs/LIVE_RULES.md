# Live rules

Standing rules for anything that drives the live practice game. They used to live in a temporary
`requests.md` under `/tmp`, which macOS wiped on the 2026-10-07 13:03 reboot. They live here now,
versioned with the code.

## Where live things go

- **Live workspace:** `../live/` next to this repo, which persists across reboots. It holds
  `operator_log.md` (plain-English progress lines), `notes.md` (coordination notes between
  workflows, newest last), `attempts/` (one folder per attempt), `night/` (reports and scoreboards).
- **Never** write evidence, reports, scoreboards or helper scripts under `/tmp`, `/private/tmp` or
  a Claude scratchpad. They are deleted on restart.
- **Helper scripts** belong in the package (`python -m rsg ...`) or in `scripts/`, never in a
  scratch folder.

## Tools

The 10-06 / 10-07 `ops/` and `night/` scripts died with `/private/tmp`. Their package homes, all run
with the repo venv (`.venv/bin/python -m ...`), all tested (`tests/live/test_live_toolbox.py`,
`tests/practice/test_oracle_cli.py`), all writing under `../live/` only:

| Need | Command | Notes |
|---|---|---|
| Live output root | `paths.live_dir` (default `../live`; env `RSG__PATHS__LIVE_DIR`) | `rsg.live run`, `rsg segment run`, `rsg commander run/report` default `--out` to `../live/attempts`; bench to `../live/bench`. A root under `/tmp`, `/private/tmp`, `/var/folders` or a scratchpad is refused (`rsg.live.paths`) |
| Oracle queries | `python -m rsg.practice.oracle_cli hello\|status\|player [--no-inv]\|world\|snapshot\|tick\|stopcheck [--unfreeze]\|wait [--timeout S]` | Read only. Any process, no Terminal. Token never printed |
| Oracle changes | `... oracle_cli cmd "/time set day"`, `... oracle_cli call OP '{json}' --mutate` (`--input` for `input.*`) | Refused while the operator pause is on. `input.release_all` / `input.disengage` always allowed. `--operator-log ../live/operator_log.md` logs each mutation. Quit the game with `call client.quit --mutate` |
| Is the Mac / game ready? | `python -m rsg.live.probe state\|machine\|wait-ready [--need oracle,unpaused,unlocked,memory]\|freeze-check [--cycles N]` | `machine` applies the memory / disk limits below. `freeze-check` is the pause probe for tick-freeze pauses (TRAINING); it always ends unfrozen |
| Operator pause | `python -m rsg operator status\|pause\|resume\|start\|stop` | Never resume a pause the user set |
| Game window | `python -m rsg.live.window perms\|info\|capture [--twice S]` | Read only (never activates). `info`: title, bounds, how much other windows cover it, frontmost app, screen lock. `capture`: the window's own image to `../live/checks/` (a fully covered window's image goes stale: `--twice` shows it). Re-runs itself in Terminal for Screen Recording |
| Mod frames | `python -m rsg.shell.mod_frames status\|grab\|compare\|bench` | The background-mode frame path; no permission needed |
| Run something in Terminal (TCC) | `python -m rsg.live.terminal [--timeout S] -- -m MODULE ARGS` | Jobs in `../live/jobs/`; exports only `RSG*` variables |
| Relaunch (exception only) | `python -m rsg.live.launcher status\|open\|capture [NAME]\|click X Y [--capture-after NAME]\|quit` | `open` / `click` refuse while the game runs, the screen is locked or the operator pause is on; `click` also needs the launcher frontmost and on top at the point. Never types. Stop at any login, terms, purchase or update prompt |
| Perception on saved frames | `python -m rsg.live.perc FRAME.png ... [--only f3,hud,screen]` | Offline. Full-size frames; half-size evidence frames are upscaled with a warning |
| One attempt | `python -m rsg.live.inspect latest\|summary [ATTEMPT]\|trace [ATTEMPT] [--follow]` | Calls / tokens by model, programs, fallbacks, milestones; `trace --follow` is the watcher |
| Milestone timeline | `python -m rsg.live.timeline EVIDENCE_DIR ...` | The scoreboard's shared metric |
| Scoreboard | `python -m rsg.live.scoreboard build`; `... scoreboard note ATTEMPT_ID --cause T --fix T [--invalid REASON]` | Rewrites only the marked block of `night/SCOREBOARD.md`; hand-written sections stay. Invalid / infra attempts are listed but not counted |
| Videos | `python -m rsg.live.video timelapse\|prune` | Frames pruned after 3 days |
| Instances | `python -m rsg instances status\|measure\|guard\|estimate\|set-profile` | Per instance: profile, render distance, max fps, java pid, RSS, heap flag, fps; `measure` adds the physical footprint (`footprint -p`) and appends to `night/instances_measure.jsonl`; `guard` exits 4 below the memory limits |
| Parallel A/B | `python -m rsg segment ab SEGMENT --arms commander,direct --instances 1,2 --n 4 [--dry-run]` | One arm per instance, concurrently, instances swapped between rounds; record in `attempts/ab/` |
| Make an instance | `.venv/bin/python scripts/make_instance.py --n 2 --profile practice_lean` | Reads instance 1 only; writes `live/INSTANCE2_SETUP.md` (launcher steps for the user) |
| Fresh world with a village at spawn | `live/overnight/find_village_world.sh <instance> <name prefix> [tries] [template]`, then `next_run.sh <instance> <world> <segment> <arm>` | The user 2026-10-23: start a fresh run only when the model sees a village from spawn (beds, bread). Each try (~1 min on the cloud machine): a new random-seed world (`scripts/new_world.py`), the game relaunched on it, `scripts/spawn_village_check.py` (4 level views with the world frozen, one Claude call, exit 0 village / 3 none / 2 failed). A world without a village is quit and deleted; views and answers in `../live/screens/` |
| Spawn anchors | `python -m rsg.live.anchors list\|audit\|locate\|survey\|scan\|verify\|prepare\|goldens --instance N` | S1 / S1b / the chop smoke start at the audited `s1_clean` anchors (variant = anchor index), restored from per-instance golden snapshots; `--anchor-set s1_stress\|none` on run / ab. `audit --offline` reads region files only (safe on an idle instance). docs/ANCHORS.md |
| Motor smoke | `python -m rsg.live.motor_smoke run scan\|leaves\|descent\|walk\|snow --instance N [--variant K] [--operator-log FILE]`; `... plan walk\|descent --instance N` (offline) | One measured check per motor complaint on audited anchors (DECISIONS 19:25 [restart]); summary in `<attempt>/smoke.json` and `night/restart_smoke.jsonl`; refuses when no world is loaded |
| Incident fixtures (F1) | `python -m rsg.live.incident events\|from-attempt\|show\|compile-sim\|compile-practice\|run-sim\|report` (alias `rsg.live.fixture`) | Offline only: a saved attempt moment -> `rsg/live/data/incidents/<id>.yaml`; sim verdicts `passed / failed / unexercised / unclaimed / false_claim` (oracle goal AND the agent's own completion), plan declared before results, HEAD + source-tree hash per run, in `../live/checks/study_early/incidents/`; `compile-practice` writes override JSON + validated commands, sends nothing. docs/INCIDENTS.md |

Every attempt row in `results.json` now carries `flags` (the Commander A/B flags and the sentinel that
were on), next to `mode`, `input_path` and `capture_path`.

## Test sites

- **Fresh-spawn segments start at spawn anchors** (`docs/ANCHORS.md`), never at a raw `spawn.structureless`
  variant. v0 is world spawn, on the `portal.lava_pool_cast` lava pool; v1 is a snowy peak; v2 and v4 carry
  earlier attempts' crafting tables.
- **Terrain-changing scenarios stay near world spawn** (portal casts, the nether-arrival portal, death bed,
  shelters), at least 1000 blocks from every clean anchor. Do not add a clean anchor or a terrain-changing
  site without the distance test in `tests/live/test_anchors.py`.

## Driving the game

- **One live driver at a time.** Only the agent named as the live driver sends game input.
- **Background mode only** while the user may be at the Mac: input through the practice mod
  (`input_path` `mod`), frames from the mod (`capture_path` `mod`). Never OS keyboard or mouse
  events, never raise or activate windows, never full-screen or screen-region captures.
- **Relaunch exception:** if the game has exited and the screen is unlocked, the launcher may be
  driven to click Play on "RSG Practice (Fabric)" (focus-verified, launcher window only). The mod's
  `autoload_world` opens "New World". If the screen is locked, log it and work offline.
- **Quitting the game:** use the oracle op `client.quit` (clean exit). A SIGTERM makes the launcher
  show a "crashed, exit code 143" screen.
- **Operator pause:** never override a pause the user set (hotkey, or the mod's pause when they
  click into the game window). Wait and log it. The daemon runs from `scripts/operator_daemon.command`.
- **Practice runs** use RunMode TRAINING with tick-freeze think pauses. Record mode, input path,
  capture path and the feature flags in every result row.
- **The oracle** scores attempts and sets up scenarios. It never feeds the agent's world model.

## Two practice instances

- **Selection:** `--instance N` / `--game-dir PATH` / `RSG_PRACTICE_GAME_DIR` (`rsg.practice.instances`). Instance 1 is
  `minecraft-rsg-practice` (oracle 47615 / frames 47616), instance N is `minecraft-rsg-practice-N` (47615 + 10 (N - 1) / + 1).
  Ports, token and settings profile are read from that game directory. Evidence goes to `attempts/i<N>/`; all rows go to `attempts/results.json`.
- **Background only:** `rsg.live run --instance N` needs `--background`. The OS window is not looked up (frame size from the mod),
  so either window may sit on any desktop, as long as the mod's fps stays at 20 or above (App Nap; check `rsg instances status`).
  A run WITHOUT `--instance` still looks its window up by title on the current desktop: keep instance N's window off
  instance 1's desktop, or every new legacy attempt is refused (`AmbiguousWindow`). Never OS input with two instances.
- **One pause for all:** the operator pause (hotkey, `rsg operator pause`, a click into either game window) stops every instance.
  Heartbeats are per instance (`~/.rsg/agent_session.i<N>.json`).
- **Same profile in an A/B:** both instances run `practice_lean` or both run `practice`. Switch an instance only while its game is
  closed (`rsg instances set-profile`), at a natural restart, and note the time on the scoreboard.
- **Memory guard:** do not start or drive a second instance, and do not begin an A/B round, unless `memory_pressure` free is at least
  20 % and swap free is at least 1.5 GB (`rsg instances guard`). The runner and `rsg.live run --instance N` check this themselves.
- **Starting instance 2** is the user's click in the launcher (`live/INSTANCE2_SETUP.md`). Never edit `launcher_profiles.json`
  while the launcher runs. Quit instance 2 with `oracle_cli --instance 2 call client.quit '{}' --mutate`.

## Machine limits

- **The Mac is the user's laptop:** no game, torch model, bench or data collection runs on it while the user works (the user 2026-10-23: "i need my laptop to not lag"). Those run on the cloud machine; the Mac keeps the Claude bridge.
- **Memory:** check `memory_pressure | tail -1` and `sysctl vm.swapusage` before loading torch
  models. Load one model per process, and skip if free memory is under 25% or swap free is under 2 GB.
  No torch training while the game runs unless that holds.
- **Tests:** no broad test runs during live trials. Run targeted files with timeouts. Never leave
  pytest running in the background. Run `./gradlew --stop` after any Gradle build.
- **Disk:** video recording skips below 5 GB free. Old attempts' raw frames are pruned after 3 days
  (`python -m rsg.live.video prune`).
- **Sleep:** keep the Mac from idle sleep during long runs (`caffeinate -i`). On 2026-10-07 a
  hibernation failure caused a kernel panic and reboot.

## Privacy and secrets

- **Captures:** only the game's own pixels (mod frames or the game window's image).
- **Secrets:** never print or store the game's command line, which contains an access token.
- **Accounts:** never type credentials or accept prompts.

## Changing the system

- **One architecture** (`docs/ARCHITECTURE.md`): new behaviour goes behind a flag, off by default,
  and is adopted only after a measured A/B on the live stage scoreboard.
- **Records:** decisions with evidence go in `docs/DECISIONS.md`; knowingly added debt goes in
  `docs/DEBT.md`.
- **Fixes:** every fix is made at the root cause in the right layer and comes with a regression
  test. Do not commit unless the user asks.
- **Physical failures first become incident fixtures** (docs/INCIDENTS.md): a live failure of movement, gathering or
  hazard handling gets a fixture (`python -m rsg.live.incident from-attempt ...`, reviewed, `draft: false`) before
  its fix, and the fix is judged by that fixture's verdicts (`passed` needs the oracle's goal and the agent's own
  completion; `unexercised` is not a pass; failures are findings, never retried to green).

## Flags and defaults

One place: docs/ARCHITECTURE.md section 0.3 (what is on by default, every flag's switch and status, where each kind of
switch lives) and 0.2 (the policies; `--arbiter commander` is the CLI default since 2026-10-08). The top-level model is
Opus 5.5 (DECISIONS 22:35 [models]); pass `--arbiter` and any `--commander-config` explicitly in every live attempt.
Early-game study flags (all OFF; R1-R6 + `incident_capture`): the recommended live A/B arms are in
docs/research/STUDY_EARLY_GAME_REPORT.md (control `{}` vs `progress_stop` + `collect_loop` + `pending_drops` +
`layered_stuck`, guarded control, `incident_capture` on in both arms; not `resumable_skills`, not in advisory).
