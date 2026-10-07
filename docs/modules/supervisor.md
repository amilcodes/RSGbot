# M16 supervisor: implementation notes

Owner paths: `rsg/supervisor/`, `tests/supervisor/`, this file. It imports `rsg.core`, `rsg.knowledge` (goal graph and food table for exit gates and INV-E) and `rsg.gates` (evidence-level helpers, signal payloads, `ForcedOption`). It never imports the strategist, the LLM clients, the runner or a body. `rsg.supervisor.testing` imports `rsg.arbiter` and `rsg.gates` lazily, for test wiring only.

Tests: `.venv/bin/pytest tests/supervisor -q` gives 191 passed in about 8 s, all offline. The SimBody acceptance tests are in `test_sim_acceptance.py`. The core suite stays green (117 passed).

The supervisor has no external dependency, so it has no `@placeholder` and no `@untested` code. What stays unproven until other modules land is listed under "Untested until enabled".

## Public API

| Name | File | Purpose |
|---|---|---|
| `Supervisor(ruleset, facts, bus, *, phase_table=None, predicates=None, config=None, milestones=None, key=None, phase_sink=None, exit_gates=None, phase_routes=None, skill_names=None, request_replan=None, start_phase=OVERWORLD_KIT, invariants=None, alarms=None, replace_predicates=False, subscribe_deaths=True, alarm_lang=None)` | `supervisor.py` | One per run. It is the MilestoneLedger writer and owns the phase and stage epoch, the directive in force and the risk policy in force. |
| `.tick(view, *, force=False) -> SupervisorReport` | | Death handling runs on every view. Everything else runs on the 1 Hz IGT tick: milestones, invariants, the clock (exit gates and deadlines), the anti-stall, loops, the IGT cap and completion. |
| `.on_call_started(call, view)`, `.on_outcome(call, outcome, view, *, spec, action, tracked=True, interrupted=False) -> credited ids` | | The executive calls these around every skill call. `interrupted=True` (the supervisor cancelled the call or paused the world under it): a failure then counts neither toward a loop nor toward the forced action's attempts. |
| `.set_skill_names(names)` | | Who can run forced skills (the executive passes its registry). An invariant skill nobody registered is never queued and never preempts. |
| `.bind_world_model(wm)` | | Calls `wm.bind_supervisor(ledger, key)`; the WorldModel becomes the phase sink (`set_phase(..., key=)` plus `refresh()` after crediting). |
| `.phase`, `.stage_epoch`, `.completed`, `.terminal`, `.terminal_detail`, `.policy_in_force`, `.directive()`, `.phase_for_views()` | | Read-only state. `phase_for_views` is the `phase` callable that SimViews takes. |
| `.next_milestone()`, `.strategist_state(view=None) -> dict` | | The fields of `rsg.strategist.StrategistState(**fields)`: phase, stage_epoch, next_milestone, deadlines in force and the time left on each deadline. |
| `.check_strategist_request(request) -> bool` | | INV-G. The runner should call it on every assembled `StrategistRequest` and drop the request on False. |
| `.directives.submit(directive) -> DirectiveVerdict` | `directives.py` | The strategist scheduler's `on_directive` sink. |
| `.request_replan_now(reason, source)`, `.set_terminal(outcome, detail)`, `.death_records()` | | Used by the operator, the executive and the attempt record. |
| `Executive(supervisor, *, clock, pause, lock, views, skills, options, arbiter, inventory, coords, fallback_arbiter=None, facts=None, predicates=None, bus=None, config=None, on_outcome=None, context_extras=None)` | `executive.py` | The decision loop. `step() -> StepReport`, `run(max_steps=None, monitor=True) -> ExecutiveResult`, `monitor_once(view)`, `stop()`, `last_option_set`. |
| `MilestoneClock` | `clock.py` | Exit gates, sub-routes and the five deadline kinds. `adjust` (bounds only), `thresholds()`, `remaining(view)`, `switch_route`, `abandon_route`, `block_exit`/`unblock_exit`, `trigger_fallback`, `evaluate_exit`. There is no delete or disable API. |
| `AntiStall`, `LoopDetector`, `ProgressTracker` | `stall.py` | Stall levels 1/2/3, then STALLED; same-call loops and position-variance loops; loop cool-downs. |
| `InvariantMonitor`, `INVARIANT_CHECKS`, `INVARIANT_ACTIONS` | `invariants.py` | INV-A..G checks and what each violation forces. |
| `AlarmWatchdog`, `AlarmHit`, `SubtitleMatcher`, `resolve_risk_params`, `validate_alarm`, `REQUIRED_PARAMS` | `alarms.py` | `alarms.yaml` at frame rate; `risk_field_*` params resolve from the policy in force. Every alarm is validated at construction (`ValueError`). Subtitle keys match in every form perception emits (prefixed, stem, listed sound events, and by the client's rendered text for a `None` key); hostile alarms carry per-alarm `max_age_s`/`refire_s`; `suppress(class_or_id, until_tick, at=, radius=)` opens a quiet window for PRESENCE lines only, ended when the player moves `radius` blocks from `at`; presence and seen alarms are quiet inside a verified shelter. A hit keeps the matched subtitle (arrow, age), the facing yaw and pitch, and the position. `last_landing` records falls of 2+ blocks (explained damage). |
| `ThreatFollowUps`, `advisory_skill`, `cue_from_hit`, `absorbed_by_running`, `covered_classes`, `explained_damage` | `threats.py` | Threat alarms -> the `survival.threat_response` advisory with merged cues; which hits a running threat skill already covers; non-mob causes of a health drop; `survival.threat_assessed` (read by kind) -> follow-up advisories with `on_blocked` fallbacks and quiet windows. |
| `DirectiveGate`, `DirectiveVerdict` | `directives.py` | Stale, out-of-bounds and not-offered parts are dropped (lenient by default; `strict_directives=True` drops the whole directive). |
| `DeathHandler`, `DeathEpisode`, `DeathDecision` | `deaths.py` | Attribution into `DeathRecord`, then the answer: recovery, re-entry or re-plan. |
| `MilestoneCrediter`, `STATE_CHECKS` | `milestones.py` | The only path into the MilestoneLedger. |
| `ActionQueue`, `ForcedAction`, `ActionSource` | `actions.py` | Forced actions, deduplicated by `(source, source_id, skill)`, with attempt counting and phase scoping. `ForcedAction.advisory` (offered, never forced over the arbiter); `ActionQueue.held(key)` / `release(source, id)`: an action dropped as `attempts_exhausted`, `skill_not_registered` or `invalid_params` is held off for `loop_cooldown_s`. |
| `register_supervisor_predicates(registry, ctx)`, `SUPERVISOR_PREDICATES` | `predicates.py` | Every `supervisor.*` name in `phases.yaml` and `invariants.yaml` (a test enforces the coverage). |
| `SupervisorContext`, `ExitGateChecker`, `RouteState` | `context.py` | The state the predicates read, and the M01 exit-gate adapter. `RouteState.budget_route` / `clock_key` and `SupervisorContext.route_elapsed` carry ROUTE_MINUTES time across switches. |
| `SupervisorConfig` (`clock`, `stall`, `alarms`, `invariants`, `deaths`, `executive`, `policy`, `strict_directives`), `DEFAULT_STALL_FALLBACKS` | `config.py` | Tunables. These are engineering parameters, not game numbers. |
| Events `supervisor.*` and reason codes `supervisor.{preempted,alarm,loop,phase_changed,terminal}` | `events.py` | See "Events". |
| `rsg.supervisor.testing` | `testing.py` | `make_supervisor`, `sup_view`, `at_tick`, `make_directive`, `ScriptedSkill`, `failing`, `evidence`, `wire_executive`, `build_executive`/`ExecRig`, and the gates builders re-exported. Other modules may use them in tests. |

### Runner wiring (sketch)

```python
facts = load_fact_base(settings)
deck = load_cards(cards_dir(settings), facts=facts)
supervisor = Supervisor(ruleset, facts, bus, predicates=predicate_registry,
                        phase_routes={p.value: tuple(deck.routes(p)) for p in deck.phases()},
                        skill_names=skill_registry.names,
                        request_replan=lambda trig, note: strategist_loop.request(trig, note))
world_model = WorldModel(ruleset, clock, bus, facts, lang=...)
supervisor.bind_world_model(world_model)          # ledger + key; phase sink
gates = GateRegistry(facts, predicate_registry, bus=bus, risk_policy=lambda: supervisor.policy_in_force)
options = GatedOptionGenerator(gates, bus, guide=StaticPhaseGuide.from_cards(...), capabilities=body.capabilities)
executive = Executive(supervisor, clock=clock, pause=pause, lock=lock, views=world_model, skills=skill_registry,
                      options=options, arbiter=arbiter, fallback_arbiter=coded_scheduler,
                      inventory=world_model.inventory, coords=world_model.coords,
                      on_outcome=world_model.ingest_outcome, context_extras={"calculators": ...})
strategist_loop = build_strategist_loop(..., state=lambda: StrategistState(**supervisor.strategist_state(world_model.latest())),
                                        options=lambda: executive.last_option_set,
                                        on_directive=supervisor.directives.submit, ...)
result = await executive.run()                      # ExecutiveResult(outcome=AttemptOutcome | None, ...)
attempt.deaths = supervisor.death_records()
```

## Design notes

**One authoritative phase.** The supervisor's `SupervisorContext.phase` and `stage_epoch` are the truth. The view's copies lag by one refresh, so the supervisor evolves the view it evaluates after a phase change or a credit.

**Exit gates.** The item and food part comes from M01 `exit_gate_check`, with `worn=` taken from `worldmodel.armor_worn` (or the `nether.gold_boots_on` milestone). The conditions are evaluated with `on_unknown` forced to FALSE. A gate is never passed on missing evidence: an unknown inventory, a missing goal graph (`NotConfiguredEncountered` is published once) or an unregistered predicate all count as not met. Several gates may pass in one tick, so a mid-run start advances in order. Each advance increments the epoch, publishes `PhaseChanged` and calls `set_phase` on the sink. The dragon gate (credits) completes the run with terminal COMPLETED.

**Sub-routes.** The default route of a phase is the route of its first ROUTE_MINUTES deadline that is not itself a fallback target (`pearls.barter`). Otherwise it is the first card route that is not a fallback target (`overworld.structure_start`, `portal.surface_lava`). A route-switch fallback abandons the old route. A directive may not revive an abandoned route. The route's `params` (`portal.cave_lava` `max_y: 10`) reach skills through `SkillContext.extras["supervisor.route"]`.

**Route budgets cannot be bypassed.**
* ROUTE_MINUTES time is banked per route over the whole phase (`SupervisorContext.route_elapsed`). Switching away and back resumes the clock; directive ping-pong between barter and warped-forest hunting cannot keep either budget from firing.
* A route without a budget of its own that replaces a budgeted route keeps spending that budget (`pearls.stables` -> `pearls.leave_bastion` -> `pearls.next_source` still answers to `pearls.barter_budget`), unless it is the budget's own fallback target.
* When stall level 3 abandons the active route (`core.route_change`), the next route is the abandoned route's budget fallback target, else the next default route that is neither abandoned nor timed out, so a timed route stays active. Only when there is none is the phase left without a route.

**Deadlines.**
* Timed deadlines fire once per phase entry when the threshold passes and the extra condition holds.
* If the condition is false at the threshold, the deadline is met (`supervisor.deadline_satisfied`) and never fires in that phase.
* The exception is DAY_TIME_TICK. Dusk is watched for the whole night: after a firing it re-arms once the player stayed safe for `condition_rearm_s`, and fires again (no sooner than `condition_refire_min_s`) when the player is exposed again the same night, e.g. after the seal-in failed or the player left the shelter. It is reset each new day.
* CONDITION deadlines fire on the rising edge. They re-arm after the condition has stayed false for `condition_rearm_s`, with a minimum `condition_refire_min_s` between fires.
* Thresholds move only through `MilestoneClock.adjust`, inside `DeadlineSpec.bounds`.
* Fault isolation: the exit gate and the deadlines are evaluated independently. A raising goal graph, exit-gate checker, predicate or malformed payload makes that part unknown (exit: not met; a deadline condition: its declared `on_unknown`) and publishes `supervisor.executive_error`. A safety deadline is never skipped because the exit gate broke.

**Predicate defaults on unknown.** Exit conditions default to FALSE. Progress deadlines (no structure chosen, no iron, kit incomplete, exposed on the surface, no surface lava) default to TRUE: their fallbacks are the conservative branch, so an unreadable state takes it. Situation deadlines (stables, gold gone, quadrants exhausted, two blazes charging, bedrock without bricks, a deep branch, platform gap or burial) default to FALSE: they need positive evidence, and the gates and alarms cover the unknown case.

**Anti-stall.** Progress means ledger progress only:
* a new milestone;
* a new accepted coordinate entry (hazards, waypoints and death points do not count);
* an inventory count above its high-water mark for an item relevant to the current exit gate. Relevant items are the gate items plus their goal-graph prerequisites, widened to tag variants of the same kind (a birch log counts like an oak log), plus food when the gate has a food budget. When the goal graph or food table is missing, no inventory change counts at all (fail closed).

Potatoes do not count. The levels:
* Expiry 1 re-plans.
* Expiry 2 runs the phase's scripted fallback (`DEFAULT_STALL_FALLBACKS`; fortress, End arrival and dragon have none and re-plan).
* Expiry 3 and later fire `core.route_change`, which abandons the sub-route and re-plans.
* More than `max_level3_repeats` (2) level-3 expiries end the run as STALLED.

**Loops.** K = 3 failures (FAILED, UNVERIFIED or UNAVAILABLE) of the same `(skill, params)` within 10 minutes of IGT count as a loop. Failures with reason `core.world_paused` or `core.preempted`, and calls the executive reports as interrupted, do not count. So does a movement skill (globs in `StallConfig.movement_skill_globs`) staying within 4 blocks for 60 s. A loop withholds that call from the arbiter for `loop_cooldown_s` (`supervisor.options_restricted`) and re-plans. The position loop also cancels the running call (`supervisor.loop`).

**Invariants.** They are evaluated before the exit gate, so INV-D's exit block reflects the current tick. A violation queues the forced skill named in `on_violation`, unless no registered skill can run it (then `NotConfiguredEncountered` once and a re-plan; it is never queued, so it can never preempt) or it is held off after a drop it could not recover from.
* INV-A: a chest whose contents were never read is *unknown*, not safe, unless it is sealed beside the active respawn point. It is a violation when irreplaceables left the inventory since the chest was placed (1 Hz history in `SupervisorContext.irreplaceable_history`).
* INV-B preempts. The executive cancels the running call only for a preempting action it can serve next (registered, not gate-blocked in the last option set).
* INV-C is exclusive: the other options are withheld while it is pending.
* INV-D is active as soon as the base exists: `portal.frame_cast` / `portal.lit`, or a PROPOSED or ACCEPTED OW_PORTAL entry (in the stronghold: the portal-room entry or `stronghold.portal_room`). It blocks the exit and forces `set_respawn` first, then `place_spare_kit`, exclusively, so the portal-entry option is withheld until both are done. While the player is confidently in another dimension than the base it forces no bed skill (the bed gate would block it anyway): it blocks the exit and re-plans once ("return to the base"). With a bed and a chest but no recorded base position it is unknown.
* INV-E runs at REFLEX priority and preempts when health is dropping (strictly falling over three 1 Hz samples, or below `retreat_health_hp`).
* INV-G re-plans.

`InvariantViolated` is published on the edge and then every `repeat_violation_s`. An action is resolved as soon as its invariant holds. A violation with nothing to do (no safe food held) is logged as a warning and forces nothing. INV-E's second clause, "top up before any fight", is enforced by the executive: a fight-tagged choice while hunger is below `pre_fight_min_hunger` runs `survival.eat` first.

**Alarms.**
* Alarms fire on danger evidence: any value-carrying reading at any confidence. Unknown never fires.
* `risk_field_*` params come from the policy in force.
* Subtitles must be fresh (`age_s` <= 1.5 s).
* Each alarm waits 3 IGT seconds before it can fire again.
* The fall detector measures from the top of the descent and resets on landing. A boat ride (`mounted`) is never a fall.

**Alarm actions by tier.**
* No alarm is evaluated while the player is dead or the death screen is up.
* Pause tier: the executive pauses through `PauseController.pause(ALARM)` and cancels the running call. It offers the alarm's reflex as an *advisory* option (offered through `forced=`, so it passes the gates and skips the phase filter, but never overrides the arbiter's choice; dropped after one decision) and requests a re-plan (StrategistTrigger.ALARM). The next decision is made with the world frozen, and the world resumes before the chosen call runs. Timing-window reflexes are never offered in the pause tier (`ExecutiveConfig.pause_tier_reflex_denylist`, default `reflex.water_bucket_save`: the safe route replaces the clutch with nothing reactive).
* Realtime tier: the reflex runs at once under a REFLEX lease, which revokes the skill's lease, so the skill's outcome is `core.preempted`.
* An unregistered reflex releases all keys (safe idle) and publishes `supervisor.reflex_unavailable`.

