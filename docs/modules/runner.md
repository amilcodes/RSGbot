# M22 runner: implementation notes

Owner paths: `rsg/runner/`, `rsg/cli.py`, `rsg/__main__.py`, `tests/runner/`, `tests/integration/`, this file.
The runner imports every module, but only lazily where the module is privileged: bodies come
through `rsg.core.registry` factories, the evaluator, the practice-mod scan and the sentinel run
as child processes, and SimBody is imported only by the offline campaign. Importing `rsg.cli` or
`rsg.runner` loads no module on `AGENT_FORBIDDEN_MODULES` and no `rsg.practice` (tested in a child
interpreter), so a ruleset AGENT process can still install its import guard after the CLI started.

Tests: `.venv/bin/pytest tests/runner tests/integration -q`. The suite is 112 tests. All but
the eight campaign tests take about 60 s. The campaign tests run 20 SimBody attempts in worker
processes plus a 2-seed think-pause campaign and take about 5 minutes on 10 cores. The core
suite stays green (117 passed).

## What is here

| File | Contents |
|---|---|
| `rsg/cli.py` | The typer `app`: `run`, `doctor`, `ruleset`, `selftest`, `lessons`, `eval` and `sim-campaign`. `rsg/__main__.py` makes `python -m rsg` the same CLI. |
| `wiring.py` | `run_agent(options, settings)` covers one attempt from start to finish, with a shielded cleanup that also runs on cancellation. Also `RunOptions`, `RunResult`, `resolve_ruleset`, `check_cli_body_policy`, `check_run_options`, `exit_code_for` and the `EXIT_*` codes. |
| `stack.py` | `build_upper_stack(...)` wires everything above the body, and `UpperStack.run()` drives it. Also `StackConfig`, `IntegrationRefused` and `build_motor_policy` (Track B from config). |
| `perception.py` | `PerceptionPump`, the `WorldViewProvider` that feeds every capture into the WorldModel, and `UnavailablePerceptionWatch`. |
| `extras.py` | `ExtrasHub` and `build_skill_extras_hub` turn the skill modules' trackers into WorldView extras. |
| `executive.py` | `RunnerExecutive` (dynamic context extras, loop cool-downs keyed by validated params, the `cycle_gate` that serialises strategist think pauses with decision cycles, `halt()`) and `GoalCheckedStrategist` (INV-G on every request). |
| `registry.py` | `build_skill_registry` registers every skill module. `integration_problems` and `referenced_names` back acceptance tests 3 and 4; `GATE_TAG_EXEMPTIONS` (per-tag reasons) and `KNOWN_GATE_TAG_GAPS`. |
| `manifest.py` | `RunDirectory`, `build_manifest`, `declaration` (RULESET.md), `build_attempt_record` and `splits_from_milestones`. |
| `preflight.py` | Practice-mod scan, `RulesetSentinel` and `certify_world` (all child processes), `install_guards`, `require_game_dir` and `PracticeAnnouncementWatch`. |
| `evaluator.py` | `EvaluatorProcess` (`python -m rsg.eval during`; stderr to `<runs_dir>/<run_id>.evaluator.stderr`, `exited()`, `early_exit_error()`, `status_note()`), `during_command`, `postrun_command` and `run_postrun`. |
| `doctor.py` | `run_doctor`, `enablement_reports`, `summarise` and `DoctorReport.ruleset_blockers()`. |
| `selftest.py` | `run_selftest`: the PixelBody self-test, `@untested`. |
| `sim_campaign.py` | The offline campaign: `CampaignConfig`, `run_sim_attempt` (a raising attempt becomes a `crashed` row, `crashed_summary`), `run_campaign` (process workers), `render_report`, and `ScriptedPlannerClient`, the deterministic stand-in LLM provider. |
| `sim_drivers.py` | SimBody phase drivers, the skill-layer doubles used by the `drivers` campaign profile. Also the `NoOpAsNotNeeded` adapter for real skills. |

## Public API

```python
from rsg.runner import RunOptions, run_agent, build_upper_stack, StackConfig, build_skill_registry, integration_problems
res = await run_agent(RunOptions(tier=TimingTier.PAUSE, mode="ruleset", body="pixel"))      # rsg run
res.outcome, res.attempt, res.manifest, res.run_dir, res.postrun                             # AttemptOutcome, AttemptRecord, RunManifest, (code, verdict)
stack = build_upper_stack(settings=..., ruleset=..., clock=..., bus=..., body=..., pause=..., lock=..., knowledge=kb, latency=...,
                          registry=None, motor_policy=build_motor_policy(settings, ruleset, bus),
                          config=StackConfig(arbiter_kind=None, knowledge_mode="phase_cards", pump_mode="pull"|"push", cycle_ticks=0))
result = await stack.run(max_steps=None)                                                     # ExecutiveResult
stack.llm_usage()                                                                            # strategist rows + LLM-arbiter rows
stack.executive.think_between_cycles(reason)                                                 # the pause-tier think hook (async cm)
stack.executive.halt(reason)                                                                 # stop now, body preempted at OPERATOR
from rsg.runner.sim_campaign import CampaignConfig, run_campaign, render_report
report = await run_campaign(CampaignConfig(seeds=range(1, 11)), out_dir=Path("out"), workers=8)
```

CLI:

* `rsg run --tier pause|realtime --mode ruleset|rehearsal|offline --body pixel|state|sim|hybrid [--scenario fresh_spawn:3] [--arbiter coded|random|jev|openjev|llm] [--knowledge none|phase_cards] [--max-steps N] [--world-dir W] [--no-evaluator]`
  * A ruleset run with `--body state|sim|hybrid` is refused (exit 2) before anything else happens, as is `--no-evaluator` with a ruleset run, a body the mode does not allow (`--mode offline` with the default `pixel`, `--mode rehearsal --body sim`), an unsafe `--run-id` and an unknown `--knowledge`. None of these is a traceback.
  * The post-run verdict is printed (`post-run verdict: verified|rejected|unverifiable|...`).
  * Exit codes: 0 completed (verified, for a ruleset run), 1 ended without completion, 2 refused, 3 completed but the post-run verdict is not `verified`, 4 NOT_CONFIGURED.
* `rsg doctor [--live] [--json]` walks every `ENABLEMENT` row and then each module's own health check: `JarAssetSource`, the game directory, the PixelBody `doctor_checks`, the Anthropic, OpenAI and Claude Code availability checks, `arbiter_availability` for coded, jev, openjev and llm, `detector_health`, `VptPolicy`, `bridge_doctor`, the evaluator inputs, `audio_availability`, and the practice-mod scan in a child process. A check that raises `NotConfigured` is NOT_CONFIGURED with its `what_to_set` and config key; any other failing check is UNAVAILABLE with its error; neither ever reads as available. "Ruleset run ready" also requires the operator kill switch (`shell.kill_switch` AVAILABLE or UNTESTED), and the summary lists every blocker.
* `rsg ruleset [--tier] [--mode] [--run-id]` prints RULESET.md, including the source and config hashes.
* `rsg selftest [--calibrate-aim] [--phase] [--machine-id]` builds the PixelBody as a pause-tier ruleset run would (same V20 pause-variant decision), but installs no guards, then runs `PixelSelfTest`. The exit code uses the same gate a ruleset start uses (`selftest_problems`), the body is always stopped, and any failure is reported, not raised. Without the jar, the permissions or the window it prints NOT_CONFIGURED (exit 4).
* `rsg lessons <args>` runs `python -m rsg.knowledge.promote <args>`, a REVIEWER process.
* `rsg eval <args>` runs `python -m rsg.eval <args>`, an EVALUATOR process.
* `rsg sim-campaign --seeds N [--start-seed S] [--arms none,scripted_llm] [--skills drivers|real] [--arbiter coded|random] [--think-pauses] [--workers K] [--out DIR] [--json]` prints the completion rate, the IGT median and mean, deaths by phase, deaths recovered, and the deadlines and fallbacks fired per arm, plus a per-attempt table. With `--out` it writes `report.json`, `REPORT.md` and one `events.jsonl` per attempt.

## How one run is wired (`run_agent`)

1. **Option refusals, before anything is created.** `check_cli_body_policy` refuses a ruleset run with a non-pixel body. `resolve_ruleset` builds the AGENT ruleset: `ruleset` gives RULESET_PAUSE or RULESET_REALTIME with the IGT cap from `settings.run`, `rehearsal` gives REHEARSAL, and `offline` gives OFFLINE_SIM. Then `check_body_allowed`, then `check_run_options`: a ruleset run always installs the process guards (`install_guards=False` is for in-process tests of offline runs) and always runs the evaluator (`--no-evaluator` is for rehearsal and offline runs). Each raises `RulesetViolation`; the CLI turns it into exit 2.
2. **Run directory and bus.** The run directory is `<runs_dir>/<run_id>/`. The bus gets a `JsonlSink` for `events.jsonl` and a memory sink that collects `NotConfiguredEncountered`.
3. **Ruleset preflight** (ruleset runs only):
   * `paths.minecraft_dir` is required; without it the run ends `NotConfigured("guards.game_dir")`.
   * The practice-mod scan runs in a child process.
   * The sentinel lock is created by a child process. A child that fails, hangs or cannot be spawned refuses the start.
4. **Guards.** `install_ruleset` and then `install_process_guards`. The forbidden roots are `paths.forbidden_runtime_roots()` (the game directory, `extra_forbidden_dirs` and the evaluator sink). The client jar is allow-listed.
5. **Knowledge, Track B, skills.** `KnowledgeBase.load(settings, ruleset=)` loads the facts, the phase table, the strict-lint cards, the goal graph, the foods and the retriever. Lessons are read only with `LESSONS_READ`. In the realtime tier `build_motor_policy` builds `VptPolicy` from `models.policy_weights_path`; unset, missing or unloadable weights publish `NotConfiguredEncountered("motor.policy")` and the run continues without `motor.policy_run` (the load itself is `@untested`). The skill registry and its integration report are built here, once.
6. **Evaluator** (ruleset runs). `python -m rsg.eval during ...` is spawned. Its stop file is `<runs_dir>/<run_id>.evaluator.stop` and its stderr goes to `<runs_dir>/<run_id>.evaluator.stderr`, both outside the run directory the evaluator may not read (a file, not a pipe, so an hour-long child can never block on a full pipe). A spawn failure refuses the start; so does a child that has exited after `EVALUATOR_GRACE_S` (0.5 s) or before the stack starts (`NotConfigured("eval.during")` when its stderr says NotConfigured, otherwise `RulesetViolation`).
7. **Manifest.** **The manifest and RULESET.md are written before the first tick.** The manifest carries the ruleset and its hash, the config hash, the source hash, the model ids (with `motor_policy` when built), the installed guards and notes: the evaluator status, the gate tags no registered skill declares, and the known cross-module tag gaps (`sprint`).
8. **Body.** It comes through `body_factory`.
   * Pixel: `build_pixel_body(..., facts=, latency=)`.
   * Sim: `build_sim_body(..., scenario=)`, then `align_clock`.
   * State and hybrid: the capability tokens plus a `BridgeTickSource`. Core has no late tick-source binding, so the runner sets `clock._tick_source` (see core request 5).
   * Then `body.start()` and `clock.start()`.
