# The hybrid per-step policy ("direct" mode of the Commander)

Status: built offline 2026-10-07 (`rsg/commander/direct*.py`); not yet run live. OFF unless chosen:
`--arbiter direct`, or `granularity: step` in the Commander config. Decision record: docs/DECISIONS.md
("[direct] Hybrid per-step policy").

## What it is

A **mode of the Commander**, not a new system. The Commander asks the model for a 1-5 step program per call.
Direct mode asks it **before every move**. Each call sees:

* the current frame at 1280 px, with the code-drawn grid (cells a1-h4) and marks A-H;
* the Commander's packet: F3, vitals, inventory with the segment exit gate, surroundings with the offered
  skills, memory (objective stack and landmarks), and MAP when spatial memory is on;
* a `DIRECT` block: who decides and why, how many decisions have passed since the last objective
  progress, the model's own **notes** scratchpad (it rewrites the notes), and the last 8 actions with
  their **observed effects** (moved, facing, targeted block, inventory delta, health, dimension, IGT).

The model answers 1-3 actions. Each action is one of two kinds:

| kind | actions | how it runs |
|---|---|---|
| primitive (exact; the world runs only for its ticks) | `look(dyaw,dpitch)`, `look_at(px:U/V \| mark:C \| cell:e2 \| bearing:YAW)`, `move(keys, ticks)` (forward/back/left/right/jump/sneak/sprint), `attack(ticks)`, `mine_target` (break the F3-targeted block via `motor.break_block`), `use(ticks)` (`motor.use_item`), `hotbar(1-9)`, `inventory(open/close)`, `click_slot(slot, button, shift)`, `drop`, `wait_ticks`, `craft_item(item, n)` (`motor.craft`, recipe book) | consecutive primitives make one `direct.prims` skill call (`rsg/commander/direct_skill.py`) |
| skill action | any Commander DSL op: `gather`, `craft`, `goto`, `approach`, `mine_down`, `find_lava`, `build_portal`, `light_portal`, `enter_portal`, `find_structure`, `barter`, `blaze_rods`, `shelter`, ... `use_skill` | compiled by the Commander's `StepCompiler`, with the same budgets, default guards, postconditions (verified from perception), feasibility pass and failure index |

**Models.** Sonnet 5.5 (role `commander`, effort low) makes every routine decision. Opus 5.5 (role
`escalation`) decides in these cases:

* the start of the attempt, a death, a respawn or a phase change;
* after damage, or on a change of dimension;
* when 8 decisions pass with no milestone and no inventory change ("stuck"). The detailed MAP is
  requested when spatial memory is on;
* every 15 decisions at the latest, as a reflection that rewrites the notes;
* when the previous answer set `escalate`;
* when a Sonnet answer contains a risky skill action. The same packet is re-asked to Opus, which
  confirms the action or chooses another. If Opus cannot sign it off (no budget left, a provider error
  or an invalid answer), the risky action and everything after it are **cut, never run unreviewed**.
  The next decision gets a `risky_unsigned` trigger;
* when 3 decisions in a row changed nothing (`loop_decisions`), and on the Commander's
  `no_progress_global` and `loop_detected` triggers.

**Circuit breakers.** No loop can spend model calls for a whole attempt:

* After 6 decisions in a row that changed nothing (2x `loop_decisions`), the coded scheduler takes
  `coded_takeover_decisions` decisions.
* The Commander's IGT no-progress watchdog applies unchanged: each decision counts as a program. It
  fires after 120 s IGT without progress, and the second firing hands control to the coded
  scheduler.
* A skill action that fails 3 times in the failure index hands control to the coded scheduler, as in
  the Commander.

**Hard gates in code.** These apply only where they cannot be wrong:

* A `move` is refused before the keys go down if its corridor holds **visible, located** lava, or a
  **known** drop deeper than 3 blocks (or the void). The check repeats every 5 ticks. The corridor
  covers the next chunk at the fastest speed the held keys allow (7.2 b/s when sprint-jumping), plus
  a 1.5-block stop margin.
* Any loss of health, against the previous reading, releases every key and ends the call
  (`direct.damaged`). It is checked between chunks and after every primitive. The next decision goes
  to Opus, and so does the next decision after a skill action that lost health.
* `drop` is refused while the held item is irreplaceable, or while the held slot is unread
  (`direct.held_unknown`).
* Timed primitives (`move`, `attack`, `wait_ticks`) count the game clock's ticks. The outcome names
  the ticks actually held.
* Unknown or unverified columns never block a move. That over-caution is what kept walk_to sneaking
  at 1.3 b/s.