**Directives.** The core `Directive` model already forbids structural fields, and its bounds are floors. The gate still re-validates everything. Lenient mode strips offending parts:
* `out_of_bounds`: deadline bounds, a fixed deadline, or a risk update;
* `unknown_skill`: a preferred skill not offered in the latest option set of the same epoch, or a bias or skill objective naming an unregistered skill;
* `invalid`: an unknown deadline, route or milestone;
* `inactive`: the deadline already fired or was met;
* `abandoned_route`.

Each stripped part publishes `supervisor.directive_part_dropped`, and `DirectiveReceived(reason="partial: ...")` is published for the rest. The risk policy in force persists across phases; the directive itself goes stale at the next phase change. An `explore` or `route` objective naming an Overworld structure records the structure choice, which stops the 2-minute structure box.

**Deaths.**
* Deaths run on every view, because IGT stops while the death screen is up.
* An episode opens on the WorldModel's `Death` event, or on two consecutive death views. Further signals only refine it.
* A new death cancels the running call (`core.death`) and clears the action queue, because every queued action assumed the old inventory and position.
* While the death screen is visible, no skill runs. The executive clicks `death.respawn` under a SUPERVISOR lease once `respawn_after_views` death views have been seen (`supervisor.respawn_clicked`).
* The respawn is confirmed by the `Respawned` event or by two alive views: a game screen, `dead=False`, or a HUD with health above 0.