9. **Pause controller and self-tests.** `PauseController` gets the preferred variant from `settings.run`; V20's effective status decides F3+Esc. A pause-tier ruleset run refuses to start unless `pause.self_test()` passes. A pixel ruleset run additionally requires `PixelSelfTest(...).run("world")` and `require_selftest_pass`.
10. **Body lock.** `BodyLock(body)`, then `body.bind_lock(lock)` when the body has it (the PixelBody kill switch). `OperatorKill` and the practice-mod announcement call `RunnerExecutive.halt`: the supervisor's terminal is set, the executive stops, the body is preempted at OPERATOR priority (keys released, the running skill's lease revoked) and any lease taken afterwards is revoked before the skill can press anything. The practice case is recorded as `ruleset violation: practice mod present (...)`.
11. **Upper stack** (`build_upper_stack`):
    * The skill registry, checked by `integration_problems`. A problem refuses the start (`IntegrationRefused`).
    * `Supervisor` with the phase table, the card routes, `skill_names` and `request_replan`, which goes to the strategist scheduler. The supervisor's callback passes a plain reason string; the runner wraps it in a `TriggerNote` (a bare string made every strategist call with a pending note fail context assembly).
    * `WorldModel`, with the jar's language table when the jar is configured, bound through `supervisor.bind_world_model`.
    * `ExtrasHub` and `PerceptionPump`.
    * `GameClock.on_slept` wired to `survival.bed_clicked(slept=True)`.
    * `GateRegistry` (risk policy taken from the supervisor) and `GatedOptionGenerator` with a `StaticPhaseGuide` built from the cards.
    * The configured arbiter, falling back to the coded scheduler on NotConfigured, with the coded scheduler also as the executive's fallback. An LLM arbiter gets its own `UsageMeter`; `UpperStack.llm_usage()` returns the strategist's rows and then the arbiter's, so the attempt record carries both.
    * The strategist (`build_strategist`, `UnavailableStrategist` without a key) wrapped in `GoalCheckedStrategist`, and `build_strategist_loop`:
      * `StrategistState` comes from `supervisor.strategist_state(view)`.
      * The digest is `wm.digest`.
      * Directives go to `supervisor.directives.submit`.
      * The pause-tier think hook is `RunnerExecutive.think_between_cycles(THINK_STRATEGIST)`, never a raw `pause.think`: it takes the executive's `cycle_gate`, which every decision cycle (view, supervisor tick, decide, execute) holds, so the world is frozen only between cycles, never under a running skill, and `Executive._ensure_running` cannot resume the world while the strategist still reasons about it frozen.
    * `RunnerExecutive`, with `on_outcome=wm.ingest_outcome` and context extras holding one `EndgameMemory` per run, the latency monitor and the language table.
12. **Termination, always.** Everything below runs in a cleanup shielded from a second cancellation (`_shielded`), also when the run task is cancelled (Ctrl-C under `asyncio.run`), after which the cancellation is re-raised:
    * The halt preemption (if any) finishes, then **the body is stopped first** (every key and button released).
    * `RunEnded` is published.
    * The evaluator is stopped (stop file, off the event loop) and the sentinel removed by a child process, because the agent's filesystem guard forbids the game directory. A sentinel that could not be removed is named in the attempt notes.
    * `attempt.json` is written. It carries the IGT (exact or estimated), the pause accounting with the retime, deaths from `supervisor.death_records()`, splits from the MilestoneLedger, LLM usage (strategist and arbiter), the NotConfigured components, the wall time and notes (the detail and any evaluator problem: start failure, non-zero exit, stderr tail).
    * `python -m rsg.eval postrun ... --config-hash --declaration RULESET.md` runs (off the event loop; skipped after an interruption). Its exit code becomes the verdict in `RunResult.postrun`; a COMPLETED ruleset run that is not verified exits 3.

Outcomes:

* NotConfigured anywhere ends the run NOT_CONFIGURED and names the components.
* A refused start (RulesetViolation, a practice-mod finding, a failed self-test, a missing or dead evaluator, or the integration checks) is recorded as ABORTED_OPERATOR with `start refused: ...` in the detail, exit 2. It never counts as an attempt result, and core has no dedicated value for it (core request 4).
* A `RulesetViolation` raised after the first decision cycle (a guard tripping during play) is not a refused start: ABORTED_OPERATOR with `ruleset violation during the run: ...`, exit 1 (core request 4 asks for a RULESET_VIOLATION value).
* A cancellation is ABORTED_OPERATOR `cancelled (...)`; the cleanup ran and the cancellation propagates.
* A crash is recorded as CRASHED.
* A `--max-steps` stop without a terminal status is ABORTED_OPERATOR with the step count in the detail.

### Perception pump

The WorldModel is the single writer of views but never captures. The pump replaces the raw body's
`capture` with a tap, because core has no observation listener (core request 2). The tap merges the
skill trackers' extras into the observation and calls `WorldModel.update`, so the WorldModel sees
every capture, including the ones motor primitives take directly. A death frame or a portal transit
a skill saw is therefore never missed.

* **Pull mode** (SimBody): `next_view` captures once.
  * `cycle_ticks` (5 for SimBody) runs the world that many ticks per decision cycle, but only while no lease is held. This models the wall time a real client keeps running while the coded scheduler decides; the coded scheduler takes no think pause.
  * Without it a stepped simulator freezes IGT between zero-tick calls. IGT-based cool-downs, the 1 Hz supervisor tick and the anti-stall clock then never advance. That was observed as an endless `survival.eat` loop at one tick.
