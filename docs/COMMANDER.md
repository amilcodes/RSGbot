# The Commander loop: a frontier model writes short verified programs

> **Revised 2026-10-06 after an adversarial review (section 18).** Text changed by that review is
> marked **[Rn]**, where n is the rank of the change in section 18. Where a marked passage and an
> unmarked one disagree, the marked passage wins.

Status: built offline 2026-10-06 (`rsg/commander/`, section 19); not yet run live. This spec says what to build, which existing
classes it reuses, wraps or replaces, how to evaluate it, and what it costs. Read it with
`docs/ARCHITECTURE.md` (sections 5, 7, 12 and 13), `docs/modules/arbiter.md`, `docs/modules/strategist.md`,
`docs/modules/vision_advisor.md` and `docs/modules/live.md`.

## 0. Summary and pushback

**What changes.** Today Claude picks one skill per decision (`LlmArbiter`), Opus writes directives
every 10 decisions (`StrategistScheduler`), and the vision spotter finds targets. Most live runs still
fall back to the coded scheduler. Under this spec, one model call (the **Commander**, Claude Sonnet 5.5
by default) reads a grounded observation packet and the current frame. It returns a typed **program**
of at most 5 steps in our own DSL, through structured output. Code validates the program, compiles each
step to existing skills with budgets, guards and expected postconditions, runs it under the existing
executive, gates, supervisor and reflexes, and checks every postcondition from perception. Deterministic
monitors interrupt at frame rate. A cheap glance (Claude Haiku 4.5) at check-in points answers only
"continue / abort / adjust". Claude Opus 5.5 is called on escalation, and a critic reviews risky steps.

**Where I push back on the original idea:**

1. **No second "fast translator" model.** Structured output is the translation layer. A second model
   adds latency, cost and a new place for errors, and translates nothing a JSON schema plus a compiler
   cannot. Free-form generated Python is also out: it cannot be gated, budgeted or verified, and it
   would bypass the input policy.
2. **"An Opus judge for every move" is the expensive way to buy what programs give for about 5% of the
   price.** At API prices it costs $20-60 per 60-minute attempt and 3-5 hours of wall time on the Max
   plan (section 13). Most moves are deterministic set pieces that the model cannot improve. The model
   earns its cost in choosing targets, ordering steps, recovering from failures and handling new
   situations.
3. **The current bottleneck is execution, not judgment.** The walking micro-bench succeeds about 60%
   of the time at 1.3-1.5 blocks/s (the target is 3.5 or more). That is because the 854x480 window
   leaves about 4% of each frame verifiable, and F3 lines become unreadable at some coordinates
   (bench/dashboard.md, W1 notes). A Commander cannot fix a walk primitive that fails 40% of the time.
   **Restoring the 1440x900 window (or GUI scale 2) is step 0 and costs nothing.** Segment success
   is roughly the product of the skill success rates, so each skill needs to be at 90% or better for a
   full run to be plausible. The Commander's job is to pick which skill to run, on what, and when to
   give up. Its value shows up only once the primitives work.
4. **Fast inference matters little.** Pausing is free in IGT (tick freeze in TRAINING; F3+Esc/Esc in
   the ruleset), so latency costs only wall time. What matters is the success rate per attempt, the
   dollars per attempt, and the wall time per evaluation batch (iteration speed). That makes the
   number of calls the lever, not tokens per second. So the design gates calls (salience-gated
   glances, programs of up to 5 steps) instead of buying fast mode.
5. **Do not trust the model's geometry.** Distances read from pixels are poor. Every number the model
   reasons with comes from F3 or the ledgers, and every pixel target is turned into a bearing and
   verified on the F3 targeted-block line before anything is committed. This already works for the
   spotter (`rsg/skills/overworld/vision.py`).
6. **Haiku glances are unproven on Minecraft frames.** They are advisory until the replay eval
   (section 14) shows a false-abort rate of 5% or less. The deterministic monitors keep the authority.

## 1. The loop at a glance

```
before each decision cycle (RunnerExecutive.set_before_cycle -> CommanderPlanner.process_due)
  if a (re)plan is due:  [world paused: tick freeze in TRAINING, F3+Esc / Esc in ruleset]
    ObservationPacket <- WorldView + ledgers + CoordinateBook + memory + frame (+ contact sheet)
    model = EscalationPolicy.pick(trigger, history, budget)          # Sonnet | Opus
    Program <- Commander(model) via structured output                 # <= 5 steps
    validate (pydantic) -> compile (StepPlan per step) -> 1 repair round if invalid -> else coded fallback
    submit a Directive with the current step's skill objective(s)     # so the gated generator offers them
decision cycle (Executive.step, unchanged)
  options = GatedOptionGenerator(...)          # gates remove unsafe steps; removal -> GATE_BLOCKED -> replan
  CommanderArbiter.choose -> the current step's SkillCall
      abort_conditions = base aborts + step guards + commander.interrupt
      critic first if the step is risky (section 9)
  forced supervisor actions / alarms / reflexes still win (unchanged)
  run_skill_call (tick budget, abort polling) ----------------------------------------------+
      motor cycle boundaries -> CheckpointHook: check-in due? salience? -> Haiku glance      | continue
      verdict abort/adjust -> commander.interrupt -> call cancelled -> replan / reissue      |
  postconditions verified from perception (VERIFIED / FAILED / UNKNOWN -> one inventory read)
  next step, or replan on any failure
```

## 2. What is reused, wrapped, replaced and new

