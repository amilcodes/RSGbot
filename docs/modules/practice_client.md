# practice_client: implementation notes

Owner paths: `rsg/practice/`, `tests/practice/`, this file. MODULES.md has no section for this module; the requirements came from the task and from `mods/rsg-practice/PROTOCOL.md` (protocol 1, including the "implementation round 1" additions) and `mods/rsg-practice/DESIGN.md`. Both files were present and were followed. Where they were ambiguous, the mod source in `mods/rsg-practice/src` decided (noted below).

Depends on `rsg.core`, and in the adapter modules only on `rsg.eval` (OracleSource), `rsg.validation` (ValidationDriver) and `rsg.training` (LabelSource, SyncStepper, ScenarioControl). None of those packages imports `rsg.practice`, and no agent-side package does either (`tests/practice/test_boundary.py`).

Tests: `.venv/bin/pytest tests/practice -q` gives 190 passed (stable over repeated runs with `-W error`). `.venv/bin/pytest tests/core -q` gives 117 passed. The client is exercised over real loopback sockets against `rsg.practice.testing.FakePracticeServer`, an in-process implementation of the protocol. It has never talked to a live rsg-practice build with a loaded world: the mod's own status says nothing that needs a world has run yet.

## What is here

| File | Contents |
|---|---|
| `__init__.py` | Package docstring, `refuse_in_ruleset_process()` (runs at import: raises `PrivilegedImportForbidden` if a RULESET_* ruleset is installed), and the main exports |
| `errors.py` | `PracticeNotEnabled` (a `NotConfigured`: gate refusals, missing ops, refused hello, `not_running`, `version_mismatch`), `PracticeOracleError` (an `Unavailable`) with `PracticeConflict`, `PracticeBadRequest`, `PracticeTimeout` (also a `TimeoutError`), `PracticeDisconnected` and `PracticeProtocolError`. Every error carries `.code`. `error_from_wire` is the single mapping from code to class |
| `protocol.py` | Protocol constants, `OP_TABLE` (every PROTOCOL.md op plus the session ops, each with gate level, required capability channel and client timeout), `op_spec` (fail-closed rules for unknown ops), `channel_for_push`, `client_timeout_s`, `encode_request` / `decode_frame`, the wire models `HelloInfo`, `GateState`, `PushFrame`, `OracleEvent`, `CommandResult` and `ClockReading`, `redact_seed` and `redact_seed_text` (the vanilla `Seed: [n]` text) |
| `command_policy.py` | `required_channels(command)`: the channels a `world.command` line needs beyond COMMANDS (`/rsgp tick` -> SYNC_STEPPING except `status`, `/rsgp labels` -> TEACHER_LABELS, `seed` -> SEED, `function`/`schedule` -> every gated channel, `execute ... run` checked at every `run` token; unknown `/rsgp` subcommands refused) |
| `config.py` | `PracticeClientConfig` (host fixed to `127.0.0.1`, port, timeouts, queue sizes, `from_settings`, `resolve_token`, `not_running_hint`) and `ModConfigView`, a parse of `<gamedir>/config/rsg-practice.json` (token kept out of repr and dumps). Env vars: `RSG_PRACTICE_TOKEN`, `RSG_PRACTICE_PORT`, `RSG_PRACTICE_GAME_DIR` |
| `client.py` | `PracticeOracleClient(PrivilegedAdapter)`: `connect`/`close`/`async with`, `request`, `call` (both dependency signatures), `subscribe`/`unsubscribe`, `next_push`, `wait_push`, `add_listener`, `iter_events`, `clock_sync`, `reading()` (wraps a value as a `Provenance.PRIVILEGED` `Reading`), typed helpers (`state_player`, `state_world`, `state_blocks`, `state_entities`, `state_structures(locate=)`, `eye_target`, `dragon`, `snapshot`, `world_command(command, as_player=name|True|False|None)`, `authorize_command`, `ping`, `status`, `ops_list`), `availability()`, `grant()`/`holds()`, `ruleset_refused` / `clear_ruleset_refusal()` and `ClientStats` |
| `scenarios.py` | `PracticeScenarios` (scenario.list/start/status/stop/reset, kits, `locate`, a record cache fed by the `scenario` channel, `wait_finished`, which never invents an outcome, and `run_command` through `world.command`). `ScenarioDefinition`, `check_record`. `/rsgp` builders: `rsgp_scenario_start`, `rsgp_scenario`, `rsgp_kit_apply`, `rsgp_locate`, `rsgp_player_reset`, `rsgp_difficulty`, `rsgp_time`, `rsgp_validate`, `rsgp_validate_mark`. Every token is validated, so no argument can inject a flag or a second command |
| `validation_driver.py` | `PracticeModDriver(ValidationDriver)` (with `game_version()` from the hello, `pause_controller()`, `claimed_experiments` / `experiment_exclusions`, `start_observer` / `finish_observer`), `experiment_claim`, `PracticeDriverError` (an `RconError`, so the harness reports `error` instead of crashing) and `probe_from_player_state` |
| `eval_source.py` | `PracticeClientOracleSource(PracticeOracleSource)` with a per-`run_id` record cache, and `practice_oracle_source(...)` |
| `training.py` | `practice_label_source`, `practice_tick_stepper` (the SYNC_STEPPING token comes only from `TrainingMode`), `practice_scenario_control`, `mod_max_step` and `PracticeTrainingLink` (labels, stepper, scenarios and clock from one session) |
| `detect.py` | `scan_game_dir`, `scan_world`, `scan_announcements`, `inspect_jar`, `require_no_practice_mod`, `require_certifiable_world`, `title_announces_practice`, `f3_announces_practice`, `publish_scan` and `RulesetSentinel`. CLI: `python -m rsg.practice.detect` (exit 0 clean, 3 found, 2 usage) |
| `events.py` | Bus events `practice.session_opened`, `practice.session_closed`, `practice.mod_detected`, `practice.experiment_finished` and `practice.scenario_finished` |
| `__main__.py` | `python -m rsg.practice detect / sentinel create\|remove / doctor` |
| `testing.py` | `FakePracticeServer` (test double), `FakeWorld`, `FakeOpError`, `practice_rulesets`, `client_tokens` and `make_client` |

