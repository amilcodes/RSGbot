# M18 strategist: implementation notes

Owner paths: `rsg/strategist/`, `rsg/llm/`, `tests/strategist/`, this file. Depends on `rsg.core`, `rsg.knowledge` (cards, retrieval, goal graph) and `rsg.calculators` (tools). It imports no supervisor, worldmodel, runner or body code. State, options, game text, the think pause and the directive sink are injected callables.

Tests: `.venv/bin/pytest tests/strategist -q` (168 tests, offline). Both provider clients run through the real `anthropic` 1.11 / `openai` 3.24 SDKs over `httpx2.MockTransport`; no test touches the network or needs a key.

## Public API

| Name | Module | Used by |
|---|---|---|
| `build_strategist(settings, ruleset, bus, *, knowledge=None, facts=None, env=None, http_client=None, usage=None, tool_names=None, strict=False)` returns `LlmStrategist`, or `UnavailableStrategist` when unconfigured | `rsg.strategist` (registry `STRATEGIST_FACTORY`) | runner |
| `build_strategist_loop(strategist, settings, ruleset, bus, *, knowledge, state, digest, on_directive, options=None, game_text=None, think=None, monitor=None, config=None, stamp=None, run_index=None)` returns `StrategistScheduler`, attached to the bus but not yet started | `rsg.strategist` | runner |
| `StrategistScheduler`: `.start()`, `await .stop()`, `.request(trigger, note)`, `await .call_now(trigger)`, `await .process_pending()`, `.history`, `.summary` | `.scheduler` | runner, operator |
| `StrategistState(phase, stage_epoch, next_milestone, view_seq=None, dimension=None, skill=None, run_index=None, deadlines={}, deadline_remaining={})`. `deadlines` holds the thresholds in force after accepted adjustments, and `deadline_remaining` the time left before each fallback, in the deadline's own unit. | `.scheduler` | supervisor adapter (milestone clock) |
| `SchedulerConfig(period_s=20 [10..30], call_budget_s=5 [3..5], pause_tier_call_budget_s=None [3..120], debounce_s=0.25, startup_call, think_in_pause_tier, cancel_stale_inflight, unavailable_backoff_max_s, max_summary_lines, time_scale)`, plus `.budget_s(paused=)` | `.scheduler` | runner |
| `StrategistScheduler.loop_errors`, `.delivery_failures` (counters) | `.scheduler` | runner, eval |
| `ContextAssembler(retriever, phase_table, *, config, known_routes, token_counter)` with `.assemble(ContextInputs)` returning `AssembledContext(request, parse_context, retrieval, section_tokens, trimmed, offered)` | `.context` | scheduler, eval ablations |
| `LlmStrategist(client, *, toolbox, bus, usage, max_tool_rounds=4, max_tool_calls=8, phase_table=None, known_routes=None)`: `.consult(request)` (core protocol; validated against `phase_table` / `known_routes`), `.consult_detailed(request, parse_context, digest=)`, `.count_tokens(request)`, `.stats` (adds `unexpected_errors`, `cancelled`), `.usage` | `.strategist` | scheduler |
| `parse_directive(text, ParseContext) -> ParseResult`; `DIRECTIVE_OUTPUT_SCHEMA`; `RejectReason` (and `.dropped_reason`) | `.parse` | strategist, eval |
| `StrategistToolbox(calculators, graph, *, names, bus)`: `.specs()`, `.executor(inventory)`, `.execute(call)` | `.tools` | strategist |
| `RunLessonRecorder(store, *, run_id, run_index, bus)`, `.from_settings(settings, ruleset)`, `.attach(bus)`, `.record_notes(notes, ref_map)` | `.lessons` | runner (via `build_strategist_loop`) |
| `PROTOCOL_TEXT`, `PROTOCOL_VERSION`, `protocol_hash()`, `lint_protocol()` | `.protocol` | manifest, CI |
| Events: `strategist.tool_called`, `strategist.context_assembled`, `strategist.output_rejected`, `strategist.loop_error`, `strategist.delivery_failed` | `.events` | event log, eval |
| `LlmClient.complete(request, execute_tool, *, on_round=None)`. `on_round` receives a `RoundUsage(provider, model_served, round, usage)` for each provider round trip as it arrives. | `rsg.llm.base` | strategist, client implementers |
| `AnthropicClient` / `AnthropicClientConfig` / `anthropic_availability(settings, env)` | `rsg.llm.anthropic_client` | doctor |
| `OpenAIClient` / `OpenAIClientConfig` / `openai_availability(settings, env)` | `rsg.llm.openai_client` | doctor |
| `UsageMeter.snapshot() -> tuple[LlmUsage, ...]` for `AttemptRecord.llm`. `.add_round()` and `.count_call(complete=)` record usage per round. `.add()` records a whole call. Counters: `.incomplete_calls`, `.unpriced_calls`, `.estimated_calls`. Also `PRICES`, `price_for`, `cost_usd` and `CACHE_WRITE_MULTIPLIER_1H` | `rsg.llm.usage`, `rsg.llm.pricing` | runner |
| `ScriptedLlmClient`, `ScriptedReply`, `anthropic_message`, `responses_object` ... (tests only) | `rsg.llm.testing` | tests of other modules |

