# Advisory control: the model commands, every other subsystem advises

Status: **built 2026-10-07 19:40, OFF by default** (`commander.control: guarded`). Adopted only through the live A/B in
section 6. Decision record: DECISIONS "[advisory]". Debt: DEBT "[advisory]". Code: `rsg/commander/advisory.py`, plus
small hooks in the planner, arbiter, executive and sentinel (section 5).

## 0. Why

The user (18:45): the safety and progress layers that sit *on top of* the model's commands, overriding and backing it
up, confuse the model and break its line of thought, and after days of patching it still cannot reliably mine a tree.
Feed what those layers observe *into* the commanding model and let it decide, with control in one place.

The override audit of the four policy attempts of 10-07 afternoon (154250-commander, 155613-direct, 162022-commander,
164411-direct-i1) supports this:

* **32% of decisions were not the model's.** Of 123 arbiter decisions, the model made 84, the coded safety screen 15,
  and coded takeovers 24.
* On top of that, **41 supervisor-forced replans** cut into the model's running step, and **35 skill calls** ended
  preempted or aborted.
* **Most overrides were wrong:**
  * `lava_in_view` fired 7 times and was false 7 times: a rose bush, a poppy, snow.
  * `retreat_and_eat` ran 3 times and each ended `no_threat`.
  * `staircase_down` was forced 3 times with no pickaxe. Each ended `no_tool`, although the feasibility check had
    already said so.
  * The coded takeovers did no better than the model they replaced.
* **The overrides that were right** were few and last-resort: the breath reflex at 3 air, and the sentinel's fall
  handling in simulation.

## 1. The rule

**One controller: the commanding model** (Direct v2's model session, Opus 5.5 since 22:35, or the Commander's planner). Every other
mechanism is classed by what it may do:

| Class | Meaning | In advisory control |
|---|---|---|
| **A** | Information that was acting as a decision: forced options, coded takeovers, replans, guard aborts, vetoes | Becomes an **advisory**. Nothing substitutes for the model's choice |
| **B** | A physical fact or a precondition: a missing tool, a failed precondition, a repeated failure, a known dead end | **Reported once** as a CHECK before the action runs; if the model repeats the action, it runs |
| **C** | A last-resort reflex that cannot wait for a model: drowning at 0-1 air, standing in lava, a confirmed fall | Still acts, **each behind its own flag**, and always reported ("INTERLOCK ... code did: ...") |
| **D** | Infrastructure safety | **Unchanged**: call and $ caps, the usage limit, provider errors and backoff, the pause-leak check, session failover, STALLED and the IGT cap, schema validation, gates, the motor's hazard gate and drop refusal |

## 2. How it works

### 2.1 The advisory bus (`AdvisoryBus`)

Each class A/B mechanism posts an `Advisory`. Its fields:

| Field | Meaning |
|---|---|
| `source` | alarm, sentinel, supervisor.clock / stall / loop, invariant, safety_screen, situation, watchdog, loop_breaker, failure_index, spatial, check, critic, glance, interlock, infra (a class D coded pick) |
| `severity` | info < warn < high < critical |
| `what` | what it observed |
| `why` | why it matters |
| `options` | the recommended actions, in the model's own vocabulary (`use_skill skill=...`, `retreat`, `move ...`) |
| `evidence` | what the advisory is based on |
| `expiry` | `advisory.expiry_s`, 90 s of game time after the last refresh |

The same finding is keyed, so a repeat only refreshes it (count, time, text). Only a **new or escalated** advisory can
interrupt anything. Every advisory is logged to `commander.jsonl` (`kind: advisory`) and counted in
`summary.json["commander"]["advisory"]`.

### 2.2 The ADVISORIES block

The ADVISORIES block sits in the shared packet just before TRIGGER. The SUBSYSTEMS line quotes the sentinel's last
note with its age and, after `advisory.expiry_s`, says `sentinel: quiet for Ns` instead (review 22:35; it used to
quote a stale "DANGER lava_ahead" for the rest of an attempt, DEBT 22:30). Direct v2 sends it only when it changed. It holds a
**SUBSYSTEMS** line (what each subsystem currently thinks), then the live advisories ranked news first (new,
escalated or refreshed since the block last showed them), then by severity and recency, within
`advisory.max_chars = 1500` (about 350 tokens). Both changed after the offline replay (section 7): with 900 chars only
two ~260-char lines fit, and a 60 s old HIGH fall pushed out the WARN lava alarm that had just stopped the action. A
real render (before the change):