`mine_target`, `use` and `craft_item` reuse the verified motor primitives with their own safety rules
(never dig underfoot or overhead, lava checks, no pearl, bed or lava bucket use). The supervisor's
alarms, reflexes, invariants and gates, plus the coded safety screen in `CommanderArbiter`, apply
unchanged.

## What is reused (no duplicated plumbing)

`DirectPlanner(CommanderPlanner)` inherits most of its machinery:

* the think pause (tick freeze in TRAINING, Esc / F3+Esc in the ruleset) and the pause-health check;
* the packet builder and its trust tags, `CommanderMemory` with landmarks and the failure index, and
  the spatial hook;
* `RoleClients`, `ModelCaller` (meter, usage latch, `ModelCallRecord`, and the replay set at
  `commander/calls/NNN`), and `commander.jsonl`, to which this mode adds `direct_decision` and
  `direct_action` rows;
* decisions.md lines (`DECIDE`, `STEP`, `ACT`);
* coded fallback and backoff, and `infra:*` outcomes;
* supervisor events and the directive submission. `CommanderArbiter` is used as is.

Direct mode overrides only the decision loop: `process_due`, `want` and `on_outcome`. It shares the
Commander's helpers for:

* the before-cycle preamble (`_cycle_view`);
* the coded tier (`_coded_tier`);
* the invalid-answer fallback (`_invalid_answer`);
* the progress mark (`_progress_mark`, to which it adds the whole inventory). The changes
outside `rsg/commander` are one line each:

* the `--arbiter` choice in `rsg/live/__main__.py`;
* the commander checks in `rsg/live/agent.py` and `rsg/live/director.py`, which become
  `in ("commander", "direct")`.

**Budgets** are per attempt, because the world is frozen while the model thinks and IGT says nothing
about how many calls an attempt needs:

* `direct.calls_per_attempt`: commander 800, escalation 120;
* `direct.usd_per_attempt`: 60 shadow $.

Glances are off, because the policy itself looks at every frame.

## How to run

```
# offline
.venv/bin/python -m pytest tests/commander/test_direct.py -q          # 27 tests, ~20 s
# real calls on saved frames, no game (scratchpad driver over rsg.commander.direct_replay.replay_direct)
PYTHONPATH=. .venv/bin/python <scratchpad>/direct/run_direct_eval.py OUT [--failed-gather --only 0,2,4]
# LIVE (only when the live driver hands over the game)
RSG__PATHS__CLIENT_JAR_PATH=".../1.16.1.jar" .venv/bin/python -m rsg.live run S1_wood_to_stone \
    --arbiter direct --mode training --background --variant 1
#   overrides: --commander-config '{"direct": {"opus_every_steps": 10, "stuck_steps": 6}}'
```

## Measured offline (2026-10-07)

These numbers come from 15 real calls on the Max login through claude_code ($0 billed). The inputs
were 12 saved frames from S1, T1 and W1: the Commander eval's points, none under
`quarantine_private`.

* **First decisions.** All 12 answers were schema-valid and all 12 compiled with the feasibility
  pass.
  * Sonnet latency: p50 3.4 s, range 3.0-6.4 s, 260-330 output tokens, about $0.018 shadow per call.
  * Opus latency: 5.0-8.9 s, 390-760 output tokens, $0.05-0.08 shadow per call.
  * Sonnet usually chose the skill action (`gather` or `craft`).
  * Opus on the underwater frame chose `move forward+jump` to leave the water, then `craft`.
* **After two simulated `gather -> no_source` failures** (3 calls, all valid, 3.5-4.0 s), the policy
  dropped to primitives:
  * `look_at cell:g3` plus `move forward` toward an oak trunk at g2-g3 (checked on the frame);
  * `look_at cell:b3` toward a birch trunk on the left;
  * `mine_target expect=#logs` with a spruce log targeted at reach.

**Cost per game minute.** It is recorded in `summary.json` under `commander.direct.cost`: `usd_per_igt_min`,
`decisions_per_igt_min` and `think_wall_s_per_igt_min`. The offline estimate was about $0.4-1.0 shadow
and 1.5-3 wall minutes per IGT minute, before Opus calls.

**Review 2026-10-07 02:30.** These defects were found and fixed before the first live run (DECISIONS
"[direct] Adversarial review"):

* pitched-camera `look_at` aimed up to 9 degrees off;
* tick overrun;
* regenerated health hid damage;
* unsigned risky actions ran anyway;
* unbounded loops;
* duplicated preamble code.

**How it will be judged:** see the DECISIONS entry. In short, it is compared with the Commander and
the coded arm on the stage scoreboard, using the same segments and variants.