The answer to a death:
* An End death outside the dragon phase forces `endgame.respawn_and_reenter` (fallback `dragon.respawn_reenter`). In the dragon phase the `dragon.death` deadline does it, through `supervisor.died_in_end`, so it is never queued twice.
* A recoverable death forces `survival.death_recovery` (fallback `core.death_recovery`). It is not forced when the despawn clock leaves less than `corpse_run_margin_s`. The clock is the world model's; when it is unknown (no death-point extra or `despawn_ticks_remaining: None`) the supervisor uses fact `items.despawn_ticks_loaded` minus the IGT since the death. Without the fact there is no corpse run (`NotConfiguredEncountered`, re-plan).
* An UNKNOWN cause is chased only on positive evidence: the death point says `items_lost: false`, or the death position is known and no lava/void record (HAZARD entry with `hazard`/`kind` lava or void, or a LAVA_POOL) lies within `unknown_cause_hazard_radius_blocks` (8). Otherwise it re-plans.
* A lava or void death, or items reported lost or despawned, forces a re-plan "from the spare-kit chest".
* One frame handed in twice (same `seq` and stamp: the monitor and the step loop both read it) counts once toward every death, respawn and alive debounce; the alarm watchdog evaluates it once too.

`DeathRecord.recovered` is set from the recovery skill's credited outcome, or from the next End entry.