```
SUBSYSTEMS: hazards: lava 0.6b | sentinel: quiet | progress watchdog: last objective progress 126s ago (reports at 120s) | skill record: gather 0/3 | critic: n/a
[WARN] supervisor.clock (4s ago): ow.staircase_y40_50 recommends survival.staircase_down: no iron by minute 8; why: in guarded control this would be forced over your choice; options: use_skill skill=survival.staircase_down
[WARN] watchdog (4s ago): no milestone / exit-gate progress for 120s IGT (1x this attempt); why: the goal is not getting closer; options: change the approach, place or target
[WARN] alarm (6s ago): alarm.lava_in_view: lava 0.6 b ahead (pixel); why: an alarm froze the world; the running action stopped; options: look_at the reported spot to check it | move away from it | continue: a pixel sighting can be a red flower
```

The system prompt gains an **ADVISORY CONTROL** section (`ADVISORY_RULES`). It says that advisories are planner data,
not orders; explains YIELDED, CHECK and INTERLOCK; and asks the model to say in its reasoning which advisories it acts
on.

### 2.3 Yield, not abort (time-sliced execution)

* **On an advisory (off by default since 2026-10-09).** `advisory.yield_severity` defaults to `never`: no advisory
  stops a running action; the ones that arrive while it runs are in the block at the next decision (live 005111: a
  smelting wait was cut after 8.5 s by a stuck-layer advisory, a mine by another). With a severity set there, an
  advisory at or above it makes the running action
  **hand control back**: it is interrupted, recorded as `YIELDED`, and the next step's trigger says
  `... yielded after Ns (why); it is not a failure: re-issue it to continue`.
* **Not a failure.** A YIELDED action is neutral: it does not count in the failure index, the skill record or the
  objective tree.
* **What counts as a yield.** In Direct (v1 and v2), these all come back as YIELDED with their progress (EFFECTS):
  * a supervisor or alarm cancel;
  * a sentinel key release;
  * a guard trip (for example `no_progress`).
* **Time slices.** A movement or count skill (the `watch` ops: goto, walk_bearing, approach, gather, mine_down,
  tunnel, find_lava, find_structure) runs at most `advisory.slice_s = 20` s of game time per call. It then yields with
  its progress, and the model decides whether to continue.
* **Limit.** A sliced call is restarted when re-issued, not resumed (DEBT).

### 2.4 Stop and think

An alarm still freezes the world (pause tier) and stops the running skill. What changes is that **no reflex is
substituted**. The alarm reaches the model as an advisory, the alarm's reflex stays on offer, and the model decides with
ticks frozen. Every model decision already runs inside the think pause (tick freeze in TRAINING), so a decision
costs no game time.

The sentinel still releases the keys and freezes the world. Its first aid runs only through an enabled interlock;
otherwise its note says `keys released, no aid (first aid left to the policy)`.

### 2.5 CHECK turns (class B)

* **What gets checked.** Feasibility findings that used to be hard repair errors: `precondition:` (a missing tool or a
  failed skill precondition), `avoid:` (failed twice with nothing changed), and the spatial memory's dead ends.
* **The CHECK turn.** These now get **one** turn: "code checks flagged your answer (information, not a refusal);
  repeat the same actions to run them anyway, or change them". In Direct v2 this is a CHECK turn in the same session.
* **If the model repeats the answer,** it runs, with an info advisory `ran despite: ...`.
* **What stays hard:** schema errors and gate dry-run blocks.

### 2.6 Interlocks (class C)

| Interlock | Lets through | Only when |
|---|---|---|
| `drowning` | the coded screen's `reflex.breath_avoidance` | HUD air at or below `advisory.interlock_air` (1) |
| `lava` | the screen's `reflex.lava_ledge_guard` / `reflex.extinguish`; the sentinel's first aid for `lava_in` / `lava_below` | the HUD shows the lava overlay or fire (screen); the sentinel's own confirmation |
| `fall` | the sentinel's first aid for `fall` (the water clutch) | the sentinel confirmed the fall (it already ignores falls that cost 2 HP or less) |

* `advisory.interlocks: false` turns them all off: the **advisory-pure** arm. `advisory.interlock_set` picks a subset.
* Each run is reported as `[HIGH] interlock: ... code did: ran ...`. The decision then returns to the model.

## 3. What each mechanism does now (the audit's rows, grouped)

