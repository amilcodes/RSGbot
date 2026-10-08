# M17 arbiter: implementation notes

Owner paths: `rsg/arbiter/`, `tests/arbiter/`, this file. Depends on `rsg.core` only. It imports no supervisor, strategist, runner, body, gates or worldmodel code.

Tests: `.venv/bin/pytest tests/arbiter -q` gives 204 passed and 1 skipped (40 of them in `test_llm_arbiter.py`, all offline with a fake provider). The skipped test is the live-Jev `untested_integration` test, which runs only when `RSG_LIVE_JEV` and `TYPESAFE_API_KEY` are set. The core suite stays green.

## What is here

| File | Contents |
|---|---|
| `base.py` | `BaseArbiter` (the one decision template), `CallBuilder` + `CallPolicy` (offered option to `SkillCall`), parameter fillers (`ParamFiller`, `DEFAULT_FILLERS`, objective-scoped), `FailureCooldown`, `ArbiterStats`, `RecentChoice`, `DecisionDraft`, the events `ArbiterInvalidAnswer` (`arbiter.invalid_answer`) and `ArbiterUnavailable` (`arbiter.unavailable`), and `MOTOR_BASE_NAMESPACES` |
| `coded.py` | `CodedScheduler` (the fallback of the LLM picker and the coded comparison arm; `models.arbiter: llm` is the default since 2026-10-06) with `screen()` (the shared safety-first pre-filter, result `Screened`), `CodedSchedulerConfig`, `SafetyRule`, `DEFAULT_SAFETY_RULES`, `SAFETY_TRIGGERS`, `CodedTier`, `COMBAT_TAGS` |
| `random_arbiter.py` | `RandomArbiter(seed)` (the ablation baseline) and `seed_from_run_id` |
| `decision_model.py` | `DecisionModelArbiter` (the shared Jev-style logic), `DecisionModelConfig`, and the `probe()` health check |
| `jev.py` | `JevArbiter` (`@placeholder`, `@untested`): TypeSafe hosted Jev, called directly or through OpenRouter. Also `jev_availability` and `decision_timeout_s` |
| `openjev.py` | `OpenJevArbiter` (`@placeholder`, `@untested`): a self-hosted OpenJev / DiffusionGemma server. Also `openjev_availability` |
| `wire.py` | The decision wire format: `ChoiceQuestion`, `build_request_body`, `detect_dialect`, `resolve_endpoint`, `parse_choice_answer`, `DecisionClient` (httpx, `@untested`), and the errors `DecisionTransportError`, `MalformedResponse` and `InvalidChoice` |
| `text_state.py` | `TextStateRenderer`, `TextState`, `TextStateConfig`, `RULES_TEXT`, `QUESTION_INSTRUCTIONS`, `quote_game_text` |
| `catalog.py` | Safety-skill names taken from core data (the alarm reflexes, invariant actions and survival fallbacks), and `HEALING_OR_SHELTER_SKILLS` (the narrower policy set that may answer low health and is exempt from the health abort) |
| `llm_arbiter.py` | `LlmArbiter` (`models.arbiter: llm`): any `rsg.llm` client picks one gated option per decision in the pause tier, coded screen first, coded scheduler as the fallback. Also `LlmArbiterConfig`, `Cadence`, `ConsultOutcome`, the decision-log event `LlmArbiterDecision` (`arbiter.llm_decision`), `parse_answer`, `answer_schema`, provider resolution (`resolve_llm_client`, `register_llm_provider`) and `llm_arbiter_availability` |
| `factory.py` | `build_arbiter(kind, settings, ruleset, bus, **kw)`, `arbiter_kind`, `arbiter_availability` |
| `testing.py` | Test builders: `offer`, `option_set`, `arbiter_view`, `directive`, `stub_spec`, `registry`, `MockDecisionServer` (an httpx `MockTransport` handler). The eval ablations may use them. |

### Wiring (runner, supervisor)

```python
arbiter = build_arbiter(settings.models.arbiter, settings, ruleset, bus,
                        registry=skill_registry,                 # params validation + default tick budgets + milestone objectives
                        facts=facts, monitor=latency_monitor,      # share the run's LatencyMonitor
                        risk_policy=lambda: directive_gate.policy_in_force)
coded = build_arbiter("coded", settings, ruleset, bus, registry=skill_registry, facts=facts,
                      monitor=latency_monitor, risk_policy=...)    # the executive's fallback
decision = await arbiter.choose(view, directive, option_set)
if decision.status in (ArbiterStatus.UNAVAILABLE, ArbiterStatus.INVALID):
    decision = await coded.choose(view, directive, option_set)
...
arbiter.record_outcome(outcome, view)                              # history and failure cool-down
```