**Milestones.**
* There are two paths: state checks (`STATE_CHECKS`) and skill outcomes. Both require evidence the mode accepts, and the ledger re-checks it.
* State checks cover the current phase and earlier ones.
* Count milestones take their count from the id (`pearls.pearls_14`). The id defines the milestone; it is not a game number.
* State evidence is committed inventory entries (with their read provenance), confident F3, eye and screen readings, and accepted coordinate entries. Derived provenances are never evidence, so a CALCULATED bastion estimate waits for a skill outcome or a pixel sighting.
* An outcome credits `SkillSpec.milestones` of the current or an earlier phase. It never credits a milestone whose state check is False now. An unknown state does not block it.
* A SUCCEEDED outcome whose evidence the mode refuses publishes `supervisor.milestone_refused` and credits nothing.
* `end.arrived` is recorded again on every new End entry, as the gates require.

**Executive.**
* Forced actions go to the option generator (`forced=`, `routes=`), so they skip the phase filter but never the gates.
* When the arbiter chooses something else while the head forced action was offered, the supervisor's own call runs (`supervisor.forced_override`).
* A forced action that is gated out, has invalid params or keeps failing is dropped after `forced_attempts` attempts.
* A forced skill nobody registered is dropped immediately, with `NotConfiguredEncountered(component="skill:<name>")`.
* An arbiter that is UNAVAILABLE, INVALID, raising or not configured falls back to `fallback_arbiter` (the runner passes the coded scheduler).
* Decisions run inside `pause.think(THINK_ARBITER)` in the pause tier for non-coded arbiters (`pause_for_decisions`).
* NOT_CONFIGURED is declared after `not_configured_after` (5) consecutive cycles in which nothing could run: no skills registered, options offered but every arbiter UNAVAILABLE, INVALID or raising, a resume that cannot be confirmed, or the outcome UNAVAILABLE. Nothing is fabricated, and no milestone is credited (tested).
* Pause safety: no lease-taking action (skill call, reflex, respawn click) starts while the world is paused. The executive resumes first; if the resume cannot be confirmed it skips the action (`supervisor.executive_error`, step `<action>.resume`) and retries next cycle.
* Whether the option generator takes `forced=`/`routes=` is decided once from its signature. A `TypeError` raised inside the generator propagates to the step's error handling instead of silently dropping the forced options.
* The executive never publishes `ArbiterDecided`; the arbiter does.