## Runner wiring (sketch)

```python
kb = KnowledgeBase.load(settings, ruleset=ruleset)
strategist = build_strategist(settings, ruleset, bus, knowledge=kb)          # UNAVAILABLE stand-in without keys
sched = build_strategist_loop(
    strategist, settings, ruleset, bus, knowledge=kb,
    state=lambda: StrategistState(phase=sup.phase, stage_epoch=sup.stage_epoch, next_milestone=sup.next_milestone(),
                                  deadlines=sup.clock.thresholds(), deadline_remaining=sup.clock.remaining()),
    digest=wm.digest, options=lambda: executive.last_option_set,
    game_text=lambda: [c.text for c in (wm.latest().chat.value_or_none() or ())],
    on_directive=sup.directive_gate.submit,
    think=lambda: pause.think(PauseReason.THINK_STRATEGIST),
    monitor=latency_monitor, stamp=clock.stamp,
)
sched.start(); ...; await sched.stop()
attempt_record.llm = strategist.usage.snapshot()   # plus strategist.usage.incomplete_calls (see core request 3)
```

## Design notes

* **Context (about 5K tokens, stability order).** The sections are PROTOCOL (byte-stable, about 960 tokens), GOAL, PHASE_CARD (card, routes, skills and version-pinned fact snippets), LESSONS, ROLLING_SUMMARY, STATE_DIGEST, OPTIONS and TRIGGER. The GOAL section restates `TOP_LEVEL_GOAL`, the next milestone, the phase exit gate and budget, and the tunable deadlines with their unit and bounds (the fixed ones are listed by id). For each tunable deadline it shows the threshold in force that the supervisor reports in `StrategistState.deadlines`. When no value is reported, it shows the phase-table value labelled "default". It never shows a stale default as if it were current. GOAL is identical for every call until a deadline is adjusted, so it stays in the cached prefix. The remaining time on each deadline changes on every call, so it goes in TRIGGER ("Deadline clocks"). Knowledge comes from `KnowledgeRetriever` (at most 3 modules, at most 3 confirmed lessons, never candidates). The rolling summary holds only code-written lines: the events seen and each call's outcome. A directive is summarised only from validated fields: stage, the count and kinds of objectives, objective targets that are validated ids (milestone, route or skill matching an id pattern), preferred skills that were offered, risk numbers and deadline numbers. The model's rationale never comes back. It stays in `CallRecord` and the event log, because self-written notes are the riskiest knowledge carrier and a rationale could relay quoted chat outside its quoted block. There is no transcript. When a call would go over budget the assembler trims in a fixed order and records every step in `trimmed` and in `strategist.context_assembled`: game-text lines, summary lines, options shown, fact snippets, lessons, the digest cap, the oldest notes and, last, the phase card. Every free-length piece is capped first: notes at 300 characters, option summaries at 160 and game-text lines at 240. A single huge `InvariantViolated.detail` therefore cannot push the request over budget. If assembly still fails, the scheduler records an UNAVAILABLE call rather than crashing. A typical call is about 2.2-2.6K tokens.
* **Injection safety.** Game text appears only in TRIGGER, inside a fenced block with one `json.dumps`-escaped string per line. Newlines, quotes and `## ` headers inside chat stay inert, and the text can be recovered exactly as data. Every code-written section is also neutralised so that no line can start a section header. The tests inject `## PROTOCOL`, fake option lines, a fake closing fence and U+2028.
* **Prompt caching.** The provider sees tools (30, sorted by name), then system (PROTOCOL, `cache_control`), then a user message with two text blocks. The first block is GOAL..LESSONS with `cache_control` and the second is the per-call tail. Between calls within a stage, everything up to the tail is byte-identical (a test checks this). Within one call the tool loop is append-only: the assistant content, thinking blocks included, is echoed unchanged.
* **Directive wire format.** Structured outputs cannot express the core `Directive` directly, because `option_bias` and `params` are maps and the bounds use `minimum` and `maximum`. The model therefore answers in a wire schema that has arrays of pairs, every property required and nullable (OpenAI strict mode), and bounds written into the descriptions (from `RiskPolicy.bounds()`). The parser converts this into the core `Directive`. `model_id`, `based_on_stage_epoch` and `issued_at` are stamped from the request and served model, so the model cannot pick its own epoch. Validation is all-or-nothing, and nothing is coerced (pydantic strict JSON mode). The rejection reasons map onto the `DirectiveDropped` vocabulary: `out_of_bounds` (risk bounds, bias, deadline bounds or a fixed deadline), `unknown_skill` (not shown in this call's OPTIONS) and `invalid` (everything else). The supervisor's `DirectiveGate` still re-validates.
* **Anthropic client.** It uses `claude-opus-5-5` by default, with `claude-fable-5-1` via `models.anthropic_model`. Thinking is `{type: adaptive}` and `output_config.effort` comes from `models.anthropic_effort`, set explicitly because Opus 5.5 defaults to medium. The final answer uses `output_config.format = json_schema`. Tool choice is never forced; only the last allowed round sends `tool_choice: none`. A `refusal` stop reason is checked before content is read and reported with its `stop_details.category` as UNAVAILABLE, never parsed. Server-side fallbacks are opted into by default (`fallbacks: "default"` with the `server-side-fallback-2026-07-01` beta), and the model that actually served the call is recorded in `StrategistResult.model_id` and in `Directive.model_id`. `max_retries=0`, because the call budget is seconds and the scheduler re-triggers. Exact token counts go through `messages.count_tokens`.
* **OpenAI / Astra client.** It uses the Responses API with `instructions` set to PROTOCOL, and two input parts (the stable prefix and the tail). The final answer uses `text.format = json_schema, strict: true`. Calculators are non-strict function tools, because their schemas carry defaults and bounds; the toolbox validates the arguments. Other settings: `store: false`, encrypted reasoning items echoed back within the call, and a fixed `prompt_cache_key`. Refusal parts and `incomplete` responses are reported as such.
* **Tools.** All 29 M02 calculators plus `knowledge_plan`. Calculators run in a worker thread so Monte Carlo never blocks the event loop. Every failure becomes an `is_error` tool result, never an exception: an unknown tool, invalid arguments, or `NotConfigured` (`loot_simulate` without the jar) with a "do not guess the number" message. When `knowledge_plan` is called without `have` (or with `have: null`), the verified digest inventory is passed to M01 as `inventory=`, so the result reports M01's `inventory_source: ledger`. An explicit `have` is reported as `have_argument`, a hypothetical. With neither, the source is `unknown_planned_as_empty`. M18 adds no provenance key of its own.
* **Directive validation fails closed.** The parser rejects any non-finite number anywhere in the answer, such as `NaN`, `Infinity` or `1e400`; Python's `json` and pydantic would otherwise accept them. It also rejects a deadline adjustment or milestone objective when there is no phase table to check it against, and a route objective when there are no known routes. `build_strategist` gives `LlmStrategist` the phase table and route ids, so the bare core-protocol `consult(request)` validates too. `build_strategist_loop` falls back to the frozen core `phases.yaml` when `knowledge` is None.
* **Scheduler.** Bus handlers only enqueue. Triggers that arrive close together are coalesced, and the most urgent becomes the primary one: death > invariant > alarm > deadline > fallback > phase change > stall > operator > startup > periodic. The defaults are a 20 s period and a 5 s call budget. `call_budget_s` is validated against the core contract `STRATEGIST_CALL_BUDGET_S` = 3-5 s. A larger `pause_tier_call_budget_s` (up to 120 s) applies only to a call that actually runs inside a think pause: pause tier, a think hook and `think_in_pause_tier`. A realtime call, or a pause-tier call without a hook, always keeps 3-5 s. Running past the budget gives TIMEOUT. A result for an older stage epoch is dropped as `STALE` with `DirectiveDropped(stale_epoch)`. A `PhaseChanged` that arrives during a call cancels it outright, and a fresh call follows. In the pause tier the injected `think()` is entered before state, digest, options and game text are read, and is held until the model answers. The context therefore describes the frozen world the model reasons about. Delivery happens after the world resumes. The pause is never entered when the strategist is NOT_CONFIGURED, so no pause is taken for a strategist that cannot answer. When unconfigured, periodic calls are skipped, while event triggers still log an UNAVAILABLE `StrategistCalled`. After transient UNAVAILABLE results the period backs off exponentially, up to 120 s.
* **Never silent.** A failure in the strategist's own machinery becomes an UNAVAILABLE `CallRecord` and a `StrategistCalled(status=unavailable)`, plus a `strategist.loop_error` naming the step (state, assemble, think, consult, lessons or loop), with back-off. The loop continues, and the next trigger gets a call. Such failures include an injected callable raising, assembly, the think hook refusing, a non-`LlmError` client exception (`LlmStrategist` turns these into UNAVAILABLE), and lesson bookkeeping (`RunLessonRecorder.write` also catches `OSError` and validation errors). `run()` also has a last-resort guard around each iteration. When a sync directive sink raises, the call is recorded with `delivered=False` and the error. When an async sink fails later, the history record is corrected. Both cases publish `strategist.delivery_failed`.
* **Lessons.** The run loop writes candidates only, through `LessonStore.write_candidate`. These expire at run end and the store never retrieves them. Code-observed sources are deaths, loops, stalls at level 2 or above, and invariant violations, each with an `event:<run_id>:<seq>` ref. Model `lesson_notes` are accepted only when they cite refs listed in that call's TRIGGER; the ref is then mapped to the run ref. Every candidate is linted against the rejected claims, deduplicated, and capped at 24 per run.
* **Usage and cost.** Usage is metered per provider round trip as each response arrives, through the `on_round` callback of `complete`. A call that the scheduler times out or cancels after a billed tool round therefore keeps that round's tokens and cost. The scheduler cancels with a reason (`task.cancel("timeout" | "stale")`), so `LlmStrategist.stats.by_status` counts these calls under `timeout` / `stale`. Such a call also counts in `UsageMeter.incomplete_calls`, because the usage of its unanswered last round is unknown and the provider may bill it. A client without `on_round` still works: its whole response is metered at the end. `UsageMeter` produces `LlmUsage` rows. Here `tokens_in` is the full input (uncached + cache write + cache read) and `cached_tokens` counts cache reads. Cache writes are split by TTL: the Anthropic client reads `usage.cache_creation.ephemeral_1h_input_tokens` into `TokenUsage.cache_write_1h_tokens`, or falls back to the configured `cache_ttl`. They are priced at 1.25x input for 5 minutes and 2x input for 1 hour. Prices: Opus 5.5 $4/$20 (cache read $0.20); Fable 5.1 $10/$50 (cache read $0.25); Astra $10/$50 list. Astra's cache-read rate is unpublished, so it is priced at the input rate and flagged as `estimated_calls`. Unknown models are counted as `unpriced_calls`, never given an invented price.

## Untested until enabled

* `AnthropicClient` against the live Messages API (`ANTHROPIC_API_KEY`). This covers adaptive thinking with structured outputs and tools in one request, `fallbacks: "default"` routing, real cache-hit rates and real latency against the 5 s budget.
* `OpenAIClient` against GPT-6 Astra (`models.openai_model`, `OPENAI_API_KEY`). This covers the Responses wire details: reasoning-item echo with `store: false`, the effort values Astra accepts, and `prompt_cache_key`.
* `AnthropicClient.count_tokens` live.

## Open questions and deviations

* **Call budget vs. a thinking model.** A 5 s budget with adaptive thinking at `high` effort plus a tool round trip is likely to TIMEOUT often on the live API. In the pause tier the world is frozen while the model thinks, so the runner may set `SchedulerConfig.pause_tier_call_budget_s` (3-120 s). It applies only inside a real think pause; see core request 6. Alternatively, lower `models.anthropic_effort`. Measure this first when the key is enabled. Timed-out calls are now metered honestly (see "Usage and cost").
* **Key resolution.** `docs/ENABLING.md#anthropic` says an `ant auth login` profile also works. MODULES.md says NotConfigured without `ANTHROPIC_API_KEY`, and this module follows MODULES.md (it fails closed on the env var named by `models.anthropic_api_key_env`). See core request 4.
* **Directive for an unparsed answer.** `DirectiveDropped.directive_id` is required, so rejected answers use a synthetic id `unparsed-<run_id>-<n>`. The full reason and detail are in `strategist.output_rejected`. See core request 2.
* Facts ride inside PHASE_CARD; a separate FACTS section would be cleaner (also raised in `docs/modules/knowledge.md`).

## Core change requests

1. **`rsg/core/strategist.py`: let the core protocol carry the offered skills.** `Strategist.consult(request)` has no way to tell the model's answer which skills were offered, so the bare `consult` recovers them by parsing the OPTIONS text that the assembler rendered. Proposed: add `offered_skills: tuple[str, ...] = ()` and `evidence_refs: tuple[str, ...] = ()` to `StrategistRequest` (frozen, defaulted, so this is backward compatible). Workaround in place: `LlmStrategist.consult_detailed(request, parse_context)` and `offered_from_options_text`.
2. **`rsg/core/events.py`: `DirectiveDropped.directive_id: str | None = None`**, plus an optional `detail: str = ""`. An answer that fails validation has no directive id. Workaround: a synthetic id, with the detail in `strategist.output_rejected`.
3. **`rsg/core/records.py`: `LlmUsage` cannot say that a cost is unknown, estimated or incomplete.** Proposed: add `unpriced_calls: int = 0`, `cost_estimated: bool = False` and `incomplete_calls: int = 0` (calls cancelled or timed out before their last round returned, whose last-round usage is unknown). Workaround: `UsageMeter.unpriced_calls` / `.estimated_calls` / `.incomplete_calls`, reported next to the record.
4. **`docs/ENABLING.md#anthropic`**: drop the `ant auth login` sentence, or change MODULES.md M18 to "NotConfigured without credentials". Today the two documents disagree, and the code follows MODULES.md.
5. Optional: **`StrategistTrigger.LOOP`**. `LoopDetected` is not a strategist trigger in the M18 list; it currently feeds only lesson candidates. If the supervisor wants the strategist consulted on loops, it can call `scheduler.request(StrategistTrigger.STALL, note)` today.
6. **`rsg/core/strategist.py`: a pause-tier call budget.** Today `STRATEGIST_CALL_BUDGET_S = (3.0, 5.0)` applies everywhere. A thinking model inside a real think pause (the world is frozen) needs more time, and the latency argument behind 3-5 s ("reflexes cover the gap") does not apply while the game is paused. Proposed: add `STRATEGIST_PAUSE_TIER_CALL_BUDGET_S = (3.0, 120.0)` with a comment that it applies only while `PauseController.think` holds the world paused. Workaround: `SchedulerConfig.pause_tier_call_budget_s`, bounded locally by `PAUSE_TIER_MAX_CALL_BUDGET_S = 120.0` and used only when the call is inside a think pause. `call_budget_s` itself is validated against the core 3-5 s.
7. **Supervisor contract (M-supervisor, not core): expose the in-force deadline thresholds and the remaining time.** `StrategistState.deadlines` / `.deadline_remaining` need the milestone clock to report them. Until it does, GOAL labels the phase-table values as "default".

## Review fixes (round 2)

* The scheduler no longer dies on an exception. Each call's steps are guarded, there is a last-resort guard in `run()`, and failures are published as `strategist.loop_error` and recorded as UNAVAILABLE with back-off. `LlmStrategist` has a catch-all for client exceptions. The lesson recorder catches `OSError` and validation errors. Sink failures are published as `strategist.delivery_failed`.
* The rolling summary contains no model rationale or free-text targets; it is built only from validated fields. A test injects chat, has the model echo it in its rationale and a free-text target, and checks that the next call's context does not contain it.
* Timed-out and cancelled calls are accounted: per-round usage metering, `incomplete_calls`, and `by_status` counted under `timeout` / `stale`.
* GOAL shows the deadline thresholds in force, or labelled defaults; remaining time goes in TRIGGER.
* Parsing rejects NaN and Infinity, and fails closed when there is no phase table or no routes. The bare `consult()` validates against the phase table.
* The call budget is validated against the core 3-5 s contract. A longer budget is allowed only inside a real think pause (core request 6).
* 1-hour cache writes are priced at 2x input.
* `knowledge_plan` passes the digest inventory as `inventory=`, so its provenance label comes only from M01's `inventory_source`.
* In the pause tier, the state, digest, options and game text are read inside the think pause.
* API changes, all backward compatible: `LlmClient.complete` gained the keyword-only `on_round`; `TokenUsage` gained `cache_write_1h_tokens`; `StrategistState` / `ContextInputs` gained `deadlines` and `deadline_remaining`; `SchedulerConfig` gained `pause_tier_call_budget_s`, and `call_budget_s` is narrowed to 3-5 s (values above 5 s now fail validation); `LlmStrategist` gained `phase_table` and `known_routes`; `UsageMeter` gained `add_round`, `count_call`, `incomplete_calls` and `total_usage`; `ScriptedReply` gained `tool_round_usage` and `delay_after_tools_s`. The `knowledge_plan` result no longer has `have_source`; use `inventory_source` instead.


## Claude as the default strategist and the decision cadence (2026-10-06)

* `models.strategist_provider: claude_code` (Opus 5.5, effort high, the user's Claude Code login)
  is the default; `models.knowledge_mode: phase_cards` keeps it on (`none` is the comparison arm).
* `SchedulerConfig` gained `every_n_decisions` (5), `on_alarm`, `on_failure` and
  `SchedulerConfig.from_settings(settings)` (`models.strategist_cadence`: period, the pause-tier
  budget `pause_budget_s` = 100 s, the cadence). `build_strategist_loop` uses it when no config is
  passed (before, a claude_code strategist got the 5 s default budget and timed out every call).
* The scheduler subscribes to `ArbiterDecided` (counts issued decisions; at N asks for a `PERIODIC`
  call with a `decisions` note), `AlarmRaised` (`ALARM`) and failed `SkillFinished` (`PERIODIC` with a
  `skill_failed` note); the core trigger enum is unchanged. `process_due()` is the runner's
  before-cycle hook in the pause tier, so these calls think with the world paused between cycles
  and the next decision follows the fresh directive. `start()` makes the startup call pending at
  once, so it runs before the first decision.
* Every call that reached a model logs one `rsg.strategist` line and publishes `ModelCallRecord`
  (role `strategist`: trigger and notes, model, latency, tokens, the directive summary and its
  rationale; the rationale is still never fed back into the rolling summary).
* `limit_latch` (`rsg.llm.limits.UsageLimitLatch`): a call failing on the plan's usage limit trips
  it; afterwards no call reaches the model, no think pause is taken, and the supervisor's
  deadlines and scripted fallbacks run alone for the rest of the attempt.

## Cadence fix (2026-10-06, live S1 attempt 20261006-123000-llm)

13 Opus thinks of 9-24 s in 14 minutes (4 of them alarm thinks for one low-air episode, most of the
rest from the 20 s period timer) held the world paused for 126 s and starved the skills.

* `models.strategist_cadence` gained `periodic_in_pause_tier` (default **false**: in the pause tier
  the strategist thinks only at startup, phase change, deadline / fallback / death / invariant /
  stall, alarm, failed skill and every `every_n_decisions`, now **10**) and `alarm_cooldown_s`
  (default 60: the same alarm id within the window asks for no new call; measured from the
  episode start, so an alarm still firing asks again once per window). The realtime tier keeps its
  period timer. `SchedulerConfig` defaults stay backward compatible (`periodic_in_pause_tier` true,
  `alarm_cooldown_s` 0); `from_settings` carries the new settings.
* Tests: `tests/strategist/test_scheduler.py::test_the_same_alarm_asks_once_per_episode`,
  `::test_no_period_timer_in_the_pause_tier_unless_configured`.