## Public API for dependents

```python
from rsg.practice.client import PracticeOracleClient       # PrivilegedAdapter(MINEFLAYER_STATE_FULL) [+COMMANDS, TEACHER_LABELS, SYNC_STEPPING, SEED]
client = PracticeOracleClient(rs.require(Channel.MINEFLAYER_STATE_FULL), rs.require(Channel.COMMANDS),
                              config=PracticeClientConfig.from_settings(settings), publish=bus.publish)
await client.connect()                                     # hello; refuses protocol != 1, MC != 1.16.1, any gate == ruleset_run
await client.call("state.player", inventory=True)          # eval PracticeOracleCaller style
await client.call("tick.step", {"n": 1})                   # training OracleSession style (needs SYNC_STEPPING)

# validation (VALIDATION / VALIDATOR)
driver = PracticeModDriver(client, operator=False)          # await driver.start(); harness = build_validation_harness(..., driver=driver)
# eval
source = practice_oracle_source(client, rs.require(Channel.MINEFLAYER_STATE_FULL)[, rs.require(Channel.SEED)], locate=False)
await source.start()                                       # subscribes to scenario pushes for the per-run cache
# training (TRAINING / TRAINER)
link = PracticeTrainingLink(TrainingMode(rs), config=cfg)  # link.stepper(), link.labels(configure=...), link.scenarios(), await link.clock()
# teacher (TEACHER / TEACHER)
labels = practice_label_source(client, rs.require(Channel.TEACHER_LABELS))
# ruleset preflight (in a CHILD process, before guards are installed)
[sys.executable, "-m", "rsg.practice.detect", "--game-dir", str(game_dir)]   # exit code 3: refuse the run
```

## The privileged boundary in this module