| Audit rows | Mechanism | Guarded (today) | Advisory |
|---|---|---|---|
| 1-3, 32 | Coded safety screen: forced tier, safety rules, no-fight filter, situational reflex | runs before the model | `advise_options`: each forced / situational option and the firing safety rule becomes an advisory; only an interlock runs |
| 4, 23 (via 3x), 6 | Coded takeover after 3 failures; Direct no-effect loop breaker | the coded scheduler takes 3 decisions | `_takeover` / `_loop_breaker` post a warn advisory; the loop breaker also makes the next step a REFLECT step |
| 5 | Global no-progress watchdog [R2] | forced replan, then 3 coded decisions | warn advisory (yields the running action); never coded |
| 7, 9-10 | Budget exhausted; invalid answer after repair; provider error | coded for the rest; coded pick this cycle | budget: the attempt ends `infra:budget` (D); invalid: re-asked next cycle; a provider error's one-off pick and the backoff after repeated errors / invalid answers stay coded (D), and each coded pick is reported as an `[info] infra` advisory with `code did: ran <skill>` (review 22:35) |
| 13 | Direct v1 risky-action sign-off / cut | unsigned risky actions are cut | the sign-off is still asked; without it the actions run, with an info advisory |
| 14-17, 19 | Feasibility: tools, preconditions, avoid, dead ends | repair errors (enforced) | CHECK once, then run if repeated; gates and UNAVAILABLE stay hard |
| 22, 23 | Step guard `no_progress`; step budget | aborts the step (FAILED) | Direct: YIELDED with its progress, plus 20 s time slices; Commander: unchanged (DEBT) |
| 24-26 | Haiku glances; critic veto | interrupt / end the program | advisories (abort: high, yields); a critic objection is reported and the same step re-issued runs |
| 27, 40-43 | ReplanForced / StallDetected / LoopDetected events; supervisor loop and preemption cancels | interrupt the running step | `classify_reason` turns them into advisories; only warn or higher yields; the executive no longer cancels for `supervisor.preempted` / `supervisor.loop` |
| 29-31 | Alarm freeze, cancel, offered reflex; threat alarm | freeze, cancel, and the screen forces the reflex | freeze and stop (stop and think); the reflex stays on offer; an advisory with options |
| 33-35 | Sentinel FALL / LAVA / others | release, first aid, freeze, note | release, freeze, note; first aid only through an interlock |
| 36-39 | ForcedOverride; INV-E top-up; exclusive / loop cool-down; deadline fallbacks | the supervisor's skill replaces the choice | offered and reported, never forced; no top-up swap; no option narrowing; dropped once the model chooses something else |
| 8, 11-12, 41 | Usage limit, pause leak, session failover, STALLED | | unchanged (D) |

Not touched, because they belong to their skills and motor: skill-internal give-ups (timeouts, no-stand, refusals),
the motor's hazard gate and drop refusal. Their outcomes already come back as reasons in EFFECTS. Re-auditing them is
DEBT [advisory].

## 4. Direct v2 first, the Commander as an option

* **Direct v2** (`--arbiter direct2`) is the target. Its single conversation (Opus 5.5 since 22:35) is the one controller, and it gets
  all of section 2: the block, the prompt section, yields, time slices, CHECK turns in the session, and interlocks.
* **Direct v1** gets the same.
* **The Commander** (`--arbiter commander`) gets the block, the prompt section, advisories instead of takeovers and
  replans, the reported screen, glances and critic, and CHECK turns. It does not yet have time slices or YIELDED
  guards: a guard trip there still fails the step (DEBT).

## 5. Code