| Piece | Status | How |
|---|---|---|
| `rsg.supervisor.executive.Executive`, `rsg.runner.executive.RunnerExecutive` | **reused** | Unchanged decision cycle. The Commander plans in the `set_before_cycle` hook (the same slot as `StrategistScheduler.process_due`). Forced actions, alarms, reflexes, respawn and the body lock behave exactly as today. |
| `rsg.supervisor.Supervisor` (alarms, invariants INV-A to INV-G, stall/loop, milestone clock, deadlines, death recovery) | **reused** | Unchanged and authoritative. `LoopDetected`, `StallDetected` and `AlarmRaised` become Commander triggers. |
| `rsg.gates.GatedOptionGenerator`, `GateRegistry.allows` | **reused** | A step runs only if its skill is offered after the gates. `allows(view, spec)` does a dry run before the critic (the critic never reviews a step the gates already forbid). |
| `rsg.core.skill.run_skill_call` | **reused** | Tick budgets, abort-condition polling, cancellation and key release. Step guards and the glance interrupt are abort conditions, so no new executor path is needed. |
| Every registered skill (`overworld.*`, `portal.*`, `nether.*`, `endgame.*`, `survival.*`) and `rsg.motor` | **reused** | The DSL compiles to them (section 5). `use_skill` is an escape hatch to any registered non-motor, non-reflex skill. |
| `rsg.arbiter.coded.CodedScheduler` (+ `screen()`) | **reused** | The safety screen still runs first (forced and safety picks are code's). It is the fallback on model error, usage limit or budget. It is also the comparison arm. |
| `rsg.vision_advisor.VisionAdvisor` (`spot`, `assess`), `encode_views`, `ImageMap` | **reused** | `look_around` steps and spot references. Contact sheets reuse `encode_views`. |
| `rsg.vision_advisor.frames.GameFrameKeeper`, `rsg.llm.images` (downscale + encoder) | **reused** | The current in-game frame for the packet (never a pause or GUI screen). |
| `rsg.perception.detector.camera.pixel_to_offsets`; `rsg.skills.overworld.vision.aim_at_target`, `verify_block` | **reused** | Pixel to bearing, aiming and F3 verification for `approach`. |
| `WorldModel.digest`, `InventoryLedger`, `CoordinateBook`, `MilestoneLedger` | **reused** | Packet fields and postconditions. Landmarks of record are CoordinateBook entries. |
| `rsg.knowledge` phase cards (`CardDeck.card(phase)`), facts | **reused** | The second cached prompt block (the phase card for the current phase). |
| `rsg.llm.base` (`LlmRequest`, `ContextBlock`, `LlmImage`, `LlmClient.complete`) | **reused** | Every Commander, glance and critic call is a plain `LlmRequest` with `output_schema` and no tools. |
| `rsg.llm.limits.UsageLimitLatch`, `rsg.llm.calllog.ModelCallRecord` | **reused** | One latch per attempt (roles `commander`, `glance`, `critic`). Every call is logged. |
| `rsg.live.SegmentDirector`, `PracticeArena`, `TickFreezePauser`, `BenchDirector`, `ReasoningLog` | **reused** | Segment attempts, oracle scoring, the background mod input and frames, and decisions.md. |
| `rsg.llm.claude_code_client.ClaudeCodeClient` | **wrapped** | Add `claude-haiku-4-5` to `SUPPORTED_MODELS`. For Haiku, omit `effort` and `thinking` (Haiku 4.5 has no adaptive thinking or effort). Check with one real call that the CLI accepts this. |
| `rsg.llm.anthropic_client.AnthropicClient` | **wrapped** | Add a single-shot, no-tools path for these roles. Set the cache TTL per role (`1h` for Opus, whose calls are sparse; `5m` for Sonnet). Skip `fallbacks` and thinking for Haiku. Keep `fallbacks: "default"` (beta `server-side-fallback-2026-07-01`) for Opus and Sonnet on the Claude API. `max_retries=0`. |
| `rsg.llm.pricing`, `rsg.llm.usage.UsageMeter` | **wrapped** | Add the `claude-haiku-4-5` price ($1 in / $5 out / $0.10 cache read). Add **shadow pricing**: an API-equivalent cost is computed for `claude_code` calls (billed $0) and flagged `estimated`. |
| `rsg.live.reasoning.ReasoningLog` | **wrapped** | New line kinds: PLAN, STEP, VERIFY, CHECK, SKIP, ABORT, CRITIC, ESCALATE, FALLBACK (section 11). |
| `rsg.arbiter.llm_arbiter.LlmArbiter` | **replaced in commander mode** | By `CommanderArbiter`. Its pieces are reused: `resolve_llm_client`, the coded-fallback tiers and the decision-log pattern. |
| `rsg.strategist.StrategistScheduler` / `LlmStrategist` | **replaced in commander mode** | Off (`knowledge_mode: none`). The Commander owns planning, and the phase cards go into its cached prefix. The strategist stays as the comparison arm. |
| Segment goal directive (`SegmentDirector.submit_goal`) | **replaced in commander mode** | The segment goal becomes the root of the Commander's objective stack, and the Commander submits the step directives. |
| `rsg/commander/` | **new** | Section 3. |

## 3. New package `rsg/commander/`

| File | Contents |
|---|---|
| `config.py` | `CommanderConfig` (all knobs in this doc, defaults, bounds). It is loaded from `config/commander.yaml` plus CLI overrides until core adds `models.commander` (core change request 1). |
| `dsl.py` | Pydantic models: `Program`, `Step` (a union discriminated on `op`), `TargetRef`, `Guard`, `Expect`, `LandmarkProposal`. `program_wire_schema()` builds the provider-safe JSON schema; `parse_program(text) -> ParseResult`. |
| `compile.py` | `StepCompiler(registry, facts, coords, memory)`: `Step` becomes a `StepPlan` (one or more `PlannedCall(skill, params, tick_budget, abort_conditions)`, plus `expect` checks, a risk class and critic flags). It also holds `DEFAULT_EXPECT`, `RISKY_OPS` and `CRITIC_TAGS`. |
| `packet.py` | `PacketBuilder` turns a view and memory into an `ObservationPacket` (`.blocks()` gives `ContextBlock`s; `.images()` gives `LlmImage`s). It also builds the contact sheet. |
| `prompts.py` | The stable prefixes: `COMMANDER_SYSTEM`, `DSL_REFERENCE`, `EXAMPLES`, `GLANCE_SYSTEM` and `CRITIC_SYSTEM`. Each is linted with `lint_text_against_rejected_claims`, and `prefix_hash()` goes into the attempt record. |
| `planner.py` | `CommanderPlanner`: `process_due()` (the before-cycle hook), `request_replan(trigger)`, program state, the repair round and directive submission. |
| `arbiter.py` | `CommanderArbiter` (Arbiter protocol): `choose()` returns the current step's call, `record_outcome()` runs verification, gate-blocked steps are detected. |
| `monitor.py` | The `commander.*` guard predicates, `Salience`, `CheckpointHook`, `Glance` and the interrupt flag. |
| `critic.py` | `Critic.review(step, plan, packet, gate_report) -> CriticVerdict`. |
| `policy.py` | `EscalationPolicy.pick(trigger, memory, meter) -> RoleChoice`. |
| `memory.py` | `CommanderMemory`: the objective stack, landmarks, the step log, the failure index and quoted intents. |
| `meter.py` | `CommanderMeter`: per role and model it counts calls, tokens, billed $ and shadow $, latency and paused wall time. It enforces the budget. |
| `providers.py` | `RoleClients.from_config(cfg, settings, ruleset)` builds one `LlmClient` per role (`commander`, `escalation`, `glance`, `critic`). |
| `segments.py` | Segment specs S1-S6 (section 12), registered with `rsg.live.spec.register`. |
| `replay.py` | The offline replay eval over saved evidence: frames, `agent_view.jsonl` and `oracle.jsonl` (section 14). |
| `cli.py` | `rsg commander ...` (section 12). |

## 4. Observation packet

Built while the world is paused, from the WorldView the decision is made on, so the text and the frame
show the same instant. Unknown values are written as `unknown (<status>)`, never 0, exactly as
`TextStateRenderer` does. All game text (chat, subtitles, death message, signs) is JSON-quoted on lines
labelled data. Planner text (earlier intents, critic reasons) is quoted the same way.

| Block | Contents | Size (tokens) | Source |
|---|---|---|---|
| `HEADER` | mode/role, segment id, IGT (s), phase, stage epoch, attempt budget left (IGT s, shadow $) | ~40 | clock, supervisor, meter |
| `F3` | feet XYZ (1 dp) + block pos, dimension, yaw/pitch + cardinal, biome, block/sky light, targeted block (id + xyz), targeted fluid, chunk-relative pos, day time (ticks + day/dusk/night) | ~130 | `WorldView` F3 readings |
| `VITALS` | health, food, air, armour, effects, on fire, selected slot | ~40 | HUD readings |
| `INVENTORY` | verified counts by item (ledger), hotbar map; unverified marked; phase exit-gate items as `have/need` | ~150-250 | `InventoryLedger`, phase table |
| `SURROUNDINGS` | hazards (kind, bearing, distance, confidence), detections (class, bearing, distance), latest spotter targets as `t0..t5` (class, bearing, distance est., confidence, age) | ~100-250 | `WorldView.hazards/detections`, `vision_input.targets_text` |
| `MEMORY` | objective stack; landmarks `L1..` (max 12 shown: kind, xyz, radius, verified?, age); last 8 steps (op, compact args, outcome, reason code, IGT used, VERIFY verdicts); `AVOID` lines from the failure index; last intent (quoted) | ~450 | `CommanderMemory` |
| `TRIGGER` | why now: `start`, `program_done`, `step_failed{op, reason, detail, verify}`, `guard{id}`, `glance_abort{reason}`, `gate_blocked{gate ids}`, `critic_veto{reason}`, `supervisor_interrupt{alarm/forced}`, `death`, `phase_change`, `repair{validator errors}` | ~60-150 | planner |
| `GAME_TEXT` | quoted chat / subtitles / death message lines | 0-100 | WorldView |

That is about 1.2-1.8K tokens of volatile text.

**[R4] Field trust.** Every numeric field in `F3`, `VITALS` and `INVENTORY` carries a trust tag:
`ok`, `stale(<age>s)`, `low_conf(<c>)` or `suspect(<rule>)`. A deterministic `ConsistencyCheck`
(in `packet.py`, no model) marks fields `suspect` when they contradict each other. Examples: air
below 10 while neither the eye-level block nor the targeted fluid is water; Y changing more than 3
blocks between two reads 1 tick apart; a ledger count that fell without a drop, craft or use; a
dimension that changed without a portal. A `TRUST` block lists the suspect fields in one line each.
The system prompt says that a plan must never rest on a `suspect` or `low_conf` field. If the plan
depends on one, the first step must be a cheap re-read (`use_skill motor.read_full_inventory`,
`look_around`, or the new `reread` op) instead. Postcondition checks treat `suspect` like unknown.
The evidence is S1 attempt 20261006-123000-llm: phantom "air 1-2" readings on dry land raised
`alarm.low_air` pauses again and again. Opus noticed the readings were "low confidence" but still
planned `reflex.breath_avoidance`, and the attempt ended `stuck` (29.6 s IGT in 150 s of wall time).

**Image policy.**

* **Default:** one image, the current game frame from `GameFrameKeeper`, downscaled to 768 px on the
  long side (768x432 is about 442 tokens at (w x h)/750), JPEG q80. The label line gives its size, the
  facing at capture and the FOV. Frames older than `max_age_s` are not sent. The F3 text in the image is
  unreadable at this size and redundant: the prompt says the numbers in the F3 block are authoritative.
* **Pointing aid (A/B in the replay eval):** thin tick marks every 64 px on the image border, labelled
  in image pixels, so pixel answers land better. Keep it only if it improves grounding error.
* **[R7] Set-of-marks instead of free pixels.** Before a frame goes into a Commander packet, code
  draws labelled marks on it: the detector's candidate boxes and the spotter's `t*` targets as `A..H`,
  plus a coarse 8x4 cell grid labelled `a1..h4`. The model names a mark or a cell
  (`{"kind": "mark", "mark": "C"}` / `{"kind": "cell", "cell": "e2"}`). It does not give `[u, v]`
  coordinates. Code turns a mark into its box centre and a cell into an angular window, and
  `approach` then scans that window with F3 targeted-block reads for the expected block. Raw `pixel`
  stays in the schema for the replay A/B only. Choosing a label is a recognition task, which VLMs
  do well; giving coordinates is a regression task, which they do badly (the Pokemon and Vals runs
  stalled on navigation, not on knowledge).
* **[R7] The 360 view is free in TRAINING.** Mouse look still applies while ticks are frozen
  (PRACTICE_MOD.md, "While frozen..."), so `commander.survey` takes its four views inside the think
  pause at 0 IGT. In ruleset mode the pause menu covers the frame, so a survey costs about 2-3 s of
  IGT. Segment rows record `survey_mode: frozen|igt` so TRAINING results are not read as ruleset
  results (R9).
* **Contact sheet:** four views (yaw +0/+90/+180/+270 at pitch 10 deg), each 384x216, tiled 2x2 into
  one 768x432 image. That costs the same ~442 tokens as one frame instead of 4 x 442. Each tile is
  labelled with its absolute yaw, and `ImageMap`s map tile pixels back to frame pixels. Sent at a phase
  start, after a respawn, when `no_progress` fires twice, and after a `look_around` step. Tiling the
  spotter's 4-view ring the same way is a free saving there too (about 1.3K tokens per spotter call).
* **Glance image:** 512x288 (~197 tokens).
* Images go after the cached prefix and before the volatile text (`LlmRequest.user_content()` already
  does this).

**Grounding targets.** A step names a target in one of five ways: `landmark` (`L3`), `xyz` (F3
numbers), `spot` (`t2`, already turned into a facing by the spotter), `pixel` (`[u, v]` in image
`i`), or `bearing` (absolute yaw plus a rough distance). Code converts `pixel` through the `ImageMap`
and `camera.pixel_to_offsets` with the facing and FOV recorded for that view, giving an absolute yaw
and pitch. The `approach` macro aims there and verifies on the F3 targeted-block line. The model's
distance estimates only set the length of walking legs, never block cells.

## 5. The DSL

### 5.1 Program semantics

* A program is a list of 1 to 5 steps run in order. A step starts only after the previous step's
  postconditions are VERIFIED (or the previous step has `on_fail: skip` and failed).
* Every step has a budget in IGT seconds, capped at the op's maximum. The program's total budget is
  the sum of its step budgets, capped at `program_max_igt_s` (default 300 s). Budgets are converted to
  ticks and enforced by `run_skill_call`.
* A program ends at the first of these:
  1. all steps are verified (trigger `program_done`);
  2. a step fails (outcome FAILED / UNVERIFIED / UNAVAILABLE / CANCELLED, or a postcondition FAILED)
     and its `on_fail` is `replan` (default) or `stop`;
  3. a guard trips (`effect: fail`);
  4. a glance aborts;
  5. a gate removes the step (`gate_blocked`);
  6. the critic vetoes;
  7. a program-level `replan_if` guard trips;
  8. a phase change, a death or a respawn.
* `on_fail: skip` is allowed only for steps marked optional in the op table (`loot`, `look_around`,
  `eat`).
* Supervisor forced actions and alarm reflexes **suspend** the program and run as they do today. When
  they finish, the program resumes the current step, unless one of these material changes happened:
  health fell below `retreat_health_hp`, the player moved more than 8 blocks or changed dimension, or
  the player died. Then a replan is triggered (`supervisor_interrupt`).
* Steps are idempotent where possible: a step that is reissued (after an adjust or a resume) computes
  its own remaining work from the ledgers (for example, `gather` counts what is already held).
* Programs never change gates, invariants, deadlines or risk floors. There is no field for it, and the
  directive the planner submits holds only `skill` objectives.

### 5.2 Wire schema (structured output)

The source of truth is the pydantic models in `dsl.py`, with `extra="forbid"`. `program_wire_schema()`
derives the provider schema from them as `rsg.strategist.parse` does today. Every property is required
and nullable. Numeric bounds are written into `description` because structured outputs do not enforce
`minimum` / `maximum`. The code is the validator: all-or-nothing, nothing coerced, and NaN or Infinity
anywhere means rejection. `Step` is an `anyOf` of one object per op, each with `op` as a single-value
`enum`. If the provider's grammar refuses the size, the fallback is `{op, args_json: string}` validated
by the same models (record which form ran).

**[R5] Default wire form: compact clauses.** With every property required and nullable, each target,
guard and expect object writes out 8 to 11 nulls. The S1 example below comes to about 800 output
tokens of JSON before any thinking, which is about twice the 700 the cost model assumed. Over the
claude_code CLI the schema also becomes a `StructuredOutput` tool whose validation failures the CLI
retries invisibly. So the **default** wire form keeps the program skeleton typed (`intent`,
`confidence`, `escalate`, `steps[]` with `op` as an enum, `budget_s` and `on_fail`) and writes
targets, guards, expects and args as short clause strings in a mini-grammar that `dsl.py` parses
strictly:

```
"args":   "target=spot:t0 stop_within=3 expect_block=#logs"
"guards": ["no_progress(6s,1b)", "health_below(8)"]
"expect": ["near(spot:t0,4)", "has_item(#logs,4)"]
```

The grammar has one form per guard, expect and target kind (section 5.4). It accepts no free text and
no defaults the table does not list. A parse error counts as a validator error and goes to the repair
round. The fully typed schema below remains the reference and the replay A/B arm. Record per call
which form ran, its output tokens and its parse/repair rate. Keep the typed form only if it beats the
compact form on compile rate by more than 5 points.

```json
{
  "type": "object", "additionalProperties": false,
  "required": ["intent", "confidence", "escalate", "steps", "landmarks", "replan_if"],
  "properties": {
    "intent":     {"type": "string", "description": "<= 200 chars: what this program achieves and why now"},
    "confidence": {"type": "number", "description": "0..1, your probability that every step verifies"},
    "escalate":   {"type": "boolean", "description": "true if this situation needs the stronger model"},
    "steps":      {"type": "array", "minItems": 1, "maxItems": 5, "items": {"$ref": "#/$defs/step"}},
    "landmarks":  {"type": "array", "maxItems": 3, "items": {"$ref": "#/$defs/landmark"}},
    "replan_if":  {"type": "array", "maxItems": 3, "items": {"$ref": "#/$defs/guard"}}
  },
  "$defs": {
    "step": {"anyOf": ["<one object per op: {op: {enum:[<op>]}, args: <op args>, why, budget_s, guards, expect, on_fail}>"]},
    "common_step_fields": {
      "why":      {"type": "string", "description": "<= 120 chars"},
      "budget_s": {"type": "number", "description": "IGT seconds, 1..op max (op table)"},
      "guards":   {"type": "array", "maxItems": 4, "items": {"$ref": "#/$defs/guard"}},
      "expect":   {"type": "array", "maxItems": 3, "items": {"$ref": "#/$defs/expect"}},
      "on_fail":  {"enum": ["replan", "skip", "stop"]}
    },
    "target": {
      "type": "object", "additionalProperties": false,
      "required": ["kind", "landmark", "xyz", "spot", "pixel", "image", "bearing_deg", "distance"],
      "properties": {
        "kind":        {"enum": ["landmark", "xyz", "spot", "pixel", "bearing"]},
        "landmark":    {"type": ["string", "null"], "description": "L<n> from MEMORY"},
        "xyz":         {"type": ["array", "null"], "items": {"type": "number"}, "description": "3 numbers, F3 feet coordinates"},
        "spot":        {"type": ["string", "null"], "description": "t<n> from SURROUNDINGS"},
        "pixel":       {"type": ["array", "null"], "items": {"type": "number"}, "description": "[u, v] in image pixels"},
        "image":       {"type": ["integer", "null"], "description": "image index (0 = current frame; contact sheet tiles are separate indices)"},
        "bearing_deg": {"type": ["number", "null"], "description": "absolute F3 yaw, -180..180"},
        "distance":    {"type": ["number", "null"], "description": "rough blocks; only sets walking legs"}
      }
    },
    "guard": {
      "type": "object", "additionalProperties": false,
      "required": ["guard", "effect", "hp", "n", "cls", "blocks", "seconds", "y", "item", "center"],
      "properties": {
        "guard":   {"enum": ["health_below", "hunger_at_most", "hostile_within", "no_progress", "outside_radius",
                             "y_below", "y_above", "took_damage", "air_below", "night", "item_at_least"]},
        "effect":  {"enum": ["fail", "done"], "description": "done = stop the step early as a success (item_at_least only)"},
        "hp": {"type": ["number", "null"]}, "n": {"type": ["integer", "null"]}, "cls": {"type": ["string", "null"]},
        "blocks": {"type": ["number", "null"]}, "seconds": {"type": ["number", "null"]}, "y": {"type": ["number", "null"]},
        "item": {"type": ["string", "null"]}, "center": {"anyOf": [{"$ref": "#/$defs/target"}, {"type": "null"}]}
      }
    },
    "expect": {
      "type": "object", "additionalProperties": false,
      "required": ["expect", "item", "n", "target", "blocks", "dimension", "block", "milestone", "lo", "hi", "kind"],
      "properties": {
        "expect": {"enum": ["has_item", "near", "dimension", "targeting", "milestone", "y_between", "landmark_recorded"]},
        "item": {"type": ["string", "null"]}, "n": {"type": ["integer", "null"]},
        "target": {"anyOf": [{"$ref": "#/$defs/target"}, {"type": "null"}]}, "blocks": {"type": ["number", "null"]},
        "dimension": {"type": ["string", "null"]}, "block": {"type": ["string", "null"]}, "milestone": {"type": ["string", "null"]},
        "lo": {"type": ["number", "null"]}, "hi": {"type": ["number", "null"]}, "kind": {"type": ["string", "null"]}
      }
    },
    "landmark": {
      "type": "object", "additionalProperties": false, "required": ["name", "kind", "target"],
      "properties": {"name": {"type": "string"}, "kind": {"type": "string"}, "target": {"$ref": "#/$defs/target"}}
    }
  }
}
```

Example (S1, the opening program):

```json
{"intent": "Logs from the birch cluster t0, then a table and wooden pickaxe on the spot, then stone.",
 "confidence": 0.75, "escalate": false,
 "landmarks": [{"name": "birch cluster", "kind": "trees", "target": {"kind": "spot", "spot": "t0", "...": null}}],
 "replan_if": [{"guard": "night", "effect": "fail", "...": null}],
 "steps": [
  {"op": "approach", "args": {"target": {"kind": "spot", "spot": "t0"}, "stop_within": 3, "expect_block": "#logs"},
   "why": "nearest trunk", "budget_s": 25, "guards": [{"guard": "no_progress", "seconds": 6, "blocks": 1, "effect": "fail"}],
   "expect": [{"expect": "near", "target": {"kind": "spot", "spot": "t0"}, "blocks": 4}], "on_fail": "replan"},
  {"op": "gather", "args": {"item": "#logs", "count": 4}, "why": "table + sticks + pickaxe", "budget_s": 60,
   "guards": [], "expect": [{"expect": "has_item", "item": "#logs", "n": 4}], "on_fail": "replan"},
  {"op": "craft", "args": {"items": [{"item": "wooden_pickaxe", "n": 1}], "gather": false}, "why": "tool for stone",
   "budget_s": 40, "guards": [], "expect": [{"expect": "has_item", "item": "wooden_pickaxe", "n": 1}], "on_fail": "replan"},
  {"op": "mine_down", "args": {"target_y_min": 55, "target_y_max": 62, "mine_ores": false}, "why": "reach stone",
   "budget_s": 60, "guards": [{"guard": "item_at_least", "item": "cobblestone", "n": 6, "effect": "done"}],
   "expect": [{"expect": "has_item", "item": "cobblestone", "n": 6}], "on_fail": "replan"},
  {"op": "craft", "args": {"items": [{"item": "stone_pickaxe", "n": 1}, {"item": "stone_axe", "n": 1}], "gather": false},
   "why": "segment goal", "budget_s": 40, "guards": [], "expect": [{"expect": "has_item", "item": "stone_pickaxe", "n": 1}], "on_fail": "replan"}]}
```

(`"...": null` stands for the remaining nullable fields; the real answer carries all of them.)

### 5.3 Ops

Budgets are IGT seconds, written as default / max. **Risk** marks ops that get a critic pass (section 9). "Macro" means a new
`commander.*` skill registered in the skill registry (so gates, preconditions and budgets apply to it).
Every op also accepts the common fields. Default `expect` rules apply when the model gives none.

| op | args | compiles to | budget | risk | default expect |
|---|---|---|---|---|---|
| `goto` | target, tol | Overworld: `overworld.walk_to {x,z,tol}` (falls back to `motor.walk_to` after one `motor.blocked`). Nether: `nether.travel {x,z,mode}` | 60 / 300 | lava when Nether | `near(target, tol+1)` |
| `walk_bearing` | yaw_deg, blocks (<= 64) | x,z from the F3 position, then `overworld.walk_to` | 30 / 120 | - | `near` |
| `approach` | target, stop_within, expect_block? | macro `commander.approach`: target to facing (section 4), `look_to`, verify on the F3 targeted block, walk the bearing in legs of 8 or fewer blocks with re-aim, stop within reach | 30 / 120 | - | `near`, `targeting` if expect_block |
| `look_around` | views (4/8), pitch, spot_classes? | macro `commander.survey`: `capture_ring` (vision.py) builds the contact sheet; with spot_classes, one `VisionAdvisor.spot` call; targets go to `t*` | 5 / 15 | - | none (info step, optional) |
| `spawn_survey` | - | `overworld.spawn_survey` | 30 / 60 | - | landmark_recorded |
| `gather` | item, count | `overworld.gather {item, count}` | 60 / 300 | - | `has_item(item, count)` |
| `mine_down` | target_y_min/max, heading?, mine_ores | `overworld.staircase_down` (never straight down) | 60 / 400 | **yes** (lava) | `y_between` |
| `tunnel` | heading, n | `motor.tunnel_1x2` (Overworld) / `motor.tunnel` | 60 / 240 | - | `near` |
| `craft` | items [{item,n}], gather | `overworld.craft_kit {items, gather}` | 40 / 300 | - | `has_item` per item |
| `smelt` | item (output), n | `overworld.craft_kit {items:{item:n}}` (the goal graph plans the furnace and fuel) | 60 / 300 | - | `has_item` |
| `place` | block, target, face? | `motor.place_block` | 5 / 20 | - | `targeting` |
| `bucket` | action fill/pour/scoop, fluid, target | `motor.select_item` + `motor.use_item {expect_count_delta}` | 10 / 30 | **yes** if lava | `has_item(bucket kind)` |
| `eat` | target_hunger? | `survival.eat` | 10 / 40 | - | none (optional) |
| `loot` | structure (village/shipwreck/ruined_portal/buried_treasure) | `overworld.loot_village` / `loot_shipwreck` / `ruined_portal_look` / `buried_treasure` | 120 / 600 | - | none (optional) |
| `golem` | - | `overworld.golem_pillar`, then `overworld.kill_golem` (2 calls) | 90 / 300 | **yes** | `has_item(iron_ingot, 3)` |
| `find_lava` | cave | `portal.find_lava` | 60 / 300 | - | landmark_recorded(lava) |
| `build_portal` | - | `portal.prepare_pool`, then `portal.cast` | 180 / 600 | **yes** | milestone(portal.frame) |
| `light_portal` | - | `portal.light` | 10 / 40 | **yes** | milestone(portal.lit) |
| `set_base` | respawn, spare_kit | `portal.set_base` (or `survival.set_respawn` / `survival.place_spare_kit`) | 60 / 240 | - | milestone |
| `enter_portal` | target (landmark/nearest) | macro `commander.enter_portal`: walk into the portal interior, hold up to 10 s, `dimension` changes on F3; the way back is `nether.exit_home_portal` | 15 / 60 | **yes (Opus critic on first Nether and End entry)** | `dimension` |
| `nether_arrival` | - | `nether.arrival` | 30 / 120 | - | milestone |
| `find_structure` | want (bastion/fortress/any) | `nether.structure_search` (then `nether.search_step_out`) | 120 / 900 | **yes** | landmark_recorded |
| `classify_bastion` | - | `nether.bastion_classify` | 30 / 120 | - | none |
| `gold_boots` | - | `nether.gold_boots` | 30 / 180 | - | milestone(nether.gold_boots_on) |
| `bastion_gold` | route (reachable/bridge) | `nether.reachable_gold` / `nether.bridge_chalice` | 120 / 600 | **yes** | `has_item(gold_ingot, n)` |
| `barter` | target_pearls | `nether.booth_barter` | 300 / 1200 | **yes** | `has_item(ender_pearl, n)` |
| `pearls_endermen` | target_pearls | `nether.enderman_cell_hunt` / `overworld.enderman_cell_hunt` | 300 / 1200 | **yes** | `has_item(ender_pearl, n)` |
| `blaze_rods` | target_rods | `nether.fortress_approach`, then `nether.spawner_bunker` | 300 / 1500 | **yes** | `has_item(blaze_rod, n)` |
| `bank` | - | `nether.bank_at_portal` / `survival.bank_objectives` | 60 / 300 | - | milestone |
| `exit_nether` | - | `nether.exit_home_portal` | 60 / 300 | **yes** | `dimension(overworld)` |
| `craft_eyes` | target | `endgame.craft_eyes` | 30 / 60 | - | `has_item(ender_eye, n)` |
| `triangulate` | - | `endgame.triangulate` (`endgame.follow_eye` fallback) | 600 / 2400 | - | landmark_recorded(stronghold) |
| `dig_to_stronghold` | x, z | `endgame.dig_to_stronghold` | 300 / 600 | **yes** | `y_between` |
| `stronghold_search` | - | `endgame.stronghold_dfs` / `stronghold_backtrack` | 300 / 1200 | - | landmark_recorded(portal_room) |
| `portal_room` | enter | `endgame.portal_room` | 300 / 600 | **yes (Opus)** | milestone |
| `end_arrival` | - | `endgame.end_arrival` (+ `end_bridge_west` / `end_staircase_west`) | 120 / 480 | **yes (Opus)** | milestone(end.inside_ring) |
| `crystals` | - | `endgame.shoot_crystals` / `endgame.caged_crystal` | 300 / 600 | **yes** | milestone(dragon.crystals_cleared) |
| `dragon` | mode (melee/bed) | `endgame.first_perch_watch`, then `endgame.perch_melee` / `endgame.perch_bed` | 300 / 600 | **yes (Opus for bed)** | milestone(dragon.killed) |
| `exit_end` | - | `endgame.exit_portal` | 20 / 120 | - | none |
| `shelter` | mode (seal/sleep/seal_and_eat) | `survival.seal_in` / `sleep_or_seal_in` / `seal_and_eat` | 60 / 360 | - | none |
| `retreat` | from_cls? | `survival.evade_threat` / `survival.break_line_of_sight` | 15 / 60 | - | none |
| `fight` | target_cls, bearing? | `survival.fight_threat` / `survival.pillar_fight` | 30 / 120 | **yes** | none |
| `pillar` | n | `motor.pillar_up` | 10 / 40 | **yes** if n > 4 | `y_between` |
| `wait` | seconds (<= 30), until (day/null) | macro `commander.wait`: stand still, sneaking, all guards active | 10 / 30 | - | none |
| `reread` **[R4]** | fields (f3/vitals/inventory) | `motor.read_full_inventory` and/or a forced full F3/HUD capture with `keep_f3_open` | 2 / 5 | - | the named fields come back `ok` |
| `use_skill` | skill, params | any registered skill outside `motor.*` / `reflex.*`, params checked by `SkillSpec.validate_params` | the spec's default / max | the skill's risk class + tags | none |

`use_skill` keeps the DSL from lagging behind the skill library. The typed ops are there because they
carry good defaults (expect, risk) and keep programs short and readable.

### 5.4 Guards and expectations

Guards compile to `PredicateSpec` abort conditions on the `SkillCall`. `run_skill_call` already polls
them against the latest WorldView, so a guard trip cancels the call within one view refresh. Guards
can only add aborts. The base aborts (`core.health_below(retreat_health_hp)`, `core.dead`) and the
exemptions in `CallPolicy` stay as they are.

| guard | predicate | notes |
|---|---|---|
| `health_below{hp}` | `core.health_below` | hp >= the policy floor |
| `hunger_at_most{n}` | `core.hunger_at_most` | |
| `hostile_within{cls, blocks}` | `core.detection_within` | |
| `no_progress{seconds, blocks}` | new `commander.no_progress` | position delta over the IGT window, from the WorldView history ring the guard keeps. Count mode: the item count, or any other item gained, 1.5 b of travel, 1 block of descent, or a block broken (F3 target vanished while still); one half-window grace while a block is targeted |
| `outside_radius{center, blocks}` | new `commander.outside_radius` | |
| `y_below{y}` / `y_above{y}` | new `commander.y_below` / `y_above` | |
| `took_damage{hp}` | new `commander.health_dropped` | health dropped by `hp` or more since the step started |
| `air_below{n}` | new `commander.air_below` | |
| `night` | `core.day_time_at_least` | dusk tick taken from facts |
| `item_at_least{item, n}` | `core.item_at_least` | `effect: done` stops the step as a success |
| (always added) | new `commander.interrupt{program, step}` | true when a glance, the operator or the planner has set the flag |

The new predicates are registered into the run's shared `PredicateRegistry` under the `commander.*`
namespace, with `on_unknown=FALSE` (as for the core abort predicates; the supervisor's alarms cover
unknown vitals).

**[R8] Guards are checked against the op before they run.** Guards are written by the model. A
`no_progress` guard on `gather` (the player stands still while chopping), on `craft`, on `wait` or
on `shelter` would trip on correct play and freeze progress through repeated replans. So:

* Each op declares which guard kinds it accepts, and the compiler rejects any other guard (a
  validator error, sent to the repair round). For stationary ops `no_progress` means **count
  progress** (ledger delta), never position.
* Each op has default guards with tuned thresholds (for example, `goto`: `no_progress(8s,2b)`). The
  model can only tighten a default guard within a bounded factor (at most 2x stricter). Looser
  values are clamped to the default.
* A guard trip whose deciding reading was `suspect` or `stale` (R4) does not fail the step. It
  forces one fresh perception read; the step fails only if the guard still trips on that read.
* Every guard trip is logged with the guard, its reading and the reading's trust. The replay eval
  scores guard **precision**: whether the oracle shows the step would still have verified
  without the trip. A guard kind whose precision is below 70% falls back to its default thresholds
  and is reported.

Expectations are checked after each step on the latest view, and on the outcome evidence:

| expect | check | when unknown |
|---|---|---|
| `has_item{item, n}` | verified ledger count (`InventoryLedger`, pixel-committed) | run `motor.read_full_inventory` once (about 1-2 s), then judge |
| `near{target, blocks}` | F3 feet position | one forced perception re-read, then FAILED(unknown) |
| `dimension{d}` | F3 dimension | as above |
| `targeting{block}` | F3 targeted-block id | as above |
| `milestone{id}` | `MilestoneLedger` | - |
| `y_between{lo, hi}` | F3 Y | as above |
| `landmark_recorded{kind}` | a new CoordinateBook entry of that kind since the step started | - |

Verdicts are VERIFIED, FAILED or UNKNOWN. UNKNOWN after the single re-read counts as FAILED, with
reason `verify.unknown`. A skill's SUCCEEDED outcome never counts as a postcondition by itself: the
supervisor credits outcomes only on evidence already, and the Commander adds its own checks on top.

## 6. Executor

### 6.1 Planner (`CommanderPlanner.process_due`, before each cycle)

1. Return at once when no replan is due and the current step is still pending or running.
2. Enter `pause.think(PauseReason.THINK_ARBITER)`. In TRAINING this is the `TickFreezePauser`: no
   menu, and the frame stays the game view. Core change request 2 asks for `THINK_COMMANDER`.
3. Build the packet. Pick the model (section 8). Call `LlmClient.complete` with no tools, the program
   schema, and a per-role `timeout_s` (Sonnet 30 s, Opus 90 s).
4. Parse and compile. **[R2] Compilation also does a feasibility pass on step 1.** It checks the
   compiled skill's `SkillSpec` preconditions against the current view (tools, items, dimension) and
   runs `GateRegistry.allows` dry. It also looks up the failure index (section 7) under the step's
   **failure key**, and a key that already has 2 or more failures in this attempt makes step 1
   infeasible unless the TRIGGER shows that the cause has changed. Later steps get the precondition
   check against the state that the expects of earlier steps promise. Any failure here is a validator
   error with the reason code: for example `precondition: overworld.staircase_down needs a pickaxe;
   ledger has none`, or `avoid: spawn_survey failed 2x (perception_unknown)`. That catches before
   execution the loops seen in the S1 llm attempts, where `staircase_down` was picked again and again
   with no pickaxe (`overworld.no_tool`) and `spawn_survey` was re-requested after repeated
   `perception_unknown` failures. On validator errors (unknown landmark, an item not in the registry,
   a `pixel` off the image, a budget over the maximum, a skill the compiler cannot build, a feasibility
   failure), run one **repair round**:
   the same model, the same prefix, and a TRIGGER of `repair` listing the errors. If that also fails,
   issue the coded scheduler's pick for this cycle (`tier=coded_fallback`) and back off 2 cycles.
5. Record landmark proposals in `CommanderMemory` (unverified, with the F3 position at the time plus
   bearing and distance as an xyz and a radius).
6. Submit a `Directive` (model id `commander:<model>`, `stage` = current phase, the current stage
   epoch) through `supervisor.directives.submit`. It carries the current step's `skill` objective(s)
   at priority 10, with the step's params. `DirectiveGate` validates it as for any strategist directive.
   The gated generator then offers the step on the next option set (directive skill objectives are
   candidates even outside the phase card; see gates.md).
7. Leave the think pause.

On the next steps of a program, the planner submits the next step's directive at the step boundary,
with no model call.

### 6.2 Arbiter (`CommanderArbiter.choose(view, directive, options)`)

1. `CodedScheduler.screen` runs first (as in `LlmArbiter`). Forced and safety picks are code's, and the
   program is suspended while they run.
2. Find the offered option whose skill and params match the current planned call. Then build the
   `SkillCall` with `CallBuilder` (params already merged by the generator), `tick_budget` = step budget
   (capped by `SkillSpec.max_tick_budget`), and abort conditions = base aborts + step guards +
   `commander.interrupt`.
3. If the skill is in `options.removed`, the step is GATE_BLOCKED (gate ids from `removed`). Return
   the coded pick only if it is a safety pick; otherwise return `NO_OPTION` with rationale
   `replanning`, and set `replan_due(gate_blocked)`. The next cycle's before-hook replans. One idle
   cycle is the cost.
4. If the step is risky (section 9) and not yet reviewed, the critic runs inside this decision's
   think pause.
5. `record_outcome(outcome, view)` runs the postcondition checks (5.4), updates memory and the
   failure index, and advances the program or sets `replan_due(step_failed)`.

The arbiter publishes `ArbiterDecided` like every arbiter. Accepted Commander calls carry
`tier=commander` and `model_id`.

### 6.3 Deterministic monitors (frame rate, no model)

* Unchanged: supervisor alarms (fire, lava, falling, low air, creeper, damage), invariants, the stall
  and loop detectors, reflex skills, base aborts and gates.
* Added: the step guards (5.4) and the program's `replan_if` guards (evaluated by the planner on every
  view while a program is active).