* **Construction.** The client is a `PrivilegedAdapter` and needs a `MINEFLAYER_STATE_FULL` token. That is the channel DESIGN.md section 6.7 maps the mod's unfiltered state onto, so a ruleset AGENT can never construct one. `grant()` accepts only COMMANDS, TEACHER_LABELS, SYNC_STEPPING and SEED tokens, each verified against the installed ruleset. A token for any other channel is refused, so the client never carries unrelated privileges.
* **Per-op authorization before the socket.** Every request and subscription is checked against `OP_TABLE` / `CHANNEL_GRANTS`; tests check that a refused op never reaches the server.
  * Unknown ops are fail-closed: `tick.*` needs SYNC_STEPPING, `labels.*` needs TEACHER_LABELS, `state.*` needs STATE_FULL, and anything else needs COMMANDS.
  * Grants by process (from `GRANTS` in core): VALIDATOR gets state + commands + seed but no labels and no tick. TEACHER gets state + labels + commands. TRAINER gets everything; SYNC_STEPPING comes only from `TrainingMode`, and a static test checks that this package never calls `require(Channel.SYNC_STEPPING)`.
* **`world.command` cannot bypass the per-op checks.** The mod runs any command line at permission level 2, `/rsgp ...` included. The client therefore authorises the command line itself (`command_policy.required_channels`), in `_authorize` so `call("world.command", ...)` is covered too: `/rsgp tick <not status>` needs SYNC_STEPPING, `/rsgp labels` TEACHER_LABELS, the vanilla `seed` SEED, `function`/`schedule` every gated channel (a function body cannot be inspected), and `execute ... run <cmd>` is checked recursively at every `run` token (an entity named `run` cannot hide the inner command). Unknown `/rsgp` subcommands are refused. Tests show none of these reaches the fake server.
* **Seed.** Without a SEED token, every world seed in results and pushes is replaced by `None`: `state.world`, `world.seed` in snapshots, scenario records and validation results (live pushes and results recovered from a file alike). An experiment's own `seed` parameter is left alone. As defence in depth the vanilla `Seed: [n]` text is redacted in `world.command` feedback and in `events`/`log` pushes (`chat` events). `ClientStats.redacted_seeds` counts the replacements. The `labels` and `tick` channels never carry a seed and skip the pass; the SEED check is cached per installed ruleset instead of hashing it per push.
* **Ruleset sentinel.** If any gate in the hello reports `ruleset_run`, the client closes the session and raises. When the sentinel appears mid-session the mod sends a fatal `ruleset_run` error frame; `ruleset_run` and `shutdown` are session-fatal codes, so every pending request and waiter fails with `PracticeNotEnabled("ruleset_run")` (a NotConfigured). Either way the client latches the refusal: `connect()` raises without opening a socket until `clear_ruleset_refusal()` is called, and `availability()` reports NOT_CONFIGURED. The validation driver surfaces this as not_configured and does not try to reconnect.
* **Token handling.** The token is used only to send `hello`. It is never stored in a repr, an event or `model_dump`, and the fake server records `<redacted>`.
* **Import refusal.** `import rsg.practice` raises `PrivilegedImportForbidden` while a RULESET_* ruleset is installed (tested in a child interpreter too). This is defence in depth until the core denylist entry below exists.
* **Readings.** `client.reading(value)` tags values `Provenance.PRIVILEGED`, and a null becomes an UNKNOWN reading. The eval adapter produces eval truth records, which are scoring data. The training adapters produce `TeacherState` (PRIVILEGED) through the training module.

## Design decisions and deviations

