# rsg-agent architecture

rsg-agent is an AI system that plays Minecraft: Java Edition 1.16.1 Random Seed Glitchless (Any%) through the real game client. It sees only rendered pixels (and optionally game audio) and acts only through keyboard and mouse. It plays a random, unseen, unfiltered seed with no resets, on Easy, under a published AI ruleset.

This document is the design contract; **section 0 is the as-built component map** (what runs, what is on by default, what is flagged and why). The code contract is `rsg/core` (frozen, one owner). `docs/MODULES.md` splits the implementation into modules with disjoint file ownership. `docs/ENABLING.md` lists every external dependency the user must enable.

Sources (read both in full before changing anything here):

* **Design report**: `reports/Minecraft RSG AI agent design.md`. It covers the layered stack, cadences, the training plan, the realtime / sub-10 problem and the staged build plan.
* **Safe-completion report**: `reports/Minecraft safe completion strategies.md`. It covers the pause regime, the safe playbook with exact numbers, where knowledge lives, the 21 validation facts and the six builds.

---

## 0. The system as built (2026-10-07, after the first overnight program; refreshed 2026-10-08 by the aligned-priorities cleanup)

Sections 1-18 are the design contract and still hold. This section is the as-built map: what runs, what is on by default, what sits behind a flag and why, and how a flagged part gets adopted. When this section and a later one disagree about *what exists*, this section is the current truth; when they disagree about *rules* (ruleset, boundary, authority), the later section wins.

### 0.1 One pipeline, one seam per layer

```
body (PixelBody: OS input, or practice-mod input in TRAINING/VALIDATION)
  -> perception (F3 OCR, HUD/GUI icons, screen classes, classical hazard channel; learned detector slot empty)
  -> world model + memory (WorldModel -> WorldView; ledgers; CoordinateBook; CommanderMemory; [spatial memory])
  -> decision policy  <- the ONE swappable seam: StackConfig.arbiter_factory + RunnerExecutive.set_before_cycle
  -> skills / macros (registered SkillSpecs, run_skill_call; commander.* macros; direct.prims)
  -> motor primitives (look_to, walk_to, break/place, GUI) -> body
across all layers: supervisor (alarms, invariants, stall/loop, milestones, deaths), gates, reflexes, [sentinel], PauseController / TickFreezePauser, body lock
```

Rules the overnight tracks followed and every new part must follow: a new component is a flagged module behind an existing interface, OFF by default, adopted only by a measured A/B on the stage scoreboard (0.6), with a decision entry in docs/DECISIONS.md and its knowing debt in docs/DEBT.md. No second packet, memory, provider, meter or call log: the Commander's are the shared ones.

### 0.2 Decision policies (all plug into the same seam)

The aligned direction (2026-10-07 18:55): **one central controller, advised, never overridden.** Direct v2 is that
controller once a live A/B adopts it; the Commander is the alternative policy and today's CLI default; the coded
scheduler is the fallback (and the safety screen); `llm` is a comparison arm. With `commander.control: advisory` every
guard, gate, reflex, alarm and critic becomes an advisory the model sees; only the flagged class C interlocks and the
infrastructure limits (operator pause, kill switch, ruleset boundary, budgets) act on their own (0.4,
docs/ADVISORY_CONTROL.md). Code owns facts and structure (objective tree, goal graph, progression ladder, landmarks,
spatial memory, skill record); the model steers through checked edits.

| `--arbiter` | What decides | Code | Status | Live evidence (2026-10-07) |
|---|---|---|---|---|
| `direct2` | One persistent conversation per attempt (Opus 5.5 since 22:35), rotated in chapters; 1-4 exact primitive or skill actions per turn, measured EFFECTS fed back; the objective TREE or NEXT block in the packet | `rsg/commander/direct2*.py` (docs/DIRECT_V2.md); `granularity: direct2` | **The intended central controller**, pending its live A/B (DECISIONS 17:40, 19:20 [direct2]; offline sequence replay 19:00) | none counted yet (live runs paused 19:23) |
| `commander` | Claude writes 1-5 step verified programs (Sonnet routine, Opus escalation, Haiku glances, Sonnet critic); code compiles each step to skills with budgets, guards and perception-checked postconditions | `rsg/commander/` (docs/COMMANDER.md) | **CLI default** of `rsg.live run` / `rsg segment run` (DECISIONS 2026-10-08 00:50 [cleanup]); the alternative policy | S1 0/5 scored (N2-N5, C2), S1b 0/3 (I1-I3), S2 0/5 (P2-P6), FULL F1: log 30 / table 107 / wpick 124 / cobble 169 s, then blocked by the icon-vocabulary defect |
| `direct` | Hybrid per-step policy: Claude chooses 1-3 actions per call, each an exact primitive or any Commander skill action; Opus at start / stuck / damage / every 15 decisions | `rsg/commander/direct*.py` (docs/DIRECT.md); `CommanderConfig.granularity="step"` | **Equal-standing candidate** (A/B undecided, n = 1 per arm) | S1 D1 0 logs; S1b D2 deepest descent (49 b); FULL F2: the night's only stone pickaxe (spick 915 s) |
| `llm` | Legacy Claude top level: Opus strategist (`Directive`) + Sonnet skill picker over the gated OptionSet + vision spotter | `rsg/arbiter/llm_arbiter.py`, `rsg/strategist/` | **Comparison arm** (`--arbiter llm`; `models.arbiter` default for `rsg run`, core is frozen); kept, not extended (CLEANUP_PLAN D-2) | 2026-10-06 S1 runs only |
| `coded` | `CodedScheduler`: the safety screen every policy runs first, the fallback on model error / usage limit / circuit breaker, and the comparison arm | `rsg/arbiter/coded.py` | Always present (fallback) | Takes over in Direct after 6 no-effect decisions or 3 failures of one skill |
| `random`, `jev`, `openjev`, `decision_model` | Ablation arm; learned arbiters at the arbiter slot (RC-S11) | `rsg/arbiter/` | Parked (need endpoints/keys) | none |

Commander, Direct and Direct v2 share `PacketBuilder` (the one packet: F3, HUD, clean inventory, SOUND, ADVISORIES, MEMORY, NEXT / TREE, SURROUNDINGS), `CommanderMemory`, `RoleClients`, `ModelCaller`, `CommanderMeter`, `StepCompiler`, the failure index and the call log; `Direct2Planner -> DirectPlanner -> CommanderPlanner` is inheritance (coupling, DEBT P2-2, CLEANUP_PLAN D-1). Every frame a model sees goes through `rsg/llm/images.py`. The legacy `llm` path shares only `rsg.llm` clients, `GameFrameKeeper` (`rsg/vision_advisor/frames.py`) and the vision advisor with them.

### 0.3 Component map (what is on by default)

| Layer | Component | Code | Default | Switch | Why it is where it is |
|---|---|---|---|---|---|
| Body | PixelBody, OS input | `rsg/bodies/pixel`, `rsg/shell` | ON | ruleset runs: the only body | |
| Body | Practice-mod input + tick-freeze think pause | `rsg/shell/mod_input.py`, `rsg/live/background.py`, `TickFreezePauser` (`rsg/live/operator.py`) | OFF | `--background --mode training` (all overnight runs) | privileged channel: TRAINING / VALIDATION only (section 4.7) |
| Perception | F3 OCR, HUD/GUI icon reader (`ROUTE_ITEMS` vocabulary), screen classes, classical hazard channel with F3-verified lava cells | `rsg/perception/*` | ON | | |
| Perception | Learned hazard detector | `rsg/training/hazard_detector.py` (+ `models.detector_*`) | OFF (no real-frame weights) | `models.detector_runtime=torch` + weights | collection queued; training deferred by the memory gate |
| World model | WorldModel, ledgers, CoordinateBook | `rsg/worldmodel` | ON | | single writers (section 9) |
| Memory | Commander objective stack, landmarks, failure index | `rsg/commander/memory.py` | ON with commander/direct | | |
| Memory | Spatial memory: compact MAP block, loop warnings, dead-end refusals | `rsg/worldmodel/spatial.py`, `rsg/commander/spatial_hook.py` | OFF | `--commander-config '{"spatial_memory": true}'` | replay-tuned on 135 attempts; no live A/B yet |
| Memory | Coded long-horizon search (`search.target`) | `rsg/worldmodel/search_policy.py`, `rsg/commander/search_skill.py` | OFF | `spatial_memory` + `search_policy` | toy-world bench only |
| Context | Progression context: NEXT block (milestone ladder, pace, how-to, rules, skill record), auto-landmarks, phase card trimmed to the milestone | `rsg/knowledge/data/progression.yaml`, `rsg/knowledge/progression.py`, `rsg/commander/progression.py` | OFF | `--commander-config '{"progression_context": true}'` | tests + SimBody only; needs the single-flag A/B (DECISIONS 2026-10-07 09:45) |
| Decision | see 0.2 | | `commander` (live CLIs), `llm` (`models.arbiter`, `rsg run`) | `--arbiter` | |
| Decision | Advisory control (advisories instead of overrides; class C interlocks) | `rsg/commander/advisory.py` (docs/ADVISORY_CONTROL.md) | OFF (`guarded`) | `commander.control: advisory`, `advisory.interlocks` | pending the live A/B (DEBT A-1) |
| Decision | Top-level model | `rsg/commander/config.py` | Opus 5.5 (escalation, Direct v2); Sonnet routine / per-step, Haiku glances | `--commander-config` (`escalation.model`, `direct2.model`) | DECISIONS 22:35 [models]; Fable 5.1 selectable per run |
| Context | Objective tree (TREE block replaces NEXT; checked edit ops) | `rsg/knowledge/objective_tree.py`, `rsg/commander/tree_hook.py` (docs/OBJECTIVE_TREE.md) | OFF | `commander.objective_tree` | replay ties NEXT; pending A/B |
| Context | SOUND block; clean INVENTORY (counts + hotbar map) | `rsg/commander/sound.py`, `packet.py` | OFF for commander / direct, ON in Direct v2 | `commander.sound_block`, `commander.clean_inventory` (`direct2.sound`, `direct2.clean_inventory`) | |
| Evidence | Attempt video | `rsg/live/video.py` | ON | `live.video` | DECISIONS 09:30 |
| Decision | Commander glances / critic | `rsg/commander/monitor.py`, `critic.py` | ON in commander, OFF in direct | `--commander-config` | |
| Skills | overworld / portal / nether / endgame / survival skills; `commander.*` macros; `direct.prims` | `rsg/skills`, `rsg/commander/macros.py`, `direct_skill.py` | ON | | |
| Skills | Precise eye (exact yaw ledger + sub-pixel eye, 2 throws 30 b apart) | `rsg/calculators/{yaw_ledger,eye_subpixel,precise_eye}.py`, `rsg/skills/endgame/precise_eye.py` | OFF | `EndgameConfig.precise_eye` (no live switch yet, DEBT P2); needs sensitivity 0.058765005 (core profile) | 100% right chunk in sim vs 82.5% |
| Skills | F3+C reader; ballistics v2; pie-ray | `rsg/calculators/f3c.py`, `ballistics.py`, `pie_ray.py` | OFF / OFF / not wired | `EndgameConfig.precise_f3c`, `ballistics_v2` | f3c is a declared human-parity option (section 3) |
| Skills | Early-game study: R1 coded receipts, R2 resumable skills, R3 progress stop, R4 any-stance collect loop, R5 pending drops, R6 layered stuck (report-only); F1 incident capture (director, judge-only) | `rsg/skills/{receipt,progress,request}.py`, `rsg/skills/overworld/{collect,drops}.py`, `rsg/commander/stuck.py`, `rsg/live/incident*.py` (docs/STUDY_EARLY_GAME.md) | OFF (all seven) | `commander.coded_results`, `resumable_skills`, `progress_stop`, `collect_loop`, `pending_drops`, `layered_stuck`, `incident_capture` | sim only (docs/STUDY_EARLY_GAME_EVAL.md): next live arm R3+R4+R5+R6 in guarded; R1, R2 need work (DECISIONS 2026-10-08 [study-early] landed) |
| Motor | Primitives with stale-read guard in `look_to`; lava memory in `walk_to` | `rsg/motor` | ON | `MotorConfig` | |
| Across | Supervisor: alarms, invariants, stall/loop, milestones, deaths | `rsg/supervisor` | ON | | |
| Across | Danger sentinel (release -> first aid -> freeze -> one line) | `rsg/supervisor/sentinel` | OFF | env `RSG_SENTINEL=1` | the only feature with a positive live proxy (P6, F1, F2 ran with it); adoption A/B pending |
| Across | Gates, body lock, InputPolicy, PauseController | `rsg/gates`, `rsg/core` | ON | | |
| Research | VPT / STEVE-1 learned task skills; ROCKET-3 + SAM pointing controller | `rsg/policy_vpt`, `rsg/policy_rocket` | OFF, offline only | | Track B experiments; never run in a live attempt |