* **Salience** (`monitor.Salience`, computed each view, cheap) is a score from:
  * a new detection class or hostile since the last glance;
  * health or food dropping;
  * a new hazard reading (lava, drop, water) within 6 blocks;
  * progress below 50% of expected (blocks per IGT second toward the target for movement ops; count
    rate for gather and mine);
  * a biome or dimension change;
  * a light level drop or crossing dusk;
  * a hostile subtitle;
  * the targeted block differing from the step's expect_block.

  Salience gates the glances (6.4). It never aborts anything on its own.

### 6.4 Check-ins (glances)

**[R6] What glances are for, and the v1 cadence.** A glance does not catch hazards. At 4 s of IGT
and the 3.5 b/s target speed, the player covers about 14 blocks between glances, and a lava edge or
a drop arrives well inside one interval. A 512x288 frame also sees no more than the hazard detector
does. Lava, drops, water, mobs and fire belong to the deterministic monitors alone (6.3), and in
TRAINING to lockstep stepping (`SyncStepper.step_observe`) where the motor supports it. Glances catch
**slow semantic failures**: the wrong target, a walk in a wrong but safe direction, circling, a
structure misread, or a step whose purpose has gone (for example, the trees ran out). So **v1 has no
periodic cadence.** A glance runs only:

* when salience fires (6.3);
* when progress stays below 50% of the expected rate for 2 checkpoints in a row;
* at a step boundary under the rule further down.