* **Channel for scenario / validate reads.** DESIGN.md 6.7 says `scenario.*`, `kit.*` and `validate.*` need COMMANDS. Here only the ops that change the world need COMMANDS (`start`/`stop`/`reset`, `kit.apply`, `validate.run`/`mark`/`abort`, `world.command`). The reads (`scenario.list/status`, `kit.list`, `validate.list/status/results`) need STATE_FULL. This lets the eval `PracticeOracleSource`, which holds only STATE_FULL, read scenario records. Every role that holds STATE_FULL in a practice setup also holds COMMANDS, so nothing is lost.
* **`labels.configure` needs TEACHER_LABELS.** It is READ-gated in the mod but changes global label settings for every session.
* **Session-level errors.** `unauthorized`, `protocol_mismatch`, `busy`, `slow_consumer`, `ruleset_run` and `shutdown` (and any error before the hello completes) fail every pending request with that code; the mod then closes the session. Other unmatched `error` frames (for example `internal` from a crashed handler) are recorded in `ClientStats.session_errors` and the session continues, as `OracleSession.java` does. Unknown frame types are ignored (PROTOCOL.md section 12).
* **Push queues.**
  * Labels drop the oldest frame once `label_queue_size` is exceeded. Drops are counted per channel (`client_dropped`), alongside the mod's own `dropped`, and the count (plus any `dropped` the lost frames carried) is added to the `dropped` field of the next frame `next_push` delivers, so `OracleLabelSource.dropped_total` sees every gap.
  * Other channels never drop silently. Past `event_queue_size`, further pushes are counted and the next `next_push` raises `PracticeProtocolError("client_overflow")` once.
  * `subscribe(..., queue=False)` keeps pushes only for listeners, `wait_push` and a bounded history. The validation driver and the scenario cache use this so that an undrained channel cannot grow without bound.
  * Sequence gaps per channel are counted (`stats.seq_gaps`) and logged as errors for non-label channels. Push `seq` counts from 1 per session and channel, so a first push with `seq > 1` is a gap too.
* **Availability.** A read-gate refusal that is configuration (`dev_mode_off`, `ruleset_run` ...: the `NOT_ENABLED_CODES`) reports NOT_CONFIGURED with the matching enable hint, as the requests raise NotConfigured; transient ones (`no_world`, `busy`) report UNAVAILABLE.
* **`as_player`.** `OracleOps.worldCommand` reads the target from `player` and `as_player` as a JSON boolean, so `world_command(cmd, as_player="Dev")` sends `{"player": "Dev", "as_player": true}`; `as_player=False` forces the server source. The fake server models the same parsing.
* **Timeouts.**
  * The client timeout is always longer than the mod's: the mod default is 5 s and the client uses 15 s; `scenario.start/reset` use 130 s; `structures.locate` uses 70 s; tick steps use their own `timeout_ms` + 10 s; `validate.run` with `wait` uses 4 h + 60 s.
  * A client timeout raises `PracticeTimeout("client_timeout")` and states that the request may still run in the game. Late responses are counted, never matched to a new request.
* **Reconnect.** `connect()` after a drop opens a new session and restores the subscriptions with their filters. Pending requests of the old session fail with `disconnected`; none is replayed.
* **Validation driver.**
  * **Which experiments it claims.** `FactScenario.run` takes the experiment path whenever `supports_experiment` is true, and that path only waits for `validate_finished`. So the driver claims only experiments the mod measures on its own (`experiment_claim`): automatic ones, and semi-automatic ones when a human operator is attached (`operator=True`). Observe-only experiments (V09, V10, V18), experiments whose `measures` say the Python side does part of the measurement (V10 pie chart, V20 frame diffs) and semi-automatic experiments with the agent as operator (V01, whose Python procedure performs the casts) run their Python procedure instead. `start_observer` / `finish_observer` let such a procedure run the mod's ground-truth observer alongside. `experiment_exclusions` names the reason per experiment.
  * **Procedure path.** `game_version()` returns the hello's `minecraft_version` with source `rsg-practice oracle hello (mod ..., session ...)`; the client refuses any session that is not 1.16.1, so this is a verified source. `pause_controller(variant)` builds the core `PauseController` over the subject body (shared clock or a private `GameClock`), refusing with `RulesetViolation` when the active ruleset forbids pauses, exactly like the RCON driver.
  * Experiments run with `wait: false`, and the driver then waits for the `validate_finished` push. The push may arrive before the `validate.run` reply; the push history covers that.
  * If the session is lost mid-run (disconnect, malformed frame, `busy`, game not answering), it reconnects up to `reconnect_attempts` times and recovers the result only from `validate.results` plus a readable result file (a relative path is resolved against `config.game_dir`; the document is seed-redacted without SEED). When the run has finished but its result cannot be read, it fails at once with `PracticeDriverError(code="result_unreadable")` instead of waiting for a push that went to the dead session. Every other oracle failure, including `connect`/`subscribe` in `start()`, becomes `PracticeDriverError`; refusals stay NotConfigured. On its own timeout it calls `validate.abort`.
  * `param_policy="declared"` (the default) forwards only the params the mod's experiment declares in `validate.list`. The validation scenarios pass their RCON procedure's parameters (`origin`, `landing_y` ...), which the mod's experiments do not define. Keys left out are named in `ScenarioRun.notes`.
  * `INTEGRATED_WORLD` is claimed only when `state.world.dedicated` is false. `WORLD_ROTATION` is never claimed: the oracle cannot create worlds.
  * `wait_ticks` polls `world_time`. A paused or frozen world raises `PracticeDriverError("stalled")` rather than hanging.
