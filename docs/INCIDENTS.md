# Incident fixtures (F1)

Every live failure becomes a reproducible fixture before it is fixed, and the fixture is judged from outside the
agent (docs/STUDY_EARLY_GAME.md section 9; the Mine AI MCP study, docs/research/MINE_AI_MCP.md). The tools are
offline: they read saved evidence and run the simulator. They never contact the game, the oracle or the mod.

## The workflow

1. **Pick the moment.** `python -m rsg.live.incident events ATTEMPT_DIR` lists the failure-class events of a saved
   attempt: failed or partial skills, skills cut by a guard or a budget, alarms, stalls, loops, deaths, and failed
   receipts (R1). Preemption by an alarm is not counted as the skill's failure.
2. **Draft the fixture.** `python -m rsg.live.incident from-attempt ATTEMPT_DIR [--event N | --at IGT_S | --wall S]
   --id ID --out rsg/live/data/incidents/ID.yaml` writes a draft (`draft: true`):
   * the start state is the oracle sample at the start of the failing skill: position, facing, health, food;
   * the inventory is filled slot by slot. Counts come from the oracle. Slots come from the agent's HUD where it saw an
     item in one slot, otherwise they are assigned. Slots and durability come from the incident capture when the
     attempt made one;
   * the day time is estimated from the setup's `/time set` plus the IGT ticks since then;
   * the site is the scenario and variant, or the anchor;
   * the terrain is the incident capture, else the anchor golden ("terrain as at attempt start"), else none;
   * the task is the failing skill with its params and budget;
   * default goal and guards are filled in by task.
3. **Review it.** Declare the `hazard`: the predicates of which at least one must become true for a trial to count.
   A hazard that already holds in the start state is refused at load unless `hazard_at_start: true` says the start IS
   the hazard (a ledge lip arranged by the start); `judge` also ignores a hazard true only at the start. List in
   `hazard_blocks` the blocks the hazard depends on: a trial whose world substituted one (the sim renders no rose bush)
   is `unexercised`. The goal needs at least one `goal.oracle` predicate (the agent's claim alone never passes).
   Check the goal and guards and the `plan` (`n`, `pass_min`). Fill `fidelity` and `needs_live` honestly, then set
   `draft: false`. `run-sim` refuses drafts.
4. **Run it.** `python -m rsg.live.incident run-sim ID [--n N] [--flags '{"collect_loop": true}'] [--arm NAME]` first
   declares the run's plan in `plans.jsonl`: n, pass_min, seeds, the fixture's sha, the arm, the flags, and the source
   identity (git HEAD, the dirty files with their hashes, one hash over `rsg/` and the fact data). It then runs one
   trial per seed on SimBody (`inventory_mode="observed"`) and appends each verdict to `results.jsonl` under
   `../live/checks/study_early/incidents/ID/`. A result for an undeclared run, for another fixture sha, or beyond the
   declared n is refused. Nothing is retried.
5. **Read the report.** `python -m rsg.live.incident report ID` lists every run with its source identity and its
   verdict counts. A later pass never erases an earlier failure.
6. **Prepare a live run** (later, when the games are back and the user allows it):
   `python -m rsg.live.incident compile-practice ID --out DIR` writes three things:
   * a `static` scenario override (dimension, day time, health, food, saturation, death fail, time limit);
   * a kit override: the inventory slot by slot, with `{Damage:N}` where durability is known;
   * `commands.txt`, the `world.command` lines: scenario start, `/fill` (tiled to 32768 blocks), `/setblock`, and
     `/tp @p` with the facing.

   Every token is validated, and every line needs no channel beyond `COMMANDS`. Copy `scenarios/` and `kits/` into
   `<gamedir>/config/rsg-practice/` before the game starts (they are read at mod init). This tool sends nothing.

`python -m rsg.live.fixture ...` is the same tool.

## Verdicts (`rsg/live/verdict.py`, pure)

| Oracle goal (and guards) | Agent completion | Hazard happened | Verdict |
|---|---|---|---|
| any | any | no | `unexercised`: not a pass and not a failure; reported apart |
| yes | claimed | yes | `passed` |
| yes | not claimed | yes | `unclaimed` (a failure) |
| no | claimed | yes | `false_claim` (a failure, flagged) |
| no | not claimed | yes | `failed` |

* **Oracle.** The judge-only truth: the simulator's world (positions every tick, inventory every second, the blocks
  the player broke) or a live `oracle.jsonl`.