`max_silence_s` goes up to 30 s IGT. The periodic cadence below becomes an A/B arm (`--checkin-s 4`),
kept only if replay or live data shows it catches failures that salience misses. Target: 60-120
glances per 60 IGT minutes instead of about 400.

* **Cadence (A/B arm only, [R6]):** `checkin.cadence_s` (default 4 s IGT, configurable 2-10) applies only to "watch" ops
  (goto, walk_bearing, approach, gather, mine_down, tunnel, find_lava, find_structure, nether travel,
  fight, retreat, triangulate legs). Set pieces that own their own safety loop (`build_portal`,
  `barter`, `blaze_rods`, `portal_room`, `crystals`, `dragon`) use 10 s. GUI ops (craft, smelt, chest,
  bank) get none, because the HUD is hidden and the world is not pausable inside a container screen.
* **Skip rule:** a due glance is skipped (logged SKIP) when salience is 0 and progress is on track.
  Silence is capped by `max_silence_s` (20 s IGT): a glance is forced after that much time without
  one.
* **Step boundaries:** a glance runs before the next step unless the previous step was VERIFIED,
  salience is 0, the next step is not risky, and its target is not a `pixel`/`spot` reference to an
  older frame.
* **Where it runs (cooperative checkpoints):** `ctx.extras["commander.checkpoint"]` is a
  `CheckpointHook`. The motor's long loops await it at cycle boundaries where no keys are held: each
  `walk_to` gait cycle, each block in `tunnel`/`staircase_*`, each log in `gather`, each sweep step.
  When a glance is due, the hook enters `pause.think`, runs the glance, applies the verdict and
  resumes. This is one `await maybe_checkpoint(ctx)` line per loop in `rsg/motor/primitives/move.py`
  and `blocks.py` and in the overworld `gather` loop. It needs no new pause path, and in the pause tier
  the motor already pauses at these points for move-pause-check. Skills that never reach a checkpoint
  within 2 x cadence are covered by the deterministic guards. v1 logs `checkin_missed`. The fallback is
  an executive-level pause like the alarm path (`Executive.pause_running_for(reason)`, a runner change
  request), built only if replay data shows missed glances matter.
* **Glance request (Haiku 4.5, no thinking):**
  * system: about 450 tokens; no caching, because this is below Haiku's 4,096-token minimum
    cacheable prefix and a call costs about $0.002 anyway;
  * text: about 700 tokens (step op, args, why, expect, budget used, progress metrics, vitals,
    detections and hazards, salience reasons);
  * one 512x288 frame.
* **Glance answer schema:** `{"verdict": "continue|abort|adjust|escalate", "reason": "<= 120 chars",
  "hazard": "none|lava|drop|water|mob|stuck|wrong_target|other", "adjust": {"param": "...", "value":
  ...} | null}`.
* **Verdicts:**
  * `continue`: nothing happens.
  * `abort`: sets `commander.interrupt`. The call is cancelled by its own abort poll (outcome
    CANCELLED, reason `commander.glance_abort`), and the planner replans with the glance reason and
    the same frame.
  * `adjust`: allowed only for whitelisted params of idempotent ops (`goto`/`walk_bearing` target
    offset of 8 blocks or fewer, `gather` count, a budget extension of up to +50%). At most one adjust
    per step. The call is cancelled and reissued with the new params. Anything else counts as an abort.
  * `escalate`: abort, then an Opus replan.