* **`ScenarioDefinition.set_piece`** is `bool | str`. The real `scenarios.json` uses a boolean flag where PROTOCOL.md shows a set-piece id; a test parses the real catalogue (25 scenarios).
* **`/rsgp` command values.** `--param k=v` values are compact JSON and must be one token, because the mod splits flags on whitespace. A mark value and `validate` params are greedy arguments that the mod parses as JSON, so they may contain spaces. Newlines are impossible (`ensure_ascii` JSON) and refused in raw command lines.
* **Detection.**
  * Blocking findings: the game marker, a loadable mod jar (matched by `fabric.mod.json` id *or* by the mod's package, resources or mixin config, so a jar with an edited id is still found; nested jar-in-jar `META-INF/jars/*.jar` entries are inspected recursively up to depth 2, and a nested jar that cannot be inspected is unreadable), an unreadable jar in `mods/` (fail closed), the world marker of the world being certified, a world to certify that is missing or has no `level.dat` (`world_missing`; the CLI returns 2 for a `--world` that is not a directory), and the `RSG PRACTICE` announcement in a window title or the F3 column.
  * Warnings: a `.jar.disabled` copy, `config/rsg-practice.json`, the `rsg-practice/` output directory, and old practice worlds under `saves/` (a ruleset run uses a new world).
  * The real built jar (`mods/rsg-practice/build/libs/rsg-practice-0.1.0.jar`) is detected in a test.

## Untested until enabled

* Any session with a live rsg-practice build, the client included: the hello against a real `OracleSession`, state ops from a loaded world, events, labels with real frames, lockstep stepping, experiments and scenarios. `PracticeOracleClient`, `PracticeModDriver`, `PracticeClientOracleSource`, `PracticeScenarios`, `practice_tick_stepper` and `PracticeTrainingLink` carry `@untested` markers saying so (the training ones name the lockstep requirements: tick.enabled, integrated cheats world, LAN closed, uncapped FPS).
* The mid-session `ruleset_run` frame and the `as_player` wire shape are modelled on `OracleServer.java` / `OracleOps.java`; only the fake server has produced them.
* `python -m rsg.practice doctor` against a running game. It is tested here only for the not-configured paths and through `run_doctor` on the fake server.
* Result recovery from a result file on a real game directory (tested with the fake server writing into `tmp_path`).

To enable: build the mod and install it in a separate 1.16.1 instance (docs/PRACTICE_MOD.md). Set `dev_mode` and `oracle.enabled` in `config/rsg-practice.json`, create the world with cheats, and set `RSG_PRACTICE_GAME_DIR` (or `paths.minecraft_dir` for that instance), plus `RSG_PRACTICE_TOKEN` or let the client read the token from that instance's config. Then run `python -m rsg.practice doctor --mode validation`.

## Config

`RSG_PRACTICE_PORT` must be an integer in 1024..65535 (the mod's `oracle.port` range); anything else is NotConfigured naming the variable, never a pydantic traceback in `doctor`.

## Core change requests

1. **Add `rsg.practice` to the agent and evaluator import denylists** (`rsg/core/guards.py`). The ruleset AGENT must never import this privileged client. The import guard currently does not cover it, and only this package's own import-time check refuses it. Proposed:

   ```python
   AGENT_FORBIDDEN_MODULES: tuple[str, ...] = (
       ...,
       "rsg.validation",
       "rsg.training",
       "rsg.practice",          # rsg-practice mod client: unfiltered state, commands, tick control
       ...,
   )
   EVALUATOR_FORBIDDEN_MODULES: tuple[str, ...] = (
       ...,
       "rsg.bodies",
       "rsg.practice",          # the evaluator during a ruleset run has no business with the practice mod
   )
   ```

2. **Practice-mod detection in the pre-run checks** (runner, before `install_process_guards`). Because of request 1, the agent process cannot import `rsg.practice.detect` itself. The runner should spawn the scan in a child process while it may still look at the instance:

   ```python
   # rsg/runner (pre-run, RULESET_* only, before install_process_guards)
   import subprocess, sys
   r = subprocess.run([sys.executable, "-m", "rsg.practice.detect", "--game-dir", str(settings.paths.minecraft_dir), "--json"],
                      capture_output=True, text=True, timeout=120)
   if r.returncode != 0:  # 3 = practice mod / markers found, 2 = bad game dir; anything else is a failed check
       raise RulesetViolation(f"rsg-practice preflight refused the run:\n{r.stdout}{r.stderr}")
   ```

   Pass the client window title with `--title` when the shell has found the window. The scan is stdlib + pydantic + `rsg.core` only. If the core owner prefers no subprocess, `detect.scan_game_dir` and `inspect_jar` are about 80 self-contained lines and can be vendored into `rsg.core.guards` as `practice_preflight(game_dir)`.

3. **Ruleset sentinel around every ruleset run** (runner). Create `<gamedir>/rsg-ruleset-run.lock` before launching or attaching to the game and remove it afterwards: `python -m rsg.practice sentinel create|remove --game-dir DIR --run-id ID`, or vendor `detect.RulesetSentinel`. With the lock present the mod refuses to start, and this client refuses any session whose gates report `ruleset_run`.

4. **Window title regex** (`rsg/core/config.py`, `InputConfig.window_title_regex`). The default `^Minecraft\*? 1\.16\.1` also matches a practice client (`Minecraft* 1.16.1 - Singleplayer | RSG PRACTICE`). Proposed default: `^(?!.*RSG PRACTICE)Minecraft\*? 1\.16\.1`, so PixelBody's window finder can never attach to a practice client.

5. **A `practice` section in Settings** (`rsg/core/config.py`) plus an `ENABLEMENT` row. `Settings` rejects unknown `RSG__*` overrides, so this module reads its own env vars today. Proposed:

   ```python
   class PracticeConfig(BaseModel):
       model_config = ConfigDict(extra="forbid")
       game_dir: Path | None = None          # practice instance (never the ruleset instance)
       oracle_port: int = 47615
       token_env: str = "RSG_PRACTICE_TOKEN"
   class Settings(BaseModel):
       ...
       practice: PracticeConfig = Field(default_factory=PracticeConfig)

   EnableItem(component="practice.oracle", config_key="practice.game_dir", env_var="RSG_PRACTICE_TOKEN",
              check="python -m rsg.practice doctor connects (protocol 1, Minecraft 1.16.1, read gate open)",
              blocks="practice-mod validation driver, practice OracleSource, practice labels / tick stepping",
              anchor="practice-mod")
   ```

   `PracticeClientConfig.from_settings` would then read `settings.practice` first.

6. **Optional: `Channel.PRACTICE_ORACLE`** (seconds PRACTICE_MOD.md request 5 and eval.md request 4), granted to VALIDATOR, TEACHER and TRAINER. The client's `REQUIRED_CHANNELS` and `OP_TABLE` state entries would switch from `MINEFLAYER_STATE_FULL`, a one-line change in each.

7. **docs/ENABLING.md**: add a "practice-mod" section, the anchor named in request 5, with the enabling steps above.

## Requests to other modules (not core)

* **perception_overlay**: report the F3 tag line `RSG PRACTICE <version> ...` (appended after the vanilla lines) as an extra (for example `perception.practice_mod_tag`). The runner can then feed it to `detect.scan_announcements(f3_lines=...)` and refuse the run.
* **runner**: wire requests 2 and 3; in EVAL_POSTRUN call `detect.require_certifiable_world(world_dir)`. The eval module's `WorldFileOracle` already flags `PRACTICE_WORLD_MARKER`.