### Threat alarms (hostile subtitles, hostile in view, unseen hits)

* `ExecutiveConfig.alarm_advisories` maps alarm ids to the skill offered after them (`alarm.hostile.*`,
  `alarm.health_drop`, `alarm.hit_taken`, `alarm.low_health`, `alarm.creeper_hiss` -> `survival.threat_response`), used
  only when that skill is registered (otherwise the alarm's reflex is offered as before).
* Every threat hit of one frame merges into one advisory (`source_id="alarm.hostile"`, params `cues` (at most 4, attack
  first) and `mode`), REFLEX priority. A running threat skill (`threat_skills`) absorbs only the hits it covers
  (`threats.absorbed_by_running`): a classless damage hit (it watches the health; a fight aborts at the retreat
  threshold itself), a class in its cues / target / pillar classes (zombie-like together), and, for a threat response
  still searching for an unknown attacker, presence and seen lines of any class. Never a creeper (unless the running
  response already has a creeper cue) and never another class's attack line: those pause and cancel it like any skill,
  and the re-assessment carries the cancelled call's cues too (its pending action is dropped as `superseded` so the
  cancelled call's outcome cannot complete the new one; `ActionQueue.complete` checks the action id). A presence or
  seen hit while a protected skill runs (`presence_no_interrupt_globs`: sealing, the bunker, the endgame, the threat
  skills) queues the advisory without pausing or cancelling.
* A classless health drop (`alarm.hit_taken`, `alarm.health_drop`) with a non-mob cause on the same frame (fire or lava
  overlay, poison or wither effect, an empty hunger bar, a landing after 3+ blocks within `AlarmConfig.explained_damage_s`:
  `threats.explained_damage`) is not a threat alarm: `ThreatAdvisoryQueued(explained=...)`, the hazard's own alarm
  answers it (`alarm.health_drop` keeps its reflex). `alarm.low_health` always is one.
* Realtime tier: `realtime_threat_direct` (default) runs the threat skill at once under a REFLEX lease (mode
  `realtime`); with it off, the alarm's reflex runs and the advisory follows (`realtime_follow_up`). The reflex call is
  tracked (`Executive._reflex_run`) so the frame monitor watches it, a hazard reflex (lava, fire, a fall, air) cancels
  a threat response running as the reflex and runs next (same REFLEX priority: it used to wait for the whole response),
  and an uncovered threat hit cancels and replaces it with merged cues. While a hazard reflex runs, a threat hit queues
  the advisory for the next decision instead of being dropped.
* `survival.threat_assessed` events (the bus, by kind: no import of the skills) become advisories
  (`source_id="threat.follow_up"`) whose `ForcedAction.on_blocked` is the fallback; in `_decide`, an advisory a gate
  removed is replaced by its fallback and the option set is generated again. A resolved threat suppresses its classes'
  PRESENCE alarms for `max(AlarmConfig.hostile_quiet_s, event.quiet_s)` while the player stays within
  `AlarmConfig.quiet_radius_blocks` (2) of where it was resolved; attack lines (shoots, angry, attacks), sightings
  (`seen_*`) and damage are never suppressed. The skill asks for the long `quiet_s` only behind a two-layer plug, a
  pocket or a box still closed.
* Coded arbiter: among forced options, hazard reflexes first, then the threat skills, then the rest (the alphabetical
  tie-break put `survival.eat` first); the safety rule `safety.threat` takes the threat skills on a fresh attack-severity
  subtitle. The LLM and decision-model arbiters run the same coded screen first, so an alarm advisory is decided there;
  the text state labels it `ALARM <id> <class> arrow <arrow>`.
* **Deciding after a monitor alarm.** An alarm raised by the frame monitor while a call runs pauses the world with the Esc
  menu, so the next capture has no F3 (unknown dimension: `gate.dragon.first_perch_in_open` and the other End gates fail
  closed and remove every `shelter`/`hide` skill, the threat response included). While its own alarm pause holds, the
  executive decides on the frame that raised the alarm (`Executive._alarm_view`, cleared on resume): the world is frozen
  since. Inline alarms (checked at the top of `step`) already used that frame.
* **Taking the pause over from the running call.** An alarm pause taken while a call runs (pause tier) revokes that
  call's body lease, as a preempting owner would (`Executive._take_over_from_running`). A motor step inside the skill
  that held its own AIM_CHECK pause, or reached its pause just after the alarm's, otherwise marked it as its own and
  resumed the world as the cancelled skill unwound (`Stepper.finish` resumes only while its lease is active), and the
  decision was made on a running world. If the world is running again anyway when the step decides, it is paused again
  (`alarm_repause`) and the decision uses that step's fresh frame.
* **A fresh follow-up absorbs its own mob's hits.** A threat follow-up (`threat.follow_up`, the fight the response handed
  on) queued less than `ExecutiveConfig.follow_up_hold_s` (3 s IGT) ago covers further hostile or damage hits of its own
  mob class (zombie-like classes together) or a classless hit or drop: no pause, no new threat-response advisory over
  it (which would drop the fight and cost a decision's ticks under the mob's hits); `ThreatAdvisoryQueued(absorbed=True)`
  records it. Low health (`health_below`), a creeper and a hit of another class re-assess (`threats.absorbing_follow_up`).