* **Advisory mode:** until the replay eval passes (section 14), `checkin.authority: advisory`. Verdicts
  are logged and scored against the oracle afterwards, and only `abort` with `hazard` in
  {lava, drop, water} takes effect.

### 6.5 Fallback to the coded scheduler

| Condition | Effect |
|---|---|
| Provider error or timeout on a Commander call | Coded pick for this cycle. After 3 consecutive failures, back off 5 cycles (as `LlmArbiter` does). |
| Invalid program after the repair round | Coded pick for this cycle, then retry the Commander next cycle with trigger `repair_failed`. |
| Usage limit (`UsageLimitLatch` tripped by any role) | **[R11]** In a scored segment run, **end the attempt** with outcome `infra:usage_limit`. It is excluded from the arm's success denominator and listed separately, and the batch stops (no retry loop on the limit). Switching to coded mid-attempt would credit the Commander arm with coded results. In a full run outside a benchmark, coded + the segment goal directive as before. Row field `usage_limit`. |
| **[R3]** Think-pause health: the world fails to resume (`tick.status` not `running` within 1 s of the end of a think pause, or IGT not advancing within 2 s), or the IGT/wall ratio over the last 60 s of wall time falls below 0.2 while no think pause is open | Force `tick.unfreeze` as the owner, re-confirm, and log `PAUSE_LEAK`. A second leak ends the attempt with `infra:pause_leak`. Glances stop for the rest of the attempt (fewer pauses). |
| **[R2]** No objective progress: the milestone ledger and the exit-gate `have/need` have not advanced in 3 programs **or** 120 s of IGT | Opus replan with trigger `no_progress_global`. The packet gets the last 3 intents and their outcomes, and the plan must change the strategy slot (section 7) or name a different failure key. After a second trigger, the coded scheduler takes 3 decisions, then the Commander resumes. |
| Budget: 70% of `budget_usd` used | Opus only for deaths and phase starts; glance cadence doubles. |
| Budget: 100% | Coded scheduler for the rest of the attempt. Row field `budget_exhausted`. |
| The same **failure key** failed 2 times across programs **[R2]** (was: (op, args-hash) 3 times, which a re-plan escapes by changing one count or budget) | The feasibility pass (6.1 step 4) rejects that key until the cause changes. After a third failure, the coded scheduler takes 3 decisions, then the Commander again with an AVOID line. |
| Glance or critic provider down | Glances off (deterministic guards only). The critic falls back to "gates only, plus a conservative veto of first Nether/End entry without a confirmed respawn and bank". |

## 7. Memory and landmarks (`CommanderMemory`, code-owned)

* **Objective stack:**
  * the run or segment goal (`SegmentSpec.goal` or `TOP_LEVEL_GOAL`);
  * the phase objective (the phase exit gate with `have/need` from the ledger);
  * the program intent, quoted as planner data (200 characters or fewer).
* **Landmarks:** `L1..L32`. Verified entries mirror the CoordinateBook (portals, bed/spawn, chests,
  structures, lava pools, stronghold estimate). Commander entries come from landmark proposals, pixel
  estimates and spot targets (xyz plus a radius, source `pixel_estimate`, `verified: false`). They are
  promoted only when the CoordinateBook commits a matching entry on evidence. The packet shows the 12
  nearest and phase-relevant entries.
* **Step log:** the last 8 steps (op, compact args, outcome status, reason code, IGT used, VERIFY
  verdicts, guard / glance / critic reason). Written by code only.
* **Failure index [R2]:** `failure key -> count, last reason, the state fingerprint at failure`. The
  failure key is `(compiled skill, reason class, target cell)`:
  * the reason class is the outcome reason code with its detail removed (`perception_unknown`,
    `no_tool`, `blocked`, `timeout`, `guard:no_progress`, ...);
  * the target cell is the landmark id, or the target's xz rounded to a 16-block cell, or `-` when
    the step has no target.

  Changing a count or a budget therefore gives the same key. The state fingerprint (tools held, the
  dimension, the time-of-day bucket, the trust of the fields the step read) is what "the cause
  changed" in 6.1 is checked against. A failure whose verify verdict was UNKNOWN because of perception
  counts under the reason class `perception` and does **not** count against the plan (R4). It still
  feeds the perception failure taxonomy. Rendered as `AVOID` lines; feeds escalation.
* **[R10] Strategy slot (plan of record).** One code-owned record per phase: the route choice (for
  example `structureless` / `village` / `shipwreck` / `ruined_portal`; in the Nether
  `bastion:<type>` / `fortress_first`), the exit-gate checklist with `have/need`, and up to 3 named
  sub-goals with IGT deadlines from the milestone clock. **Only an Opus call writes it**: at a phase
  start, on `no_progress_global`, or on an escalation whose program sets `strategy_change: true`
  (a new schema field, with a reason of 160 characters or fewer). Sonnet programs must name the
  sub-goal they serve, and the compiler rejects a step that serves none. Shown verbatim (quoted) in
  MEMORY. This stops Sonnet from changing the route on every replan. The strategist runs already
  showed this pattern: one directive moved to `structureless`, and a later directive put
  `spawn_survey` and `loot_village` back in its preferred list. It also gives Sonnet the long-horizon
  thread that a stateless 5-step planner otherwise loses.
* **No other free model text is fed back.** Only the intent and the critic's reason, both quoted.
  This follows the strategist's rule that self-written notes are the riskiest knowledge carrier.
  Program rationales go to the logs only.

## 8. Escalation policy (`EscalationPolicy.pick`)

| Role | Default model | When |
|---|---|---|
| Commander | `claude-sonnet-5-5`, effort `low` (A/B against `medium` in the replay eval) | every plan not listed below |
| Escalation | `claude-opus-5-5`, effort `medium` (set explicitly) | phase start (the phase-opening program); 2nd consecutive failed program on the same objective; any death, respawn or invariant violation; a program with `confidence < 0.5` or `escalate: true`; a glance `escalate`; two critic vetoes on one step; the first entry into a new risk zone (bastion approach, fortress approach, End) |
| Glance | `claude-haiku-4-5`, no thinking | check-ins (6.4) only; never plans |
| Critic | Sonnet; Opus for irreversible steps | section 9 |

* **De-escalation:** after one Opus program verifies in a phase, the next plan goes back to Sonnet.
* **Budget-aware:** see 6.5.
* **Single-model arm:** run Opus at effort `low` as the only Commander as well. The newest model at low
  effort often matches a cheaper model at higher effort, and a single model keeps one cache namespace
  (caches are per model). The replay eval decides between the two-model cascade and one model.
* **Providers:** `claude_code` (the user's Max login) is the default for every role. The `anthropic`
  API path is implemented but off (`commander.provider: claude_code`) until the user adds a key and
  approves a budget. No code path in this workflow spends API money.

## 9. Critic for risky steps

* **Which steps get a critic.** A step gets a critic when any of these holds:
  * the op is in `RISKY_OPS` (the **risk** column in 5.3);
  * a compiled skill's `SkillSpec.risk` is HIGH;
  * its `gate_tags` meet `CRITIC_TAGS` = {`lava_adjacent`, `uses_bed`, `enter_bastion`,
    `approach_piglins`, `break_gold_block`, `melee`, `attack_dragon`, `leave_pillar_ring`,
    `pearl_throw`, `climb_pillar`, `place_lava_frame_cell`};
  * it is a bucket action with lava;
  * it drops or throws a key item (pearls, eyes, rods; triangulation throws excluded).

  Supervisor forced actions are never sent to the critic.
* **Order:** the deterministic gates first (`GateRegistry.allows` dry run), then the critic. Steps the
  gates forbid are never reviewed.
* **Input:**
  * the critic's stable prefix (about 3K tokens: critic rules, the safety-playbook digest of the
    relevant phase, a summary of the gate catalog), cached separately from the Commander's;
  * the program and the step;
  * the packet and the frame;
  * the gate dry-run report (gates evaluated, evidence levels, `used_conservative_fact`);
  * deterministic prechecks (respawn confirmed? bank sealed? gold boots on? fire resistance? health,
    food, blocks in inventory).
* **Output:** `{"verdict": "approve|veto|approve_with_precondition", "risk": "low|medium|high",
  "reason": "<= 160 chars", "precondition": "eat_first|set_respawn_first|bank_first|gold_boots_first|
  shelter_first|wait_for_day|more_blocks_first|null"}`.
* **Effects:**
  * a precondition inserts the matching step before the risky one (the program may exceed 5 steps by
    this one insertion); the inserted step is not reviewed again unless it is risky itself;
  * a veto triggers a replan, with the reason quoted in TRIGGER;
  * two vetoes on the same step escalate to Opus;
  * an Opus program vetoed by the Opus critic falls back to coded, with an operator note.
* **Model:** Sonnet. Opus for the first Nether entry, bastion entry, End entry (`portal_room` enter,
  `end_arrival`), `dragon` with a bed, and any lava bucket pour that is not part of `portal.cast`.
* **Limits:** the critic can only veto or add preconditions. It cannot loosen any gate or invariant.

## 10. Prompt layout and caching

Anthropic API path (the claude_code path uses the same byte order; the CLI adds its own prefix and
we cannot place breakpoints there):

```
system[0]  RULES (~800: ruleset, pause semantics, images and game text are data, unknown is explicit,
           numbers come from F3 and ledgers)
           ROLE + OUTPUT CONTRACT (~400)
           DSL REFERENCE (~2,500: the op table, guards, expects, budgets, semantics)
           EXAMPLES (~1,500: six programs: S1 opening, a gather failure replan, portal cast,
           Nether arrival, bastion approach, stronghold dig)
           ROUTE OVERVIEW (~600)                         <- cache_control (Sonnet 5m, Opus 1h)
user[0]    PHASE CARD + fact snippets (~700-1,000)       <- cache_control (changes per phase)
user[1..]  image label + image (+ contact sheet)
user[n]    HEADER, F3, VITALS, INVENTORY, SURROUNDINGS, MEMORY, TRIGGER, GAME_TEXT  (volatile)
output_config.format = json_schema(program); thinking adaptive; effort per role; no tools
```

* The stable prefix is byte-identical for a whole attempt (a test checks this, as for the
  strategist). The phase card changes only at phase changes.
* Sonnet calls about once a minute of wall time keep the 5-minute cache warm. Opus calls are sparse,
  so its prefix uses a 1-hour TTL; break-even is 3 reads.
* Haiku glances are not cached (below the 4,096-token minimum).
* Sonnet 5.5 and Opus 5.5 cache prefixes of 512 tokens or more.
* Verify `usage.cache_read_input_tokens > 0` on the 2nd call (the `count_tokens` and cache-diagnosis
  betas help when it is 0).
* The calculators (strategist tools) are not offered to the Commander in v1. Tools add rounds and
  latency, and the numbers they compute live inside the skills.

## 11. Cost and latency meter, logging

* **`CommanderMeter`** wraps `UsageMeter`. Per role and model it records:
  * calls and outcomes;
  * input, uncached, cache read, cache write and output tokens;
  * billed $ (0 on claude_code) and **shadow $** at API prices;
  * wall latency p50/p90;
  * wall seconds paused for thinking.

  It publishes `commander.meter` after each call and enforces `budget_usd` (default $5 for 60 IGT
  minutes, scaled per segment by IGT budget). claude_code token counts include the CLI's own system
  prompt (the arbiter rows show about 4.8K input for a ~2K prompt), so the shadow $ there is an upper
  bound flagged `estimated`. The replay eval also records our own request size, from
  `count_tokens` when an API key exists, otherwise chars / 3.5.
* **`decisions.md`** (through `ReasoningLog`, written live; `tail -f`):

```
00:41 PLAN  sonnet-low 4.1s ~$0.012 trigger=start conf=0.75 "Logs from the birch cluster t0, then table..."
            1) approach t0 <=3b [25s]  2) gather #logs x4 [60s]  3) craft wooden_pickaxe [40s] ...
00:47 STEP  1/5 approach -> overworld.walk_to {x:-961,z:12,tol:3}
00:52 CHECK haiku 1.2s continue "trunk ahead, clear path"
00:56 SKIP  check (salience 0, 1.9 b/s on track)
01:03 VERIFY near(t0,4): VERIFIED (2.6 b)
01:41 ABORT guard no_progress(6s,1b) step 4/5 mine_down
01:42 ESCALATE opus: 2nd failed program on objective cobblestone
01:58 PLAN  opus-medium 13.0s ~$0.05 trigger=guard{no_progress} ...
02:30 CRITIC sonnet light_portal: approve (risk low) "frame verified, no flammables within 2"
02:31 FALLBACK coded: usage limit (role glance)
```

