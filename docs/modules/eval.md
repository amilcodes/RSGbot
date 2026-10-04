# M19 eval: implementation notes

Owner paths: `rsg/eval/`, `tests/eval/`, this file. Depends on `rsg.core` only. It imports no strategist, supervisor, skills, motor, perception, bodies, worldmodel or arbiter code, so the evaluator process passes the EVALUATOR import guard. The agent can never import `rsg.eval`, because it is on `AGENT_FORBIDDEN_MODULES`.

Tests: `.venv/bin/pytest tests/eval -q` gives 204 passed and 3 skipped. The skipped tests are `untested_integration` tests that need a real save, OBS, or SpeedRunIGT records. The core suite stays green.

## What is here

| File | Contents |
|---|---|
| `benchmarks.py` | `Benchmarks.load()` / `load()` give a typed view of `rsg/core/data/benchmarks.yaml`: `PassBar` per tier, `EloBandTable` (seconds, fastest band first), `DeathPrior`, the six builds, the ablation catalogue and the fast-mode track. It validates `phase_to_segment` against `PhaseId` and the table's segments. Also `parse_mmss` and `format_mmss`. |
| `sources.py` | **The pluggable `OracleSource` protocol.** Typed truth records: `WorldTruth`, `PlayerTruth`, `AdvancementTruth`, `StatsTruth`, `StructureTruth` (with `BoundingBox`, `BastionType`, portal room), `EyeTargetTruth`, `DragonTruth`, `ScenarioRecordTruth`. Also `OracleFeature`, `StructureQuery`, `filter_structures`, `StructureCoverage` / `chunks_in_disc` and `BaseOracleSource`, whose features all raise `OracleFeatureUnavailable` by default. `PracticeOracleSource` adapts the rsg-practice mod's ops. `WorldTruth` carries the world-generation settings (`generate_features`, `bonus_chest`, overworld generator type and settings, `large_biomes`, biome source). `CHUNK_BLOCKS` is derived from `rsg.core.units`. The `practice_*_from_json` converters follow PROTOCOL.md 6.1 / 9. |
| `oracle.py` | `WorldFileOracle` (needs `WORLD_FILES` and `SEED` tokens) reads level.dat (seed, version, difficulty, allowCommands, game type, rules, DragonFight, and the legacy `RandomSeed` and `DimensionData.1.DragonFight` locations), player data (level.dat `Player` or `playerdata/<uuid>.dat`), advancements, stats, and region-file structure starts. `RegionFile` is a minimal Anvil reader handling gzip, zlib and uncompressed chunks; it skips external `.mcc` chunks explicitly. `structures_from_chunk` reads bastion type from the start-piece template, the stronghold portal room (`shpr`) and the start staircase (`shstart`). The oracle also detects the rsg-practice world marker, reads `WorldGenSettings.dimensions."minecraft:overworld".generator` (and legacy `generatorName`), and records every saved chunk's `Level.Status` for `structure_coverage` / `chunk_statuses`. |
| `logs.py` | `LoggedEvent` is a generic event record. Module-defined kinds stay readable without importing agent modules, and `.typed()` re-types core kinds. `parse_event_lines` keeps every malformed line as a problem rather than dropping it. `RunArtifactReader` (`RUN_LOG_READ`) reads `events.jsonl`, `manifest.json` and `attempt.json`. |
| `evaluator.py` | `StateOutputReader` / `parse_state_output` / `StateTimeline` (evaluator-side pause count, paused time and world exits; UNKNOWN samples never become change points; the world-load pause is counted separately as `load_pauses`). `SpeedRunIgtRecordReader` / `parse_speedrunigt_record`. `WriteOnlyResultSink` is hash-chained, append-only (`O_APPEND`) and has no read API. `verify_sink_chain` and `SinkReader` (`RUN_LOG_READ`, post-run) check it. `ObsVideoHook` (`@placeholder`, every exchange bounded by `timeout_s`) and `obs_auth_string`. `VideoProbe` uses lazy cv2. `EvaluatorSession` (any OBS failure only marks video unavailable; the process-guard description goes into the sink) and `EvaluatorReport` (with `guards`). |
| `process.py` | `python -m rsg.eval during` and `python -m rsg.eval postrun`; `evaluator_command`, `postrun_command`, `run_during`, `evaluate_postrun`, `evaluator_ruleset`, `postrun_ruleset`, `EXIT_*` codes. |
| `verify_run.py` | `verify_run(VerifyInputs, VerifyPolicy) -> VerifyReport` (about 45 checks), `apply_verification`, `declaration_hash` / `declaration_hash_line`, `DEFAULT_WORLDGEN` and `MILESTONE_ADVANCEMENTS`. |
| `campaign.py` | `CampaignSpec`, `Campaign` (an append-only ledger, optionally JSONL-persisted), `evaluate_pass_bar` / `PassBarResult` / `PassBarStatus` / `BarKind`, `rehearsal_pass_bar`, `not_configured_status`, `campaign_ruleset`, `manifest_declaration_problems` and `seed_selection_accounting`. |
| `attribution.py` | Phase intervals (from `phase_changed` events, or approximately from splits), `segment_durations`, `compare_segments` / `campaign_split_comparison` (equivalent Elo band per segment), `attribute_deaths` (exact binomial test per prior category, plus per-run rates with Wilson CIs), `death_category(phase, dimension)` and `PHASE_TO_DEATH_CATEGORY`. |
| `ablations.py` | `AblationMatrix` (`.arbiter()`, `.knowledge_x_pause()` (B4), `.pause()`, `.perception_ladder()`), `AblationCell`, `cell_overrides` giving `CellOverrides`, `LADDER_CHANNELS`, and `evaluate_matrix` (Fisher test against the baseline, plus the ladder's max-drop check; ruleset-mode matrices count only verified completions and report `pending_verification` per cell). |
| `field_tests.py` | The bastion-finder field test (B2): `BastionFinderTrial`, `BearingClaim`, `FieldTestConfig`, `score_trial` (labels TP, FP_NO_BASTION, FP_WRONG_BEARING, FN and TN), `summarize` (headline = first claim per seed; `seeds`, `n_claims`, `claim_counts`), `run_bastion_finder_field_test(trials, resolve_oracle, config)` (scores only trials with complete structure coverage) and `trials_from_events`. |
| `scenarios.py` | `score_scenarios` scores pass rates after retries against `set_piece_pass_rate_after_retries_min`; `meets_target` is `None` below `min_trials` (default `ceil(1/(1-target))`, 100 for B3), and `ci_lower_meets_target` reports the Wilson lower bound. Also `ScenarioCollector` (polls any `OracleSource` with `SCENARIO`) and `scenario_report`. |
| `reports.py` | `build_campaign_report`, `render_campaign_markdown` and `write_report_bundle` (writes `report.json`, `REPORT.md`, `RULESET.md` with the run-id-free declaration hash, and `rulesets/<run_id>.md` per attempt). `declaration_consistency` is the B6 check; `pass_bar_headline` renders `PASS (median target missed)` and labels the B5 rehearsal bar. `six_build_checklist`, `training_spend_allowed`, the verify, field-test, ablation and scenario renderers, and `attempts_table_markdown`, which raises `RegimeMixError` on mixed regimes or tiers. |
| `stats.py` | Wilson interval, exact binomial two-sided p, Fisher exact, quantiles and `min_successes_for_rate`. |
| `testing.py` | `SyntheticWorld` writes 1.16.1-shaped worlds with nbtlib, including region files, `WorldGenSettings.dimensions` and saved chunks without structures (`generate_area`, `generated_chunks` with any `Level.Status`). Also `FixtureOracleSource`, `FakePracticeCaller`, `make_attempt`, `make_timing`, `make_manifest`, `death` and `RunLogBuilder` (built on the real core `Event` classes and `EventBus` sequencing). Other modules may use these. |

## The OracleSource interface (for practice_client, validation and the runner)

```python
class OracleSource(Protocol):
    origin: OracleOrigin            # world_files | practice_mod | fixture
    source_id: str
    def features(self) -> frozenset[OracleFeature]: ...
    def availability(self) -> HealthReport: ...
    async def world(self) -> WorldTruth: ...
    async def player(self) -> PlayerTruth | None: ...
    async def advancements(self) -> dict[str, AdvancementTruth]: ...
    async def stats(self) -> StatsTruth: ...
    async def structures(self, query: StructureQuery) -> list[StructureTruth]: ...
    async def structure_coverage(self, dimension, center, radius_blocks) -> StructureCoverage: ...
    async def eye_target(self, from_pos=None) -> EyeTargetTruth: ...
    async def dragon(self) -> DragonTruth: ...
    async def scenario_record(self, run_id=None) -> ScenarioRecordTruth | None: ...
```

* An unsupported feature raises `OracleFeatureUnavailable`, which subclasses `rsg.core.errors.Unavailable`. A missing dependency raises `NotConfigured`. Unknown fields are `None`. Nothing is fabricated.
* **Structure coverage.** Absence of a structure is truth only when the source shows its list is complete. `BaseOracleSource.structures_exhaustive` (True for fixtures and for `PracticeOracleSource(..., locate=True)`) answers `complete=True`; `WorldFileOracle` answers from the saved chunks (every chunk within the radius at `structure_starts` or later); any other source raises `OracleFeatureUnavailable`.
* **practice_client hookup.** The practice_client module's connected oracle client needs only `async def call(op: str, **args) -> Any`. That returns the response `result` or raises on an error frame, as in the PROTOCOL.md section 13 sketch. Wrap it like this:

  ```python
  rs = active ruleset (VALIDATION/VALIDATOR, TEACHER, or TRAINING)
  src = PracticeOracleSource(client, rs.require(Channel.MINEFLAYER_STATE_FULL), rs.require(Channel.SEED))  # SEED optional
  b2 = PracticeOracleSource(client, rs.require(Channel.MINEFLAYER_STATE_FULL), locate=True)  # for the B2 field test
  ```

  The SEED token is verified against the installed ruleset (`verify_token`), so a token minted from another ruleset raises `CapabilityError`. The ops used are `state.world`, `state.player` (with `inventory=True`), `state.structures` (default) or `structures.locate` (`locate=True`; same args: `kinds`, `dimension`, `from`, `radius_chunks`, `max`), `state.eye_target`, `state.dragon` and `scenario.status`. PROTOCOL.md says `state.structures` never loads structure data, so only `locate=True` is treated as exhaustive (an @untested assumption until the mod runs). Results are re-filtered client-side with `filter_structures`, so the query semantics match the world-file oracle exactly. Without a `SEED` token, `WorldTruth.seed` is always `None`.
* **Feeding the field test.** Call `run_bastion_finder_field_test(trials, resolve_oracle, config)`. `resolve_oracle(trial)` returns, or awaits, the `OracleSource` for that trial's world: a `WorldFileOracle` for post-hoc scoring, or a `PracticeOracleSource` for live practice. A trial whose truth is unavailable, or whose oracle cannot show complete structure coverage within `detection_radius_blocks + structure_margin_blocks` (default margin 128 blocks), is listed in `summary.unscored` and blocks `published`. `published` also needs `n_required` distinct seeds (`world_ref`, else `run_id`), not trials.
* **Feeding scenario scoring.** `ScenarioCollector(source).wait_finished(run_id, timeout_s=...)` returns a finished `ScenarioRecordTruth`, or `None` on timeout. Then call `score_scenarios(records, max_retries=...)`. Retries of one trial are grouped by `params["trial"]`.

## Process model (for the runner, M22)

**Required order** (verify-run depends on it):

1. spawn `during` before the agent's first tick;
2. when the agent logs `run_ended`, create `stop_file` and wait for `during` to exit (State Output must not see the world close before this, or `no_world_exit` fails);
3. then save and quit the world: this is the one `minecraft:leave_game` that `VerifyPolicy.max_leave_game` allows, and it flushes level.dat, stats and advancements (skip the credits with Esc first; `world_ticks_excess_tolerance_s`, 300 s, bounds the post-completion ticks);
4. only then run `postrun` (the world-file oracle reads stale files if the world is still open).

The two processes in detail:

1. **During the run.** Start the evaluator with `subprocess.Popen(evaluator_command(run_id, tier, stop_file, agent_run_log_dir=run_dir))`. `agent_run_log_dir` is mandatory (keyword-only, no default; `--agent-run-log-dir` is required on the CLI). The child does the following:
   * installs `Ruleset.ruleset_run(tier, role=EVALUATOR, run_id=...)` and `install_process_guards(..., agent_run_log_dir=...)`, which make agent internals unimportable and the run-log directory unreadable; the returned description is written into `evaluator_started` and `evaluator_report` (`guards`), and verify-run's required `evaluator_isolation` check needs the run directory under its `fs_guard_roots`;
   * samples State Output and, if configured, starts OBS (any OBS error or a hang beyond 10 s only marks `eval.obs_video` unavailable);
   * appends to `<paths.eval_sink_dir>/<run_id>/sink.jsonl`.

   When the stop file appears, the child reads the SpeedRunIGT record written since its start, writes `evaluator_report` and exits 0 (4 on an internal error). It prints nothing to stdout.
2. **After the run.** Run `postrun_command(run_id, run_dir, world_dir, source_root=..., previous_seeds_file=..., config_hash=settings.config_hash(), declaration=RULESET.md)`, or call `evaluate_postrun(...)` in an `EVAL_POSTRUN` process. The run verified is `run_id` from the command line; the agent's manifest and attempt record must name the same run (`run_id_matches_evaluator`), and the sink's `evaluator_started` must too. Without `config_hash` and `declaration` the run stays unverifiable (`VerifyPolicy.require_config_hash` / `require_declaration`). Exit codes (`process.EXIT_*`):

   | Code | Meaning |
   |---|---|
   | 0 | verified |
   | 1 | rejected |
   | 2 | unverifiable: required evidence missing (also argparse usage errors) |
   | 3 | evaluator sink tampered (chain broken, or its `evaluator_started` names another run) |
   | 4 | evaluator error (any exception; never reported as "rejected") |

   It appends `postrun_verification` and `evaluated_attempt` to the sink, or, when the sink failed verification, to a fresh `postrun.jsonl` beside it (the tampered sink is never appended to). The evaluated attempt has the seed filled in, `verified` set, and the official SpeedRunIGT IGT substituted. The agent's estimate is kept in `notes`. The runner then calls `Campaign.record(evaluated_attempt)`.
3. **Run-directory layout** expected by `RunArtifactReader`: `events.jsonl` (the `JsonlSink` format), `manifest.json` (`RunManifest`) and `attempt.json` (`AttemptRecord`). Other names can be passed explicitly.
4. The post-run step also checks the sink's hash chain and the rsg-practice world marker. That covers PRACTICE_MOD.md request 3: a world carrying `data/rsg_practice.json` fails the `no_practice_mod` check.

## Decisions and deviations

* **verify-run never verifies on missing evidence.** `verified` is `True` only if every *required* check passes. It is `None` (unverifiable) if a required check is UNAVAILABLE, and `False` on any required FAIL. By default the video, the SpeedRunIGT record, State Output, the world files, the sink chain, the config hash, the RULESET.md declaration and the evaluator's isolation guard are all required (`VerifyPolicy`). Without OBS or a video directory, every attempt therefore stays `None` and the pass bar stays INCOMPLETE. This is deliberate: you can relax it per policy, but the relaxation is visible.
* **verify-run identity and ruleset checks.** The evaluator's own run id (`expected_run_id`) and mode (the evaluator report's `mode`, or `expected_mode`) are the authority: `run_id_matches_evaluator`, `evaluator_run_id` and `ruleset_mode` are required. `game_version` (level.dat `Version.Name` and SpeedRunIGT `mc_version` against `GAME_VERSION`), `manifest_game_version`, `default_worldgen` (`DEFAULT_WORLDGEN`: features on, no bonus chest, `minecraft:noise` + `minecraft:overworld`, `vanilla_layered`, no large biomes) and `difficulty_declared` (the manifest ruleset's difficulty; renamed from `difficulty_easy`) are required world checks.
* **verify-run timing.** `realtime_no_pauses` is required for realtime attempts and does not depend on State Output: any agent pause count or paused time, any `pause_started` event or any evaluator-seen thinking pause fails it. The evaluator's count excludes the world-load pause (`load_pauses`). `cap_consistent` FAILs only when the agent's `over_cap` disagrees with the official IGT by more than the IGT tolerance from the cap; inside it is a WARN, because `apply_verification` recomputes `over_cap`. `world_ticks_match_igt` FAILs (required) when the world played more than `world_ticks_excess_tolerance_s` beyond the official IGT (played before the run) and WARNs below it.
* **Declarations (B6).** `Ruleset.ruleset_hash` includes the run id, so the campaign RULESET.md cannot carry any attempt's hash. It carries `Declaration hash (run id excluded): <declaration_hash>` instead, and verify-run's `declaration_hash` check accepts either the manifest's exact `Ruleset hash:` (the per-attempt `rulesets/<run_id>.md`) or that run-id-free hash. Both files pass `postrun --declaration`.
* **Pass bar.** A completion counts only if it is COMPLETED, verified `True` and under the campaign cap. The cap is re-checked from `igt_seconds` against the campaign's declared cap, not only from `timing.over_cap`.
  * A NOT_CONFIGURED attempt leaves the window only when it provably never played (verified `True`, no splits, deaths, seed or terminal phase). An unverified one with no sign of play keeps the bar INCOMPLETE; any other (verified `False`, or with play evidence) counts as a failure. Relabelling a bad world cannot filter seeds.
  * The bar is INVALID if a seed repeats inside the window, a world was reset, an option-set log is missing, the campaign is a smoke run, the cap exceeds the bar's cap, or (when manifests are passed) a window attempt lacks a manifest or its manifest does not carry the campaign declaration.
  * FAIL is declared as soon as the bar is out of reach. PASS is declared only after N attempts with no pending verifications and evaluator-filled seeds.
  * REHEARSAL campaigns are judged on the B5 stage-one bar (`rehearsal_stage1_completion_min`, `BarKind.REHEARSAL_STAGE1`), never the ruleset consistency bar, and the report labels it. They have no verify-run, so unverified completions count (rejected ones never do). OFFLINE_SIM campaigns are NOT_APPLICABLE.
  * The seed-selection regime is NOT_APPLICABLE to the consistency bar, because `resets: none`. It gets `SeedSelectionAccounting` instead: discarded worlds, all wall time, worlds and hours per completion, and completions under 15 and under 10 minutes. Only verified completions count; the rest are `pending_verification`.
  * The realtime median 20-40 minute target is reported as `median_target_met` and, when missed, in `reasons` and as `PASS (median target missed)` in the headline. It is not part of the PASS condition, because `benchmarks.yaml` calls it a target while the bar is completion within the cap.
* **Campaign ledger.** It refuses:
  * another campaign id, regime, tier or source hash (`RegimeMixError` / `CampaignIntegrityError`);
  * a skipped or duplicated index, or a duplicated run id;
  * any reset in the no-reset regime.

  There is no delete. On reload every line is re-admitted, so a line removed after the fact is detected.
* **Death categories.** `PHASE_TO_DEATH_CATEGORY` maps `pearls` to bastion, `nether_search` to nether_before_structure, `exit_locate` to blind_travel, and `end_arrival` / `dragon` to end. `death_category(phase, dimension)` corrects by dimension: an Overworld death in a Nether-category phase (the pearls phase's enderman fallback) is `overworld`, a Nether death in an Overworld-category phase is `nether_before_structure`, any End death is `end`. The prior counts human deaths with *no spawn set*, made while optimising speed; agent deaths cannot yet be split by spawn state (core request 7). Reports say so and compare shares, not absolute rates.
* **Segments.** A segment is compared only when every phase mapped to it has ended. The comparison uses completed attempts by default, because the table is winners' medians. Without an event log, intervals come from splits and are flagged `approximate`.
* **Field-test truth.** Negatives (TN, FP_NO_BASTION) come from absence, so a trial is scored only with complete coverage to R plus `structure_margin_blocks` (default 128 blocks, a conservative evaluation margin for a bastion's reach from its start chunk; it also equals the 8-chunk ring of `structure_starts` chunks the server keeps around full chunks). Headline metrics use the first claim per seed; every claim is in `claim_counts`.
* **Field-test geometry.** "In range" is the horizontal distance to the nearest point of the bastion's bounds. The bearing is measured to the bounds centre. A claim scores TP if it is within tolerance of *any* in-range bastion. The tolerance defaults to 22.5 degrees (one octant), an evaluation parameter that is declared in every report. The detection radius has no default: pass it, or derive it from the declared render distance with `FieldTestConfig.from_render_distance`.
* **Ablations.**
  * Ruleset-mode matrices (B4 defaults to RULESET_PAUSE) count only verified completions and report `pending_verification` per cell; REHEARSAL / OFFLINE_SIM matrices count unverified ones (`count_unverified`, printed in the report). A rejected attempt never counts.
  * A pause ablation on a ruleset matrix runs its `no_pause` cells as RULESET_REALTIME (`AblationMatrix.run_mode`).
  * The perception ladder runs in REHEARSAL. `state_all` uses the `state` body; every other rung uses `hybrid`, with the pixel channels listed in `LADDER_CHANNELS`.
  * The ladder holds while completion is within `hybrid_ladder_max_drop_points` of the all-state rung.
* **SpeedRunIGT and State Output formats.** Neither file schema is formally documented (the research notes say so). The parsers are tolerant: they read `final_igt`, `final_rta`, `retimed_igt`, `is_completed`, `open_lan`, `is_cheat_allowed` and `timelines` as a list or a dict, and keep unknown fields in `raw`. State Output states follow the `wpstateout.txt` convention (`inworld,paused`, ...). Unrecognised content becomes UNKNOWN and is never guessed. Both are covered by `untested_integration` tests that run against real files when env vars are set.
* **World-file field names** follow the 1.16.1 save format. They are exercised against nbtlib-written synthetic worlds, and are untested against a real save until `RSG_TEST_WORLD_DIR` is provided. In particular, the stronghold piece ids `shpr` and `shstart` and the bastion `pool_element.location` path should be confirmed on a real 1.16.1 save.

## Placeholders and untested paths

* `ObsVideoHook` is `@placeholder("eval.obs_video", ...)`. It raises `NotConfigured` until `eval.obs_websocket_url` is set. The obs-websocket v5 Hello, Identify and Request exchange (`_exchange`) is `@untested`; `_request` bounds it with `asyncio.wait_for` (tested with a hanging fake). `obs_auth_string` is unit-tested against the documented algorithm.
* `VideoProbe` uses OpenCV and is tested with a synthetic MJPG clip.
* `test_integration.py` holds the real save, OBS and SpeedRunIGT tests, gated on `RSG_TEST_WORLD_DIR`, `RSG_TEST_OBS_URL` and `RSG_TEST_SPEEDRUNIGT_RECORDS`.

## Requests to other modules

* **M14 / perception (bearing claims for B2).** Publish one event per bearing measurement, for example `nether.bastion_bearing` with fields `origin: [x, y, z]` (Nether F3), `yaw: float | None`, `detected: bool`, `method` and `confidence`. `field_tests.trials_from_events` reads it, along with `perception.bastion_bearing`, and tolerates `position` / `bearing_deg`. `LedgerCommitted.detail` is free text, so it cannot be scored.
* **M22 runner.**
  * Use `evaluator_command` / `postrun_command` and the run-directory layout above.
  * Pass the world folder of the run to `postrun`. The agent must never read it, so the runner resolves it from `paths.minecraft_dir/saves/<world>` only after termination, in the postrun process.
  * Write `attempt_index` and `campaign_id`, and record evaluated attempts in a `Campaign`.
* **M18 / runner (knowledge ablation).** `CellOverrides.knowledge_mode` (`none`, `phase_cards` or `large_static_kb`) has no Settings field yet. Until the core request below lands, the runner should pass it to the strategist directly.

## Core change requests

1. **`Settings.eval.obs_password_env: str = "RSG_OBS_PASSWORD"`** (`rsg/core/config.py`, `EvalConfig`). The obs-websocket password is a secret, and Settings only carries env-var *names*. The hook currently hard-codes `RSG_OBS_PASSWORD` (`evaluator.OBS_PASSWORD_ENV`). Proposed:

   ```python
   class EvalConfig(BaseModel):
       ...
       obs_password_env: str = "RSG_OBS_PASSWORD"
   ```

   Also add `EnableItem(component="eval.obs_video", config_key="eval.obs_websocket_url", env_var="RSG_OBS_PASSWORD", check="obs-websocket 5.x answers Hello/Identify; StartRecord/StopRecord round-trip", blocks="verify-run video check (attempts stay unverifiable)", anchor="evaluator-mods")`.
2. **`AttemptRecord.ruleset_hash: str | None = None`** and **`AttemptRecord.agent_igt_seconds: float | None = None`** (`rsg/core/records.py`).
   * B6 asks for the declaration to be "hash-matched in every attempt record". Today the hash lives only in the manifest, so `reports.declaration_consistency` needs the manifests.
   * When the evaluator substitutes the official IGT, the agent's estimate is kept only as text in `notes`. A typed field would keep both figures machine-readable.
3. **`RunConfig.knowledge_mode: Literal["none", "phase_cards", "large_static_kb"] = "phase_cards"`** (`rsg/core/config.py`). This makes the B4 knowledge axis a Settings override like `models.arbiter` and `run.timing_tier`. `ablations.cell_overrides` would then emit `settings["run.knowledge_mode"]`.
4. **`Channel.PRACTICE_ORACLE`**, granted to VALIDATOR, TEACHER and TRAINER. This seconds PRACTICE_MOD.md's request 4. `PracticeOracleSource.REQUIRED_CHANNELS` would switch from `MINEFLAYER_STATE_FULL` to it, a one-line change here.
5. **A core `BearingClaimed` event** (kind `perception.bearing_claimed`: `structure_kind`, `origin`, `yaw`, `detected`, `method`, `confidence`). The alternative is to bless the M14 event above. Either way the B2 producer and consumer share a typed contract instead of a tolerant reader.
6. **`rsg.core.units.CHUNK_SIZE = 16`** (block width of a chunk). `rsg.eval.sources.CHUNK_BLOCKS` derives it today as `ChunkPos(1, 0).origin_block()[0]`; a named core constant would replace that.
7. **`DeathRecord.spawn_set: bool | None = None`** (`rsg/core/records.py`). The MCSR death prior counts only deaths with no spawn point set; the agent sets spawn deliberately. With the field, `attribute_deaths` would compare only `spawn_set is False` deaths with the prior shares and report the rest separately.
8. **A FactBase fact `bastion.max_extent_blocks`** (horizontal reach of a 1.16.1 bastion's pieces from its start chunk). `FieldTestConfig.structure_margin_blocks` would default to it instead of the declared conservative 128.

## Review fixes (round 2)

Every critical, major and minor finding was fixed; none was rejected. API changes that dependents see:

* `evaluator_command(..., agent_run_log_dir=...)` is now required (keyword-only); `postrun_command` gained `config_hash` and `declaration`; `main` returns `EXIT_*` (3 for a tampered sink, 4 for any error).
* `evaluate_postrun` verifies `ruleset.run_id` (raises `RulesetViolation` for `unassigned`); `PostRunResult` gained `verdict_file` and `sink_tampered`.
* `VerifyInputs` gained `expected_run_id`, `expected_mode` and `agent_run_log_dir`; `VerifyPolicy` gained `require_config_hash`, `require_declaration`, `require_evaluator_isolation` (all default True) and `world_ticks_excess_tolerance_s`. Check `difficulty_easy` is now `difficulty_declared`.
* `OracleSource` gained `structure_coverage`; `BaseOracleSource.structures_exhaustive`; `PracticeOracleSource(..., locate=False)`; `WorldTruth` gained the world-generation fields; `StructureTruth.anchor()` now returns y = 0 (only x / z are used).
* `FieldTestSummary.n` now counts seeds (headline); new `seeds`, `n_claims`, `claim_counts`; `FieldTestConfig.structure_margin_blocks`; `TrialScore.seed_key`.
* `PassBarResult` gained `bar_kind`, `not_configured_counted`, `not_configured_pending`; `evaluate_pass_bar` / `Campaign.evaluate` take `manifests=`; `SeedSelectionAccounting.pending_verification`.
* `ScenarioScore` gained `min_trials` and `ci_lower_meets_target`; `score_scenarios(min_trials=...)`.
* `StateTimelineSummary` gained `load_pauses` and `load_paused_seconds`; `EvaluatorReport.guards`; `WriteOnlyResultSink` / `SinkReader` take `file_name=`.
* `CampaignReport` gained `declaration_hash` and `attempt_declarations`; `campaign_ruleset` moved to `campaign.py` (still importable from `reports`).