* **Push mode** (pixel, state): a background task captures at 20 Hz.
* `UnavailablePerceptionWatch`: when 20 consecutive captures have every channel UNAVAILABLE, the body is unconfigured. The watch publishes `NotConfiguredEncountered("perception")` and the supervisor ends the run NOT_CONFIGURED.
  * This is needed because the skills turn UNAVAILABLE readings into FAILED `*.perception_unknown` before acting. The executive's own NOT_CONFIGURED rule counts only UNAVAILABLE outcomes, so a body without its jar, weights or permissions would otherwise idle into a stall.

### Skill extras (`ExtrasHub`)

These trackers are attached to the bus, and their readings are merged into the next observation's
`extras`:

| Tracker | Extras |
|---|---|
| `ShelterTracker` | `survival.enclosure` |
| `PillarTracker` | `survival.pillar` |
| `FrameCellTracker` | `portal.frame_cell` |
| `NetherSignals` | the four `nether.*` keys |
| `EndgameSignals` | eight `endgame.*` keys |
| `DragonTracker.from_facts` | `endgame.dragon` |

The readings arrive one capture late, and each keeps the stamp it was computed with. This stands in
for the requested core `ExtrasProvider` hook (core request 1). The campaign proves the path works
end to end:

* `gate.portal.water_before_lava` opens once `FrameCellChecked` is published.
* `gate.dragon.perched_only` opens on the tracker's perched dragon plus a counted zero crystals.
* INV-B fires when frames are visible.
* `nether.quadrants_exhausted` fires from `SearchProgress`.
* `end.buried` fires from `ArrivalClassified`.

## Acceptance tests (docs/MODULES.md M22)