* **`commander.jsonl`:** one record per program, step, check-in, critic call and verification, with
  the compiled calls, packet hash and image refs.
* **`commander/calls/NNN/`:** `request.json` (the full `LlmRequest`, images as files), `frame.jpg`,
  `response.json` and the verdicts. This is the **decision replay set**: every live call can be re-asked
  offline with a new prompt or model.
* **Attempt row** (`results.json`):

```json
"commander": {"programs": n, "steps": n, "verified": n, "replans_by_trigger": {}, "glances": n, "skipped": n,
              "aborts_by_source": {}, "critic": {"approve": n, "veto": n, "precondition": n},
              "calls_by_model": {}, "usd_billed": 0, "usd_shadow": x, "think_wall_s": x, "fallback": null}
```

## 12. CLI and segments

```
rsg commander segments                         # S1..S6 with scenarios, kits, exit gates, budgets
rsg commander run SEGMENT [--n 10] [--variant N|random] [--mode training|validation]
                  [--commander sonnet|opus] [--effort low|medium|high] [--escalation opus|off]
                  [--glance haiku|off|advisory] [--checkin-s 4] [--critic on|off]
                  [--provider claude_code|anthropic] [--budget-usd X] [--out DIR] [--fix-note TEXT]
rsg commander replay --evidence DIR... --role commander|glance|critic --model M [--effort E]
                  [--limit 30] [--pointing-ticks on|off] [--out DIR]          # offline, no game
rsg commander cost [--igt-min 60] [--profile lean|default|heavy]           # prints section 13
rsg commander report [--out DIR]                                            # per-segment dashboard
rsg segment run SEGMENT --arbiter commander ...  # same thing via the existing CLI (arbiter choice added)
```

`run` reuses `SegmentDirector` with `arbiter="commander"`, `knowledge_mode="none"` and
`think_pause="tick_freeze"` (TRAINING). It also uses mod input and mod frames (background play), the
FOV and screen-lock guards, and oracle scoring. The runner needs `StackConfig.arbiter_factory` (or
`arbiter_kind="commander"` routed in `build_upper_stack`) and `executive.set_before_cycle(planner.process_due)`.

| Segment | Scenario (variants) | Start kit | Exit gate (oracle) | IGT budget |
|---|---|---|---|---|
| S1 wood to stone tools | `spawn.structureless` (8) | none | stone_pickaxe AND stone_axe | 600 s |
| S2 iron, bucket, flint | `spawn.village_golem` / `spawn.shipwreck_treasure` / `spawn.ruined_portal` (8 each) | stone tools via `declared_extra` | bucket >= 1 AND flint_and_steel >= 1 (ruined-portal variant: obsidian >= 7 OR the frame completed) | 900 s |
| S3 build and light portal | `portal.lava_pool_cast`, `portal.cave_lava_cast` (8 each) | `portal_cast` | scenario_outcome success (portal lit), then in the Nether after `enter_portal` | 600 s |
| S4a find structure | `nether.arrival` then `nether.structure_search` (8) | `nether_entry` | near a bastion or fortress (scenario outcome) | 900 s |
| S4b pearls | `pearls.barter_booth` (4), `bastion.*` (4 each), `pearls.warped_enderman_cell` (4) | scenario kits | ender_pearl >= 10 | 1200 s |
| S4c blaze rods | `fortress.blaze_bunker` (8) | `fortress` | blaze_rod >= 6 | 900 s |
| S5 eyes and stronghold | `exit.eye_triangulation` (16), `stronghold.entry` / `stronghold.portal_room` (8) | `eye_throw` / `stronghold` | within 20 b of the portal room / portal active (scenario outcome) | 900 s |
| S6 End | `end.arrival` (5), `end.crystals_intact` (1), `end.dragon_perch` (1) | `dragon` | dragon killed (scenario outcome) | 900 s |

**Metrics per segment and arm:**

* success rate with a Wilson 90% interval;
* IGT median and p90 over successes;
* wall median;
* deaths;
* replans and their triggers;
* calls by model;
* shadow $ per attempt and **$ per success**;
* a failure taxonomy (perception, motor, plan, gate, critic, budget, environment).

**Arms:** coded | llm picker (today) | commander-sonnet | commander-sonnet + opus escalation |
commander-opus-low. A segment is "done" at 70% or more over 10 attempts. Then the next segment gets
the attention. A route estimate (the product of segment success rates) shows where effort pays most.

**[R9] Keeping segments honest.**

* **Validation arm.** Every segment that reaches 70% in TRAINING gets 5 attempts in VALIDATION (Esc /
  F3+Esc think pauses, `survey_mode: igt`). The dashboard shows the two columns side by side. The
  route estimate uses the VALIDATION rate. W1 v7 shows why: 9/10 in TRAINING but 3/5 in VALIDATION,
  with both failures being `motor.pause_unconfirmed`.
* **Held-out variants.** Each scenario's variants are split into dev (6) and held-out (2). Prompt,
  example and threshold changes are tuned only on dev; the "done" claim needs the held-out variants
  too.
* **Chained hand-offs.** Kits from `declared_extra` give a clean inventory at daytime with full
  vitals. Real hand-offs are messier: a cluttered hotbar, dusk, half food, unknown landmarks. Once
  two adjacent segments each pass 50%, run them **chained** (S1 then S2 in one attempt, with memory
  and the CoordinateBook carried over). The route estimate then uses the chained rate for that pair.
  Where the practice mod can snapshot the world, save each segment's end state; otherwise record it
  (inventory, vitals, time, landmarks). Recorded end states become extra start variants with
  `declared_extra` matching what was actually held.
* **Infra outcomes are not scored.** `infra:*` outcomes (usage limit, pause leak, screen lock,
  operator interrupt, `refused`) are listed but excluded from success rates. An arm with more than
  20% infra outcomes is marked "not measured". The current S1 sheet would be marked that way. Of its
  15 attempts, 11 were infra outcomes: 7 `aborted` (interrupted), 2 `stuck` with the world frozen,
  1 `refused`, and 1 that ended when the window size changed. The other 4, all coded, timed out at
  600 s. No S1 attempt has succeeded yet.

## 13. Cost model (API prices, 60-minute IGT full run)

**Per-call assumptions** (from the measured claude_code rows: the arbiter used ~4.8K in / 150 out, the
spotter ~4.5K in with 4 images / 380 out, Opus strategist ~21K in / 1.1K out; adjusted to the layout
above):

| Call | Cached read | Uncached in | Out | $ / call |
|---|---|---|---|---|
| Commander, Sonnet 5.5 low | 6,800 | 2,042 (1,600 text + 442 image) | 700 | 0.0124 |
| Escalation, Opus 5.5 medium | 6,800 | 2,500 | 2,000 | 0.0514 |
| Glance, Haiku 4.5 | 0 | 1,350 (incl. 197 image) | 60 | 0.0017 |
| Critic, Sonnet / Opus | 3,000 | 2,242 | 400 / 1,200 | 0.0091 / 0.0336 |
| Spotter, Sonnet (existing, 4 images) | 1,236 | 3,241 | 383 | 0.0106 |

**Cache writes per attempt:** Sonnet about $0.08, Opus about $0.15 (1h TTL), critic about $0.02.

| Profile | Commander (Sonnet) | Opus | Glances | Critic (S/O) | Spotter | **$ / attempt** | Think wall (claude_code) |
|---|---|---|---|---|---|---|---|
| lean (glance 8 s, salience-gated; Opus only at phase starts and deaths) | 45 | 8 | 150 | 12 / 3 | 30 | **~$2.0** | ~16 min |
| **default** (4 s cadence, salience-gated) | 70 | 18 | 400 | 18 / 7 | 40 | **~$3.5** | ~33 min (~17 min on the API) |
| heavy (Opus is the Commander for every program) | - | 90 | 900 | 0 / 25 | 40 | **~$7.8** | ~70 min |
| "Opus judges every decision" (for comparison) | - | 400-1,200 | - | - | - | **$20-62** | 2-5 h |

* **[R5][R6] Revised default.** Two changes push in opposite directions:
  * Typed-schema programs run about 2x the assumed output (about 1.4K instead of 700 for Sonnet, with
    thinking). That would add about $0.9 per attempt. The compact clause form brings the JSON back
    to about 350 tokens, so the assumed 700 holds.
  * Event-triggered glances (60-120 instead of 400) save about $0.5 and **about 12-15 minutes of
    wall time** per attempt on claude_code.

  Net: about **$3.0 per attempt** with the compact form, or $3.9 with the typed form. Think wall time
  is about 20 minutes on claude_code. The table below is the original estimate.
* **Default breakdown:** Commander $0.95, Opus $1.08, glances $0.66, critic $0.42, spotter $0.42.
* **Per segment** (default, scaled by IGT): S1 (10 min) about $0.6; S4b (20 min) about $1.2.
* **A 100-attempt consistency campaign** at default: about $350 at API prices, or $0 billed on the Max
  plan within its usage limits.
* **Sensitivity:** output tokens dominate (adaptive thinking is billed as output). Sonnet at `medium`
  instead of `low` roughly doubles Commander output (+$0.5). Opus is 30% of the bill, so the escalation
  triggers are the main tuning knob.
* **Measured claude_code latency** (62 logged calls, 2026-10-06): the Sonnet arbiter has a median of
  3.2 s and a maximum of 13.3 s (about 150 output tokens). The Sonnet spotter has a median of 4.4 s.
  The Opus strategist has a median of 12.1 s and a maximum of 23.8 s. A Sonnet program with about
  700-1,400 output tokens should take about 8-15 s. Haiku has not been measured yet.
* **Rate limits:** a default run is about 570 calls. On the Max plan this may hit the 5-hour usage
  window across several attempts in a row. That is why the salience gate and the usage-limit latch
  matter. Glances are the cheapest calls to drop.
* **Wall time per 60-minute IGT attempt** (claude_code): about 60 min IGT, plus about 33 min of think
  pauses, plus motor and perception overhead. That is about 2-2.5 h. On the API it is about 1.5-2 h.

## 14. What to measure first (in order)

0. **Window size (not Commander work, but it caps everything).** Restore 1440x900 pt or use GUI scale
   2, then recalibrate. Rerun W1 and T1. Expect walking to go from about 1.5 to 3+ b/s and fewer
   `motor.f3_unreadable` failures.

   **[R1] Primitive gate before any live Commander segment.** On the coded scheduler, in TRAINING,
   with the fixed window, each of the skills S1 compiles to must reach **90% or better over 10 calls**
   from the S1 start variants: `overworld.walk_to` (W1), `overworld.gather #logs` (T1),
   `overworld.craft_kit` (wooden, then stone tools), `overworld.staircase_down` to Y 55-62 with 6 or
   more cobblestone. Coded S1 itself must reach **50% or better**. Today it is 0 successes in 4 scored
   attempts, all of them 600 s timeouts that cycled through `craft_kit` / `staircase_down` with
   `cancelled` and `partial` outcomes. Until then, live time goes to these primitives. The Commander
   work that runs in parallel is offline only (items 1-4). Reason: an S1 program is about 5 skills in
   series. At today's rates of about 60-80% per skill, it succeeds about 5-30% of the time **whatever
   the planner does**, and Commander-vs-coded comparisons at n=10 cannot resolve that.

   **[R3] Pause soak.** In both modes, run a scripted loop of 500 think pauses (freeze/resume in
   TRAINING, F3+Esc/Esc in VALIDATION) over a walking or gathering skill, with no model calls.
   Measure the unconfirmed and leaked pauses. A default 60-minute attempt opens about 300-550 think
   pauses (plans, glances, critic, spotter, alarms). At a failure rate p per pause, the chance of a
   clean attempt is (1-p)^500: about 61% at p = 0.1% and 95% at p = 0.01%. So the target is **p of
   0.01% or less in TRAINING and 0.1% or less in VALIDATION**. Until VALIDATION meets its target,
   `checkin.authority` stays advisory there and the glance trigger is step boundaries only. Evidence
   for the risk: attempt 20261006-090238 (`world frozen for 90s ... while the agent believed it
   running`), attempt 20261006-123000 (`pause/resume loop`), and the two `pause_unconfirmed` failures
   in W1 v7 VALIDATION.