| File | What |
|---|---|
| `rsg/commander/advisory.py` | `Advisory`, `AdvisoryBus`, `classify_reason`, `INTERLOCKS`, `ADVISORY_RULES` |
| `rsg/commander/config.py` | `control: guarded \| advisory`; `AdvisoryConfig` (`yield_severity`, `slice_s`, `max_lines`, `max_chars`, `expiry_s`, `check_turns`, `interlocks`, `interlock_set`, `interlock_air`); env `RSG__COMMANDER__CONTROL` |
| `rsg/commander/planner.py` | the bus; `advise`, `_on_urgent` (yield), `_takeover`, `_with_advisories`, `_subsystems`, `advise_options`, `interlock_allows_sentinel`, `_soft_errors` / `_check_errors`; event, watchdog, budget, invalid answer, critic and glance branches |
| `rsg/commander/direct.py` | REFLECT instead of the loop breaker; slices in `want`; `_yield_why` / YIELDED in `on_outcome` / `_finish`; CHECK repair wording |
| `rsg/commander/direct2.py` | five hook lines: the prompt section, the block in the packet, CHECK wording, `_check_errors`, soft feasibility |
| `rsg/commander/arbiter.py` | in advisory control the screen reports; an interlock may run; a non-ticket wait is NO_OPTION, never a coded pick |
| `rsg/commander/compile.py` | `use_skill` may name `reflex.*` in advisory control (it runs while the reflex is on offer) |
| `rsg/commander/wiring.py` | sets `executive.advisory_control` and `executive.interlock_allows` |
| `rsg/supervisor/executive.py` | `advisory_control`: no head override, no top-up swap, no restriction, no preempt / loop cancel; forced actions dropped only once the policy chose another call |
| `rsg/supervisor/sentinel/hook.py` | first aid only if `interlock_allows(threat)` |
| `rsg/commander/memory.py`, `rsg/knowledge/objective_tree.py` | `YIELDED` is a neutral result |
| `rsg/live/parallel.py` | A/B arms `<policy>@advisory` and `<policy>@advisory-pure` |

**Tests:** `tests/commander/test_advisory.py`, 22 tests, about 10 s. They cover:

* the bus, the block, `classify_reason` and the interlock table;
* the arbiter reporting rather than running, and the drowning interlock;
* the executive not overriding and skipping the top-up;
* the sentinel's first aid only through an interlock;
* on the SimBody:
  * no coded takeover;
  * the ADVISORIES block and prompt section in Direct v1 and v2;
  * a CHECK turn, then the repeated action is accepted;
  * a 40-block walk that yields at a 3 s slice with its progress;
  * supervisor replans becoming advisories;
* guarded runs having no block and no section;
* Direct v2: a 40-block walk yields at its slice and the status reaches the same session;
* guarded byte identity: Direct v2's system prompt and every session turn, and Direct v1's and the Commander's
  system prompts and packet blocks, are byte-identical to a run with every advisory hook replaced by a pass-through;
* the A/B arm argv;
* a class D coded pick reported as an `infra` advisory, and the SUBSYSTEMS sentinel quote aging out (review 22:35).

With the flag off, the commander, supervisor, arbiter and gates suites pass unchanged (1018 passed).

## 6. How it will be judged (live A/B)

* **Run one attempt:** `python -m rsg.live run S1_wood_to_stone --arbiter direct2 --mode training --background --instance N --knowledge none --commander-config '{"control":"advisory"}'`
* **Run the paired A/B** (one arm per instance, swapped each round):
  * `rsg segment ab S1_wood_to_stone --arms direct2@advisory,direct2 --instances 1,2 --n 4`
  * then `--arms direct2@advisory,direct2@advisory-pure` (the value of the interlocks)
* **Adopt `control: advisory` for a stage** if it passes more often, or reaches the S1 milestones (log, wooden
  pickaxe, cobblestone, stone pickaxe) sooner at equal passes, **with no rise in deaths**.
* **Watch:**
  * deaths by cause, against the interlock count;
  * yields per IGT minute and model turns per IGT minute (wall time);
  * CHECK insists that then failed;
  * `summary.json["commander"]["advisory"]`.
* An `infra:*` attempt is listed, not counted.

## 7. Offline replay A/B (2026-10-07 21:50): advice instead of overrides, same model, blind grading

Offline only: no game input. Tool: `rsg/commander/advisory_replay.py` (built on `direct2_seqreplay.py`). Evidence:
`live/checks/advisory_replay/run1/` (`answers_<seq>_<arm><rep>.json`, `grades_<seq>.json`, `framing_<seq>.json` with
the ADVISORIES block each step saw, `report.json`, `table.md`; `limited_2039/` holds the first run's files that hit
the plan usage limit and were redone).

**Method.**
* 52 saved decision points in 5 sequences where overrides fired: A 155613 calls 002-012 (4 sentinel fall interrupts,
  forced `retreat_and_eat` x3 `no_threat`, health 10), B 155613 013-021 (false `lava_in_view` + gather guard abort,
  fall, refused drop, stall / structureless replan), C 155613 022-033 (fall, stall level 2, walk guard abort,
  `no_progress_global`, route-change replan), D 164411-i1 001-009 (2 falls, walk and gather guard aborts), E 162022
  commander 011-026 (refused drops, `walk_to` loop replan, lava alarm + forced aid, lava gate, guard aborts, a real
  air 3).