| # | Requirement | Test |
|---|---|---|
| 1 | Every external dependency unconfigured gives NOT_CONFIGURED, zero milestones and `NotConfiguredEncountered` | `tests/integration/test_not_configured.py`, three depths: `rsg run` with nothing configured (no guards possible), `rsg run` with only the game directory (scan, sentinel, guards, manifest and evaluator child all run, then the PixelBody cannot be built), and the full upper stack in-process over a body whose every channel and input raise NotConfigured, with the Anthropic strategist and Jev selected but unconfigured. |
| 2 | SimBody end-to-end smoke run of a short scenario | `tests/integration/test_sim_smoke.py` (`run_agent`, offline, `fresh_spawn:3`, 25 steps, real skills: artefacts, event log, WorldModel fed, no truth on the bus) and the full campaign below. |
| 3 | Every skill, reflex and route name in `rsg/core/data` resolves | `tests/runner/test_registry_names.py`: phase-table fallback skills and route switches, invariant actions, gate exceptions, alarm reflexes, card skills and route ids. A missing module is reported precisely. |
| 4 | Every gate tag in `gates.yaml` is declared by some skill | Same file. The pause-tier registry (no policy skill, so the ActionShield is no argument) declares every catalog tag except those in `GATE_TAG_EXEMPTIONS`, an explicit per-tag table naming where scripted code refuses the behaviour (a motor primitive such as `refuse_unsafe_break`, or a skill's own guard such as the combat swing guards) or that only the policy skill could produce it, plus the pinned known gap `sprint` (`KNOWN_GATE_TAG_GAPS`: `survival.threat_response` sprints without declaring it; reported in the manifest notes). Any other undeclared tag is an integration problem that refuses the start (tested with a motor-only registry). With `motor.policy_run` registered, every catalog tag is declared except the shield's. |
| 5 | `--body state` with a ruleset run is refused | `tests/runner/test_cli.py` (CLI, exit 2) and `tests/integration/test_guards_and_factories.py` (`run_agent`). |
| 6 | Each registry factory imports in its allowed mode and is refused by the guard in a ruleset child | `test_guards_and_factories.py`: every body factory loads in its allowed mode. In a guarded ruleset child, state, sim and hybrid are refused by both `check_body_allowed` and the import guard; pixel, arbiter and strategist load; `rsg.eval`, `rsg.validation`, `rsg.training` and `rsg.practice` are refused; the game directory is unreadable. |
| 7 | Manifest contains the ruleset hash and the source and config hashes | `tests/runner/test_manifest.py` and the child-process run in `test_not_configured.py`. |

## The offline campaign (`rsg sim-campaign`)

Each attempt runs exactly what `run_agent` builds over a fresh `fresh_spawn:<seed>` SimBody world in
OFFLINE_SIM, from spawn to a terminal status. That is the WorldModel through the pump, the
supervisor, the gates and option generator, the coded scheduler (or the seeded random arbiter), the
executive and every registered skill. Hostile spawning is off (`natural_spawning=False`), so deaths
come from the drill and from the simulated dragon, not from chance.

**Strategist arms.** `none` is knowledge-ablation "none": no strategist, the supervisor alone.
`scripted_llm` runs the real strategist machinery (context assembler, parser, scheduler with a 10 s
period, directive gate, INV-G) over `ScriptedPlannerClient`, a deterministic provider that:

* answers the current phase as the stage;
* adds the next milestone as a priority-8 milestone objective, which the coded scheduler resolves to the offered skill that credits it;
* prefers the first offered progression skill.

`think_in_pause_tier` is off by default in the campaign (`CampaignConfig.think_in_pause_tier`, `--think-pauses`), so the recorded results stay comparable; see "Think pauses in the campaign" below. It is safe to turn on: think pauses go through `RunnerExecutive.think_between_cycles` exactly as in `rsg run`.

**Skill profiles.**

* `drivers`: 40 progression and base-building skills are replaced by SimBody **phase drivers** (`sim_drivers.py`).
  * Each keeps the real `SkillSpec`: name, params model, budgets, milestones, gate tags, risk and preconditions. Four documented overrides are the exception.
  * Each stages the set piece's effect in the simulator while game time passes through the body, then reads it back through perception: the inventory screen, F3, chat, the eye track, the credits screen.
  * Outcomes cite only SIM readings taken after the effect, and the supervisor credits milestones from the WorldModel's verified state. The real `survival.eat`, `sleep_or_seal_in`, `seal_in`, `reinforce_shelter`, `seal_and_eat`, `break_line_of_sight`, `threat_response`, `evade_threat`, every `motor.*` and `reflex.*` skill, and the real `endgame.remeasure_stronghold`, `follow_eye`, `caged_crystal` and others still run whenever chosen.
  * Completion here measures the upper stack, not the M13-M15 skills.
* `real`: only the real registered skills, with no drivers or adapters. The scripted planner adds `overworld.craft_kit(gather=true)` in the Overworld (`REAL_SKILL_HINTS`), which a strategist that read the card would ask for.

**Spec overrides** (reported in every campaign report): the drivers drop `fight_blaze_open` from `nether.fortress_approach` and `nether.spawner_bunker`, and drop the `core.in_dimension` precondition from `nether.arrival` and `endgame.end_arrival`. These are real cross-module deadlocks, listed below.

### Results (2026-10-06, 10 seeds, both arms, `--workers 10`, `drivers` profile)

The integration test (`tests/integration/test_sim_campaign.py`) asserts the following, and passes:

* **Completion:** all 20 attempts reach the credits. The completion rate is 100% in both arms.
* **Phase progression:** each attempt enters the nine phases in order, with IGT increasing.
* **Milestones:** the evidence-backed milestones are credited, from `ow.kit_complete` to `dragon.exit_portal_entered`.
* **Deadlines and fallbacks:**
  * `ow.structure_box` fires on every seed, followed by `ow.go_structureless`.
  * `pearls.stables` fires, followed by `pearls.leave_bastion`.
  * `end.buried` fires, followed by `end.staircase_west`.
  * `dragon.death` fires each time with `dragon.respawn_reenter`; the counts match.
* **Death recovery:** every drilled fortress death on seeds 3, 6 and 9 is recovered, and those attempts complete.
* **Directives:** accepted directives appear only in the `scripted_llm` arm.

The last full report before the final fixes (`c3`, same configuration) shows the shape:

| arm | completed | IGT median | IGT mean | deaths by phase | recovered | directives |
|---|---|---|---|---|---|---|
| none | 9/10 | 37.5 min | 39.0 min | dragon 9, fortress 3, portal 13 | 22 | 0 |
| scripted_llm | 9/10 | 37.0 min | 39.1 min | dragon 9, fortress 3, portal 12 | 22 | 257 |

The one failure per arm was seed 2: a cast driver placed the frame where the player stood, and
death recovery teleported the player back into the block, giving 13 suffocation deaths. Both now
land on standable cells (`safe_teleport`); seed 2 then completes, and the test campaign is 20/20.

Other things that fired across the campaign:

| Kind | Fired |
|---|---|
| Deadlines | `ow.structure_box` x10, `pearls.stables` x2, `end.buried` x6, `dragon.death` x9, `nether.quadrants_exhausted` x1 |
| Fallbacks | `ow.go_structureless`, `portal.cave_lava_y10` (stall level 2), `nether.step_out_432`, `pearls.leave_bastion`, `pearls.warped_forest`, `exit.remeasure`, `stronghold.back_to_five_way`, `end.staircase_west`, `dragon.respawn_reenter`, `core.death_recovery`, `core.route_change` |

### Think pauses in the campaign

With `think_in_pause_tier=True` every strategist call of the `scripted_llm` arm freezes the
SimBody world between decision cycles. Measured on 2026-10-06 (drivers profile):

* **Safety property:** across 8 attempts of seed 1 and 1,192 think pauses, none started while a skill held
  the body lease (counted from `body_lock_changed` / `pause_started` in the event logs);
  `test_think_pauses_never_land_on_a_running_skill` asserts it on seeds 4 and 5. The
  `core.world_paused` outcomes that do occur are the supervisor's own pause-tier alarm pauses,
  which cancel the running skill by design.
* **Completion:** seed 1 completed 5 of 8 times; seeds 2 and 3 stalled (one run each), seeds 4
  and 5 completed. Without think pauses seeds 1-10 all complete (seed 1: 8 of 8). The stalls are SimBody-driver liveness
  gaps that the different directive timing exposes (directives now arrive fresh before every
  cycle, so the scheduler takes other branches), not pause faults:
  * dragon phase: once `endgame.first_perch_watch` is "already done" no driver waits for a later
    perch, `endgame.perch_melee` stays gated by `gate.dragon.perched_only`, and the run idles to
    the stall abort;
  * stronghold: INV-D (no confirmed respawn point) preempts the `endgame.portal_room` driver after
    it marked the bed as placed, so `survival.set_respawn` then answers "already done" and INV-D
    is never satisfied.
  Both are in `sim_drivers.py` (runner-owned) and listed under "Open questions".

### Real-skill campaign (`--skills real`, seeds 1-3, both arms, 600+ steps each)

**0 of 6 completed. Every attempt stalls in `overworld_kit` without a single milestone.**

* `overworld.spawn_survey` succeeded 558-722 times per attempt, a no-op success the coded scheduler keeps choosing.
* `overworld.craft_kit` fails `kit_incomplete`: with `gather=false`, which is what the coded scheduler issues, it never gathers.
* `overworld.staircase_down` fails `no_tool`.
* `overworld.gather` is not on the phase card.

With the planner's `gather=true` hint, seed 1 reaches `ow.logs` at IGT 55 s. Then `craft_kit` exceeds its tick budget (`core.timeout`), `staircase_down` still has no pickaxe, and the run stalls (150 steps).

The bugs behind this are listed below. They belong to other modules.

## Cross-module bugs found (module, file, symptom, proposed fix)

1. **gates + skills_nether: the fortress is unreachable.**
   * Where: `rsg/gates/predicates.py` `not_in_blaze_bunker`, gate `gate.blaze.doorway_only`; `rsg/skills/nether` specs of `nether.fortress_approach` and `nether.spawner_bunker`.
   * Symptom: both skills declare `fight_blaze_open`. The gate removes every such option while no verified `nether.blaze_bunker` reading says "in a bunker", and unknown counts as active. Only `spawner_bunker` builds the bunker. Neither skill is ever offered, so no blaze rods can be gathered.
   * Fix: drop `fight_blaze_open` from `spawner_bunker`, which fights from the doorway (keep `melee` and `combat`), and from `fortress_approach` ("self-defence swings only"). Alternatively, make the predicate FALSE while no blaze is in view.
2. **portal / skills_nether: nothing enters the lit Nether portal.**
   * Where: the `portal.*` skills; `rsg/skills/nether/arrival.py` (`nether.arrival` precondition `core.in_dimension the_nether`).
   * Symptom: the portal exit gate passes beside the portal. Every `nether_search` card skill requires being in the Nether, so the run stays in the Overworld until night kills it. This was seen in the first campaign runs.
   * Fix: `nether.arrival` steps into the portal itself (drop the precondition, walk in, wait for the transit), or add a `portal.enter` skill to the `nether_search` card.
3. **skills_endgame: nothing places the last eye or enters the End.**
   * Where: `endgame.portal_room`, `endgame.end_arrival` (precondition `core.in_dimension the_end`).
   * Symptom: the stronghold exit gate (frames but one, bed, chest) passes before the last eye is placed. On the `end_arrival` card every skill requires being in the End.
   * Fix: `endgame.end_arrival` places the last eye (or activates the portal) and jumps in when it starts in the Overworld beside an active portal room.
4. **knowledge + skills_overworld: no wood.**
   * Where: `data/cards/overworld_kit.yaml` routes; `rsg/skills/overworld/kit.py` (`CraftKitParams.gather=False`).
   * Symptom: the card omits `overworld.gather` (and the golem skills). The coded scheduler never sets `gather`, so the real stack never obtains a log. See the real-skill campaign above.
   * Fix: put `overworld.gather` on the `overworld.structureless` route (and `structure_start`). Make `craft_kit` gather by default when the plan is short, or give the coded scheduler a goal-graph filler for `item`.
5. **skills_survival: no-op successes.**
   * Where: `rsg/skills/survival/eat.py` `_eat` returns SUCCEEDED "nothing to eat"; `rsg/skills/survival/sealing.py` `_reinforce` and `_seal_in` return SUCCEEDED with 0 placed and 0 broken.
   * Symptom: the coded scheduler ranks these SAFE skills first among phase skills and re-picks them forever. The loop detector never sees a failure, and in a stepped world no game time passes at all.
   * Fix: return FAILED `survival.not_needed`, which is already registered with exactly that description.
   * The drivers profile applies this as an adapter (`NoOpAsNotNeeded`).
   * The same pattern affects `overworld.spawn_survey`: 559 successes in one real-skill attempt.
6. **supervisor: loop cool-downs never apply.**
   * Where: `rsg/supervisor/executive.py` `Executive._restrict`.
   * Symptom: it compares `params_key(o.params)`, the offered option's raw params, against `LoopDetector` keys built from `call.params`, which `SkillSpec.validate_params` fills with defaults. They never match, so a looping call is never withheld.
   * Fix: normalise with the registry spec's `validate_params` before comparing.
   * `RunnerExecutive._restrict` does exactly this. A test shows the stock executive re-picking a looping skill 8 times in 24 cycles; the runner's picks it 3 times.
7. **supervisor: a stuck PARTIAL resets the loop detector forever.**
   * Where: `rsg/supervisor/stall.py` `LoopDetector.note_outcome` pops the failure history on PARTIAL.
   * Symptom: a skill that keeps returning PARTIAL without progress loops forever. Observed with `survival.seal_and_eat` (`cell_unplaceable`), `survival.reinforce_shelter` (`motor.break_timeout`) and `survival.bank_or_retrieve` (`chest_site`).
   * Fix: count a PARTIAL with no ledger progress since the call started as a failure, or have the skills return FAILED for "could not".
   * The drivers profile maps these reasons to FAILED.
8. **supervisor + motor: the motor layer never sees the directive-tuned risk policy.**
   * Where: `rsg/motor/context.py:107` reads `ctx.extras["risk_policy"]`; `rsg/supervisor/executive.py` `_context` provides only `extras["supervisor.risk_policy"]`.
   * Symptom: every primitive runs with the playbook defaults.
   * Fix: provide both keys, or read one agreed key.
   * `RunnerExecutive._context` adds `risk_policy`.
9. **gates + supervisor: the exit portal is never offered if the dragon dies on its first perch.**
   * Where: `rsg/gates/predicates.py` `first_perch_pending`; `rsg/supervisor/milestones.py` (no state check for `dragon.killed`).
   * Symptom: the predicate returns `perches_completed == 0` even when the dragon tracker reports DYING or DEAD. `dragon.killed` is credited only by `endgame.exit_portal`'s outcome, and `gate.dragon.first_perch_in_open` removes `exit_portal` (`enter_fountain`). Seen in the campaign before the driver changed to kill on a later perch.
   * Fix: return FALSE when the `endgame.dragon` mode is DYING or DEAD, and add a state check for `dragon.killed` from that reading.
10. **supervisor + skills_nether/survival: INV-A fights INV-C.**
    * Where: `rsg/supervisor/invariants.py` `check_irreplaceables_protected`.
    * Symptom: INV-A accepts a chest only when `attrs.respawn_entry_id` equals the active bed, but the INV-C bank sits at the Nether portal. After the active bed changes (the stronghold bed), the Nether bank violates INV-A again. The real `survival.bank_or_retrieve` then ran 3,600 ticks into `core.timeout`.
    * Fix: verify that `nether.bank_at_portal` records `respawn_entry_id` and `near_respawn_basis: linked_portal` (the drivers do). Accept linked-portal banks of any earlier confirmed bed while the run is still in that dimension pair. Retrieve the bank when leaving the Nether, as the `exit_home_portal` driver does.
11. **supervisor/gates: transient unknown dimension exhausts forced actions.**
    * Symptom: right after a respawn the dimension reading is unknown for a few frames. Nether-only and End-only gates then apply, because unknown means applies, and remove the forced `survival.death_recovery`. Three cycles later the action was dropped (`attempts_exhausted ... gate.piglin.no_container_or_gold_near`).
    * Fix: do not count `gate_blocked` attempts while the dimension is unknown, or hold the forced action until the WorldModel confirms the dimension.
12. **supervisor / arbiter: progress depends on routes and route bonuses.**
    * Symptom: `core.route_change` at stall level 3 on a phase with a single card route (`fortress.bunker`, `nether.search`) leaves the phase routeless. Its HIGH-risk progress skills (`spawner_bunker`, `booth_barter`) then rank below SAFE survival skills, and the none arm stalled. Separately, `pearls.next_source` never returns to `pearls.barter` once a non-Stables bastion is classified.
    * Fix: keep a phase's last route when it is its only route. Return to `pearls.barter` on `pearls.bastion_type_known`. Give the coded scheduler a "next milestone" tier (what the scripted planner provides through a milestone objective).
13. **skills (all) / supervisor: an unconfigured body ends STALLED, not NOT_CONFIGURED.**
    * Symptom: UNAVAILABLE perception becomes FAILED `*.perception_unknown`, so the executive's NOT_CONFIGURED rule never fires for an unconfigured body.
    * Fix: map an UNAVAILABLE reading to `Outcome.unavailable`. The runner watch covers it meanwhile.
14. **skills_endgame:** `EndgameMemory` is not exported from `rsg.skills.endgame`, although the module summary says it is. The runner imports `rsg.skills.endgame.memory`.
15. **skills_overworld:** `overworld.survey.structure_box_s()` reloads `phases.yaml` on every call. 13 loads appeared in a 10-step profile.
16. **skills_survival: `survival.threat_response` sprints without declaring `sprint`.**
    * Where: `rsg/skills/survival/defence.py` `bolt()` sends `KeyState(forward=True, sprint=True)`; the skill's spec (`rsg/skills/survival/base.py`) does not list `sprint` in `gate_tags`.
    * Symptom: `gate.edge.sneak_near_edge` removes `sprint` options near edges but cannot withhold this skill. The bolt does pick only hazard-free headings, which limits the risk.
    * Fix: declare `sprint` (and, if the gate should not block the bolt, add `survival.threat_response` to the gate's exceptions). The runner pins the gap in `KNOWN_GATE_TAG_GAPS`; a test fails once it is declared, so the entry can be removed.
17. **supervisor + strategist: the replan note type.**
    * Where: `rsg/supervisor/supervisor.py` `request_replan: Callable[[StrategistTrigger, str], Any]`; `rsg/strategist/scheduler.py` `request(trigger, note: TriggerNote | None)`.
    * Symptom: wired directly, every strategist call with a pending note failed context assembly (`ValidationError: ContextInputs.notes`), 182 of 238 calls in one attempt. Found during this review; the runner adapts the string into `TriggerNote(kind=trigger.value, text=...)`.
    * Fix: make the supervisor's callback carry a `TriggerNote`, or have `scheduler.request` accept a string.
18. **Concurrent edits.** During this build other workers changed `rsg/core/data/alarms.yaml` and `rsg/supervisor/alarms.py` while tests ran. One in-process run failed with `alarm.creeper_hiss: unknown threat_kind 'explosive'` and passed on re-run. This is not a code bug, only a note that the campaign numbers above were taken while other modules were changing.

## Core change requests

1. **`ExtrasProvider` on the WorldModel's view build.** This seconds M12, M13 and M15. Add a protocol in `rsg/core/worldview.py` (or a new `rsg/core/signals.py`): `class ExtrasProvider(Protocol): key: str; def reading_for(self, view: WorldView) -> Reading[Any] | None`. The WorldModel would add the providers' readings to the view it builds. The runner's `ExtrasHub` merges them into the next observation, one capture late.
2. **An observation listener on `ComposedBody`.** `ComposedBody.add_observation_listener(fn: Callable[[Observation], Observation | None])`, called at the end of `capture()`. The runner currently replaces the instance's bound `capture` (a tap) so that motor primitives' captures reach the WorldModel.
3. **Practice-mod safety, to complete the ruleset preflight wired here.**
   * a. Add `"rsg.practice"` to `AGENT_FORBIDDEN_MODULES` and `EVALUATOR_FORBIDDEN_MODULES` in `rsg/core/guards.py`. Today only the package's own import-time check refuses it, as the guarded child in acceptance test 6 shows.
   * b. Make the `InputConfig.window_title_regex` default `^(?!.*RSG PRACTICE)Minecraft\*? 1\.16\.1`.
   * c. Add a `PracticeConfig` Settings section (`game_dir`, `oracle_port`, `token_env`) and an `ENABLEMENT` row (`practice.preflight` / `practice.oracle`, anchor `practice-mod`).
   * d. Optionally, vendor `practice_preflight(game_dir) -> PracticeScan` into `rsg.core.guards`. The runner then would not need the child process; it spawns `python -m rsg.practice.detect` today.
   * e. Optionally, add `Channel.PRACTICE_ORACLE`.
   * f. The EVAL_POSTRUN evaluator should call `require_certifiable_world(world_dir)`. The runner's `certify_world` exists for it, but the agent never resolves the world directory.
4. **`AttemptOutcome` values for a refused start, a step limit and a ruleset violation during play.** `REFUSED_START`, `STEP_LIMIT` and `RULESET_VIOLATION` (a guard tripping mid-run, or the practice mod announced mid-run). Today all are ABORTED_OPERATOR with the detail in the notes, and only `RunResult.refused` / the exit code tells them apart.
5. **A late tick-source binding on `GameClock`.** `attach_tick_source(source)` before `start()`, seconding body_sim CR-1 and body_state CR-2. The runner sets the private `_tick_source` for state and hybrid bodies.
6. **`RunConfig.knowledge_mode: Literal["none", "phase_cards", "large_static_kb"]`.** This seconds eval's `CellOverrides.knowledge_mode`. Today it is `rsg run --knowledge` and `StackConfig.knowledge_mode`; `large_static_kb` raises NotConfigured until the context assembler supports it.

## Untested until enabled

* The PixelBody run path: capture, OS input, the pause self-test against a real client and `PixelSelfTest(...).run("world")`. `rsg selftest` and `--calibrate-aim` are `@untested`.
* The during-run evaluator with the evaluation mods, OBS and a world folder, and `run_postrun`'s verdict (`@untested`). Without the mods the child exits 4 and the attempt stays unverifiable.
* Rehearsal (`--mode rehearsal --body state|hybrid`): Mineflayer bridge, local server, `BridgeTickSource`.
* Live LLM providers for the strategist, the LLM arbiter and Jev/OpenJev. Without keys the run degrades to `UnavailableStrategist` and the coded scheduler, which is tested.
* The practice-mod scan, the sentinel and `PracticeAnnouncementWatch` against a real instance with the mod installed. They are tested with synthetic marker files, jars and F3 lines.
* The Track B learned policy: `run_agent` builds `VptPolicy` from `models.policy_weights_path` in the realtime tier and registers `motor.policy_run` when it loads. The TorchScript load (`_load_policy`, `@untested`) needs the converted weights and torch; only the NOT_CONFIGURED path (unset or missing weights) is tested.
* The evaluator early-exit check against the real `python -m rsg.eval during` child with the evaluation mods (tested with real child processes that exit or write to stderr, and with fakes in process).

## Open questions

* **Think pause versus a running skill (resolved).** Strategist think pauses are serialised with the executive's decision cycles (`RunnerExecutive.cycle_gate`); see step 11. Still open: a long LLM call holds the gate, so the next decision cycle waits for it (by design in the pause tier, where the world is frozen meanwhile; the scheduler's pause-tier call budget bounds it).
* **SimBody-driver liveness under think pauses** (runner-owned, `sim_drivers.py`): a "wait for the next perch" behaviour once the first perch was watched, and a `portal_room` driver that only records the bed once perception confirmed it, so an INV-D preemption cannot leave the driver and the supervisor disagreeing. Until then the campaign keeps think pauses off by default.
* **`cycle_ticks` in the realtime tier.** The value should come from measured decision latency. The SimBody default of 5 ticks (250 ms) is a modelling choice.

## Live S1 change (2026-10-06)

* `PerceptionPump` push mode never captures back to back: its own capture waits one period after ANY capture ended (a
  skill's tapped captures feed the WorldModel too); `pump_skips` counts the yields. Under CPU load a capture took
  300-900 ms and the old loop captured continuously, so every skill snapshot queued behind it. Test:
  `tests/runner/test_stack_parts.py::test_push_mode_never_captures_back_to_back`.
* `context_extras["overworld_memory"]`: a run-scoped `rsg.skills.overworld.kit.OverworldMemory` (placed stations),
  next to `endgame_memory`.

## Claude at the top level: stack wiring (2026-10-06)

`build_upper_stack` now wires, for every run:

* `UpperStack.limit_latch`: one `rsg.llm.limits.UsageLimitLatch` shared by the LLM picker, the
  strategist scheduler and (through `context_extras["usage_limit"]`) the vision spotter. After a
  plan usage limit every role uses its coded fallback for the rest of the run.
* `UpperStack.frame_keeper`: `rsg.vision_advisor.frames.GameFrameKeeper` as a perception-pump check
  (newest in-game frame); the LLM picker's `frame_source`. `context_extras` also carries
  `vision` (the `vision` settings) and `frame_keeper`; the vision spotter installs itself as
  `context_extras["vision_spotter"]` and the picker reads it lazily at each decision.
* Pause tier: `RunnerExecutive.set_before_cycle(scheduler.process_due)`. Strategist calls asked
  for by a phase change, alarm, failed skill or every N decisions run before the next decision
  cycle, outside `cycle_gate`, inside `think_between_cycles` (world paused). A failing hook is
  logged and never costs the cycle.
* Without `StackConfig.scheduler`, the scheduler's cadence and pause-tier budget come from
  `models.strategist_cadence` (`SchedulerConfig.from_settings`).