* `build_arbiter` raises `NotConfigured` for an unconfigured `jev` or `openjev`, after publishing `NotConfiguredEncountered`. The runner then keeps the coded scheduler and never fabricates a decision.
* `build_arbiter("random", ...)` needs an explicit `seed` or a ruleset with a real `run_id`. With `run_id == "unassigned"` it raises `NotConfigured("arbiter.random")`, because every random-arm run would otherwise share one seed.
* A ruleset whose role lacks `Channel.LLM_API` (an evaluator) gets `PrivilegedChannelForbidden` for `jev`/`openjev`, after an `ArbiterUnavailable(reason="channel_forbidden")` event. The channel is checked before any configuration or secret is read. `arbiter_availability(kind, settings, env, ruleset=...)` reports such a process as UNAVAILABLE.
* The arbiter publishes `ArbiterDecided` (one per decision) and records `Layer.ARBITER` latency itself. **The executive must not publish `ArbiterDecided` again.** It also publishes `arbiter.invalid_answer` and `arbiter.unavailable`.
* Without `risk_policy`, the fresh directive's bounded `RiskPolicyUpdate` is applied to the playbook defaults. With it, the supervisor's policy in force is authoritative.
* Without `registry`, params are passed through unvalidated and the tick budget is `CallPolicy.default_tick_budget_s` (30 s). Wire the registry in every real run.

## Behaviour common to every arbiter (`BaseArbiter.choose`)

1. A directive for another stage epoch is treated as absent. Its objectives, preferences, bias, risk update and `directive_id` are all dropped.
2. An empty option set gives `NO_OPTION`. So does an option set built for another stage epoch than the view's.
3. `NotConfigured` raised while deciding gives `UNAVAILABLE` plus `NotConfiguredEncountered`. Any other exception gives `UNAVAILABLE` (reason `exception`) and never crashes the executive. Cancellation propagates.
4. `validate_decision` runs on every decision, plus a stage-epoch check of the call. A pick that was not offered becomes `INVALID` with `call=None` and is counted (`stats().invalid`).
5. Wall latency goes into the `LatencyMonitor` (`LatencyAlarm` above 500 ms) and into `ArbiterStats` percentiles.

### Call building (`CallBuilder`)

* **Params.** The option's own params (the generator already merged objective params) are completed key by key, never overwriting, by these fillers in order:
  * directive `skill`-objective params;
  * the top `item_target` objective, when the params model has `item` or `count`;
  * coordinate-book targets. An `explore` or `route` objective whose target is a `CoordKind` value (`bastion`, `ow_portal` ...) fills `x`/`y`/`z`/`entry_id` with the block position of the latest non-retired entry in the current dimension. Explicit `x`/`y`/`z` params on the objective win. With the dimension reading unknown, or a `nether.*`/`overworld.*` skill while in the other dimension, the book contributes nothing.
  * any custom fillers passed in.

  The two objective-derived fillers (item target, coordinates) are **scoped**: they fill only skills matching `CallPolicy.objective_filler_skills` (travel/goto/approach, mine/gather/collect, barter, craft globs) or skills the fresh directive names (a `skill` objective or a preferred skill), and never `CallPolicy.objective_filler_never` (`survival.*`, `reflex.*`, `motor.*`). So `survival.eat` never gets `item=ender_pearl` from a pearl target, and `reflex.retreat_and_eat` is never pointed at the bastion.

  With a registry, the merged dict must validate, with the option's own params as the fallback. Otherwise the option is skipped as unresolvable. A target is never invented: no entry (or no known dimension) means no params, and the option is skipped.
* **Tick budget.** `SkillSpec.default_tick_budget`, capped at `max_tick_budget`.
* **Abort conditions.** `core.health_below(hp=RiskPolicy.retreat_health_hp)` and `core.dead`. The health abort is left off in three cases:
  * `reflex.*` skills (`abort_exempt_namespaces`) and the healing / shelter survival skills (`abort_exempt_skills`: `survival.eat`, `seal_and_eat`, `seal_in`, `sleep_or_seal_in`, `break_line_of_sight`, `reinforce_shelter`), because they are the ones that fix low health. Long survival trips (`survival.death_recovery`, `bank_objectives`, `bank_or_retrieve`, `set_respawn`, `place_spare_kit`) keep the abort;
  * when health is already below the threshold at decision time, because the abort would cancel the call at once (the safety tier and the alarms own that state);
  * `on_unknown` is FALSE by default, because container GUIs hide the HUD and would cancel every crafting call. `CallPolicy(health_abort_on_unknown=True)` flips this.

## CodedScheduler

The tiers below are applied in order. The tier that decided is recorded in `rationale` (`tier=...`) and in `stats().tiers`.

