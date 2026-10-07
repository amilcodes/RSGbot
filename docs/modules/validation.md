# M20 validation: implementation notes

Owner paths: `rsg/validation/`, `data/validation_results/`, `tests/validation/`, this file.
Tests: `.venv/bin/pytest tests/validation -q` (137 passed, 1 `untested_integration` skipped unless
`RSG_TEST_VALIDATION_SERVER=host:port` and `RSG_RCON_PASSWORD` point at a live server; set
`RSG_TEST_SERVER_JAR` to that server's jar so the run's version can be verified).
`tests/validation/test_safety_policies.py` covers the review fixes listed at the end.

The validation world settles the 21 facts of `rsg/core/data/validation_facts.yaml` in a real 1.16.1
world, writes fact status overlays, runs the five B3 set pieces and the seven recovery drills. It is
VALIDATION / VALIDATOR only: the harness refuses every other ruleset, every privileged piece is a
`PrivilegedAdapter` (RCON + COMMANDS for the RCON client, FACT_WRITE for overlays), and the whole
package sits under `rsg.validation`, which the ruleset AGENT import guard refuses.

## Public API

| Name | Where | Notes |
|---|---|---|
| `ValidationDriver` (ABC), `DriverCapability`, `CAPABILITY_HINTS`, `BodyAction`, `PlayerProbe`, `OfflineDriver` | `rsg.validation.driver` | The driver interface. Unsupported operations raise `DriverCapabilityMissing` (a `NotConfigured`). |
| `RconBridgeDriver(rcon, *, player, body=None, clock=None, frames=None, overlay=None, server=None, data=None, operator=False, server_jar=None, game_version=None, version_source=None)` | `rsg.validation.rcon_driver` | M20's driver: dedicated server over RCON, any `Body` as the subject. `game_version()` verifies 1.16.1 (see [Game version](#game-version)). |
| `ValidationDriver.game_version() -> (version, source)`, `ValidationDriver.pause_controller(variant) -> PauseController` | `rsg.validation.driver` | New in the review round. Every driver must verify its version; V20 pauses only through the core `PauseController`. |
| `build_bridge_subject(settings, ruleset, bus, *tokens, facts=None, transport=None) -> (Body, GameClock)` | `rsg.validation.rcon_driver` | The M08 Mineflayer bot (teacher variant) as the subject. `@untested`. |
| `RconClient(*tokens, host, port, password, timeout_s=5, opener=None)`, `.from_settings(settings, *tokens, env=None)`, `is_loopback_host` | `rsg.validation.rcon` | Source RCON, multi-packet replies re-assembled with a sentinel packet sent only after the first response packet (never two requests in flight). Loopback hosts only (`RemoteRconRefused`, a `NotConfigured`). Password only from `bridge.rcon_password_env`. |
| `ValidationHarness`, `build_validation_harness(settings, ruleset, bus, *tokens, driver=None, facts=None, subject=None, with_bridge=False, with_server=False, data=None, env=None)` | `rsg.validation.harness` | `run(key, params=, runs=, write=)`, `run_all()`, `evaluate(key, runs, run_files=, write=)`, `evaluate_stored(key)`, `ingest_practice_results(dir)`. Returns `ScenarioReport`. |
| `require_validation_ruleset(ruleset)` | `rsg.validation.harness` | Raises `RulesetViolation` unless VALIDATION / VALIDATOR. |
| `load_scenarios()`, `get_scenario(key)`, `SCENARIO_MODULES`, `FactScenario`, `ScenarioContext` | `rsg.validation.scenarios` | One module per row (`v01_bucket_portal` ... `v21_loot_tables`), each defining `Scenario`. |
| `ScenarioRun` (`rsg.validation/run@1`), `.from_practice_result(doc, path=)`, `.load(path)`, `.on_pinned_version`; `Sample`, `Mark`, `WorldInfo`; `FactDecision`, `FactVerdict`, `ScenarioVerdict` | `rsg.validation.results` | Runs mirror the mod's `validation-result@1`; verdicts map to fact ids and overlays. **`minecraft_version` is now required** (no default) and `version_source` records how it was verified. |
| `OverlayWriter(root, *tokens, facts=, catalog=)`, `read_overlays`, `lint_overlays`, `status_table` | `rsg.validation.overlays` | `data/validation_results/<V-id>.yaml`. |
| `ValidationCatalog`, `parse_sample_target` | `rsg.validation.spec` | V-id / experiment / fact-owner lookups. |
| `SetPieceRunner(driver, subject, facts, ...)`, `build_set_pieces(facts)`, `SET_PIECE_IDS` | `rsg.validation.set_pieces` | `portal_cast`, `booth_barter`, `spawner_bunker`, `two_throw_triangulation`, `sitting_dragon_fight`. |
| `DrillRunner(driver, subject, facts, ...)`, `build_drills(facts)`, `drill_ids()` | `rsg.validation.drills` | The seven `recovery_drills` of benchmarks.yaml. |
| `SubjectAgent` (protocol), `SkillSubject(registry, make_context)`, `AttemptContext`, `AttemptReport`, `TrialSpec` (+ `subject_anchor_keys`, `settle`, `branch_param` / `branch_default` / `deciding_branch`), `Settle`, `TrialRunner(..., facts=None)`, `score_trials`, `TrialScore` (+ `timing_tier`, `branch`, `decides_target`) | `rsg.validation.trials` | The trial engine shared by set pieces and drills. |
| `GroundTruthCheck`, `CheckKind` (+ `ALL_OF`), `evaluate_check` | `rsg.validation.checks` | Ground-truth judging; `None` (not evaluable) never counts as a pass. |
| `Lab(driver, evidence=None, *, scenario="", facts=None)` | `rsg.validation.lab` | Logged, restorable world operations used by every procedure (restores max health too; `extinguish`, `count_blocks` / `find_blocks`). |
| `ServerController(settings)` (+ `.version`), `read_properties`, `render_properties`, `rotation_updates`, `check_server_dir`, `server_jar_version`, `parse_server_version_line` | `rsg.validation.server` | World rotation of the user's server (`@untested` process control); version verification helpers (tested). |
| `GameVersionUnverified`, `RemoteRconRefused` | `rsg.validation.errors` | Both `NotConfigured`: the harness reports `not_configured`. |
| Events `validation.scenario_started`, `validation.scenario_finished`, `validation.overlay_written`, `validation.set_piece_trial`, `validation.recovery_drill` | `rsg.validation.events` | |
| Test doubles: `FakeServer`, `MemoryRcon`, `FakeActuator`, `fake_subject_body`, `FakeServerController`, `ScriptedSubject`, `connected_fake_driver`, `validator_tokens` | `rsg.validation.testing` | Never used at run time. |
| CLI `python -m rsg.validation list \| plan V03 \| status \| lint \| evaluate V03 RUN.json... \| ingest DIR \| run V03` | `rsg.validation.__main__` | `--write` writes overlays. The runner can call `main(argv)`. |