1. **Offline replay eval of the Commander (no game, dozens of calls).**
   * **Data:** 30 decision points sampled from the saved T1, W1 and S1 evidence (about 1,800 frames,
     101 `agent_view.jsonl`, 106 `oracle.jsonl`).
   * **[R1] Failure-enriched sampling.** In the logged S1 llm runs, the Sonnet picker chose the same
     skill as the coded scheduler in 22 of 25 picks. Random decision points therefore mostly measure
     agreement with code. At least 20 of the 30 points must come just before a failure: a step that
     ended `cancelled` / `partial` / `failed`, a loop or stall alarm, or a timeout window. The rubric
     answer is written as "what would have avoided this". Points from the 854x480 window are marked,
     because their F3 text and pixel scale differ from the frames after the fix (R1, item 0). The set
     holds no Nether, portal or End decisions, so its results say nothing about S3-S6.
   * **Arms:** Sonnet low, Sonnet medium, Opus low, Opus medium, with and without pointing ticks.
     About 30 calls per arm on claude_code; start with 2 arms.
   * **Scores:**
     * schema validity and compile rate after at most 1 repair;
     * **grounding**: the angular error of `pixel` / `spot` targets against oracle block positions
       projected into the frame (target 8 degrees or less);
     * op choice against a rubric written per decision point before the run;
     * latency and tokens.
2. **Replay eval of the glance.** 30-40 mid-step frames from the failed trials, labelled from the
   oracle: abort when a fall, water entry, stall or wrong target follows within 5 s IGT, otherwise
   continue. Measure Haiku against Sonnet on abort recall at a false-abort rate of 5% or less. If Haiku
   fails, glances stay advisory and the cadence goes to 8 s with Sonnet only at step boundaries.
3. **claude_code per-call overhead per model** (Haiku vs Sonnet, cold CLI start). If the floor is
   about 2.5 s, the salience gate is mandatory. A warm long-lived CLI session per role is the later
   optimisation.
4. **Offline SimBody mechanics with a scripted Commander** (`ScriptedLlmClient`). Cover program to
   directive to option to call to verify, guard and interrupt cancellation, gate-blocked replan,
   critic precondition insertion, every fallback row of 6.5, and a byte-stable prefix. Tests run with
   timeouts, targeted.
5. **Live S1** (only when the game is free): commander-sonnet against coded and the llm picker, 10
   attempts each in TRAINING with tick freeze.
6. **Then S3** (portal: the riskiest set piece, and the first critic use), then S4a.

## 15. Build plan

1. `dsl.py`, `compile.py` and the predicates, with unit tests. Cover the schema round trip, rejection
   of NaN, unknown ops and budgets over the maximum, compilation of every op against the real registry
   (`build_skill_registry()`), and guards becoming `PredicateSpec`s.
2. `packet.py`, `prompts.py` and `memory.py`, with tests: byte-stable prefix, quoted game text and
   planner text, unknown rendered explicitly, contact-sheet tiling and `ImageMap` round trip, lint
   against rejected claims.
3. `providers.py` and `meter.py`: Haiku support in `ClaudeCodeClient`, the Haiku price, shadow
   pricing. One real Haiku call through claude_code to confirm the CLI accepts no effort or thinking.
4. `replay.py` and `rsg commander replay`. **Run measurement 1-2 here, before any live work.**
5. `planner.py`, `arbiter.py`, `monitor.py` (checkpoint hook plus one-line motor changes),
   `critic.py`, `policy.py`, the runner wiring and SimBody tests (measurement 4).
6. `segments.py` (S1-S6), the CLI, the `ReasoningLog` lines and the dashboard. Then live S1.

## 16. Core and runner change requests

1. `rsg/core/config.py`: `ModelsConfig.commander: CommanderSettings` and `models.arbiter: commander`.
   Until then, `config/commander.yaml` is used.
2. `rsg/core/clock.py`: `PauseReason.THINK_COMMANDER` and `THINK_CHECKIN`, so the pause accounting
   splits planner and glance time. Until then, `THINK_ARBITER` with a `commander` note.
3. `rsg/core/arbiter.py`: `ArbiterKind.COMMANDER`. Until then, `getattr` fallback, as `LlmArbiter`
   does today.
4. `rsg/runner/stack.py`: `StackConfig.arbiter_factory`. `rsg/supervisor/executive.py`: optional
   `pause_running_for(reason)` (the check-in fallback, only if needed).
5. `rsg/motor`: a `maybe_checkpoint(ctx)` call at cycle boundaries in `walk_to`, `tunnel`,
   `staircase_*`, `sweep`, and the `overworld.gather` log loop.

## 17. Risks and open questions

* **Glance quality on 512 px frames is unknown.** It is advisory until measured (6.4).
* **Directive churn:** submitting a directive per step bumps nothing in the stage epoch, but the
  `DirectiveGate` validates each one. Check that rapid submissions are not rate limited, and that
  `DirectiveDropped` does not fire for steps outside the phase card.
* **The cooperative checkpoint needs the motor loops to call it.** Skills that do not call it get
  deterministic guards only.
* **Container GUIs do not pause the 1.16.1 world.** No glance or critic call may happen while a
  container screen is open. Critic calls happen before the step starts, so this holds by construction.
* **Ruleset mode:** pauses cost about 0.6-1 s wall each (Esc menu, and F3+Esc once V20 is validated),
  and the frame during a pause is the menu. Glances in ruleset mode use the last pre-pause frame, as
  the alarm path does today.
* **claude_code rate limits on long campaigns.** The API path (off by default) is the scale-out once
  the user approves a budget. Batch replay evals could then use the Batches API at 50%.
* **[R11] Call budget, not dollar budget, on claude_code.** Shadow dollars do not throttle anything on
  the Max plan; calls and usage-window headroom do. `CommanderMeter` enforces `max_calls` per role and
  per attempt (default: 40 Sonnet, 12 Opus, 120 Haiku, 20 critic per 60 IGT minutes, scaled per
  segment). It also reads the CLI's rate-limit status from `call_log` before each batch attempt. A
  batch refuses to start an attempt when the remaining headroom looks too small for one attempt's
  call budget.

## 18. Adversarial review (2026-10-06): what breaks first, ranked changes

The review asked what will break first in practice, given what is known to fail elsewhere: Vals'
Astra played from pixels for 141 h without crafting an eye of ender, and Claude Plays Pokemon stalls
in navigation loops. It checked the answer against this project's own logs: 15 S1 attempts and 62
logged claude_code calls. The ranking is by expected impact on segment success per unit of effort.
Each change is marked in the text above.

| Rank | What breaks first | Evidence | Change (where) |
|---|---|---|---|
| R1 | **Execution, before any planning question.** An S1 program is about 5 skills in series. Nothing the Commander does lifts a chain of 60-80% skills above about 30%, and n=10 comparisons cannot see planner effects under that noise. Replay sets drawn at random mostly measure agreement with code. | S1: 0 successes in 15 attempts. All 4 scored attempts were coded 600 s timeouts that cycled `craft_kit` / `staircase_down` through `cancelled` / `partial`. W1 at 60% (90% on v7, TRAINING only). The llm picker matched coded in 22 of 25 picks. | A primitive gate (90% per S1 skill, coded S1 at 50% or better) before live Commander segments; failure-enriched replay sampling (section 14, items 0 and 1). |
| R2 | **Loops: the same failing step is re-planned.** A failure key based on an args hash is escaped by changing a count. Preconditions are found only at execution. | The llm S1 runs picked `staircase_down` again and again and it failed `overworld.no_tool` (no pickaxe). `spawn_survey` was re-requested after repeated `perception_unknown` failures. | A feasibility pass at compile time (preconditions, gate dry run, avoid-keys); a failure key of (skill, reason class, target cell) with a state fingerprint; a global `no_progress_global` watchdog that forces an Opus strategy change (6.1, 6.5, 7). |
| R3 | **Pausing artefacts. Aggressive pausing multiplies them.** About 300-550 think pauses per hour mean the per-pause failure rate has to be 0.01% or lower. Freeze leaks look like "stuck". The Esc pause in VALIDATION is unconfirmed a few percent of the time. | 20261006-090238: world frozen 90 s while the agent believed it was running. 20261006-123000: IGT 29.6 s in 150 s of wall time (a pause/resume loop). W1 v7 VALIDATION 3/5, both failures `pause_unconfirmed`. | A think-pause health check after every pause (force-unfreeze, `infra:pause_leak`); a 500-pause soak test with targets per mode; glances advisory in VALIDATION until it passes (6.5, section 14 item 0). |
| R4 | **Perception errors feed confident wrong plans and alarm-driven pause storms.** The model cannot tell a misread from a fact unless the packet says so. | Phantom "air 1-2" on dry land raised repeated `alarm.low_air` pauses. Opus called the readings low confidence but still planned around them. | Trust tags plus a deterministic `ConsistencyCheck` and a `TRUST` block; plans may not rest on suspect fields; a `reread` op; perception-UNKNOWN does not count against the plan (4, 5.3, 7). Supervisor follow-up: an alarm that pauses needs 2 consistent reads, or a corroborating field such as the eye-level fluid. |
| R5 | **Schema too verbose.** All-required nullable objects roughly double output tokens, and output dominates cost. The CLI's `StructuredOutput` retries schema failures invisibly, which adds latency. | The S1 example expands to about 800 JSON tokens against the 700 assumed for JSON plus thinking. | A compact clause mini-grammar as the default wire form; typed form as the A/B arm; record tokens and repair rate per form (5.2, 13). |
| R6 | **Check-ins are both too sparse and too frequent.** At 4 s and 3.5 b/s a glance comes every 14 blocks, too late for lava or drops, and 400 Haiku calls cost about 20 minutes of wall time. | Geometry; measured CLI medians of 3-4 s for small calls. | Hazards go to the deterministic monitors only (and lockstep in TRAINING). Glances only on salience, slow progress or a step boundary; the periodic cadence becomes an A/B arm; target 60-120 per hour (6.4, 13). |
| R7 | **VLM spatial misjudgment.** Free `[u, v]` pixel answers are the weakest input in the schema. | Pokemon and Astra navigation stalls; the earlier FOV-mismatch bug (spotter angles about 2x off) shows how fragile pixel-to-angle conversion is. | Set-of-marks and grid-cell targets verified by an F3 targeted-block scan; the 360 survey free inside the TRAINING freeze, flagged as training-only (4). |
| R8 | **Guard false positives freeze progress.** Model-written `no_progress` on stationary ops trips on correct play. | By construction: `gather` stands still for seconds per log. | Guard kinds allowed per op; defaults the model can only tighten within bounds; a re-read before failing on a suspect reading; guard precision scored in replay (5.4). |
| R9 | **Segment harness realism.** Clean kits, TRAINING freezes, a free 360 survey and 8 fixed variants overstate real-run success. Most of the current S1 sheet is infra noise. | TRAINING 9/10 vs VALIDATION 3/5 on W1 v7; 11 of 15 S1 attempts were infra outcomes. | A VALIDATION arm per segment; dev/held-out variants; chained segment pairs with recorded end states; infra outcomes excluded from denominators (12). |
| R10 | **Long-horizon drift.** A stateless 5-step planner changes routes on every replan and loses the thread across phases. | Strategist directives flipped between `structureless` and survey/loot preferences within one attempt. | A code-owned strategy slot per phase that only Opus may write; Sonnet steps must name a sub-goal (7). |
| R11 | **Max-plan limits silently corrupt metrics.** Falling back to coded mid-attempt credits the Commander arm with coded results, and dollar budgets do not throttle subscription calls. | The design of 6.5; the CLI exposes rate-limit status per call. | A usage limit ends a scored attempt as `infra:usage_limit` with no retry loop; per-role call budgets; a headroom check before each batch attempt (6.5, 17). |

**What this does not change.** The coordinator's direction stands: one model hop with a typed
program, deterministic monitors with interrupt authority, Haiku glances, a critic only for risky
steps, claude_code as the default provider and the API off. The changes make each piece cheaper or
harder to fool. None of them adds a model call.

**Revised order of work.**
1. Primitives and the window (R1), and the pause soak (R3). These take live time once the game is
   free.
2. In parallel, offline: `dsl.py` with the clause grammar and compile-time feasibility (R2, R5, R8);
   `packet.py` with trust tags and set-of-marks (R4, R7).
3. Failure-enriched replay of Commander and glance (R1, R6).
4. SimBody mechanics.
5. Live S1 once the R1 gate passes, then the VALIDATION arm (R9).

## 19. Implementation status (2026-10-06)

Built in `rsg/commander/` and tested offline. No live session has run it yet, and nothing was committed.

**How to run**

```
rsg commander segments                      # S1..S6 with dev / held-out variants
rsg commander sim --steps 120               # offline: the policy fake Commander drives the full stack on SimBody
rsg commander replay --evidence <attempt dir> --limit 4 [--role glance]   # real calls on the Max login, no game
rsg commander cost --profile default
rsg commander run S1_wood_to_stone --n 10 --mode training --background    # LIVE: only when the game is free
rsg commander report
python -m rsg.live run SEGMENT --arbiter commander --commander-config '{...}'   # the same, one attempt
```