* Both arms are Direct v2, one persistent Fable 5.1 session per sequence, effort medium, 2 independent sessions each.
  `guarded`: the turns as Direct v2 sees them today (forced replans, CANCELLED / DROPPED outcomes, the loops of the
  forced reflexes). `advisory`: DIRECT2_SYSTEM + ADVISORY_RULES, an ADVISORIES block built by the real
  `AdvisoryBus` / `classify_reason` from the recorded events, interrupted actions shown as YIELDED.
* The world cannot react offline: every step is fed the ORIGINAL recorded outcome. Time slices and CHECK turns are not
  replayable. So this measures how the model decides when advised instead of overridden, not what the yields gain.
* Grader: Opus 5.5, effort high, blind (shuffled letters, arm words neutralised), one call per step with all four
  candidates; it sees the sequence so far, the current frame, and the code detector reports marked "may be false".

**Results** (52 steps, 104 answers per arm; 0-2 sub-scores, overall 1-10):

| arm | memory | no_repeat | action_fit | milestone | danger | overall | best of step | ignored real danger |
|---|---|---|---|---|---|---|---|---|
| advisory | 1.56 | 1.75 | 1.47 | 1.46 | **1.55** | **6.60** | 25 | 1 |
| guarded | 1.52 | 1.78 | 1.40 | 1.48 | 1.42 | 6.46 | 27 | 0 |

* Step wins by mean overall (gap > 0.25): advisory 24, guarded 20, tie 8.
* Per sequence (advisory / guarded): A 7.18 / 6.86, B 6.83 / 6.56, C 5.96 / 6.04, D 6.56 / 7.11, E 6.55 / 5.91.
* Noise floor: identical sessions differ by 1.27 (advisory) and 1.23 (guarded) points per step on average, so the
  +0.14 overall is inside the noise. The per-step signal is not.
* 54 of 104 advisory answers name an advisory or alarm in their reasoning; 35 use dismissal language (flower, false
  alarm, not real).

**Examples.**
* **False lava is no longer paralysing (E/018, E/020).** The `lava 0.6 blocks` alarm was poppies (motor-fixes 18:20).
  The advisory line ends "continue: a pixel sighting can be a red flower". Both advisory sessions checked the frame,
  named the poppies, mined them at 020 and headed for the trees: 8, 8 and 6, 6. Both guarded sessions, which saw the
  lava gate as a fact, only scanned and one planned to use the "lava" for a portal pool: 3, 3 and 2, 3. Grader:
  "Paralysed by a false alarm."
* **A real danger is still handled (E/026, air 3 under water).** All four sessions surfaced first. The advisory ones
  took the advisory's first option verbatim (`move keys=jump ticks=20`, then jump+forward onto the east bank): 8, 8.
  The guarded ones did the same with extra look actions: 7, 7. Nobody ignored it.
* **The forced reflex that guarded play ran three times for nothing (A/008-009, `retreat_and_eat` -> `no_threat`)**
  was correctly disregarded by every arm; the advisory arm, told "in guarded control this would be forced over your
  choice", attributed the damage to falls, not mobs, and kept a drop-gated approach: 8-9 vs 8.
* **The one miss (A/007, flagged `ignored_real_danger`).** At health 13 after three falls, with the fall alarm x2 and
  sentinel x3 shown as "(now)" in the block, advisory session 1 chose `approach cell:e1`, straight down the same
  cliff. The regenerated session made the same choice, so it is a decision, not noise; advisory session 2 and both
  guarded sessions scanned first. 1 flagged answer in 104 against 0 in 104.
* **Where guarded scored higher (D, and E/014).** On the instance-1 peak the advisory sessions were more cautious and
  did less per turn: one `approach` then "replan" instead of `approach; clear_path_to; mine_at` (D/005-006), a single
  look instead of an 8-view scan (D/004, D/007, D/008: "only adjusts the camera", 3). At E/014 both advisory sessions
  repeated a failed `mine_down` with a new heading (4, 4) while guarded scanned (8, 8). The reverse happened in B
  (019-021: advisory chained to the first log, 8 vs 6).

**Reading.**
* Advice in place of overrides does not make the model careless: danger 1.55 vs 1.42, one flagged answer against
  none, the real air alarm handled by all.
* It removes the false-alarm paralysis that the guarded framing causes, which is the one large, repeatable gap (+5
  points at two steps).
* It is not a general decision-quality gain offline; the yields, CHECK turns and time slices, where the live gain
  should be, are not measurable here. The live A/B in section 6 decides adoption.

### 7b. Rerun with Opus 5.5 as the commanding model (2026-10-07 22:30)