## Drivers

| Capability | `RconBridgeDriver` | rsg-practice driver (practice_client) |
|---|---|---|
| `commands`, `player_state`, `ground_truth` | RCON (`data get`, `execute if`, `locate`, scoreboard statistics) | oracle `world.command`, `state.*`, `structures.locate` |
| `body_actions`, `pause` | the subject `Body` (Mineflayer bot, or a PixelBody) | the real client |
| `world_rotation` | `ServerController` (edits `level-name` / `level-seed`, restarts) | new practice worlds |
| `integrated_world`, `client_overlay`, `frames` | never integrated; frames / overlay only with a real-client body attached | yes |
| `experiments` | no | `validate.run` -> `run_experiment()` returns a `ScenarioRun` |
| `game_data` | the user's jar (`JarAssetSource`) | same |

`FactScenario.run` prefers `driver.run_experiment(...)` when `driver.supports_experiment(name)`;
otherwise it checks the procedure's `requires` and runs the Python procedure. Either way the same
`evaluate()` decides. **What practice_client must implement:** a `ValidationDriver` subclass with
`capabilities()` (at least `EXPERIMENTS`, plus whatever ops it maps), `supports_experiment()` and
`run_experiment(experiment, params, operator=)` that runs `validate.run`, waits for
`validate_finished` and returns `ScenarioRun.from_practice_result(doc, path=result_path)`. Optional:
`command` via `world.command`, `probe_player` via `state.player`, `observe`/`grab_frame` from the
client, so our procedures also run on integrated worlds (V09, V10, V20). Put it under
`rsg.validation.practice` (or another package in `AGENT_FORBIDDEN_MODULES`). Results already on disk
can be evaluated today with `ingest_practice_results` / `python -m rsg.validation ingest`.