**Where each switch lives (one home per kind; DEBT P2-1 tracks the two exceptions):**

| Kind | One home | How to set it per run | Default rule |
|---|---|---|---|
| Policy | `--arbiter` of `rsg.live run` / `rsg segment run` / `rsg segment ab --arms` | the flag | `commander` |
| Commander / Direct / Direct v2 / advisory knobs and flags | `CommanderConfig` (`rsg/commander/config.py`) | `--commander-config JSON`; env `RSG__COMMANDER__<FIELD>` for every OFF-by-default bool flag and string setting (derived from the fields), `RSG__COMMANDER__JSON` for nested ones | every bool flag OFF except `ON_BY_DEFAULT` (pinned by `tests/commander/test_config_flags.py`) |
| Runner stack, perception, motor, supervisor, models, paths | `Settings` (`rsg/core/config.py`, frozen core) | `rsg.yaml` / `RSG__<SECTION>__<KEY>` env | as documented in `rsg.example.yaml` |
| Danger sentinel | env `RSG_SENTINEL=1` (exception 1) | the env var | OFF |
| Endgame skill flags (`precise_eye`, `precise_f3c`, `ballistics_v2`) | `EndgameConfig` via `SkillContext.extras["endgame_config"]` (exception 2: no live switch) | tests only | OFF |

### 0.4 Who acts on danger and on loops (overlaps are deliberate, owners are fixed)

| Signal | First responder | Then | Notes |
|---|---|---|---|
| Alarm (fall, lava, fire, hit, mobs, low air ...) | `Executive._alarms`: pause tier pauses, cancels the skill, offers the reflex to the policy; realtime runs the reflex | with `RSG_SENTINEL=1` the sentinel answers its alarm kinds first (coded first aid) and posts one `DANGER` line | one watchdog (`rsg/supervisor/alarms.py`); the sentinel reuses its hits |
| Lava / drop in a movement path | motor `walk_to` (`motor.lava_ahead`, hazard memory) | Direct's `hazard_gate` for `move` primitives; Commander glance abort (advisory) | three checks at three granularities; no second detector. One lava fact rule: a pixel sighting within 2.5 b with F3 block light <= 4 is refuted by the alarm, the sentinel, the walker and (since 2026-10-08 B-4) the gates (`rsg/motor/physics.py`) |
| Damage | `rsg/supervisor/threats.py` (explained vs threat) | Direct releases keys on any loss; next decision is Opus | |
| No progress / loops | supervisor stall (phase `stall_seconds`) and loop (same call fails K = 3) | Commander IGT watchdog (120 s) and count-mode step guard (20 s); Direct no-effect streak (3 -> Opus, 6 -> coded); spatial `stuck_area` / `oscillating` (flag) | four detectors measure different things (time, failures, decisions, space); thresholds untuned on live data (DEBT P2) |
| Operator | body lock OPERATOR lease, operator pause | everything stands down | the realtime-tier reflex paths cannot lift an operator stop: there is no PauseController pause in the realtime tier, and a REFLEX lease cannot preempt the OPERATOR lease (DEBT P1-3, closed 2026-10-08) |

With `commander.control: advisory` (flag, OFF by default; built 2026-10-07 19:40, docs/ADVISORY_CONTROL.md) these
responders report to the commanding model instead of acting over it:
* **Advisories.** They post advisories (an ADVISORIES block in the packet), and a severe one makes the running action
  yield with its progress.
* **Physical findings** get one CHECK turn.
* **What still acts:** three flagged class C interlocks (drowning, lava, a confirmed fall) and the infrastructure
  limits.

docs/SYSTEM_DESIGN.md is the short whole-system overview (docs/SYSTEM_OVERVIEW.md the plain-language one).

**Fact sources per hazard (one reading each; each consumer keeps its own threshold and its own act-path):**

| Hazard | The fact | Read by | Act-paths (guarded) |
|---|---|---|---|
| Lava | `WorldView.hazards` (+ F3 targeted fluid, F3 block light via `rsg.motor.physics`) | alarm `_hazard`, sentinel `lava_signals`, gates `lava_behind` / `lava_within_reach`, motor `lava_near` / walk checks, skills' `lava_near` | alarm reflex, sentinel first aid, gate removal, motor refusal |
| Low health / damage | `WorldView.hud.health` | alarms `low_health` / `health_drop` / `hit_taken`, INV-E, sentinel LOW_HEALTH, gate risk penalty (`view.health`), StepWatch `health_below` | reflexes, forced eat, sentinel first aid |
| Falls | F3 y over time + `rsg.motor.physics` (`fall_is_harmless`, `max_fall_drop`) | alarm `falling`, sentinel, motor drop rules | alarm reflex, sentinel clutch, motor refusal |
| No progress | IGT / steps / position since the last effect (each detector measures its own) | supervisor stall (phase `stall_seconds`, IGT) and loop (same call fails K = 3), Commander IGT watchdog (120 s) and 20 s count guard, Direct no-effect streak (3 -> Opus, 6 -> coded), StepWatch `no_progress`, `motor.no_progress`, spatial `stuck_area` / `oscillating` | replan, Opus escalation, coded takeover, skill abort |

Thresholds stay per detector until scoreboard data exists (CLEANUP_PLAN D-4); which act-paths can go is the advisory A/B's
outcome (D-3).

### 0.5 What tonight showed (why the next work is below the policy)

No stage passed: S1 0 of 6 scored (N2-N5, C2 Commander; D1 Direct), S1b 0 of 4 (I1-I3 Commander; D2 Direct), S2 0 of 5 (P2-P6 Commander), FULL_to_nether 0 of 2 (F1 Commander, F2 Direct). Every arm was bounded by defects below the decision policy, each now fixed or filed: the one-step-late facing read in `look_to` (fixed 03:10), lava measured to a raised plane (fixed 05:18/05:43), stone variants outside the icon vocabulary (fixed 06:34), and one UNKNOWN slot failing every craft (open, DEBT P0). With n = 1 per arm the policy A/B could not separate Commander from Direct (DECISIONS 05:00, 07:15). The furthest from-spawn progress is F2 (Direct): stone pickaxe at IGT 915 s; the fastest early game is F1 (Commander): cobblestone at 169 s. The offline suite was red that night (40 failing tests); since 10:05 [suite] and cleanup wave A1 it is green: 0 failed, the seven deterministic set-piece sims that still fail are strict `xfail` with their cause (DEBT P3-4), and the load-sensitive sim campaign is `run_alone`. The gate's counts per wave are in docs/CLEANUP_GATE.md; `python scripts/gate_lanes.py --out DIR` runs it. A track is done only when the full suite is green or every red test is in DEBT.

### 0.6 How a part is judged (the stage scoreboard)