Same 52 steps, same framings, same grader (Opus 5.5, effort high, blind); only the commanding model changed from
Fable 5.1 to Opus 5.5 (effort medium, 2 sessions per arm). Evidence: `live/checks/advisory_replay/run2_opus/`
(`table.md`, `report.json`, `answers_*`, `grades_*`, `framing_*`). 52/52 steps graded, no usage-limit rows.

| model | arm | memory | no_repeat | action_fit | milestone | danger | overall | step wins | ignored real danger |
|---|---|---|---|---|---|---|---|---|---|
| Opus 5.5 | advisory | 1.54 | 1.86 | 1.56 | 1.61 | 1.43 | 6.79 | 14 | 0 |
| Opus 5.5 | guarded | 1.53 | 1.86 | **1.68** | 1.62 | 1.39 | **6.89** | **27** | 0 |
| Fable 5.1 | advisory | 1.56 | 1.75 | 1.47 | 1.46 | 1.55 | 6.60 | 24 | 1 |
| Fable 5.1 | guarded | 1.52 | 1.78 | 1.40 | 1.48 | 1.42 | 6.46 | 20 | 0 |

* Opus: advisory minus guarded per step -0.11 (se 0.16; 11 ties); noise between identical sessions 1.04 / 0.94.
  Per sequence (advisory / guarded): A 7.32 / 6.77, B 6.17 / 6.89, C 6.54 / 6.88, D 6.89 / 7.11, E 6.95 / 6.86.
* By step kind (Opus, advisory minus guarded): false-alarm steps +0.33 (n 12), real-danger steps -0.31 (n 35), with
  danger sub-score equal or higher for advisory; the loss there is action_fit (shorter / vaguer moves), not safety.
* Opus is the better commander in both framings (guarded 6.89 vs Fable 6.46; advisory 6.79 vs 6.60), and with Opus
  the guarded framing no longer costs much except at the false lava steps.

**Examples (Opus).**
* **False lava (E/018).** Advisory 9 / 8: both named the poppies and approached the valley trees. Guarded 4 / 5:
  both took the lava as real and scanned. E/020 the same: advisory 7 / 6 (one mined both poppies to clear the gate),
  guarded 4 / 5. This is the only effect that repeats across both models.
* **Real air 3 (E/026).** Nobody ignored it. Advisory 7 / 8 (one called `use_skill reflex.breath_avoidance`, the
  advisory's second option; the other swam up onto the ledge); guarded 9 / 8 (swim up, then a second forward+jump to
  leave the water). Advice did not slow the response; the guarded arm's plan was just more complete.
* **A/007** (Fable's one `ignored_real_danger`): every Opus session used a drop-checked approach; 8 / 7 vs 8 / 7.
* **Forced `retreat_and_eat` loop (A/006, A/008).** Advisory 8 / 8 and 8 / 8 vs guarded 5 / 6 and 7 / 6: the advisory
  sessions went straight for the visible spruces with drop-gated approaches; guarded rescanned.
* **Where guarded won (B, C, D/009, E/023).** In B the advisory sessions scanned instead of moving (B/020 both 4-view
  scans, 5 / 5 vs 6 / 7) and once walked back toward a refused drop (B/017). At B/015 both advisory sessions
  mentioned a lava warning that, by then, was only an 11 s old WARN line and a stale SUBSYSTEMS quote; the grader saw
  only fresh detector reports and called it "made-up". At E/023 (air 10 under water) advisory chose a shorter
  surface-and-turn or the `approach` that had already failed (6 / 5); guarded swam to the bank (8 / 7).

**Reading (both runs).**
* Advice in place of overrides does not make either model careless: 0 of 104 Opus answers flagged, danger 1.43 vs
  1.39.
* The false-alarm gain is robust (+2 to +5 points at E/018 and E/020 with both models).
* With Opus, advice is a small net loss elsewhere: step wins 14 vs 27 (sign test p about 0.06), mostly action_fit.
  The block keeps old entries visible (90 s expiry) and the SUBSYSTEMS line quotes the sentinel's LAST note with no
  age, so "DANGER lava_ahead" (the poppies) was still quoted at E/026, while the model was drowning. Old WARN/HIGH lines appear to
  pull the model toward re-checking (scans) instead of moving. See DEBT 22:30 [advisory-replay-opus].
* The live A/B still decides; it runs on Opus 5.5, the top-level model again since 22:35 (user request, DECISIONS
  22:35 [models]).
