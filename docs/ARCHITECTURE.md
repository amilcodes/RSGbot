# rsg-agent architecture

rsg-agent is an AI system that plays Minecraft: Java Edition 1.16.1 Random Seed Glitchless (Any%) through the real game client. It sees only rendered pixels (and optionally game audio) and acts only through keyboard and mouse. It plays a random, unseen, unfiltered seed with no resets, on Easy, under a published AI ruleset.

This document is the design contract. The code contract is `rsg/core` (frozen, one owner). `docs/MODULES.md` splits the implementation into modules with disjoint file ownership. `docs/ENABLING.md` lists every external dependency the user must enable.

Sources (read both in full before changing anything here):

* **Design report**: `reports/Minecraft RSG AI agent design.md`. It covers the layered stack, cadences, the training plan, the realtime / sub-10 problem and the staged build plan.
* **Safe-completion report**: `reports/Minecraft safe completion strategies.md`. It covers the pause regime, the safe playbook with exact numbers, where knowledge lives, the 21 validation facts and the six builds.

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

## 5. The layer stack

| Layer | Module(s) | Cadence / latency | Reads | Writes | Evidence status |
|---|---|---|---|---|---|
| 0 Client shell | `body_pixel` (`rsg.shell`) | every frame; capture 5-15 ms; injection a few ms (measure) | game window | frames; key/button/mouse events | capture measured; injection unmeasured |
| 1 Perception | `perception_overlay`, `perception_hud_gui`, `perception_detector` | 20 Hz; ~10-15 ms | frames | typed `Reading`s with confidence and provenance | unbuilt; no full-game agent reads F3 from pixels |
| 1b World model | `worldmodel` | per perception tick | Observation, ledgers | immutable `WorldView`; ledger commits | n/a |
| 2a Motor primitives (Track A) | `motor` | per primitive; move-pause-check | WorldView, frames | verified primitive results | to be proven by the B3 set-piece scenarios |
| 2b Learned policy (Track B) | `motor` (runtime), `training` | 20 Hz; 30-40 ms inference; <100 ms e2e, alarm >200 ms; 1-2-tick chunks | frames, skill call | key states, mouse deltas | none past diamonds in public |
| 2c Reflexes / watchdog | `motor` (reflex skills), `supervisor` (alarm table) | frame rate | HUD, subtitles, hazards | pause (pause tier) or reflex (realtime) | n/a |
| 3 Tactic arbiter (optional) | `arbiter` | 2-10 Hz; <250 ms | WorldView digest, gated OptionSet, directive | one `SkillCall` | Jev-style value over a coded scheduler unproven; coded scheduler default; ablation built in |
| 4 Strategist | `strategist` | events + every 10-30 s; 3-5 s/call; never blocking | ~5K-token context | `Directive` | demonstrated with game-state tools |
| 5 Supervisor | `supervisor` | 1 Hz (alarms at frame rate) | ledgers, clock, WorldView | re-plans, fallbacks, invariant actions, milestones | unbuilt; motivated by the Vals stall |
| Offline loop | `knowledge` (review CLI), `training`, `eval`, `validation` | between runs | logs, recordings | lessons (confirmed/promoted), new skills, retrained models, validated facts | both dragon-kill harnesses improved this way |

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

Every chord and widget click goes through `InputPolicy`. In ruleset runs it denies chat and command keys, F3+C (unless declared), game-mode switches, F3+P, hide-HUD, perspective and fullscreen toggles, resource reloads, Save and Quit, Open to LAN, and difficulty controls. Unknown widgets on menu screens are refused. The pause chords Esc and F3+Esc go only through the PauseController. PixelBody checks window focus before every event batch, releases all keys on any exception or watchdog trip, and provides an operator kill switch at OPERATOR priority.

## 18. Reviewer suggestions not adopted (and why)

* *"GUI primitives are allowed while paused."* Rejected. Inventory and container screens do not pause a 1.16.1 single-player world (opening one replaces the pause screen), and clicks on the pause menu are where Save and Quit lives. While paused only capture, release and resume are legal.
* *"Pass bar: 90% within a 60-min IGT cap, median 20-40 min" for the consistency campaign.* Replaced for the pause tier by the playbook's 45-90 minute budget with a declared 90-minute cap (the safe report is authoritative there). The 60-minute bar stands for the realtime tier.
* *"Refuse to start a pause-tier run unless fact V20 is validated."* Adapted. The run refuses to start unless the *chosen* pause variant passes the startup self-test. The Esc menu is always available, and its world freeze is cited (Game Menu), so F3+Esc is used only once V20 is validated.
* *Context order exactly "protocol, phase card, digest, options, lessons".* Adapted to stability order (lessons before the digest) for prefix caching. All listed sections are still present and bounded.