* Segments (`rsg/live/spec.py`): S1_wood_to_stone, S1b_iron_kit, S2_portal, S3-S6, FULL_to_nether, FULL_from_spawn. Each attempt writes evidence (`rsg/live/evidence.py`); the oracle (`oracle.jsonl`) is privileged and used only to judge.
* Metric: pass, then the **milestone timeline** (`python -m rsg.live.timeline EVIDENCE_DIR`: first IGT second of log, table, wpick, cobble, spick, ..., nether), then wall time and Claude calls per IGT minute.
* Adoption: at least 3 attempts per arm on the same variants, arms alternated, flags recorded per attempt. Adopt when the arm passes more often, or reaches the same milestones sooner at equal passes, with no rise in deaths.
* Parallel A/B (2026-10-07, DECISIONS 16:30 [instances]): two practice instances (`rsg.practice.instances`, same seed and world copy, ONE settings profile on both) run the arms concurrently, one per instance, on the same variant per round, swapping instances every round (`rsg segment ab`, `rsg.live.parallel`). Each slot is an ordinary `rsg.live run --instance N` attempt, so rows and evidence are those of single attempts (plus `instance`, `client_profile`).

---

## 1. Two goals, two tiers

| | Consistency goal (headline) | Speed goal |
|---|---|---|
| Timing tier | **Pause tier** (default): in-game time, legal pauses while thinking | **Realtime tier**: no thinking pauses |
| Reset regime | No resets, unfiltered seeds | Pixel seed selection (later), or no resets for comparison |
| What it needs | Overlay perception, a trained detector, slow verified primitives (**Track A**) | A learned 20 Hz visuomotor policy (**Track B**) |
| IGT cap / target | 90 min cap, 45-90 min budget | 60 min cap, 20-40 min median; sub-15 then sub-10 in seed selection |
| Authority | Safe-completion playbook | Design report |

The two tiers diverge in architecture as well as in difficulty. Consistent completion is a perception-bound, pause-stepped, hour-long problem. Sub-10 is motor-bound and real time. The upper stack is shared. The motor layer differs: Track A uses a primitive library, Track B a learned policy.

## 2. Authority and precedence

The two reports conflict in places. The rule is:

1. **For the consistency goal and the pause tier, the safe-completion playbook is authoritative.** This covers route, kit, numbers, deadlines, gates, invariants, budgets, the pause regime and the evaluation bar.
2. **For the realtime tier, sub-10, layer cadences and latency budgets, and the training plan, the design report is authoritative.**
3. **Numbers never come from either report's prose at run time.** They come from the version-pinned fact base and the calculators (section 10). The reports are the source of the fact entries and of the calculator unit-test targets.

Every superseded design-report item is encoded as an explicitly rejected claim in `rsg/core/data/rejected_claims.yaml`. Each one carries lint patterns that phase cards and the strategist protocol block must not match, and where possible a gate enforces it in code:

| Superseded (design report) | Replacement (safe-completion playbook) | Enforced by |
|---|---|---|
| 7 iron | 8 iron + shield | RC-S1; overworld exit gate (`phases.yaml`) |
| 20-40 min run inside a 60-min cap | 45-90 min IGT budget, 90-min cap in the pause tier (60/20-40 kept for realtime) | RC-S2; `Ruleset.igt_cap_minutes`, `benchmarks.yaml` pass bars |
| Beds detonated from behind a *shield block*; four beds *without destroying the crystals*; crystals and bow only as fallback | All 10 crystals shot first; only a perched dragon is attacked; a bed only from behind **obsidian** (shields block bed blasts only from 1.19.3) | RC-S3, RC-S4; `gate.bed.outside_overworld`, `gate.dragon.perched_only`, `gate.crystal.no_melee` |
| Supervisor invariant "critical items stay in the inventory" (keepInventory era) | Banking invariant: inventory or sealed chest beside the active respawn point; bank before risky legs | RC-S5; INV-A, INV-C; `gate.bank.sealed_near_respawn_only` |
| "The game never pauses, every skill needs a safe idle behaviour" | Pause regime is the default; safe idle is still required for the realtime tier | RC-S6; `PauseController`, `SkillSpec.realtime_safe_idle` |
| A learned 20 Hz policy as a precondition | Track A (no learned motor policy) for the pause tier | RC-S7; section 15 |
| "40 to 65 ingots for 12 pearls" | 44 / 97 / 116 ingots (median / 90% / 95%) from the barter calculator | RC-S8; `rsg.calculators` tests |
| Two-throw 17.5-block sidestep | ~300-block baseline, 3-5 throws, sinking-eye confirmation, 14 eyes | RC-S9; endgame skills, `eyes.budget` fact |
| Pearl onto the island / pearl travel | Sneak-bridge west along Z = 0 or staircase; never pearl over the void | RC-S10; `gate.end.never_pearl_over_void` |
| Jev-like model at the motor base | Coded scheduler default; Jev optional at the arbiter slot only | RC-S11; `rsg.core.arbiter` |

The three community statements the research found wrong (RC-G1 to RC-G3) and the corrupted barter value "40 of 469" (RC-C1) are encoded the same way and linked to validation fact V16.

## 3. The declared ruleset

`rsg.core.ruleset.Ruleset` is a frozen model that is installed once per process. Its hash goes into every run manifest. `Ruleset.declaration_markdown()` generates the `RULESET.md` that ships with every result.

The ruleset has two independent axes:

* `timing_tier`: `pause` (IGT, legal Esc / F3+Esc pauses) or `realtime` (no thinking pauses; the Manifold / sub-10 comparison tier).
* `reset_regime`: `no_reset` (the first world is played to the credits on unfiltered seeds, and every attempt is published) or `pixel_seed_selection` (resets are triggered only by the agent's own pixels, and every discarded world and all wall-clock time are reported). The two regimes are never mixed in one table.

Declarations:

* `calculator_mode`: `strict_pixel` (default). Yaw and position are read off the rendered F3 overlay, and triangulation runs in our own clean-room code. `f3c_clipboard` is a declared human-parity option, off by default, that grants the `CLIPBOARD_F3C` channel.
* `difficulty`: always Easy in ruleset modes. Peaceful and keepInventory are never used.
* Banned at run time (listed in every declaration): console commands and cheats, Open to LAN, save-and-quit, file-driven or automatic resets, tick-rate or game-time manipulation, reading world/save/log/mod-state files, mods that expose state, seed knowledge or inference, multi-input macros (one key or button event per game input), x-ray, loaded-chunk scans, server sensors and human help.
* Timing: every attempt records IGT (the agent's estimate, plus the official SpeedRunIGT-style record read by the evaluator), RTA, pause count, total paused time and paused time by reason. When IGT is under 13 minutes, the MCSR top-level retime counts pauses (`retimed_igt_seconds`), and both figures are reported.
* IGT caps: pause tier 90 minutes, realtime tier 60 minutes (`default_igt_cap_minutes`).

## 4. The privileged boundary

At run time the agent perceives only human-analogous channels: frames (including the F3 overlay, Shift+F3 pie chart, F3+B hitboxes, subtitles, chat and action bar, boss bar, HUD and GUIs) and optionally audio. Privileged information (Mineflayer state, world files, logs, RCON, commands, the seed, State Output, SpeedRunIGT records, synchronous stepping, teacher labels) exists only in training, rehearsal, validation and evaluation. The boundary is structural:

1. **Typed capabilities per process role.** `GRANTS[(RunMode, ProcessRole)]` lists the channels each role may hold. In `RULESET_*` modes the AGENT holds only `HUMAN_ANALOGOUS` channels. Every privileged adapter subclasses `PrivilegedAdapter` and must be constructed with `CapabilityToken`s minted by `Ruleset.require(channel)`, which raises `PrivilegedChannelForbidden` outside the grant. Tokens cannot be constructed directly. A token minted from a ruleset other than the installed one is rejected.
2. **Data provenance.** Every reading carries a `Provenance`. `WorldView` construction raises if a field's provenance is not allowed in the mode: PRIVILEGED, STATE_LOS and SIM are refused in ruleset runs, and PRIVILEGED is refused in rehearsal, so teacher labels never reach the student. Outcomes, ledger commits and milestones count only evidence the mode accepts (pixel or audio in ruleset runs). StateBody evidence can never be credited as pixel evidence.
3. **Process guards** (`rsg.core.guards.install_process_guards`, called right after `install_ruleset`):
   * AGENT in a ruleset run: an import guard refuses `rsg.bodies.state|sim|hybrid`, `rsg.eval`, `rsg.validation`, `rsg.training`, the fact importers, lesson promotion, and NBT/RCON libraries. A filesystem audit hook refuses opens and listings under the game directory (saves, logs, options.txt, mod outputs), with the client jar allow-listed. The ruleset is then locked.
   * EVALUATOR during a ruleset run: a separate OS process. It may read State Output and the SpeedRunIGT record and write to a write-only result sink. It cannot import agent internals or read the agent's run log until the run has terminated (`EVAL_POSTRUN`, which also unlocks world files and the seed).
4. **Body policy.** `rsg.core.registry.check_body_allowed` lets ruleset runs construct only the PixelBody. The CLI refuses `--body state` with a ruleset run.
5. **Static import graph.** `tests/core/test_import_boundaries.py` checks that no agent-side package imports a forbidden module, at any nesting level, and that dependencies point one way.
6. **Run verification.** Post-run, `rsg.eval` cross-checks the agent's event log against world data, the SpeedRunIGT record, source hashes and the video (in the style of verify-run.mjs).
7. **Background input is privileged.** `Channel.INPUT_MOD` (keyboard and mouse delivered through the practice mod so the game need not be frontmost, `rsg.shell.mod_input`) is granted to TRAINING / TRAINER and VALIDATION / VALIDATOR only. It changes the input path, not perception: frames come from the window's own image and the agent still sees only pixels. Attempts using it record `input_path: "mod"` and never count as OS-input evidence.

## 5. The layer stack

| Layer | Module(s) | Cadence / latency | Reads | Writes | Evidence status |
|---|---|---|---|---|---|
| 0 Client shell | `body_pixel` (`rsg.shell`) | every frame; capture 5-15 ms; injection a few ms (measure) | game window | frames; key/button/mouse events | capture measured; injection unmeasured |
| 1 Perception | `perception_overlay`, `perception_hud_gui`, `perception_detector` | 20 Hz target; a full read measured ~185 ms (300-900 ms under load) | frames | typed `Reading`s with confidence and provenance | built and used live (F3 OCR, HUD/GUI icons, classical hazards); learned detector not trained; known gaps in DEBT P0/P1 |
| 1b World model | `worldmodel` | per perception tick | Observation, ledgers | immutable `WorldView`; ledger commits | n/a |
| 2a Motor primitives (Track A) | `motor` | per primitive; move-pause-check | WorldView, frames | verified primitive results | to be proven by the B3 set-piece scenarios |
| 2b Learned policy (Track B) | `motor` (runtime), `training` | 20 Hz; 30-40 ms inference; <100 ms e2e, alarm >200 ms; 1-2-tick chunks | frames, skill call | key states, mouse deltas | none past diamonds in public |
| 2c Reflexes / watchdog | `motor` (reflex skills), `supervisor` (alarm table) | frame rate | HUD, subtitles, hazards | pause (pause tier) or reflex (realtime) | n/a |
| 3 Decision policy | `commander` (programs, or per-step `direct`), `arbiter` (`llm` picker, coded, random, Jev) | pause tier: every decision, world frozen (seconds); realtime: 2-10 Hz, <250 ms | Commander packet (frame, F3, vitals, inventory + gate, surroundings, memory, [MAP]) or the gated OptionSet | one `SkillCall` per cycle (a compiled step or a primitive batch) | section 0.2: Commander is the experiment default, Direct an equal candidate, `llm` the CLI default; the coded scheduler screens first, is the fallback and the comparison arm |
| 4 Strategist | `strategist` (`llm` policy only); Opus escalation inside `commander` | pause tier: startup, every phase change / alarm / failed skill / N decisions, plus events and every 10-30 s, world paused between cycles; realtime: 3-5 s/call, never blocking | ~5K-token context | `Directive` | with `commander` / `direct` the strategist is off (`--knowledge none`) and Opus escalation plans instead; phase cards go into the Commander's cached prefix |
| 4b Vision spotter | `vision` (skills read `context_extras`) | on demand while paused (`vision.max_calls_per_decision`) | the downscaled frame | selected screen targets for the skills | Claude looks at the actual frame instead of blind crosshair sweeps; coded scans are the fallback |
| 5 Supervisor | `supervisor` (+ flagged `supervisor/sentinel`) | 1 Hz (alarms at frame rate) | ledgers, clock, WorldView | re-plans, fallbacks, invariant actions, milestones | built and running in every live attempt; the sentinel is flagged (section 0.4) |
| Offline loop | `knowledge` (review CLI), `training`, `eval`, `validation` | between runs | logs, recordings | lessons (confirmed/promoted), new skills, retrained models, validated facts | both dragon-kill harnesses improved this way |

**Claude at the top level (default since 2026-10-06; the policy choice is in section 0.2).** In the pause tier Claude is central. With the legacy `llm` policy: the Opus strategist sets the plan, the Claude skill picker chooses every skill from the text state plus the frame, and the vision spotter selects targets on the frozen frame. Code executes skills, enforces gates, invariants and reflexes, and verifies outcomes; the coded scheduler and scripted fallbacks take over only on a model error, timeout or the plan's usage limit (then for the rest of the attempt, `rsg.llm.limits`). Every model call is logged (`llm.model_call`). Coded / no-strategist runs remain as explicit comparison arms.

Budgets live in `rsg.core.latency.DEFAULT_BUDGETS`. `LatencyMonitor` keeps per-layer histograms and publishes `LatencyAlarm`, for example when motor end-to-end latency exceeds 200 ms.

## 6. Bodies

`Body` is one async protocol (`rsg.core.body`). Every action is cancellable and returns a `PrimitiveResult`. Angles use F3 degrees, `aim_at_screen` takes frame pixels, and `ticks` counts game ticks. Skills branch on `BodyCapabilities`, never on `isinstance`.

A body is a **composition** (`ComposedBody`): one `ObservationSource` per channel (F3, pie chart, HUD, screen, detections, hazards, subtitles, chat, boss bar, eye track, death, audio), an optional `FrameSource`, and one `Actuator`. This is what makes the build plan's stage-two ladder possible.

| Body | Actuator | Sources | Allowed in |
|---|---|---|---|
| PixelBody | OS keyboard/mouse into the verified game window | pixel perception (provenance PIXEL_*) | ruleset, validation, training |
| StateBody | Mineflayer protocol actions (camera coupled to movement and smoothed; inventory actions rendered as cursor paths for teacher recording) | LOS-filtered Mineflayer state (STATE_LOS) with F3-equivalent numeric precision and the same None fields PixelBody would produce | rehearsal, teacher, validation, training |
| HybridBody | Mineflayer actuator | per channel: STATE_LOS or pixel perception of a real client mirroring the bot | rehearsal (stage two: swap one channel at a time until completion holds within a few points) |
| SimBody | toy simulator | SIM | offline tests only |

Units (`rsg.core.units`): `Vec3` holds feet position as on the F3 XYZ line. Yaw is in (-180, 180], with 0 = south (+Z) and 90 = west (-X). Pitch is positive looking down. Mineflayer radians are converted only at the StateBody boundary (`facing_from_mineflayer` / `facing_to_mineflayer`). Overworld and Nether positions convert at 1:8. Chunk-relative offsets are `floor(x) & 15`. In 1.16.1 the eye targets chunk-relative (8, 8).

## 7. Time and the pause regime

* One `GameClock` and one `PauseController` per run, owned by the runner and driven by the supervisor. Nobody else pauses.
* IGT ticks advance only while the world runs, not while paused and not on loading screens. SimBody and StateBody use an exact tick source. PixelBody integrates unpaused wall time and labels it an estimate. The official IGT comes from the evaluator.
* Deadlines are in IGT minutes or day-time ticks (`phases.yaml`).
* **Pause tier.** `async with pause.think(reason)` presses Esc, confirms the pause from the frame and resumes after a frame check. F3+Esc (a menu-free frozen frame) is validation fact V20. Until V20 is validated the controller falls back to the Esc menu, and thinking uses the last pre-pause frame. A pause-tier ruleset run refuses to start unless `PauseController.self_test()` passes. Move-pause-check aiming uses `pause.step_then_pause(action)`.
* **Realtime tier.** `think()` is a no-op and `pause()` raises `RulesetViolation`. Alarms run scripted reflexes, and skills provide `safe_idle`.
* **While paused** only `capture`, `release_all`, `pause`/`resume` and the confirm calls are legal. Everything else raises `WorldPausedError`. Container and inventory screens do **not** pause a 1.16.1 single-player world (opening one replaces the pause screen), so GUI work always happens with the world running, ideally inside a sealed cell. This rejects the reviewer suggestion that GUI primitives be allowed while paused.
* `ClockAccountant` records every pause (reason, variant, duration) for the attempt record and the retime.

## 8. One perception tick

```
FrameSource.grab() -> ObservationSources.read(frame) (parallel) -> Observation
  -> WorldModel.update(obs): fuse, dead-reckon, commit ledgers on evidence -> WorldView(seq, stage_epoch)
  -> supervisor alarms (frame rate): pause (pause tier) | reflex lease (realtime)
  -> supervisor tick (1 Hz): invariants, milestone clock, deadlines, anti-stall, phase exit gates
  -> executive: OptionGenerator(view, directive) -> gates -> OptionSet (logged)
       -> Arbiter.choose -> SkillCall -> run_skill_call under a body lease -> Outcome (evidence)
  -> strategist (async, event/deadline/10-30 s triggers): ContextAssembler -> Directive (dropped if stale)
```

## 9. Run memory and single writers

| Store | Writer (holds the `WriterKey`) | Proposers | Readers |
|---|---|---|---|
| `InventoryLedger` | WorldModel | skills (`propose_delta`, unverified) | all, via WorldView |
| `CoordinateBook` (portals, bed/spawn, chests, structures, warped forest, stronghold estimate, eye throws, death point) | WorldModel | skills, perception (`propose`) | all, via WorldView |
| `MilestoneLedger` | Supervisor | none | all, via WorldView |
| `WorldView` | WorldModel (one immutable snapshot per tick) | none | everyone |
| Directive / risk policy in force | Supervisor (validates the strategist's directive) | Strategist | option generator, gates, reflexes |
| Phase / stage epoch | Supervisor | none | everyone |

Unknown is explicit everywhere: `None` with status UNKNOWN or UNAVAILABLE, never 0 health, (0,0,0) or an empty inventory. A skill's predicted ledger delta is committed only when a hotbar or inventory read confirms it.

## 10. Where knowledge lives

| Kind | Carrier | Location |
|---|---|---|
| Hard safety rules | option-removing gates | `rsg/core/data/gates.yaml`, implemented by `rsg.gates` |
| Deadlines and fallbacks | code-owned milestone clock | `rsg/core/data/phases.yaml`, enforced by `rsg.supervisor` |
| Exact numbers | version-pinned facts + calculators (strategist tools) | `rsg/core/data/facts_core.yaml`, `data/facts/`, `rsg.calculators` |
| Prerequisites and recipes | goal graph walked by code | `rsg.knowledge` (from 1.16.1 data) |
| Phase procedure | short flowchart phase cards (<= 1,200 tokens each) | `data/cards/`, `rsg.knowledge` |
| Deterministic procedures | scripted skills reporting observed outcomes | `rsg.skills.*`, `rsg.motor` |
| Priorities and judgment | short prose in the strategist protocol block | `rsg.strategist` |
| Lessons | scoped entries with evidence and expiry, promoted offline | `LessonStore` (`rsg.core.knowledge`), review CLI in `rsg.knowledge` |

Fact rules: every fact is pinned to 1.16.1 with a source URL and a status (cited, calculated, validated, conflicting, untested or rejected). Fragile version deltas carry `changed_in`. Untested or conflicting safety facts carry a `conservative_value`, which `FactBase.value()` returns until a validation overlay exists. Gates report `used_conservative_fact`. The 21 validation facts are in `validation_facts.yaml` (V01-V21). Facts are written only by the offline importer and by validation scenarios, never from model output. Licensing is in `docs/LICENSING.md`.

## 11. Supervisor

* **Milestone clock.** It loads `phases.yaml`: nine phases with exit gates over the inventory ledger and named predicates, budgets, and deadline-to-fallback pairs. Timed deadlines are code-owned IGT timers. The strategist may move a threshold only inside its declared `bounds` and can never delete a deadline.
* **Anti-stall.** No ledger progress (a milestone, an inventory change toward the goal graph, or a new coordinate-book entry) within the phase's `stall_seconds` forces a re-plan. A second expiry triggers the scripted fallback, and a third aborts the phase or changes the route. Loop detection catches the same skill with the same arguments failing K = 3 times, and position variance under 4 blocks over 60 s while a movement skill runs.
* **Invariants** INV-A to INV-G (`invariants.yaml`) are evaluated at 1 Hz. Models cannot change them.
* **Alarms** (`alarms.yaml`) are evaluated at frame rate. In the pause tier they pause. In the realtime tier they run a reflex under a REFLEX-priority lease.
* **Danger sentinel** (`rsg/supervisor/sentinel`, flag `RSG_SENTINEL=1`, OFF by default). When on, it answers the fall, lava, fire, fireball, piglin/hoglin aggro and low-health alarms (plus its own triggers: fall onset from F3 motion, lava under the feet, unknown screen, structure entry, a key item vanishing mid-skill) in both tiers. It releases movement through a REFLEX lease, runs the reflex table's existing skills as first aid, freezes the world in the pause tier, and posts one `DANGER ...` / `THINK ...` line as the re-plan reason. It is a hook in `Executive._alarms`; other alarms keep the path above. See docs/DECISIONS.md. It stands down while the operator holds the body or the game (lease, halt, operator pause): no first aid, no resume, no freeze.
* **Hazard detector** (`rsg/training/hazard_detector.py`, `hazard_collect.py`; training side only). A 117k-parameter plain-torch detector for 15 hazard classes (the mod's `det_cls` names), trained on practice-mod labels and exported as TorchScript in the runtime's `yolo_v8` layout. It plugs into the existing learned-detector slot (`models.detector_runtime=torch` + weights / class map paths); unconfigured = OFF. See docs/DECISIONS.md "[detector]".
* **Body lock.** OPERATOR > REFLEX > SUPERVISOR > SKILL. Preemption revokes the lease and releases all keys.
* **Death recovery** is a first-class skill (`survival.death_recovery`). The death point comes from the last F3 reading, and the cause from the death message, subtitles and hazards. Lava and void deaths are unrecoverable, so there is no corpse run and the agent re-plans from the spare-kit chest. Otherwise the corpse run is prioritised against the 6,000-tick loaded-time despawn window (Nether time is frozen while the player is in the Overworld). In the End, a death means respawning at the stronghold bed and re-entering.

## 12. Strategist contract

* Context of about 5K tokens, assembled fresh on every call in `CONTEXT_ORDER`, most stable first: PROTOCOL, GOAL (top-level goal plus next milestone, restated every call), PHASE_CARD, LESSONS (at most 3, offline-confirmed only), ROLLING_SUMMARY, STATE_DIGEST, OPTIONS, TRIGGER. There is no growing transcript, and at most 3 focused knowledge modules are loaded. `StrategistRequest` enforces the required sections, the goal restatement and the token budget. This order puts lessons before the digest. That differs slightly from the reviewer's list, because lessons are more stable than the per-call digest and prefix caching rewards stability.
* Output: a `Directive` (stage, objectives, risk-policy update, deadline adjustments, preferred skills, option biases). `extra="forbid"` means a directive cannot delete gates, deadlines or invariants. Risk settings are bounded numbers whose floors come from the playbook, so the strategist can tune but cannot ban. A directive for an earlier stage epoch is dropped (`DirectiveDropped`). Answers outside the offered options are rejected and counted.
* Calls are triggered by events, deadlines and a 10-30 s period, and take 3-5 s each. In the pause tier the world is paused while the strategist thinks. In the realtime tier reflexes and `safe_idle` cover the gap.
* Injection safety: game text (chat, signs, books) is `GameText`, rendered only inside quoted data blocks. No fact enters `data/` from model output. The run loop may write only lesson candidates that expire at run end and are never retrieved mid-run. Confirmation and promotion need the REVIEWER role offline, and promotion needs two confirming episodes or a scripted test.

## 13. Skills and set pieces

* `SkillSpec` declares a namespaced name, params model, tick budgets, required capabilities, preconditions, gate tags, risk class and milestones. `run_skill_call` is the single executor. It enforces the tick budget, abort conditions, cancellation and lease revocation, maps `NotConfigured` to UNAVAILABLE and releases keys.
* Outcomes are SUCCEEDED, PARTIAL, FAILED, CANCELLED, UNVERIFIED or UNAVAILABLE, with registered reason codes. SUCCEEDED and PARTIAL require observational evidence. The supervisor credits progress only when `outcome.credited_in(mode)` holds. It treats UNVERIFIED as failure.
* The set pieces with scenario tests (target at least 99% after retries) are the portal cast, booth barter, spawner bunker, two-throw triangulation with sinking-eye confirmation and the sitting-dragon fight. Procedures, parameters and invariants are in `docs/MODULES.md` (M12-M15).

## 14. Failure handling

* Unconfigured dependencies raise `NotConfigured` with the config key, the env var and the ENABLING.md anchor. The stack degrades: no strategist leaves the supervisor running scripted fallbacks only; no Jev leaves the coded scheduler; no detector leaves classical CV only. It never fabricates. An integration test (runner module) runs the full stack with every external dependency unconfigured and asserts a NOT_CONFIGURED terminal status with zero milestones credited.
* Perception failures degrade to UNKNOWN readings, and the body never crashes. Low confidence lowers option availability through gates and the confidence floor in the risk policy.
* Death recovery, spare-kit chests and banking (INV-A, C, D) turn most deaths into lost minutes rather than a lost run.

## 15. Training plan (two tracks)

* **Track A (pause tier, consistency).** The work here is the overlay parsers, a trained detector (labels projected from privileged teacher knowledge onto recorded frames) and slow verified primitives: aim by move-pause-check, break or place on a face, walk to a coordinate, use an item, recipe-book / chest / furnace screens. No learned motor policy is required.
* **Track B (realtime tier).** A 0.5-2B visuomotor policy with a VPT-style action head, starting from VPT weights with a KL penalty to the prior during RL. It is trained by privileged-teacher distillation: the LOS-restricted StateBody agent is the teacher, and it relabels the student's own states DAgger-style. An inverse dynamics model trained on a few hundred hours of input-logged 1.16.1 play (weighted to the bastion, fortress, eye and End segments) labels speedrun video. Teacher trackers only score episodes and are never student inputs. Synchronous stepping is granted only in TRAINING mode (`Channel.SYNC_STEPPING`). MineRL and MineStudio target 1.16.5 and MCio targets 1.21.3, so an MCio-style relay or OS-level stepping for 1.16.1 has to be built. Known risk: privileged-teacher distribution shift, which LOS restriction reduces but does not remove.
* Experiment (2026-10-06, research only): the original OpenAI VPT and STEVE-1 networks run behind `VptPolicy` as learned task skills (`rsg.policy_vpt`, docs/modules/policy_vpt.md), with the Track B shield plus a per-task action filter, F3/HUD goal checks, and pause-chunked inference in the pause tier. They are measured offline only, never in a live game.
* Heavy ML dependencies (torch, onnxruntime) are imported lazily, and that code is marked UNTESTED. `tests/core/test_placeholder_lint.py` refuses top-level imports.

## 16. Evaluation programme

All six builds come **before** any training spend (`benchmarks.yaml`, `rsg.eval`):

1. **B1 Validation world.** The 21 fact scenarios.
2. **B2 Overlay reader + bastion-finder field test.** 100 unfiltered seeds, bearings scored post-hoc against world files.
3. **B3 Primitive library under pause-stepping + the five set-piece scenarios.** At least 99% after retries.
4. **B4 Knowledge ablation.** {no guide, phase cards, large static KB} x {pause, no pause} on one fixed pixel agent, scored on milestones, deaths and time.
5. **B5 LOS-restricted Mineflayer rehearsal.** 100 unfiltered seeds; the exit criterion is 90% completion.
6. **B6 The ruleset declaration**, published with every result.

Then come recovery drills (forced deaths in each dimension, lost items, night, a creeper at base, a destroyed chest), the hybrid perception ladder, and the consistency campaign. The pass bar is **at least 90% completion over at least 100 consecutive fresh unfiltered seeds on a frozen, hash-pinned build, with no resets, every attempt published, rotating seeds and logged option sets**, inside the declared IGT cap. Per-phase splits are compared with the MCSR Elo-band table, and deaths are attributed against the MCSR death prior (bastion 46.7%, fortress 13.6%, blind travel 10.2%, End 9.3%, ...). The fast-mode track (structure-first in under 2 minutes, typed bastion routes, single-throw measurement, pearl travel, one- or zero-cycle) comes only after safe mode is reliable, only in the seed-selection regime, and targets sub-15 before sub-10. Ablations are built in: arbiter (decision model vs coded vs random), knowledge, pause and perception channel.

## 17. Input safety

Every chord and widget click goes through `InputPolicy`. In ruleset runs it denies chat and command keys, F3+C (unless declared), game-mode switches, F3+P, hide-HUD, perspective and fullscreen toggles, resource reloads, Save and Quit, Open to LAN, and difficulty controls. Unknown widgets on menu screens are refused. The pause chords Esc and F3+Esc go only through the PauseController. PixelBody checks window focus before every event batch, releases all keys on any exception or watchdog trip, and provides an operator kill switch at OPERATOR priority. An operator pause (Ctrl+Alt+Shift+P, or real operator input during a session) releases every key, blocks all input and captures, never brings the game to the front while it lasts, and resumes only after the game is frontmost again, the mouse re-primed and a fresh frame captured (docs/ENABLING.md#operator-pause).

Background input (TRAINING / VALIDATION, `input_path="mod"`): the focus check before every batch becomes `ModInputGuard` (the mod's lease is engaged and acknowledged within 1 s, the client renders at 20 fps or more, the window is still on screen), the release path is `input.release_all`, and the mod itself releases every key when the session closes, the heartbeat lapses, its gate fails, or the operator clicks or types into the game window (which also sets the operator pause). The operator daemon does not auto-pause such sessions on the operator's own input elsewhere; the hotkey pause and the kill switch apply unchanged (the kill switch also disengages the mod for good).

## 18. Reviewer suggestions not adopted (and why)

* *"GUI primitives are allowed while paused."* Rejected. Inventory and container screens do not pause a 1.16.1 single-player world (opening one replaces the pause screen), and clicks on the pause menu are where Save and Quit lives. While paused only capture, release and resume are legal.
* *"Pass bar: 90% within a 60-min IGT cap, median 20-40 min" for the consistency campaign.* Replaced for the pause tier by the playbook's 45-90 minute budget with a declared 90-minute cap (the safe report is authoritative there). The 60-minute bar stands for the realtime tier.
* *"Refuse to start a pause-tier run unless fact V20 is validated."* Adapted. The run refuses to start unless the *chosen* pause variant passes the startup self-test. The Esc menu is always available, and its world freeze is cited (Game Menu), so F3+Esc is used only once V20 is validated.
* *Context order exactly "protocol, phase card, digest, options, lessons".* Adapted to stability order (lessons before the digest) for prefix caching. All listed sections are still present and bounded.

## 19. Long-horizon goals and their changes

A live segment's goal is plain text: `SegmentSpec.goal.rationale` in `rsg/live/spec.py`. The pilot gets it at the start of every chapter. Code does not enforce it; the exit gate (`ExitGate`) only decides when the segment is done. A continued run (`RSG_CONTINUE_NOTE`) adds the stopped attempt's own notes after the goal text.

The goal is an attempt's starting condition. An attempt keeps the text it started with: a change reaches a run only at its next start or restart. A change meant for future runs therefore waits on a branch while a live run that should not see it is still going, and is merged when that run ends.

Each change is listed here with its date, the reason, and its status. The run evidence behind a change is in `live/operator_log.md`.

| Date | Goal(s) | Change | Why | Status |
|---|---|---|---|---|
| 2026-10-21 | FULL_rsg_nether_gold | New: fresh world to the Nether with the full kit, then 24 gold ingots, mined safely. | The user's overnight request. | In use. |
| 2026-10-22 | FULL_rsg_nether_gold | Boat-trap instructions for endermen. | The user's idea for pearls. | In use. |
| 2026-10-22 | FULL_rsg_nether_rods_pearls (new) | 12 pearls from warped-forest endermen; 7 rods with the fortress approached from under. Tools and food come before pearls and rods. Wither applies on every difficulty. Shelter at night in the Overworld, and never keep chopping while hit. | Fortress deaths on bridges and roofs; long gold mining; two night deaths while chopping. | In use (RSG-9-r11 to r14). |
| 2026-10-23 | FULL_rsg_nether_gold, FULL_rsg_nether_rods_pearls | Food is a standing priority: keep 10+ cooked food on hand; top up before every Nether trip, the fortress and fights; with under 5 items, getting food (by day) is the next task; never go on at under 14 HP with no food. A bed by the Overworld portal as the respawn point, and later one beside the end portal; never use a bed in the Nether or the End. | RSG-9-r14 left a fortress tunnel at 13 HP with no food, hunted chickens at night and died to a creeper. Earlier deaths respawned at the world spawn about 230 blocks from the portal. | In use since 2026-10-23 ~15:30 UTC (branch `next-goals` 231137d, merged when RSG-9-r14, attempt 20261023-050138, was stopped at the user's request: a death loop, 5 deaths, 0 pearls, 0 rods). |
| 2026-10-23 | FULL_rsg_village (new) | A full run (beat the game; deaths continue) on a fresh world kept because the model saw a village from spawn (`live/overnight/find_village_world.sh`). Village first (beds, bread, hay, chests), then the route, with the lessons of 10-21 to 10-23: pearls from warped-forest endermen, the fortress from under, `seal` in a tunnel that opens onto danger, plus FOOD_RULE and BED_RULE. `RSG_SPAWN_NOTE` adds the check's answer (the village's bearing) to the goal. | The user: a full run on the cloud machine overnight; a village start for beds and bread. | In use on instance 2 (8d33a90). |
| 2026-10-23 | all segments (the pilot's packet, not a goal text) | The F3 block's day-time line adds "you are under the open sky after dark: sleep in your bed, or wall yourself in (shelter) and wait_ticks until day" when it is dusk or night in the Overworld and F3's sky light at the feet is 8+ (`rsg/commander/packet.py`, OPEN_SKY). It restates the goals' night rule at the moment it applies; nothing is enforced. | RSGX-23 (instance 1): out of a cobweb pocket at nightfall, the pilot crossed dunes for water at night although the goal and its own notes said to avoid the surface at night, and died to a creeper, a skeleton, a husk and a zombie. Night deaths on the surface also on 10-22 (chopping) and 10-23 (RSG-9-r14). | In use from each run's next restart after this commit. |
| 2026-10-23 | FULL_rsg_village, FULL_rsg_nether_gold, FULL_rsg_nether_rods_pearls, FULL_rsg_lives; route guide; packet; the fight action | SAFETY_RULE first in each goal: zero deaths (a death is a failed run); avoid fights (wall in, dig two down and cover, or by day walk away; fight only with no safe way out or when the goal needs the kill, then one mob at 16+ health from a cell); Overworld nights boxed in or underground or asleep from day time 11500 to 23500; under 14 health, while hit, or with 2+ hostiles near: wall in, eat to 18+, wait until 20; creepers never within 7, never in a skeleton's open sight; item recovery only by day at full health. The route guide's 'running from a zombie or a skeleton rarely works: fight it' is replaced by the same avoidance advice. The packet adds a LOW HEALTH line under 14 and the open-sky night note from day time 11500 (was 12000). The fight action's description begins 'a LAST RESORT'. The goal line's cap is 12000 characters (was 6000: a continued run's goal with its carry note ran ~8800 and lost the notes' second half). | The user: "these agents are dying far too much, the expected successful run has 0 deaths ... chilling in boxes or in ground at night or in dangerous situations ... avoiding pvp at essentially any cost unless necessary, or if running away is more dangerous". Tonight's deaths were fights the pilot chose (a zombie at 12 HP, a spider in a mineshaft, a husk and a zombie at night), the surface at night, a creeper at 3 HP picking berries at night, a skeleton while recovering items at night; the guide had told it to fight. | Superseded 2026-10-24 by the next row (in use ~22:45-06:00 UTC: ~6 h of Sol runs with 0 deaths and no iron or lava). |
| 2026-10-24 | the same four goals; route guide; packet; the fight action | The leading ZERO DEATHS rule is replaced by LESSONS_RULE, placed after the route with FOOD_RULE and BED_RULE as before: nights in bed or underground working (mining, smelting) with the way in sealed, no surface travel, hunting or item recovery at night; one mob at a time with a weapon and 14+ health; walk away from creepers; wall in rather than fight a group or under 10 health, then eat and go on; no lingering in dark caves or cobweb mineshafts without a pickaxe and blocks; 5 game minutes with no new item or milestone: change the approach. The goals' 'wall yourself in and wait_ticks until day' reads 'spend it underground working'. The route guide fights one mob at good health again ('running from one zombie or skeleton by day mostly wastes time'). The packet's LOW HEALTH line is at 10 (eat, wall in if hit, until 16+) and the night note says bed or underground work, from 12000. The fight action's 'a LAST RESORT' is gone. Kept from the night: GOAL_CHARS 12000, the run clock's world day time, the frozen restarts. | The user: "we need to balance being careful with progress better or make sure priorities are correctly evaluated in the run, i think we saw far better runs with higher risk ... this is ridiculous and i think lost the motive to move forward", then "i dont want to overcorrect but i think getting back to a similar level in priority to our prior-to-this system might be good, with still some new safeties ... correctly balacned based on what e learned form deaths and runs". Under the leading rule the pilots spent whole nights in wait_ticks, fought nothing even at full health with an axe, and dismissed the stall warnings. | In use from each run's next restart after this commit. |
| 2026-10-24 | FULL_rsg_village, FULL_rsg_nether_gold, FULL_rsg_lives; the packet header | PACE_RULE after LESSONS_RULE: marks in the world's game time (stone tools by 5 minutes, the iron kit by 25, the portal lit by 45, the Nether by 60); behind a mark, the faster option that is still safe (a village chest or blacksmith, a cave or ravine with iron in view, mining down to Y 11-16 also at night, the nearest lava seen). The header shows 'world game time N min' (RSG_WORLD_TICKS0 from overnight/next_run.sh plus the attempt's IGT, which restarts at 0 with each restart). | The user: "make sure we are prioritizing progress, i dont want to keep seeing these pace regressions from earlier runs". The marks come from earlier fresh attempts' oracle records: stone tools at 2-5 game minutes, the iron kit at 11 (RSGW-56's first run) to 25; the Nether by 60 is a target (RSG-9 reached it at ~112). | In use from each run's next start after this commit. |
| 2026-10-24 | the route guide (section 10, lava) | 'Do not tunnel blind hoping to hit one' is replaced by: after ~5 game minutes of fruitless surface search, with an iron pickaxe, stair down to Y 11 and tunnel straight with the tunnel action 16 blocks at a time (it checks each cell for lava and stops, plugs and steps back); look before stepping into an opening. | Both fresh Sol runs had the iron kit by 15-22 world minutes and then searched the surface for lava past 36-38 minutes (one probed Y 12 for 16 blocks and gave up). The ban was written when the tunnel's lava probes could not see fluids (they read none live until f96274e, verified: 171 of the next 300 traced looks read a fluid). | In use from each run's next restart after this commit. |
| 2026-10-24 | Direct v2 sessions; scripts/codex_bridge.py; the pure-sol61-high arm | Asks that come back without an answer in a row wait before the next (direct2.no_answer_wait_s 5 s, doubling to no_answer_wait_max_s 120 s; an answer resets it). The Codex bridge server writes an empty stderr frame every 20 s while codex runs, so a client that gave up is seen and its codex killed; a hard cap of 900 s per run. The Sol-high arm's step timeout is 240 s (was 400). On the Mac, live/overnight/codex_tunnel_watch.sh checks `codex --version` from the cloud machine each minute and kills the tunnel's ssh after two misses. | Live 2026-10-24: the bridge tunnel died silently (16:25-16:52) and Mac network blips stalled codex streams. Lean control stays on v2 once its restarts are spent, so a dead bridge had the step re-asked at once (~970 times per run); a stalled codex never answered, ran on for up to 68 min after its client left, and each one cost the full 400 s timeout. 1720 Sol-high answers that day: p50 21 s, p99 85 s, two over 200 s. | In use from each run's next start (the bridge server and the watch since 17:37 EDT). |
| 2026-10-24 | The world model's inventory tracker; the pure arms | WorldModelConfig.full_read_max_unread (CommanderConfig.full_read_max_unread, passed by the live agent): a full inventory read may leave up to N armour / main / hotbar / offhand slots unread and still establish the inventory; the counts are lower bounds by those slots, which the commit names. The grid and the cursor must still be read. The pure arms set 8 (first 2; the rereads, once they named the slots, failed on 7 and 3: beds, the offhand shield and others, also after icon templates captured from x11grab screenshots, which evidently differ from the mod frames the harness reads); the default stays 0 (strict). | Every carry-restarted FULL_rsg_village attempt that day (5 attempts, ~40k agent views) had the inventory unknown in 100% of views, vs 97% known in the one fresh-from-spawn attempt: the segment declares no kit, and the full read failed on unreadable icons (an offhand shield on both pilots; on EC2 also a wooden pickaxe, furnace, door, sapling, stairs). NEXT / TREE asked for a reread each step and no inventory change counted as progress. Icon templates were also captured on EC2 (live/overnight/inv_read_check.py); this is the backstop for icons not yet captured. | In use from each run's next start. |
| 2026-10-24 | Direct prims' hazard gate (moves and fights); LESSONS_RULE | hazard_block also refuses visible fire on the path (direct.fire_ahead; the motor walk's fire_in_path / fire_points), so the fight's approach and gated moves stop before fire. LESSONS_RULE gains one sentence: in the Nether, do not fight or sprint beside fire or lava; without gold armour, block an angry piglin off or go back through the portal rather than fight it among fires. | Live i1 (Opus) in the Nether at world ~62 min, no gold on: an angry piglin, a fight at 19 HP with a stone axe (within the 14+ HP rule); the fight's box missed, the approach walked into a netherrack fire, 19 -> 7, and the burning killed it. Moves already stopped before fire (burning_ahead); the fight gate saw only lava and drops. | In use from each run's next start. |
| 2026-10-24 | The pixel actuator (park_cursor, close_screen) | park_cursor moves the cursor to screen.neutral twice (a settle between); open_inventory first moves it to the content's top-left corner, before the screen is read (the centred cursor's tooltip could keep the screen from reading as the inventory, and park_cursor needs that read: every open on i1 failed screen_not_opened). close_screen sends Esc for a screen read as CREDITS as for CHAT / UNKNOWN (and the second-Esc unpause applies to it too). | Live EC2 i1 (Opus): a reread opened the inventory and the game's cursor stayed on main slot 13 (an x11grab frame showed its Stone Pickaxe tooltip over the first main row). The panel fit fell short, the green attribute lines on the dark frame read as the credits screen, the close was refused, and every action failed not_in_game for ~7 min. Likely the client's own centring warp (an X11 motion event) landing after the park; it explains the main-row 11-17 misreads too. Not proven: the second move is cheap. | In use from each run's next start. |
| 2026-10-25 | Motor stairs up / down and pillar (rsg/motor/primitives/move.py) | They start from the cell the player stands in (_standing_cell): the feet cell, or, when the hitbox reaches into a neighbour and the feet cell has no floor, the overlapped neighbour that has one; none: motor.no_support with nothing moved (the bridge primitive already did this). | Live EC2 i1 (Opus) at a Nether fortress: crouched at x -120.2 on the rim of a thin brick pillar over the lava sea; 'stairs dy=8' north centred it in its feet cell x -121 (air), it fell 23 blocks into the lava and burned with its kit (second death of the run). | In use from each run's next start. |
| 2026-10-25 | LESSONS_RULE (FULL_rsg_* goals) | One sentence: without a weapon or food (after a respawn, say), do not roam caves at night; dig into a wall, seal it, wait for day, then go up for wood, food and a weapon by a known route. | i1 (Opus) died three times after respawning empty-handed at its bed on a cave floor (Y11): a creeper at 2 HP with no food, then zombies and skeletons at night, twice, while roaming the caves unarmed. Narrow on purpose (the user: do not overcorrect): it applies only without a weapon or food. | In use from each run's next start. |
| 2026-10-25 | The route guide (sections 3, 11 'Finding structures', 14); the lean contract's pie_scan line | Finding structures: a region's structure starts within its first 368 blocks per axis (x from R*432 to R*432+368); pie_scan's range is the render distance (~110 blocks at 8, ~175 at 12), so scans every ~100 blocks; when it lists a structure, take a directions=8 bearing, then a second from 30-40 blocks to the side (they cross at the structure), keep the heading until two readings agree; a share is relative, not a distance; check the estimate against the region box. Nether kit: 8+ logs (or 32 planks) and a crafting table for stone pickaxes from carried cobblestone; netherrack with stone / wooden pickaxes, the iron one kept for gold, obsidian and emergencies. Travel advice unchanged (the user: not needed). | i2 (Opus) 2026-10-24/25: (1) the iron pickaxe broke in a netherrack tunnel with 3 planks and 1 stick (cobblestone, a furnace, coal and iron ore on hand): back to the Overworld for wood, ~20 game min; (2) after 7 empty scans, bridging west along z -143 (the line to this region's fortress, start ~ -392 -152 from the seed; operator check only) a spawner appeared; one directions=8 reading said south and it turned south ~130 blocks short (the lava death on that leg: unlucky, not changed). The guide and the lean contract also said ~175 blocks and 'use scan E counts for the direction', contradicting the pie_scan action's own bearing / cross-bearing description. | In use from each run's next start (i2 not restarted: the user). |
| 2026-10-25 | BED_RULE (FULL_rsg_* goals) | One sentence after the bed-by-the-portal rule: if that portal is underground, leave a chest by the bed with a spare stone pickaxe, 4 sticks, a few planks and some food, and keep a way out you can walk. | Both runs' portals were cast at Y 11-12 with the bed beside them (the user's bed-at-portal rule, kept); every death then respawned the pilot underground with nothing, walled in by stone it cannot break by hand: i1 three cave deaths and a ghast after taking the portal empty-handed; i2 hours of hand-digging dirt at Y 29. | In use from each run's next start. |
| 2026-10-25 | motor blocks._refuse_entity_in_way (reason motor.entity_in_way); route guide section 8 | Live EC2 i1: a villager in front of spruce logs took every attack, so four mine_target/mine_at calls held 600 ticks each and the pilot left the trees. A break now fails at once (before the hold, and each hold tick) when F3's Targeted Entity names an entity under the crosshair. The night section says village beds can be slept in or broken and carried, and that villagers block attacks (hitting one angers the golem). |
| 2026-10-25 | Route guide section 7 (food and health) | Live EC2 i1 at 7 HP and hunger 17 spent ~40 decisions creeping across a spruce canopy away from one zombie (at night, in rain), with no food and so no regeneration. One sentence: below 18 hunger nothing heals; under 10 health with a mob near, get clear fast by day (wall in or stay out of reach at night), eat anything (village carrots, potatoes, bread), then carry on. |
| 2026-10-26 | MotorContext.holding (one tick with attack up before a hold that presses attack); sim attack_cooldown | The real cause of the live break timeouts (i1: 6 of 99 breaks dug nothing for 600 ticks; the villager in 19dd2f1 was at most one case): vanilla 1.16 keeps MinecraftClient.attackCooldown at 10000 on every tick a screen is open and clears it only on a tick with attack up. Under lockstep an inventory, crafting or chest screen can close with no tick after it, so a hold started then never digs; the failed hold's release tick is why a plain attack straight after worked. The sim models the cooldown; the study goldens shift by the one tick per hold (numbers only); bunker seed 5 now passes and leaves the known-red list. |
| 2026-10-26 | direct2_skill.tool_kind: nether-brick blocks (the fence too) are pickaxe blocks | '_fence' matched before 'brick', so mine_at / mine_target picked the axe for a fortress fence (live i2: no drop and 10x slower; that hold also timed out at 600 ticks for a reason not yet found). |
| 2026-10-26 | The travelled path survives a restart: spatial.trail_route / join_routes / thin_route / format_route; live/overnight/carry.py writes YOUR TRAVELLED PATH into the carry note; the note cap 6000 -> 12000; route guide: retrace your path going back, rods need no pickaxe | Live i2: the restart lost the 1443-sample Nether path portal -> fortress (the MAP's route back only follows the current attempt's trail, so it showed a straight line); going back the pilot headed straight for the portal over new ground and met an outcrop with no pickaxe. It had left the fortress with a sword, a shield and 500 netherrack because its pickaxes were worn out. i2's 9.6k carry note had also lost its chapter summary at the 6000 cut. |
| 2026-10-27 | direct_skill tunnel / stairs go on by hand: hand_or_pickaxe (the cheapest pickaxe, else a bare-hand slot that holds nothing that wears), and a pickaxe that breaks mid-cut is replaced by the next one or the hand (HAND_CUT_TRIES); the lean contract says so | Live i2: its last pickaxe broke in the Nether; tunnel and stairs stopped on motor.item_missing, so the pilot cut ~140 blocks of netherrack with one mine_target per block (3 decisions a cell, ~37 blocks an hour) though the hand breaks netherrack in 2 s. With no pickaxe the old cut also broke blocks with the held sword (2 wear a block). |
| 2026-10-27 | motor tunnel: a feet-light rise stops the cut only when it reaches TUNNEL_LIGHT_STOP 9 (_light_rose) | Live EC2 i1 at Y12: redstone ore lit by the digging took the feet light 0 -> 6; the tunnel stopped on 'lava', plugged itself, and the pilot found no lava and gave up its search at that level (~25 min). Lit redstone ore gives at most 8 beside it; lava within 6 blocks gives 9+, and the 2026-10-22 cases were 0 -> 15. |
| 2026-10-27 | Route guide (Nether travel: the lava-sea bridge is open to ghasts; never stand still over the lava sea or with a ghast heard, scan from cover); the lean contract's pie_scan line (~10 s still: solid ground in cover) | Live EC2 i1 died: pie_scanning on its bridge end at Y47 over the lava sea with a ghast crying behind it, it was blown off into the lava and lost its whole kit (no bed: respawned empty-handed at world spawn). The guide had called a lava-sea bridge from Y35 'flat and safe'. i1 was restored from its 05:00 checkpoint (RSGYC-2-r1, in a netherrack tunnel). |
| 2026-10-27 | motor _step_into: a step that ends with the feet just past the cell's edge on its level (within STEP_OVERSHOOT_BLOCKS 0.85 of the centre) is nudged back crouched, up to STEP_NUDGES 3 | Live tonight on both EC2 instances: ~1 stairs call in 3 failed motor.no_progress 'feet in X, wanted Y' with the feet 0.1-0.3 into the next cell (some after reaching the height asked for); the pilots took stairs for broken and worked around them. |
| 2026-10-27 | close_profiler_chart checks the debug screen is on afterwards (F3_RESTORE_TRIES presses, each read back); pie_scan's end calls it also when F3 is unread | Live EC2 i1 (restored run): after each crouched bridge the next action closed the chart left open and lost F3 (f3_unreadable), until a pie_scan brought it back; the pilot learned to pie_scan on bridge ends over the lava sea just to get F3, the exposure that had killed it an hour before. |
| 2026-10-27 | bridge: feet lifted mid-bridge are direct.bridge_knocked (not 'bridge_dropped'), checked before the placement result; a knock-up or a hurt on the bridge says UNDER FIRE ON AN OPEN BRIDGE and the way off (yaw, blocks back to where it started) | Live EC2 i1 died twice in two hours knocked off lava-sea bridges (a ghast blast, then a skeleton's arrow). After the arrow the bridge reported 'feet 42.00 -> 42.60 ... the feet went down'; the pilot stood on the 1-wide bridge to turn and raise its shield, and the next hit knocked it into the lava. Restored from its 06:24 checkpoint (RSGYC-2-r2, in a netherrack tunnel). |
| 2026-10-27 | bridge in the Nether: ghast_heard (a full capture's subtitles, entity.ghast*) refuses the bridge before any block (direct.bridge_ghast) and stops it mid-way with the UNDER FIRE message | Live EC2 i1's third death of the night (restored run RSGYC-2-r2): it bridged out over a lava canyon, a ghast cried and shot, and the blast knocked it off while it retraced; the guide line and the knock-up message had not stopped it. The run moved to a fresh village world (the overnight rule: a third lava-sea death). |
| 2026-10-27 | LeasedBody / ComposedBody / PixelActuator: sneak_pinned and park_after_open pass through; release_crouch reads sneak_pinned; a use aimed at a GUI block (GUI_BLOCKS) parks the cursor once a screen reads open | release_crouch read keymap / controller, which the leased facade handed to skills lacks: the pinned crouch was never lifted for the chart-closing F3 presses, so each close after a crouched bridge hid F3 (live i1). A furnace opened by a use left the client-centred cursor on a stone sword; its tooltip covered the panel, the screen read as the credits (158 views on EC2 i2) and every furnace click was refused: i2 could not smelt its iron. |
| 2026-10-27 | motor _step_reclearing: a staircase (down and up) or tunnel step that leaves the feet in their cell clears its cells again and steps once more, up to STEP_RECLEAR_TRIES 2 (the tunnel's single look-again folds into it) | Live tonight on both EC2 instances, after the overshoot nudge: stairs down still stopped one step short ('feet in (-296,45,-171), wanted (-296,44,-170)') about 1 call in 2, and the pilots then found that step's head and feet blocks standing and mined them by hand. The integrated server ran slower than the client (a pilot read F3 '9 tx'): a break the client finished early is kept by the server and sent back a few ticks later, after the motor's check. |
| 2026-10-27 | route_guide Ghasts: open ground is where a ghast kills; with one in view or crying stay in the tunnel; caught in the open, go back into the cover you came from (no shelter built in place under fire) | Live tonight EC2 i2 (Sol): it left its tunnel to sprint 15 blocks over a plateau with a ghast in view, was set alight, the shelter placed 2 blocks (blasts moved the player, fire filled the cells), and it died 20 -> 0 in four actions, the kit lost 320 blocks from the portal. Restored from the 10:03 checkpoint. |
| 2026-10-28 | bridge in the Nether: NETHER_BRIDGE_MAX (12) blocks out from land, counted along the bridge's own blocks across calls and turns (DirectPrims._bridge_out); past it the bridge refuses or stops (direct.bridge_too_long) and says walk back to land | live 2026-10-27/28 EC2 i1: four deaths knocked off long lava-sea bridges (ghast fireballs, an arrow), the last 23 blocks out after the ghast guard stopped it |
| 2026-10-28 | direct2 arrival pie_scan held while a ghast is heard (ghast_in_view on the view's subtitles; it stays armed and runs once none is) | live 2026-10-28 EC2 i1: restored beside a lava lake with a ghast shooting, the arrival scan stood it still 4.5 s and a fireball hit it, 20 -> 14 |
| 2026-10-28 | route_guide blaze rods: blazes also spawn on a fortress's own floors, so a spawner that cannot be found is no dead end (a cell beside a walkway where blazes are heard, a window, fight what comes); parallel pie bearings mean a far spawner | live 2026-10-28 EC2 i2: six hours around a fortress, one blaze killed, no rod |
| 2026-10-29 | direct2 arrival pie_scan: direct2.auto_pie_scan_at_start (False for a CONTINUE start, set by the operator's next_run.sh when RSG_CONTINUE_NOTE is set: only real arrivals scan); held also while an enderman is heard (SCAN_HOLD_SOUNDS) | live 2026-10-28/29 EC2 i1: two restarts already in the Nether ran the start scan in the open: a ghast hit 20 -> 14, then the scan's level views met an enderman's eyes and it killed the player |
| 2026-10-29 | input watchdog vs lockstep: MotorContext.wait re-asserts held keys (Body/LeasedBody/PixelActuator.refresh_held -> InputController.refresh_held, no input events) | live 2026-10-29: the 10 s wall-clock max_hold watchdog let go of a held attack ~140 lockstep ticks in; hand breaks of stone and cobblestone never ended (repro: attack ticks=300 on cobblestone via bench_action_mix failed; raw input broke it at 210); a player sealed in its own shelter burned itself to death |
| 2026-10-29 | retrace_base: a retrace started where the last one ended walks back along the trail from before that chain, not back along its own points; in_lava_now: an escape decided while hurt from a lava cell (overlay, or burning with lava in the feet cell) is not refused for lava ahead and does not back out the way it came | live 2026-10-29 EC2 i1: a second retrace walked back down into a lava flow its stairs had opened; the escape move up was refused LAVA AHEAD for its own cell |
| 2026-10-29 | goal texts (FULL_rsg_village, FULL_rsg_nether_gold, the continue pearls+rods leg): the boat trap takes a CALM enderman (view low, boat a block from its feet), never 'look at its head so it comes'; mining gold ore or opening a chest angers piglins that see it, gold boots or not | live 2026-10-29: i1 provoked endermen twice as the goal text said and died twice; i2 mined gold beside a bastion in gold boots (the text said boots prevent the anger) and piglins killed it |
| 2026-10-29 | a standing move backwards, sideways or diagonally is looked along the way its keys go (the probe turns the camera to that heading, then back to the facing before the keys go down) and stops at a drop, gap or lava like a forward move; the pilot's move text no longer says such moves are unchecked | live 2026-10-29 EC2 i2: the forward look refused a ledge, the pilot backed off it with keys=back ("backward moves aren't checked") and fell from y 110 into the lava sea with 2 rods and a pearl |
| 2026-10-30 | look-ahead: twisting vines (COLUMN_PLANTS) are not ground; a look that meets them verifies the path only up to them, and the walk stops with VINES AHEAD (break them or go around); roots, sprouts and fungi still count as ground | live 2026-10-29 EC2 i2: a forward walk read twisting vines over a gap as floor (the ground-plant rule took the block under them for ground) and fell 7 blocks, 19 -> 15; a ghast's third fireball then killed it at 3 |
| 2026-10-30 | a standing move's first look-ahead looks straight down first (PROBE_UNDER_PITCH, _under_feet): nothing within PROBE_DROP under the middle refuses the move (DROP UNDER YOU: crouch and step back); not on an escape decided while hurt. mine_target / mine_at refuse the block under the player's middle (own_floor, direct.own_floor: dig stairs). on_water counts water only down to PROBE_DROP below the feet | live 2026-10-30 EC2 i2: it mined the block it stood on atop a column (12-block fall, 19 -> 11), then crept crouched to a bridge edge, stood up, walked diagonally, slid into an unchecked air cell and fell 27 blocks, dead; a sim walk read water 10 blocks below a cliff as path |

When a goal change makes sense: a failure that recurs across runs and comes from the pilot's priorities, not from a tool. Examples: the same risky choice, a missing standing habit, or a missing strategy. A failure that comes from a tool is fixed in code with a test; the goal text does not compensate for a broken tool.