1. **forced**: any option scoring at or above `forced_score_floor` (50). The gates generator gives forced candidates 100, and its penalties and biases never move a score by more than about 3. The best such option is chosen.
2. **safety**: rules in order. The thresholds come from the risk policy in force and from facts, never from literals.
   * `on_fire`: the HUD fire or lava overlay. Chooses `reflex.extinguish`.
   * `creeper_near`: a creeper detection within max(`creeper_retreat_blocks`, fact `creeper.fuse.cancel_blocks`), or the `entity.creeper.primed` subtitle within fact `creeper.fuse.fuse_s`. Chooses `reflex.creeper_evade`, then a break-line-of-sight skill.
   * `low_health`: health below `retreat_health_hp`. Chooses `reflex.retreat_and_eat`, `survival.seal_and_eat`, `survival.eat`, the break-line-of-sight skills or `survival.sleep_or_seal_in`, then any offered skill of `HEALING_OR_SHELTER_SKILLS` (never banking, respawn, spare-kit or corpse-run trips, never unrelated reflexes).
   * `hungry`: hunger below fact `food.regen_min_hunger` (18, so at 17 or below, which matches INV-E). Chooses `survival.eat`.

   Failure cool-down applies here too: a cooling skill is passed over for the rule's next offered skill. The non-urgent `hungry` rule (`SafetyRule.respect_cooldown=True`) is skipped entirely while all its skills cool down, so a failing eat cannot livelock the scheduler; the urgent rules (fire, creeper, low health; `respect_cooldown=False`) still fall back to a cooling skill and say so in the rationale.

   Danger readings count at any confidence. Unknown readings never trigger a rule, because the supervisor's alarms cover unknown vitals.
3. **objective / preferred / bias** (fresh directive only):
   * objectives by priority: `skill` targets by name, `milestone` targets via `SkillSpec.milestones`;
   * then `preferred_skills` in order;
   * then the strongest positive `option_bias`.
4. **phase_default**: the best generator score. Ties are broken by offered order.

Tiers 3 and 4 work on a discretionary pool:

* **No fight below the retreat threshold.** Options whose tags intersect `COMBAT_TAGS` are removed while health is below `retreat_health_hp`, and while health is unknown unless `fight_on_unknown_health=True`. With only fights left the decision is `NO_OPTION` ("no fight below retreat_health_hp"). Forced fights (tier 1) are the supervisor's call and are unaffected. Without this, a fight chosen at 6 hp would run with only `core.dead` as its abort.
* Skills with a failure cool-down are skipped. A cool-down follows a FAILED, UNVERIFIED or UNAVAILABLE outcome for the same skill and params, and lasts 3 IGT seconds. That is rmalde/minecraft-agent's 3 s blacklist, measured in game time so pauses do not consume it. Preemption and cancellation do not count. If every option is cooling down, the pool is used as is. Issued calls are remembered by id (last 256) independently of the 8-entry `recent` history, so an outcome reported many polls later still cools the right `(skill, params)`; an outcome for a call this arbiter never issued (or forgot) cools down every params variant of the skill.
* `*.wait` and `*.idle` skills are skipped while anything else is offered. In the Astra+Jev harness this filter cut waits from 215 to 0.
* **pre_fight**: a combat-tagged pick is swapped for `survival.eat` when hunger is below `pre_fight_min_hunger` ("top up before any fight").

Each directive tier can be switched off in `CodedSchedulerConfig`, so the eval ablations can turn them off independently.

## RandomArbiter

* Uniform over the offered options with resolvable params, from one `random.Random(seed)` stream, so a seed plus the option sequence reproduces every choice.
* The default seed is derived from `ruleset.run_id` and logged in each rationale (`seed=... draw=... index=i/n`).
* It respects forced options by default and shares call building with the coded scheduler, so the ablation isolates the discretionary choice. `respect_forced=False` gives the pure baseline.
* `respect_safety=True` (default) runs the coded screen first: safety rules choose (no draw is spent), and fights are never drawn below the retreat threshold. Cool-downs and the idle filter are not applied, so the draw stays uniform over every safe option. `respect_safety=False` restores the raw baseline.

## Jev-style arbiters (`DecisionModelArbiter`)

* **Never at the motor base.**
  * `motor.*` and `reflex.*` options are never put to the model. If only those are offered, the decision is `UNAVAILABLE` with reason `motor_base_refused`, and no HTTP call is made.
  * `build_arbiter(..., slot=...)` with any layer other than `Layer.ARBITER` raises `ContractViolation` (RC-S11).
* **Coded safety first** (`DecisionModelConfig.coded_safety_first=True`, default). Before the model, `CodedScheduler.screen` runs, as the rmalde/minecraft-agent harness filters options before Jev decides: forced options and safety-rule picks are taken by code (`tier=forced` / `tier=safety`, "model not consulted"); fights below the retreat threshold, options on failure cool-down and idle options are removed while others remain; `record_outcome` feeds the shared cool-down. A model's combat pick is swapped for `survival.eat` below the pre-fight hunger minimum (`tier=pre_fight`). `coded_safety_first=False` switches all of this off for ablations.
* **No model call** is made for forced options, safety picks, or a single eligible option.
* The model sees the top `max_options` (32) options by score, keyed `a0..aN`. The criterion text gives the summary, the skill name, the params, and flags for directive objective, planner-preferred and safety.
* **Strict answers.** A choice outside the keys is `INVALID`: counted, logged with the raw answer, and never repaired by guessing. A structurally broken response, HTTP errors (`auth`, `rate_limited`, `server_error`, `http_<code>`), timeouts and transport errors are `UNAVAILABLE`.
* **Flip damping.** The research reports that about 10% of identical requests flip their top move. When probabilities come back and the previous choice of the same stage epoch is within `stickiness_margin` (0.05) of the top, the previous choice is kept and the rationale says so, unless that previous call was reported FAILED, UNVERIFIED or UNAVAILABLE. `stickiness_margin=0` disables this for ablation.
* **One numbering.** The state is rendered from the same option list the question uses, so with `TextStateConfig(include_options=True)` the OPTIONS lines carry exactly the question's `aK` keys.
* **Health.**
  * `availability()` is UNTESTED once configured.
  * It is DEGRADED after 1 failure and UNAVAILABLE after 3 consecutive failures.
  * After `probe()` it is AVAILABLE, or DEGRADED when over budget. `probe()` is a 2-option typed question: the budget is 500 ms for hosted Jev and 250 ms for OpenJev, as in ENABLING.md.