* **Completion.** What the agent claims: the receipt as JSON (R1, `{"kind": "receipt", "v": 1}` rows), or the skill
  outcome mapped to `succeeded` / `partial` / `failed` / `cancelled` / `unverified` with a code from its reason.
* **Unknown predicates.** A predicate the trace cannot decide (a live trace has no broken-block list) never passes.
* **Qualifying.** A fixture qualifies when `passed >= pass_min` out of its declared `n` trials.
* **Predicate kinds.** `inventory_min`, `inventory_gain_min`, `broke` (ids, `dy_min` / `dy_max` relative to the
  start feet), `fell`, `health_min`, `health_lost_max`, `alive`, `y_at_most` (`y` or `dy`), `moved_min`, `within`
  (`pos` is a block relative to the origin; the centre is the block centre), `gain_within_broken`, and `max_ticks`.

## The live capture (`commander.incident_capture`, OFF)

With the flag on, the director acts once per attempt, at the first failure-class event (a bus event, or a death the
oracle saw). It reads `state.blocks` round the player: horizontal radius 8, dy -8..+8. It appends that read, together
with the oracle's full player state (slots and durability), to `<attempt>/incident_blocks.jsonl`. This is
privileged, judge-only evidence like `oracle.jsonl`: it never appears in a WorldView, the packet, a skill context or
a prompt. With the flag off, no block read is made.

## The library (`rsg/live/data/incidents/`)

These are the four failures the user saw on 2026-10-07. They were built by `../live/checks/study_early/seed_fixtures.py`
from the saved attempts. The start states are recorded. The terrain is a **synthetic stand-in**, because the v1 snowy
peak was never captured and no golden exists for it. Every one needs a live capture before it is faithful.

| Fixture | From | Task | Flags-off sim smoke (n = 2, 2026-10-08) | What still needs a live run |
|---|---|---|---|---|
| `leaf_blocked_tree_loop` | 162022-commander, event 28 (gather 5 logs timed out, 16:35) | `overworld.gather` oak 5, 1200 ticks | `failed` 2/2: leaves broken, < 5 logs | terrain; the live start was in water |
| `snowy_peak_descent_falls` | 155613-direct, event 2 (walk ended `motor.fell`); same site as 162022 | `overworld.walk_to` the recorded target | `failed` 2/2: the walk refused at the 8-deep ravine (`motor.drop_ahead`, 6 ticks) instead of taking the stairs | terrain; snow layers are not modelled |
| `crouch_noop_loop` | 155613-direct, decision #12 (sneak forward, "did not move") | `direct.prims` the recorded sneak move | `false_claim` 2/2: `succeeded` while the player stayed on the ledge | terrain; the decision loop itself needs a Direct replay |
| `rose_bush_lava_false_alarm` | 162022-commander, event 21 (walk failed `motor.lava_ahead`) | `overworld.walk_to` (-622, 738) | `passed` 2/2, but **not faithful**: the sim renders no rose bush (it compiles to grass) | the pixel detector: a live run or a replay of frames 0067-0076 |

These attempts are not in the saved evidence, so they could not be seeded: the design's N4 (the gather cut 1 s
before its first log), T1 (a drop resting on a lower log), N2 / N3 (the slow acacia / stone harvest), and the v1
snowy-peak scan. Each needs a live capture.