**Files**: `config.py` (all knobs, `RSG__COMMANDER__*`), `dsl.py` (op table, clause grammar, compact and typed
schemas, strict parser), `compile.py` (ops to skill calls, guard rules [R8], feasibility [R2], marks and cells
to bearings [R7]), `memory.py`, `packet.py` (trust tags [R4], set-of-marks, contact sheet), `prompts.py`,
`providers.py` (claude_code default; the Anthropic SDK provider exists but is off unless
`RSG__COMMANDER__API_ENABLED=1` and a key are set), `caller.py` (one call: meter, latch, ModelCallRecord, the
decision replay set), `meter.py` (shadow $ at API prices, call and $ budgets [R11]), `policy.py`, `critic.py`
(critic and glance), `monitor.py` (guard predicates, salience, pause health [R3]), `macros.py` (`commander.*`
skills), `planner.py`, `arbiter.py`, `wiring.py` (`StackConfig.arbiter_factory`), `segments.py`, `replay.py`,
`simrun.py`, `testing.py`, `cli.py`. Edits outside the package: `rsg/runner/stack.py` (the `arbiter_factory`
hook, core change request 4), `rsg/live/{agent,director,__main__,reasoning,spec}.py` (arbiter `commander`,
`--commander-config`, no goal directive in commander mode, the attempt row's `commander` section and
`infra:*` outcomes, decisions.md lines, lazy S2-S6 registration), `rsg/llm/claude_code_client.py` (Haiku 4.5:
no effort and no adaptive thinking), `rsg/llm/pricing.py` (Haiku price), `rsg/cli.py` (`rsg commander`).

**Tests** (`tests/commander/`, 49 tests, about 15 s): the DSL and every prompt example; every op compiles
against the real registry; guard clamping; feasibility and the failure index; marks and cells to bearings;
packet blocks, trust, quoting and the byte-stable lint-clean prefix; meter, budgets and providers; monitors;
the arbiter; SimBody end to end (the policy Commander carries the drivers through the Overworld kit into the
portal phase; guard trips; done-guards; provider errors with backoff; the repair round; usage limit as
`infra:usage_limit`; budget exhaustion; critic preconditions and vetoes; one re-read on unknown
postconditions; idempotent steps); and the live director offline with `--arbiter commander`.

**First real calls** (claude_code, 5 calls, $0 billed): `rsg commander replay` on S1 attempt
20261006-123000-llm. Sonnet 5.5 at effort low gave 3 of 3 schema-valid programs that compiled with the
feasibility pass, in 4.2-7.7 s (p50 7.1 s), 500-970 output tokens, about $0.03 shadow each. On the
underwater frame of that attempt (the phantom-air case) it planned `reread fields=vitals,f3` first, which is
what R4 asks for. Haiku 4.5 glances worked without effort or thinking but took 8-13 s each and about 860
output tokens through the CLI. That is far slower than the 1-2 s the cost model assumed, so on claude_code
glances must stay rare (salience only, as R6 says).

**Deviations from this spec**

1. Glances mid-step run in the background without pausing (the motor loops do not call
   `maybe_checkpoint` yet; the hook exists in `monitor.py`). Step-boundary glances and the critic run inside
   a think pause. In `advisory` mode only an abort with hazard lava/drop/water takes effect, as specified.
2. The typed wire form carries op args as one `args_json` string (the 5.2 fallback), not a per-op `anyOf`.
3. The packet adds an `OFFERED` line (the skills the gates offer now) so programs do not start with a
   removed step.
4. `motor.*` primitives the DSL needs (`tunnel`, `place`, `pillar`, `bucket`) run through `commander.*`
   wrappers with the primitive's own params, gate tags and risk, because directive objectives cannot surface
   the `motor` namespace. `use_skill` still refuses `motor.*` and `reflex.*` (RC-S11).
5. `lava_adjacent` is not a critic tag (it is on most movement and mining skills); the op table's risk column
   decides those. `pillar` follows the op rule (risky above 4 blocks) although its primitive has
   `climb_pillar`.
6. `look_around` runs as a normal step (it costs IGT); the free survey inside the TRAINING freeze is not
   built. The spotter is not called from `look_around`; its existing targets feed `spot:t*`.
7. DSL `gather count` and `craft items` are totals to hold, so a reissued or replanned step only does the
   remaining work, and a step whose postconditions already hold is skipped.
8. `commander.wait` and `commander.enter_portal` poll their abort conditions after each chunk of ticks
   (cooperative checkpoint), because on the SimBody ticks run faster than `run_skill_call`'s 50 ms wall
   poll.
9. Infra outcomes end the attempt through `supervisor.set_terminal(NOT_CONFIGURED, "infra:<kind>")`, and
   the director writes `outcome: "infra:<kind>"`.
10. `replay.py` matches frames to state rows by order (the evidence has no shared clock), and flags this.
11. Not built yet: the 500-pause soak (R3, needs the game), the replay scoring of guard precision and
    grounding error, the dashboard beyond `rsg commander report`, and chained segment pairs (R9).

**Core change requests still open**: `ArbiterKind.COMMANDER` (uses `JEV_HOSTED` meanwhile),
`PauseReason.THINK_COMMANDER` (uses `THINK_ARBITER`), `models.commander` in core config, `rsg.commander` in
`AGENT_SIDE_PACKAGES` (excluding `simrun`, `testing` and `replay`, which are offline tools), and
`maybe_checkpoint` calls in the motor loops.

### 19.1 Offline eval with real calls (2026-10-07)

39 real calls on the Max login (claude_code; $0 billed), no game input. Points: 12 saved S1-type frames
from 11 attempts (S1 segment, bench T1 and W1), each matched to its state row by clock (the offset
between the row clock and frame mtimes is recovered per attempt; frames from before a scenario
teleport are refused by an F3 OCR check), with the logged reading statuses, F3 from the frame where
the full-resolution frame reads, the offered option set, the setup's day time and the S1 goal.
Driver: `scratchpad/ceval/run_eval.py` (uses `replay(points=...)`).

| Role (model) | Calls | Schema-valid | Compiles | Latency p50 (range) | Output tok | Shadow $/call (CLI) | Est. $/call (API, cached) |
|---|---|---|---|---|---|---|---|
| Commander (Sonnet 5.5, low), replay | 17 | 17/17 | 17/17 | 4.7 s (3.3-11.0) | 330-1310 | $0.015-0.048 (median $0.018) | ~$0.009 |
| Escalation (Opus 5.5, medium) | 3 | 3/3 | 2/3 (guard not allowed on craft; fixed) | 10.2 s (9.5-11.7) | 980-1210 | $0.044 ($0.115 cold) | ~$0.026 |
| Glance (Haiku 4.5) before fix 6 | 6 | 6/6 | - | 7.9 s (6.3-10.9) | 600-930 | $0.005-0.007 | - |
| Glance (Haiku 4.5) after fix 6 | 2 | 2/2 | - | 2.5 s (2.3-2.6) | 167-181 | $0.0027 | ~$0.0014 |
| SimBody S1 (8 Sonnet + 2 Haiku) + 1 probe | 11 | 6/9 Sonnet passed the parser (3 `on_fail: skip`, fixed) | 5/5 programs | 5.2 s | 600-1600 | $0.017-0.056 | - |

Sensible step choice (judged by hand against the frame and packet): 11 of 12 first-pass Sonnet
programs; the twelfth (wooden pickaxe in hand, facing stone, no table) looked for trees only, and
was correct after the fixes below. Grounding: no program invented a coordinate; the one bearing
(underwater: `walk_bearing yaw_deg=-45`) is the F3 facing; Opus pointed at trees with `cell:d2`.
Sonnet never used marks or cells (the detector draws no marks on these frames) and leaves target
finding to `gather`.

Fixes made from the eval:
1. `ConsistencyCheck`: a reading whose status is only capped (`status capped`, e.g. the uncalibrated HUD
   layout, on every live row) is tagged `uncalibrated`, not `suspect`. Before, every live packet said
   "hud: suspect -> reread first", which a reread cannot clear.
2. `CommanderConfig.segment_items` (set by the live director from the exit gate): INVENTORY shows the
   segment exit gate, not the whole Overworld phase gate (iron, bucket, beds, 64 cobblestone).
3. DSL text: `gather` says it scans and walks exploration legs itself; `look_around` says it costs another
   planning call; the contract asks for programs that run through to the goal. Look-only programs: 4 of 12
   on the first pass (2 of them justified by a suspect facing); on the 3 re-asked points 1 of 3, and the
   other two now plan logs -> pickaxe -> cobblestone -> stone tools in one program.
4. DSL reference lists the guard kinds each op accepts (Opus put `air_below` on `craft`).
5. Parser: `on_fail: skip` on a non-optional op becomes `replan` with a `COERCED` line instead of a repair
   round (3 of 5 sim programs needed a whole extra call for it); `spawn_survey` is optional.
6. Glance schema starts with `seen` (what the frame shows); Haiku runs with thinking disabled on the CLI.
   Output went from about 700 tokens and 8 s to 170 tokens and 2.5 s, and the underwater frame is no
   longer called "safe constructed area".
7. claude_code client: a byte-stable note asks for the answer through the StructuredOutput tool only,
   and a DEBUG trace logs each round's blocks. Remaining second rounds come from the model sending
   malformed JSON to the tool (seen in the sim probe). The API provider's constrained decoding
   removes that class; on the CLI it costs +3-6 s and about 2x tokens on 25-50% of Sonnet calls.

Sim with the real Commander: plumbing works end to end (programs, compile, critic tags, glances,
verification, re-read on unknown, budget fallback to coded), but the SimBody drivers cannot score
fine-grained programs (`craft_kit` hands out tranches whatever the items asked; `gather` has no birch
rule), so it is a plumbing check, not an S1 success estimate.

Projection at the measured unit costs and the section 13 call mix, per attempt using its full IGT
budget: S1 (600 s) about $0.31 on the API ($0.55 shadow on the CLI) and 3 minutes of think time;
a 60 IGT-minute run about $1.9 on the API ($3.3 shadow), 19 minutes of think time, and about 240
calls, which is more than the Max plan absorbs in one sitting next to the other workflows (the CLI
already reported `allowed_warning` during this eval).

### 19.2 Adversarial code review (2026-10-07)

Fixed (regressions in `tests/commander/test_review_fixes.py`):

1. **Stale calls after a program ended mid-call.** A phase change or death ended the program (and
   its StepWatch) before the replan request, so `commander.interrupt` could never fire and the old
   step's skill kept running to its own end. Ended step uids now keep their interrupt raised
   (`CommanderMonitor.ended`), so the stale call is cancelled by its own abort poll.
2. **Multi-call step with its budget spent** (`approach`, `bucket`, `golem`): `want()` returned a
   coded tier forever and the program never advanced. It now fails the step (`reason budget`) and
   replans.
3. **Invalid-program loop:** repeated invalid programs (2 calls each) never backed off. They now
   count toward `backoff_after_failures` like provider errors.
4. **Gate-blocked / vetoed / not-offered loops:** `_end_step_failed` recorded failures but never
   applied the 3x coded takeover that `_fail` applies. It does now.
5. `y_between(lo=0 / hi=0)` was read as the default band (-64 / 320).
6. Opus critic calls were counted under `critic_opus`, a key no cap read; they now count against
   the critic cap.
7. `api_enabled` could be set by `config/commander.yaml`, `--commander-config` JSON or
   `RSG__COMMANDER__JSON`; only `RSG__COMMANDER__API_ENABLED` turns it on now.
8. `commander.*` wrappers dropped `phases`, `milestones`, `realtime_safe_idle` and the primitive's
   `safe_idle` (sneak on an edge); they now copy the whole spec and delegate `safe_idle`.
9. A hard cap of 2 images per model call (`caller.MAX_IMAGES`).

Checked and fine: guards reach `run_skill_call` as abort conditions (interrupt first; suspect
readings need a second view); postconditions come from the WorldView / F3 read, a skill's own
claim counts only for steps without expects; escalation is one-shot per plan (repair + one Opus
retry at most) and bounded by the call caps; no OS input or oracle reads in `rsg/commander`
(the oracle is used only by the TRAINING tick-freeze leak check); the system prefix and both wire
schemas hash identically across `PYTHONHASHSEED` values; the packet sends at most one frame,
downscaled to `image_width`.