* Tests: `tests/supervisor/test_threat_alarms.py` (absorption by class, a creeper hiss during a fight, the lease
  revocation, low health over a queued fight, explained damage, the realtime hazard preemption, attack lines and
  sightings through a quiet window, the window ending when the player moves); end to end on SimBody:
  `tests/skills_survival/test_threat_sweep.py` (the sweep monitors the frames of EVERY call, as `Executive.run` does:
  the stand-in task, the threat response, the fights, the pillar; default suite) and `test_threat_scenarios.py` (slow).

## Signal contract for producers

When a key is absent, the dependent predicate is UNKNOWN and takes its default.

| Key | Payload | Producer | Read by |
|---|---|---|---|
| `nether.search_progress` | `NetherSearch(exhausted, quadrants_searched)` | M14 search | `supervisor.inner_quadrants_exhausted` |
| `nether.bastion_gold` | `BastionGold(exhausted, ingots_remaining_est)` | M14 booth | `supervisor.gold_gone_short_of_target` |
| `endgame.dig` | `DigState(bedrock_reached, stone_bricks_seen)` | M15 dig | `supervisor.bedrock_without_stone_bricks` (otherwise the F3 targeted bedrock block plus no stone-brick detection) |
| `endgame.portal_frames` | `PortalFrames(visible, filled, total)` | M15 | `supervisor.frames_filled_but_one`, INV-B |
| `endgame.stronghold_search` | `StrongholdSearch(depth_rooms)` | M15 DFS | `supervisor.dfs_depth_exceeds` |
| `endgame.arrival` | `EndArrival(kind: open\|gap\|overhang\|buried)` | M15 | `supervisor.platform_gap`, `supervisor.platform_buried` |
| `survival.enclosure` | gates `Enclosure`, plus an optional `interior_width_blocks` in a dict payload | M12 | INV-F, the dusk predicate |
| `worldmodel.armor_worn` | gates `ArmorWorn` | M06 | worn boots for the nether_search exit gate, `nether.gold_boots_on` |
| `worldmodel.death_point` | M06 dict | M06 | corpse-run window (`items_lost`, `despawned`, `despawn_ticks_remaining`; missing values fall back to the pessimistic fact clock) |

Other producer obligations:

* **Coordinate entries.**
  * BANK_CHEST and SPARE_KIT_CHEST carry M06 `contents` labels plus `sealed`, `respawn_entry_id` (the gates' bank contract) and `destroyed: True` when blown up (or are retired with a reason containing "destroyed").
  * Structures the run commits to carry `chosen: True`.
  * EYE_THROW entries carry `behaviour: "sinking"` when an eye sinks.
  * The surface lava pool is a LAVA_POOL entry.
  * **M13 records OW_PORTAL (attrs `lit: true`) when the portal is lit**, at least as a PROPOSED entry, before the player can step in. INV-D also starts on the `portal.frame_cast` / `portal.lit` milestones, but it can only measure the bed and chest against a recorded portal position.
  * HAZARD entries for lava or void carry `hazard: "lava"` / `"void"` (or `kind:`), so an unknown-cause death near them is not chased.
* **`SkillSpec.milestones`** lists only the milestones a SUCCEEDED outcome of that skill proves.
* **`survival.death_recovery`**, `endgame.respawn_and_reenter`, `survival.sleep_or_seal_in` and the other fallback and invariant skills take the params `phases.yaml` gives (`overworld.staircase_down` takes `target_y_min`/`target_y_max`; `nether.search_step_out` takes `step_blocks`). A params model that rejects them gets the forced action dropped as `filter.invalid_params`.

## Events

* Core events the supervisor publishes: `PhaseChanged`, `MilestoneReached`, `DeadlineExpired`, `FallbackTriggered`, `ReplanForced`, `StallDetected`, `LoopDetected`, `InvariantViolated`, `AlarmRaised`, `DirectiveReceived`, `DirectiveDropped`, `NotConfiguredEncountered`, `PauseStarted`/`PauseEnded` (through the PauseController) and `Death` (only with `DeathConfig.publish_core_death`, for a stack without the WorldModel).
* Namespaced events:
  * Gates and routes: `supervisor.exit_gate` (on change), `supervisor.route_changed`.
  * Deadlines and directives: `supervisor.deadline_adjusted`, `supervisor.deadline_satisfied`, `supervisor.directive_part_dropped`.
  * Forced actions and options: `supervisor.forced_action`, `supervisor.forced_action_dropped`, `supervisor.forced_override`, `supervisor.options_restricted`.
  * Milestones and deaths: `supervisor.milestone_refused`, `supervisor.death_attributed`, `supervisor.respawn_clicked`.
  * Errors and the run: `supervisor.reflex_unavailable`, `supervisor.executive_error`, `supervisor.run_completed`, `supervisor.terminal`.

## Acceptance tests (where)

| Requirement | Test |
|---|---|
| Dusk fires at day time 12,523; sleep-or-seal runs | `test_sim_acceptance.py::test_dusk_deadline_fires_at_12523_and_sleep_or_seal_runs` (SimBody; the ground truth shows the player enclosed), `::test_dusk_deadline_timing_is_exact_to_the_supervisor_tick`, `test_clock.py::test_dusk_*` |
| Iron at minute 8, kit at minute 12, forced re-plan | `test_sim_acceptance.py::test_iron_deadline_at_minute_8_and_kit_deadline_at_minute_12_force_replans`, `test_clock.py::test_igt_deadline_*`, `::test_kit_deadline_*` |
| Three stall levels | `test_sim_acceptance.py::test_three_stall_levels_on_simbody_then_stalled`, `test_stall.py` |
| Loop detection | `test_stall.py::test_same_call_*`, `test_sim_acceptance.py::test_position_loop_*`, `test_executive.py::test_looping_call_*` |
| Directive bounds and stale drop | `test_directives.py` |
| Each invariant violation triggers its action | `test_invariants.py` |
| Alarm actions differ by tier | `test_alarms.py::test_actions_differ_by_tier`, `test_executive.py::test_pause_tier_alarm_*` (the arbiter's choice is respected), `::test_pause_tier_never_offers_the_water_bucket_clutch`, `::test_realtime_alarm_*` |
| Reflex preemption | `test_executive.py::test_reflex_preempts_a_running_skill` (the REFLEX lease cancels the skill as `core.preempted`) |
| Death recovery versus a lava death | `test_sim_acceptance.py::test_death_recovery_after_*`, `::test_lava_death_*`, `test_deaths.py` |
| Milestones refused on SIM evidence in a ruleset-mode stack | `test_sim_acceptance.py::test_milestones_refused_on_sim_evidence_*`, `test_milestones.py::test_ruleset_mode_*` |
| Every `supervisor.*` predicate registered | `test_predicates.py::test_every_supervisor_name_in_core_data_is_registered` |

## Untested until enabled

* The real M10 reflexes and M12-M15 skills. Every fallback, invariant and death action ran against `ScriptedSkill` stand-ins. Until those modules register their skills, a forced action for them is dropped with `NotConfiguredEncountered`, and a stack with no skills ends NOT_CONFIGURED.
* The producers of the signal-contract keys above. The predicates are tested with synthetic payloads only.
* The pause tier on a real PixelBody: Esc-pause confirmation from frames, and how readable a frozen frame is under the pause menu. Only the RecordingActuator and SimBody pause paths ran here.
* The runner wiring with the real strategist scheduler (`request_replan`, `strategist_state`, `check_strategist_request` on live requests).
* Real-time latency of the frame-rate monitor against a 20 Hz PixelBody.

## Deviations and decisions

* **Predicates are closures over a per-run `SupervisorContext`.** Core predicates are `fn(view, args)`, but several supervisor conditions need state the view does not carry: routes, the structure choice, a pending End death, the risk policy in force, goal restatement. A second supervisor registering into the same registry raises unless `replace_predicates=True`.
* **INV-E "health not full"** uses M01 `should_eat`, with facts `food.regen_min_hunger` and `player.max_health`. No literal is involved.
* **Lenient directive gate by default.** MODULES.md says the gate "drops" out-of-bound adjustments and un-offered preferred skills; it strips those parts and keeps the rest. Strict mode is one flag away.
* **A pause-tier alarm offers the alarm's reflex as an advisory option.** The playbook says the planner decides with the world frozen, so the reflex is offered (the coded scheduler takes it by default) but never forced over a decision model's choice. Timing-window reflexes are not offered at all in the pause tier.

## Core change requests

1. **Shelter geometry facts** (`rsg/core/data/facts_core.yaml`), so that `SupervisorPolicy` loses its two literals (INV-F rule text, MC-2310):
   ```yaml
   - id: shelter.min_wall_thickness_blocks
     title: Seal-in wall thickness that stops corner melee (MC-2310)
     value: 2
     unit: blocks
     version: "1.16.1"
     source_url: https://mojira.dev/MC-2310
     status: cited
     safety_relevant: true
   - id: shelter.min_interior_width_blocks
     title: Seal-in interior width that keeps melee out of reach of corners (MC-2310)
     value: 3
     unit: blocks
     version: "1.16.1"
     source_url: https://mojira.dev/MC-2310
     status: cited
     safety_relevant: true
   ```
2. **`OptionGenerator.options(..., *, forced=(), routes=())`** in the core protocol (`rsg/core/gates.py`). This is the same as gates change request 3. The executive inspects the generator's signature once and uses the 3-argument call (publishing one `supervisor.executive_error`) only for a generator without the keywords.
3. **`OfferedOption.forced` / `sources`** (`rsg/core/gates.py`). This is the same as arbiter change request 1. The executive then could check that the offered option it overrides with really came from its own forced list rather than matching by name.
4. **`StrategistTrigger.LOOP`** (`rsg/core/strategist.py`). This is strategist change request 5. Loops re-plan under STALL today.
5. **A death id on core `Death` / `Respawned`** (`rsg/core/events.py`): `death_id: str | None = None`. The supervisor deduplicates by episode (one open episode at a time). With an id, a late duplicate event could never be mistaken for a second death.
6. **`MilestoneLedger.is_writer(key)`** (`rsg/core/ledger.py`). This supports worldmodel change request 5. `bind_world_model` relies on the WorldModel's identity check.
7. **Document the day-time and route deadline semantics** in `phases.yaml`'s header: "DAY_TIME_TICK deadlines are watched for the whole night (re-armed after the condition stayed false, reset each day); ROUTE_MINUTES count the time spent on the route over the whole phase, and a budget-less successor route keeps spending the replaced route's budget; other timed deadlines are met once their threshold passes with the condition false." It is implemented that way here; the data file is silent.

**Cross-module request (M11 gates, not core):** add `interior_width_blocks: float | None = Field(default=None, gt=0.0)` to `rsg.gates.signals.Enclosure`. INV-F needs the "3x3 interior" branch. `rsg.supervisor.signals.enclosure_geometry` reads it from a dict payload today.

## Review round 2: fixes

Every reported issue was fixed; none was rejected.

| Issue | Fix | Tests |
|---|---|---|
| Unrunnable preempting action livelocks the phase | Supervisor never queues an invariant skill no registered skill can run (`set_skill_names`); drops for `attempts_exhausted`/`skill_not_registered`/`invalid_params` are held off for `loop_cooldown_s`; the executive cancels for `supervisor.preempted` only when it can serve the head action | `test_invariants.py::test_unregistered_preempting_skill_is_never_queued`, `::test_dropped_invariant_action_is_held_off_then_retried`, `test_executive.py::test_unregistered_preempting_skill_never_cancels_the_running_call` |
| Inputs while paused (death screen alarm, failed resume) | Alarms skipped while dead; `_ensure_running` before every skill, reflex and respawn click; the dead branch resumes a pending alarm pause | `test_executive.py::test_no_alarm_pause_on_the_death_screen`, `::test_failed_resume_never_runs_a_skill_while_paused` |
| Exit-gate fault disables deadlines | Exit gate and deadlines isolated; per-condition and checker exceptions caught; `_condition` takes the declared `on_unknown`; `ring_radius` turns a missing fact into "unknown" | `test_clock.py::test_exit_gate_fault_never_disables_the_dusk_deadline`, `::test_raising_deadline_condition_takes_its_unknown_branch` |
| `end.inside_ring` evidence from an unrelated reading | `position_reading(..., evidence_only=True)`: evidence is the measured (non-derived) reading the ring test used | `test_milestones.py::test_inside_ring_*` |
| One frame counted twice by the death debounce | `DeathHandler.observe` and `AlarmWatchdog.check` de-duplicate by `(seq, stamp)` | `test_deaths.py::test_one_frame_seen_twice_*`, `::test_one_alive_frame_*`, `test_alarms.py::test_same_frame_twice_is_evaluated_once` |
| Route budgets lapse (Stables, level-3 abandon) and directive ping-pong | Per-route banked time, budget carry-over, successor route after abandon | `test_clock.py::test_stables_switch_keeps_the_barter_budget_running`, `::test_directive_ping_pong_cannot_reset_a_route_budget`, `test_stall.py::test_level_three_*` |
| Raising arbiter never reaches NOT_CONFIGURED | Offered options with no OK decision count as unavailable | `test_executive.py::test_raising_arbiter_without_a_fallback_ends_not_configured` |
| Alarm interruptions counted as failures | `interrupted=` from the executive; `core.world_paused`/`core.preempted` neutral for loops and attempts | `test_executive.py::test_alarm_pause_during_a_forced_call_costs_no_attempt_and_no_loop`, `test_stall.py::test_interrupted_failures_are_not_loops` |
| Misconfigured alarms silently disabled | `validate_alarm` at construction; run-time evaluator errors published once per alarm | `test_alarms.py::test_misconfigured_alarms_fail_loudly_at_construction`, `::test_runtime_evaluator_error_is_reported_once` |
| TypeError masking in `_generate` | Signature inspected once | covered by every executive test (real generator) |
| Pause tier forced the realtime reflex (incl. the water-bucket clutch) | Advisory options plus the pause-tier denylist | `test_executive.py::test_pause_tier_alarm_respects_the_arbiters_choice`, `::test_pause_tier_never_offers_the_water_bucket_clutch` |
| INV-D only after entering the Nether | Activation on frame cast/lit or a proposed entry; exclusive; no bed skills in the wrong dimension (re-plan instead) | `test_invariants.py::test_inv_d_*` |
| Death recovery fails open | Pessimistic fact clock; no chase without the fact; unknown cause needs positive evidence | `test_deaths.py::test_unknown_cause_*`, `::test_missing_despawn_*` |
| Dusk fires once per night | DAY_TIME_TICK re-arms within the night | `test_clock.py::test_dusk_refires_the_same_night_after_leaving_the_shelter` |
| Anti-stall progress fails open without knowledge data | Inventory never counts when relevance is unknown | `test_stall.py::test_missing_goal_graph_never_counts_inventory_as_progress` |
| INV-A treats unread chests as safe | Unknown unless sealed beside the active respawn point; violated when irreplaceables left the inventory since placement | `test_invariants.py::test_inv_a_unread_*` |

Public API changes (all additive): `Supervisor.set_skill_names`, `Supervisor.on_outcome(..., interrupted=False)`, `ForcedAction.advisory`, `ActionQueue(now_tick=, hold_ticks=)`, `ActionQueue.held` / `release`, `RouteState.budget_route` / `clock_key`, `SupervisorContext.route_elapsed` / `irreplaceable_history`, `MilestoneClock.route_deadline`, `validate_alarm`, `REQUIRED_PARAMS`, `OVERLAYS`, `readings.position_reading`, `predicates.ring_radius`, `DeathConfig.unknown_cause_hazard_radius_blocks`, `ExecutiveConfig.pause_tier_reflex_denylist`, `InvariantAction.replan_without_action`. Behaviour changes other modules should know: INV-D is exclusive (it withholds the portal-entry option until the respawn point and spare-kit chest exist); `MilestoneClock.abandon_route` activates a successor route when one exists.