* **Timeouts.** In the pause tier, 2.0 s for Jev and 1.0 s for OpenJev, because the executive pauses the world around slow decisions. In the realtime tier, the arbiter alarm bound (`settings.latency`, 500 ms).
* The LLM channel must be granted: `ruleset.require(Channel.LLM_API)` runs first in `from_settings`, before configuration or the API key is read, so an evaluator process cannot build one.

### Wire formats (`wire.py`)

Request (identical for every dialect):

```json
{"model": "typesafe/jev-1.13", "state": "<stable-first text>",
 "questions": {"action": {"type": "choice", "instructions": "...", "criteria": {"a0": "...", "a1": "..."}}}}
```

* **OpenRouter.** Used when `models.jev_endpoint` has an `openrouter.ai` host.
  * The request is `POST <host>/api/alpha/decisions` (a bare host gets this path) with `Authorization: Bearer <key>` and `X-Title: rsg-agent`.
  * The default model is `typesafe/jev-1.13`.
  * The answer is read at `answers.action.choice`, as `models.mjs` does in rmalde/minecraft-agent.
  * To use an OpenRouter key, set `models.jev_api_key_env: OPENROUTER_API_KEY`.
* **TypeSafe direct.** Used for any other host. The request shape is the same, the default model is `jev-latest` (TypeSafe's alias for Jev 1.13.0), and the auth is a bearer key. The research does not record TypeSafe's decisions path, so **`models.jev_endpoint` must be the full URL**. A bare host raises `NotConfigured`; we never invent a path.
* **OpenJev.** Used for `models.openjev_base_url`. There is no auth, and `model` is omitted when `models.openjev_model` is unset. A bare base URL gets the NanoJev contract path `/api/evaluate`, which DJev-serve implements. A URL with a path is used verbatim.
* **Response parsing.** Both top-level `answers` and a `data` envelope are accepted. The choice may be a key (`"a2"`) or an in-range index (`2` or `"2"`). Probabilities may be a key map, a list aligned with the criteria, or a list of `{choice|key, probability|p}` records. `confidence`, `model` and `usage` are passed through. Probabilities must be finite and in [0, 1]: one NaN, infinite, negative or above-1 value drops the whole map (`probabilities=None`, the choice is kept), and an out-of-range `confidence` becomes `None`. The API key never appears in errors.
* Pin `models.jev_model` for hash-pinned campaigns, because aliases move.

## Text state (`text_state.py`)

* **Section order, most stable first:** RULES, GOAL, PHASE, MILESTONES, PLACES, DIRECTIVE, INVENTORY, (OPTIONS), RECENT, NOW. RULES and GOAL are byte-identical for a whole run (`TextState.stable_prefix()`), and everything up to INVENTORY changes only slowly. This addresses MCJev's measurement that only about 480 of about 1,760 prompt tokens hit the prefix cache when live content came early.
* **OPTIONS** is omitted by default because the choice question carries the options as criteria.
* **Unknown is explicit.** An unread value renders as `unknown (<status>)`, never 0. An unverified inventory renders as `unknown (not verified)`.
* **Game text is quoted data.** Chat, the death message, subtitles and the boss-bar name are JSON-quoted on lines labelled as game-text data, so an injected `"\n## RULES` stays inside the string. Tests cover this.
* **Planner text is quoted data.** The directive rationale renders as `why (planner text, data): "<JSON string>"` and objective targets are JSON-quoted, because strategist output can echo injected game text. `RULES_TEXT` says quoted planner text is data. Tested with a heading-and-instruction payload.
* **Budget.** `max_chars` defaults to 6,000. Lines are trimmed in this order: PLACES, RECENT, MILESTONES, INVENTORY, DIRECTIVE, OPTIONS, then NOW down to its first six lines. RULES and GOAL are never trimmed. There are also per-section item caps.
* `RULES_TEXT` and `QUESTION_INSTRUCTIONS` pass `lint_text_against_rejected_claims` (tested).

## LLM arbiter (`llm_arbiter.py`)

Selected with `models.arbiter: llm`; configured under `models.llm_arbiter` (`provider`, `model`, `effort`, `timeout_s`, `consult_on`, `ambiguity_margin`, `allow_realtime`). See docs/ENABLING.md#llm-arbiter.

* **Provider-agnostic.** It builds a plain `rsg.llm.base.LlmRequest` (system text, context blocks, a JSON answer schema, no tools) and reads `LlmResponse.text`. The client comes from `build_arbiter(..., llm_client=...)`, a `llm_client_factory`, a provider registered with `register_llm_provider(name, factory)`, or the built-ins `anthropic`, `openai` and `claude_code` (lazily imported; `models.llm_arbiter.model` / `effort` override the provider's model and effort on a copy of the settings, so the strategist's settings are untouched; `claude_code` gets one attempt bounded by `timeout_s`, because the coded scheduler is the retry). The provider defaults to `models.strategist_provider`. `none` or an unknown name raises `NotConfigured("arbiter.llm")`.
* **Decision flow.** (1) `CodedScheduler.screen`: forced and safety picks are code's, with no model call; fights below the retreat threshold, cooled-down and idle options leave the pool. (2) The coded scheduler's own pick (`decide_sync`) is computed: it is the cadence reference and the fallback. (3) `motor.*`/`reflex.*` are never put to the model; no eligible option, or one, means the coded pick. (4) Cadence. (5) The model is asked; the answer is validated; a valid choice gets the shared call building and the pre-fight swap.
* **Prompt (stable first).** System: `RULES_TEXT` + `ANSWER_PROTOCOL`. Blocks: `GOAL`, `PHASE_CARD` (the cache breakpoint; injected as `phase_card=lambda phase: deck.card(phase)` because the arbiter may not import `rsg.knowledge`; without it the block says so), then the existing text-state sections `PHASE`, `MILESTONES`, `PLACES`, `DIRECTIVE`, `INVENTORY`, then `OPTIONS` (eligible options only, keys `a0..aN`, summary, skill id, params, directive / planner / safety flags, and an "information action" label for offered skills matching `info_skills`), `RECENT`, `NOW`, and `QUESTION` (instructions, why the model is consulted, the coded default). Game text and planner text keep their JSON-quoted data lines.
* **Strict answers.** `{"choice": "aK", "rationale": "..."}`. A bare object, a fenced ```json block or the outermost `{...}` of prose is accepted; the choice is only stripped, never repaired (a skill name or an index is invalid). Answers over `max_answer_chars` (4,000) are not searched.
* **Fallback, logged, never executed.** Invalid and unparseable answers publish `ArbiterInvalidAnswer` (label `llm`); refusals, truncation, provider errors and timeouts (`asyncio.wait_for(timeout_s)`) are logged. In every case the coded pick is issued with `tier=coded_fallback` and the reason in the rationale. The decision status stays OK, so the executive's own fallback is not needed. After `backoff_after_failures` (3) consecutive provider failures the next `backoff_decisions` (5) decisions skip the model (`skipped_backoff`). Health is DEGRADED while failures are counted.
* **Cadence** (`consult_on`, any combination): `every`; `ambiguous` (the coded pick came from `phase_default` and the runner-up's score is within `ambiguity_margin`, or scores are unknown; directive-driven picks are never ambiguous); `after_failure` (the first discretionary decision after an outcome FAILED / UNVERIFIED / UNAVAILABLE); `alarm` (the first discretionary decision after `AlarmRaised` or `InvariantViolated` on the bus, or `note_alarm(name)`). A skipped decision issues the coded pick (`tier=coded`, `skipped_cadence`).
* **Decision log.** Every decision publishes `LlmArbiterDecision` (`arbiter.llm_decision`): option set, view, phase, consulted, outcome (`accepted`, `invalid`, `unparseable`, `refused`, `timeout`, `provider_error`, `skipped_*`), triggers, provider, model, raw choice, the model's chosen skill, the coded pick, the issued skill, the model's one-line rationale (first line, at most 200 characters), latency and tokens. The last 256 are in `LlmArbiter.decision_log`; `outcomes` counts them. Accepted decisions carry `tier=llm` and the rationale in `ArbiterDecision.rationale`, and `model_id`. An optional `usage_meter` (`rsg.llm.usage.UsageMeter`) receives each round and call.
* **Tier.** Built for the pause tier. In the realtime tier `LlmArbiter(...)`, `from_settings` and `build_arbiter("llm")` raise `NotConfigured` (config key `models.llm_arbiter.allow_realtime`) unless `allow_realtime` is set. The LLM channel is checked first (`PrivilegedChannelForbidden` for an evaluator).
* **Latency.** Seconds per consulted decision. `Layer.ARBITER` latency is recorded as for every arbiter, so consulted decisions exceed the 500 ms alarm bound and publish `LatencyAlarm` (nothing consumes it today). In the pause tier this costs wall time, not IGT.

### Wiring (runner)

```python
arbiter = build_arbiter("llm", settings, ruleset, bus,
                        registry=skill_registry, facts=facts, monitor=latency_monitor,
                        risk_policy=lambda: directive_gate.policy_in_force,
                        phase_card=lambda phase: card_deck.card(phase) if phase in card_deck else None,
                        usage_meter=usage_meter)          # optional; llm_client=... to inject a client
```

## Deviations and decisions

* **Forced options are inferred from the score.** `OfferedOption` does not carry its candidate source, so "forced" means a score of at least 50, which couples this module to `rsg.gates.OptionScoring.forced` (100). See core change request 1.
* **The eat rule omits "health not full".** INV-E says to eat at hunger 17 or below *when health is not full*. No fact gives the player's maximum health, and core forbids literals, so the safety tier eats whenever hunger is below the regeneration minimum. Eating at full health with hunger 17 is harmless and keeps regeneration available. See core change request 2.
* **Unknown vitals never trigger a safety rule, and the health abort defaults to `on_unknown=FALSE`.** This deliberately departs from the predicates guidance that protective aborts should treat unknown as TRUE. Container GUIs hide the HUD, so TRUE would cancel every crafting or chest call. The supervisor's frame-rate alarms and invariants handle unknown vitals. The setting is configurable.
* **Decision-model arbiters skip the model for forced and single options.** This saves 70-500 ms per call. The Astra+Jev run called Jev even when a stage offered only one useful option. The rationale records `model not consulted`.
* **Only `DecisionModelArbiter` subclasses are placeholders.** The shared base, the wire format and the client are fully exercised offline through `httpx.MockTransport`. Only the live endpoints are untested.

## Review fixes (second pass)

Every reviewer finding was accepted and fixed; none was rejected.

| Finding | Fix |
|---|---|
| Coordinate filler used any dimension when the reading was unknown | Fails closed on unknown dimension and on a `nether.*`/`overworld.*` namespace mismatch (`test_coordinate_targets_fail_closed_on_unknown_or_wrong_dimension`) |
| Objective fillers filled any skill with matching field names, including safety skills | Fillers marked objective-scoped; `CallBuilder.objective_scoped` with `CallPolicy.objective_filler_skills` / `objective_filler_never` (`test_objective_fillers_never_touch_safety_skills`, `test_objective_fillers_only_reach_tied_skills`) |
| Safety tier ignored the cool-down (eat livelock); pre-fight swap too | Per-rule cool-down handling with `SafetyRule.respect_cooldown`; `pre_fight_swap` skips a cooling eat (`test_failing_eat_does_not_livelock_the_hungry_rule`, `test_urgent_rules_prefer_a_fresh_skill_but_never_give_up`, `test_pre_fight_swap_skips_a_cooling_eat`) |
| Cool-down key lost after `recent` eviction or for foreign calls | Issued-call map of 256 independent of `recent`; unknown params cool every variant (`FailureCooldown`, `test_late_outcome_still_cools_the_right_call_down`, `test_outcome_of_an_unknown_call_cools_every_variant_down`) |
| OPTIONS section numbered differently from the question | State rendered from the eligible list (`test_options_section_matches_the_question_keys`) |
| NaN / out-of-range probabilities accepted | Whole map dropped; confidence bounded (`test_non_distribution_probabilities_are_dropped_choice_kept`) |
| `COMBAT_TAGS` drifted from gates | Added `jump_attack`, `deflect_fireball`; equality test against `rsg.gates.signals.COMBAT_TAGS`; core change request 5 |
| Fights chosen below the retreat threshold | Discretionary no-fight filter, NO_OPTION when only fights remain, shared by every arbiter (`test_no_fight_below_the_retreat_threshold`) |
| Low-health fallback chose banking / respawn / corpse-run skills | Fallback restricted to `HEALING_OR_SHELTER_SKILLS` (`test_low_health_never_falls_back_to_long_trips`) |
| Every `survival.*` exempt from the health abort | Exemption by explicit healing list plus `reflex` namespace (`test_long_survival_trips_keep_the_health_abort`) |
| Jev / OpenJev bypassed coded safety | `CodedScheduler.screen` runs first (`coded_safety_first`), also in `RandomArbiter` (`respect_safety`) (`test_coded_safety_first_without_a_model_call`, `test_low_health_fights_idle_and_cooled_options_never_reach_the_model`, `test_coded_safety_first_by_default_and_ablatable`) |
| Flip damping pulled toward a failed choice | Damping only toward a running or succeeded previous call (`test_flip_damping_never_pulls_back_to_a_failed_choice`) |
| Planner rationale unquoted | JSON-quoted rationale and targets, RULES_TEXT extended (`test_planner_text_is_quoted_data`) |
| Secret read before channel check; doctor ignored the ruleset; forbidden channel untyped in the factory | Channel first; `*_availability(..., ruleset)`; `ArbiterUnavailable(channel_forbidden)` (`test_channel_is_checked_before_configuration_and_secrets`, `test_forbidden_llm_channel_is_typed_and_logged`) |
| Random seed shared by every unassigned run | `NotConfigured("arbiter.random")` without a run id or seed (`test_random_without_run_id_or_seed_is_not_configured`) |

### Public API changes in this pass

* `CallPolicy` defaults: `abort_exempt_namespaces=("reflex",)`, `abort_exempt_skills` = the healing survival skills; new `objective_filler_skills`, `objective_filler_never`. New `CallBuilder.objective_scoped(skill, directive)`.
* `CodedScheduler`: new `screen(view, directive, options, *, forced=True, hygiene=True) -> Screened`, `pre_fight_swap`, `pick_from`, `is_combat`, `note_outcome(outcome, params, view)`; the cool-down is the public `cooldown: FailureCooldown` (the private `_cooldown` dict is gone). `cooling_down(...)` is unchanged.
* `CodedSchedulerConfig`: new `combat_tags`, `no_fight_below_retreat`, `fight_on_unknown_health`. `SafetyRule`: new `respect_cooldown`.
* `RandomArbiter(..., respect_safety=True, facts=None, safety_config=None)`; `DecisionModelArbiter(..., facts=None, safety_config=None)` with `guard`; `DecisionModelConfig.coded_safety_first`; `JevArbiter/OpenJevArbiter.from_settings(..., facts=None)`.
* `arbiter_availability`, `jev_availability`, `openjev_availability` take an optional `ruleset`.
* `build_arbiter("random")` raises `NotConfigured` without a seed or run id.
* `TextStateRenderer.render(view, directive, options)` accepts an `OptionSet` or a sequence of offered options.
* `BaseArbiter.issued_params(call_id)`. New exports: `FailureCooldown`, `Screened`, `HEALING_OR_SHELTER_SKILLS`, `healing_or_shelter_skills`.

## Untested until enabled

* `JevArbiter` against TypeSafe's API and against OpenRouter's `/api/alpha/decisions`. This needs `models.jev_endpoint`, a key and network access. `tests/arbiter/test_decision_models.py::test_live_jev_round_trip` runs when `RSG_LIVE_JEV=<endpoint>` and `TYPESAFE_API_KEY` are set.
* The real TypeSafe decisions path and its response envelope. The parser is tolerant, but the exact live shape was never observed here.
* `OpenJevArbiter` against a real OpenJev, DJev-serve or DJEV server. That covers the default path `/api/evaluate`, whether the server needs `model`, and its probability format.
* The realtime-tier latency behaviour of hosted Jev (70-500 ms against the 500 ms alarm bound).
* `LlmArbiter` live: one smoke decision on 2026-10-06 through `claude_code` (claude-opus-5-5, effort low, the user's Max login) returned a valid choice in 3.1 s wall (2,280 input and 101 output tokens), picking the directive's log objective over the coded scheduler's higher-scored stone option. Not yet exercised: the `anthropic` / `openai` providers live, a whole run's worth of decisions against the plan's rate limits, and the executive loop with real pauses.
* Integration with the supervisor executive (M16), which will call `choose` and `record_outcome` and fall back to `CodedScheduler`, and with the eval ablations (M19), which will read `stats()`.

## Core change requests

1. **Carry the candidate source on offered options** (`rsg/core/gates.py`), so that forced-ness is not inferred from a score threshold.
   ```python
   class OfferedOption(BaseModel):
       ...
       sources: tuple[str, ...] = ()   # "forced" | "objective" | "preferred" | "route" | "phase"
       forced: bool = False
   ```
   `rsg.gates.GatedOptionGenerator._offer` would set them. The arbiter would then use `option.forced`, keeping the score floor only as a fallback for older option sets.
2. **Player maximum health fact** (`rsg/core/data/facts_core.yaml`), so the INV-E "health not full" clause can be coded without a literal:
   ```yaml
   - id: player.max_health
     title: Player maximum health without effects
     value: 20
     unit: hp
     version: "1.16.1"
     source_url: https://minecraft.wiki/w/Health
     status: cited
   ```
3. **Arbiter endpoint settings** (`rsg/core/config.py`, `ModelsConfig`), so the endpoint dialect and the OpenJev auth and path are explicit instead of inferred:
   ```python
   jev_wire: Literal["auto", "openrouter", "typesafe"] = "auto"
   openjev_path: str | None = None          # default: NanoJev /api/evaluate
   openjev_api_key_env: str | None = None   # optional bearer key for a shared GPU server
   ```
   Until then the dialect comes from the host, and the OpenJev path from the URL.
4. **Optional:** add `tier: str | None = None` to `ArbiterDecision` (`rsg/core/arbiter.py`), so the deciding tier is a field rather than a `tier=` prefix in `rationale`.
5. **One shared combat-tag set** (`rsg/core/gates.py`), so the gates scorer and the arbiter cannot drift (they already had once: `jump_attack` and `deflect_fireball` were missing here). The arbiter may not import `rsg.gates`.
   ```python
   COMBAT_TAGS: Final[frozenset[str]] = frozenset({
       "melee", "combat", "attack_dragon", "attack_golem", "attack_piglin", "melee_crystal",
       "melee_wither_skeleton", "fight_blaze_open", "jump_attack", "deflect_fireball",
   })
   """Gate tags that mean a fight (pre-fight rules, no fight below the retreat threshold)."""
   ```
   `rsg.gates.signals` and `rsg.arbiter.coded` would both re-export it. Until then `tests/arbiter/test_coded.py::test_combat_tags_match_the_gates_definition` keeps the copies equal.
6. **An `llm` arbiter kind** (`rsg/core/arbiter.py`), so LLM decisions are not reported under another kind:
   ```python
   class ArbiterKind(StrEnum):
       ...
       LLM = "llm"   # general LLM skill picker (rsg.arbiter.llm_arbiter), pause tier
   ```
   `rsg/supervisor/executive.py` needs no change (`FAST_ARBITERS` stays coded + random, so the world is paused for LLM decisions). Until this lands, `LlmArbiter.kind` is `ArbiterKind.JEV_HOSTED` (the slow hosted kind, so the executive pauses the world for it), and the decisions are told apart by `model_id`, `tier=llm` in the rationale and the label `llm` in `ArbiterDecided`, `ArbiterInvalidAnswer` and `ArbiterUnavailable` (`BaseArbiter.label`). `ArbiterStats.arbiter` also shows `jev_hosted`. The code picks up `ArbiterKind.LLM` automatically once it exists (`getattr(ArbiterKind, "LLM", ArbiterKind.JEV_HOSTED)`), and `build_arbiter` routes `"llm"` before `arbiter_kind`.
7. **Information actions for decision models** (`rsg/core/arbiter.py`, `rsg/core/gates.py`, `rsg/core/events.py`). Today an arbiter can only return one offered option. Neither `OptionSet` nor `ArbiterDecision` lets a model ask to look behind, check its six or get a fresh keyframe before choosing, and the arbiter must not invent such calls. Proposed contract:
   ```python
   # rsg/core/arbiter.py
   class InfoAction(StrEnum):
       LOOK_BACK = "look_back"                # turn 180 deg, capture, turn back (motor primitive, pause tier: step_then_pause)
       CHECK_SIX = "check_six"                # glance left/right/behind, capture each, restore facing
       REQUEST_KEYFRAME = "request_keyframe"  # attach the latest frame to the next consultation (needs an image-capable provider)

   class ArbiterStatus(StrEnum):
       ...
       INFO = "info"                          # no skill call; run the info action, then ask again

   class ArbiterDecision(BaseModel):
       ...
       info_request: InfoAction | None = None # set iff status is INFO

   # rsg/core/gates.py
   class OptionSet(BaseModel):
       ...
       info_actions: tuple[InfoAction, ...] = ()   # what the executive will honour for this set (empty: none)
   ```
   The executive would run an allowed info action under a SUPERVISOR lease (budget: at most 2 per option set), publish `InfoActionDone(action, view_seq_after)`, refresh the view and call `choose` again with the same option set id; `validate_decision` would accept INFO only when `info_request in options.info_actions`. `request_keyframe` also needs an image block in `rsg.llm.base` (`ContextBlock` with `image_png: bytes | None`). Until then `LlmArbiter` only labels offered skills whose names match `LlmArbiterConfig.info_skills` (`*.look_back`, `*.check_six`, `*.request_keyframe`, `*.look_around*`, `*.scan_surroundings`) as information actions in the prompt; no skill with such a name is registered today.


## Claude as the default skill picker (2026-10-06)

`models.arbiter: llm` is the default (`claude-sonnet-5-5` through the claude_code provider,
`consult_on: [every]`; `models.llm_arbiter.model: claude-opus-5-5` for the strongest picks). The
coded scheduler screens first (forced and safety picks), is the reference pick shown to the model
and decides on any model error, timeout or usage limit.

* **Grounded in the screen** (`vision_input.py`): `GameFrameKeeper` (`rsg/vision_advisor/frames.py`, a
  perception-pump check the runner installs for every policy) keeps the newest in-game frame, never a pause or GUI screen; `LlmArbiter` attaches
  it, downscaled to `vision.frame_width` (`encode_frame`, JPEG by default), as `LlmRequest.images[0]`
  (after the cached prefix) and adds a SCREEN block with the vision spotter's latest targets
  (`targets_text`, from `context_extras["vision_spotter"].latest_targets()`). Frames older than
  `FrameImageConfig.max_age_s` are not sent. A provider that refuses an image request is asked
  text-only from then on (`images_refused`).
* **Usage limit**: `ConsultOutcome.USAGE_LIMIT` trips the shared `rsg.llm.limits.UsageLimitLatch`;
  every later decision is `skipped_usage_limit` (coded, no model call). A bare "rate limited" error
  stays an ordinary provider error (backoff).
* **Call log**: every consulted decision also publishes `rsg.llm.calllog.ModelCallRecord`
  (`llm.model_call`, role `arbiter`) with model, latency, tokens, images, choice and rationale.
* `resolve_llm_client` ignores a `claude-*` picker model for a non-Claude provider (openai).
* Tests: `tests/arbiter/test_llm_arbiter_vision.py` (frame, spotter, image refusal, call log, latch, frame keeper).