**Sample keys.** Each scenario evaluates the `params` / `measured` keys the mod's experiments write
(read from `mods/rsg-practice/.../validate/experiments/*.java`), and our RCON procedures write the
same keys (e.g. V02 `source, distance, shield, cover, subject` / `damage, easy_equivalent`; V08
`part`; V13 `height` / `hits_taken, player_hits_landed`; V20 `world_time_advanced,
max_mover_displacement`). The mod's `measured_values` and provisional `verdict` are kept as
`driver_measured_values` / `driver_verdict` and never decide a fact ("the mod measures; Python
decides"). One exception by design: V18 counts the mod observer's caught / not-caught tallies.

## Game version

Every run is stamped with the Minecraft version of the world that produced it, from a verified
source, and only runs on 1.16.1 are evaluated (`FactScenario.own_runs`, `samples_of`,
`ScenarioRun.load`). `FactScenario.run` calls `driver.game_version()` before any command and
raises `GameVersionUnverified` (reported `not_configured`) when it fails or is not 1.16.1.

* `RconBridgeDriver`: the `ServerController`'s parsed `Starting minecraft server version X` log
  line (the process actually running) wins; else an explicit `game_version` from a verified source;
  else `bridge.server_jar_path`'s `version.json` (the check the core `JarAssetSource` applies to
  the client jar; the jar's SHA-1 is recorded in `version_source`). RCON cannot ask a vanilla server
  for its version, so with an external server the configured jar is trusted to be the one running.
* `OfflineDriver`: a `JarAssetSource` (verified on construction) or an explicit `game_version`.
* rsg-practice documents: their `minecraft_version` (now required; missing or other -> refused).

## RCON

The validation server must run on this machine: `RconClient` accepts only loopback hosts
(`127.0.0.0/8`, `::1`, `localhost`; no DNS lookup) because RCON sends the password and every
operator command in clear text. There is no opt-in for remote hosts. The client never has two
requests in flight: the end-of-response sentinel is sent only after the command's first response
packet arrived, because the 1.16.1 server reads up to 1460 bytes at a time and drops the
connection when one read holds two packets (`MemoryRcon(coalesce=True)` models this, and the test
driver uses it).

## Decision policy (overlays)

* `validated`: at least the YAML `sample_size` (its leading count; each scenario's `sample_target`
  is checked against it at construction), a consistent measurement, and the pass criterion met. The
  overlay's `measured_value` is in the fact's own shape and units and wins in `FactBase.value()`,
  also when it contradicts the recorded value (`agrees_with_recorded` says so in the verdict).
* `conflicting`: enough data but inconsistent, or a failed safety criterion. The fact keeps its
  conservative value. **Only for facts that have one**: `OverlayWriter.write` refuses a conflicting
  row for a fact without `conservative_value` (`FactBase.value` would fall back to the recorded,
  refuted value) and a validated row without a measured value. Scenarios route every refutation
  through `FactScenario.refute`: conservative branch -> conflicting; none -> validated with the
  measured worst case (V04 melee "not blocked", V06 covered-stance damage rounded up, V13 the lowest
  unhit height above every hit, V16 fortress direction `False` / fitted perch formula `1/(k + c)`,
  V20 "the menu does not freeze the world"); nothing safe to write -> inconclusive with the reason
  (V01 `fluid.mixing`, V13 with no unhit bound), see core change request 5.
* `inconclusive`: too few samples, errors, a missing capability. No overlay row; an earlier row for
  that fact is kept.
* Safety asymmetries: V07 accepts only the two candidate outcomes (anything else is conflicting, so
  crystals stay "lethal"); V08's first-spawn tick is validated only at an observation earlier than
  every candidate or at the **earliest** candidate (never a later one), and only from watches that
  started at or before that candidate; V03 decides "projectiles scaled on Easy" only if every
  deterministic probe (blaze fireball, trident) is lower on Easy; V16's perch formula is tested only
  on per-path-end samples, and its room bounds are only ever lowered by samples, never raised; V02
  marks the shield facts conflicting when the unshielded controls disagree with the explosion
  calculator (at each sample's own difficulty) by more than 1 HP; V05 validates the **worst** perch
  rate (rounded up), not the mean; V19 validates a recorded candidate band (or a widened band), never
  the narrower sample envelope; V14 writes `{"failing": [...], "tested": [lo, hi]}` so heights outside
  the tested range stay untrusted; V11 validates the eye's target only when sinking eyes ended on it
  (`/locate` alone returns the chunk centre by construction); V15 validates "no corner hits" only with
  a hit control in the same run and a mob held at the corner for 90% of the watch.
* Deaths: with `doImmediateRespawn` a death reads as `before - respawn_health`, so every damage
  reading is bracketed by the death statistic (`DeathWatch`); a sample with a death is `invalid`
  (V13 / V14 / V15 count it as a hit / an unsafe landing instead, the worst case).
* Overlay rows cite the run files (`runs/validation/<V>/<run_id>/run.json`), the command logs and
  the run ids. Writes merge by fact id, are atomic, re-validate against the fact base first, and
  refuse rows for facts another V-id owns.

## Per-scenario procedures (RCON + bridge)

| V | Procedure | RCON limits |
|---|---|---|
| V01 | `portal_cast` set piece per cast, frame cells polled for each placement result | needs the agent (`SubjectAgent`) |
| V02 | bot clicks Nether beds; arrow-detonated crystals at foot level (no pedestal) with shield / obsidian | shielded *bed* samples impossible with one player: bed fact needs the mod's stand-in |
| V03 | summoned shooter, first health drop (a burning subject is put out before every sample) | |
| V04 | blaze volleys / melee with and without Fire Resistance | |
| V05 | waits for `DragonPhase` 5, stands in the breath cloud, reads the cloud's `Duration`/`WaitTime` and follows its `Age` | needs a fresh End (live dragon) |
| V06 | at each perch the agent's `endgame.perch_bed`; an observer finds the pillow (`clone ... filtered` counts + bisection) and the stance (player `Pos`) from the world; dragon / player HP and the obsidian line checked | needs the agent; a pillow placed and clicked between two polls leaves that detonation's stance unknown (not counted) |
| V07 | bot punches a crystal, open / behind a block | |
| V08 | daytime click, death + respawn, binary search for the first sleepable tick, first new hostile in the open | 5 worlds: rotation or 5 runs on distinct seeds |
| V09, V10 | F3 counter / pie chart of the client vs located / placed ground truth | need an integrated world with a client overlay |
| V11 | `locate` at the throw point (same generator call as the eye) + the eye's tracked flight | |
| V12 | `booth_barter` set piece in 3 arenas with `piglin.baby_fraction` babies; pearls / ingots, barters (scoreboard rising edges of adults holding gold), adults served, gold on the ground, all polled from the server | needs the agent |
| V13 | stone pillars of each height (adding a block while the top height is hit, up to `max_height`), angry golem, bot swings | |
| V14 | bot boards a floating boat (seated read from the player's `RootVehicle`), gravity restored, landing damage; heights next to recorded exceptions dropped twice | |
| V15 | sealed cells with a zombie penned at the triggering spot for 5 minutes each, plus an open control | |
| V16 | fortress bearings over 100 fresh worlds, chi-square; phase-card lint for RC-G1..G3 | stronghold room counts (piece graph) and perch path ends come from the mod |
| V17 | stationary blaze snowballed by the bot, rods counted | |
| V18 | dragon tracked against an operator-given trap box | operator builds the trap |
| V19 | six `locate` probes at 1,500 blocks per world over 200 worlds | needs world rotation |
| V20 | frames and game time across Esc / F3+Esc pauses; masked frame diff, menu darkening score | needs an integrated world, frames and pausing |
| V21 | offline: every `loot.summary.*` fact re-derived from the user's data pack; playbook odds re-simulated | needs the client jar (GAME_DATA) |

## Set pieces and drills

* Targets: `set_piece_pass_rate_after_retries_min` (0.99) from benchmarks.yaml, after retries
  (`max_retries` 2), default 100 trials; `meets_target` stays `None` below `ceil(1/(1-target))` = 100
  trials. Wilson 95% interval reported.
* Limits and counts from data: portal time box (conservative branch of `portal.bucket_cast_order`),
  exit-gate counts (14 pearls, 7 rods) and phase budget upper bounds from `phases.yaml`, the corpse-run
  window from `items.despawn_ticks_loaded`, the night drill starting before
  `daycycle.sleep_window_start_tick`.
* Every attempt is judged by ground truth (blocks, inventory counts, death statistic, entity
  presence, player chunk); the subject's claim is recorded but never credited. A broken setup is a
  `setup_error`, scored as a failed trial.
* The subject sees only the spec's `subject_anchor_keys` (site positions a practice map would
  show; the triangulation subject gets only its start). Judge anchors (`stronghold_*`,
  `baseline_items`, `deaths_before`, kit lists) never reach it.
* `settle` stages: the night drill is judged after the morning (day time wrapped past its start,
  or `dawn_daytime`), the creeper drill after no harness creeper remains (or the limit). Settle
  time is recorded (`settle_ticks`) and excluded from the subject's time limit; a settle that fails
  makes the attempt unjudged (never a pass).
* `destroyed_chest` passes only when **every** banked item is carried again or every one sits in
  the reported chest (`ALL_OF`). `forced_death_end` builds the obsidian platform at `end.platform`
  itself and asserts it exists before the forced death.
* `spawner_bunker` has two branches (`fire_resistance` param, default `False`: shield only); only
  the no-potion branch can meet the target. Every score carries `timing_tier`: `pause` only when the
  driver can pause the subject, otherwise `realtime` (a dedicated server never pauses).
* `SkillSubject` runs the spec's skills through `run_skill_call`; the runner (M22) supplies
  `make_context(call) -> (SkillContext, Lease)`.

## Deviations and decisions

* **Numbers.** Game numbers come from the fact base (recorded values, candidates, conservative
  branches) or from `phases.yaml` / `benchmarks.yaml`. Two numbers the core base lacks come from
  dependents' declared defaults: `player.eye_height` (M08 `PROPOSED_FACTS`, via
  `rsg.bodies.state.constants.fact_num`) and `player.max_health` (M02 `pending`). The 1.16.1
  `DragonPhase` ids (5 sitting flaming; 5-7 perched) are literals in V05 / V06 (see the core change
  request below). Experiment parameters (distances, repeats, arena origins, poll intervals) live in
  each scenario's `default_params` and are overridable per run.
* **Max health.** Damage scenarios raise `generic.max_health`; `Lab.restore()` puts it back
  (never to a raised value), and `prepare_subject()` without an override sets the base to
  `player.max_health`, so set pieces and drills always run on a normal 20 HP player.
* **Health and damage are server truth** (`data get entity <p> Health`, the `damage_taken`
  statistic): privileged, legal only in VALIDATION.
* **`data/validation_results/` holds the overlays of real 1.16.1 runs only.** It shipped empty until
  the first runs; since 2026-10-06 it holds 14 overlays (V02-V05, V07, V08, V11, V13-V17, V20, V21)
  ingested from rsg-practice result documents of a version-verified 1.16.1 world. They are validated
  facts, not experiment overlays: they apply in every fact base (live runs included) and win in
  `FactBase.value()` (docs/DECISIONS.md 2026-10-07 [suite]). A test asserts every shipped row lints
  clean, pins 1.16.1 and cites a `runs/validation/<V>/.../run.json` record (git-ignored; checked for a
  completed, version-verified run wherever it exists). Tests that need the recorded values load the
  fact base with `include_overlays=False`.
* **Calibration** (V09 threshold, V10 pie percentages) is also written to
  `<paths.calibration_dir>/<name>.<client calibration_key>.json`.
* **V21 coverage** is "every `loot.summary.chests.*` fact"; entity and gameplay tables are compared
  too but not required.

## Untested until enabled

* Everything against a live 1.16.1 dedicated server: the RCON link (tested against an in-memory
  server speaking the real wire format), the exact feedback strings of 1.16.1 (parsers follow the
  en_us 1.16.1 keys; an unexpected reply fails the sample, never fabricates), the procedures' world
  setups and the mob behaviours they rely on.
* `ServerController.start/stop/rotate` (`@untested`; needs your server jar, EULA accepted by you,
  `enable-rcon=true`, `online-mode=false`).
* `build_bridge_subject` with a running `bridge.mjs` and a live server (`@untested`); the driver is
  tested with the M08 StateBody over its in-process FakeBridge.
* The rsg-practice driver itself (practice_client) and the mod's experiments; ingestion of its
  `validation-result@1` documents is tested on synthetic files.
* V21 against the user's own client jar (tested on a synthetic data pack).
* Frame analysis of V20 on real captures (tested on synthetic arrays).
* The 1.16.1 behaviours the review fixes rely on: `RootVehicle` on a riding player, `clone ...
  filtered` feedback counts, NBT list matching of `HandItems` in selectors, area-effect-cloud
  `Duration`/`Age`, the RCON server dropping a read with two packets (modelled by `MemoryRcon(coalesce=True)`).

## Core change requests

1. **Player geometry and dragon phase facts.** Add to `facts_core.yaml`:
   `player.eye_height` (1.62, standing), `player.max_health` (20) and `dragon.phase_ids`
   (`{holding_pattern: 0, strafe_player: 1, landing_approach: 2, landing: 3, takeoff: 4,
   sitting_flaming: 5, sitting_scanning: 6, sitting_attacking: 7, charging_player: 8, dying: 9,
   hover: 10}`, source: the 1.16.1 `PhaseType` registration order, status `cited`). Why: V05/V06 use
   the ids as literals today, and the eye height / max health come from dependents' defaults.
   `fact_num` / `FactReader.pending` already prefer the fact base, so nothing else changes.
2. **`ValidationResult` provenance fields.** Add optional `samples_used: int | None = None` and
   `pass_criterion_met: bool | None = None` to `rsg.core.knowledge.ValidationResult`. Why: today they
   go into `notes` as text; reviewers and `rsg.eval` reports would read them directly. Proposed code:
   two optional fields with defaults (backwards compatible with `extra="forbid"` files).
3. **Read-only overlay accessor.** Add `FactBase.overlay(fact_id) -> ValidationResult | None`. Why:
   `status_table` re-reads the overlay files to show dates and measured values because the overlays
   are private. Proposed code: `def overlay(self, fact_id): return self._overlays.get(fact_id)`.
4. **Practice-mod channel (from docs/PRACTICE_MOD.md).** If a dedicated `Channel.PRACTICE_ORACLE` is
   added, grant it to VALIDATION / VALIDATOR; the practice driver can then live under
   `rsg.validation.practice`, which `AGENT_FORBIDDEN_MODULES` already covers by prefix.
5. **`FactBase.value` for conflicting facts without a conservative branch.** Today it returns the
   recorded value with `used_conservative=False` (checked: `bed.damage_fully_blocked` -> 1). Proposed:
   in `FactBase.value`, `if status is FactStatus.CONFLICTING and f.conservative_value is None:` return
   the overlay's `measured_value` when present, else raise `FactNotFound(f"{fact_id} is conflicting
   with no conservative branch")`. Why: a refuted value must never stay in force. M20 already never
   writes such rows (the writer refuses them, `FactScenario.refute` records the measured worst case),
   but a refutation with no safe number (V01 `fluid.mixing`, V13 unbounded golem reach) can only be
   reported as inconclusive until this lands; it would also cover facts set conflicting in YAML.
6. **Facts the review fixes use as harness parameters.** `dawn_daytime` for the night drill
   (default: the day time wrapping to 0) and the boat-test repeats near exceptions are parameters;
   a `daycycle.hostile_spawn_end_tick` fact would let the night drill settle on the game's own number.

## Requests to other modules (not core)

* **M09 sim (`rsg/bodies/sim/rules.py` `boat_fall_exceptions`)**: a validated V14 overlay now has
  the gate's documented shape `{"failing": [...], "tested": [lo, hi]}`
  (`rsg.gates.predicates.boat_drop_height_untested` already reads it); the sim rule reads only a
  plain list and would see no exceptions. Proposed: `v = v.get("failing", ()) if isinstance(v, dict) else v`.
* **practice_client (`rsg/practice/validation_driver.py`)**: implement `game_version()` (the mod's
  hello / result documents carry `minecraft_version`) so our own procedures can run on the practice
  driver (experiments are already checked through their result documents), and
  `pause_controller(variant)` (a `PauseController` over the client body) for V20 procedures.

## Review round 2 (what changed and why)

All critical and major findings and all minor ones were fixed; one sub-suggestion was not taken:

* *V03 "exclude drops equal to the burn tick when `ticks_to_hit` does not line up"*: not added. The
  subject is now put out (water cell, `Fire` <= 0 confirmed) before every sample, so no burn tick
  can precede the hit; a heuristic exclusion would also drop real hits that happen to equal one burn
  tick of damage.
* *Hard difficulty in V02*: the explosion calculator models Easy and Normal only, so Hard samples are
  reported without a calculator comparison instead of being mapped to Normal.
* *V13 "value = min(hit height) - epsilon"*: not taken; that would claim the golem cannot reach a
  height where it did hit. The validated value is the lowest fully tested unhit height above every hit
  height (the fact is read as `player.y - golem.y >= value` means out of reach).

