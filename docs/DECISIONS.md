# Decisions

One entry per non-trivial decision: context, options, choice, evidence, how it will be judged. Newest at the bottom; each track appends its own entries.

## Index and status (architecture steward, 2026-10-07 07:45)

The entries below are the audit record and are not rewritten. This index groups them by what they decided and gives each one's status at the end of the night, so a reviewer can judge the program without reading them in order. "Pending A/B" means built, OFF by default, with an adoption test that has not been run at n >= 3. The as-built map is docs/ARCHITECTURE.md section 0; open debt is ranked in docs/DEBT.md.

**Architecture choices (flagged, OFF by default)**

| Entry | Decision | Flag | Status |
|---|---|---|---|
| 01:45 [direct], 02:30 [direct] | Hybrid per-step policy as a mode of the Commander, not a new system; review fixes before live | `--arbiter direct` | Ran live (D1, D2, F2). A/B undecided at n = 1 (05:00, 07:15). Equal-standing candidate |
| 01:40 [memory] | Compact MAP block + loop detector tuned on 135 saved attempts | `commander.spatial_memory` | Pending A/B (never run live) |
| 02:15 [memory] | Coded long-horizon search `search.target` | `commander.search_policy` (+ spatial) | Pending A/B (toy-world bench only) |
| 02:00 [sentinel], 02:50 [sentinel] | Danger sentinel: release, coded first aid, freeze, one line; 7 review defects fixed | env `RSG_SENTINEL=1` | Ran as a flagged arm in P6, F1, F2 (positive proxy: no `find_lava` preemptions). Adoption A/B pending (S1 first, n >= 3) |
| 02:00 [advantages] x3 | Precise eye (exact yaw + sub-pixel eye); clean-room boundary and F3+C policy; ballistics v2; pie-ray built, not wired | `precise_eye`, `precise_f3c`, `ballistics_v2` | Pending. No live switch yet (DEBT P2-1); needs a lattice-sensitivity profile (P3-1) |
| 02:50 [detector] | Compact plain-torch hazard detector + practice-label collector | `models.detector_*` | Not trained on real frames (memory gate) |

**Fixes from observed live failures (ON; each with a failing-then-passing test)**

| Entry | Fix | Judged by | Result so far |
|---|---|---|---|
| 02:20 [live] | Aim accepts the F3-targeted block; spawn survey fails fast; place a held table | zero craft aim failures | Symptom fix; the cause was found at 03:10 |
| 02:30 [live] | Count-mode no-progress guard accepts any item collected | mine_down not cut while digging dirt | Not separately confirmed (N5 failed on the aim stall) |
| 03:10 [live] | `look_to` re-reads a stale facing after a turn (root cause of the steep-pitch stall); landing-frame damage is a fall, not a mob | `aim_not_converged` ~0 | I2: 0 aim stalls across ~10 stone segments |
| 03:26 [live] | S1b goal text names the Y 40-50 iron band | Opus's mine_down targets | n/a |
| 04:05 [live] | Direct parser: a single required argument may be bare | `is not key=value` repairs -> 0 | Repairs remained, now mostly "at most 3 actions" (DEBT 04:25) |
| 04:25 [live] | `read_full_inventory` closes its screen when cancelled | no screen left open | Other GUI primitives unaudited (DEBT P1-5) |
| 05:05 [live] | Clear portal residue at a reused S2 site | first plan is find/cast | Applied from P2 (1 portal block, 14 obsidian cleared) |
| 05:18, 05:43 [live] | Lava measured to its F3-verified surface; 1-block cell margin | no lava alarm > 4 b from the pool | P4-P6 approached the pool for the first time; still 0/5 |
| 06:34 [live] | Stone variants and early pickups added to the icon vocabulary | no craft `screen_unreadable` | Held in F2; a worn tool exposed the general defect (DEBT P0-1) |

**Experiment management**

| Entry | Decision |
|---|---|
| 05:00 [live] | A/B checkpoint: no winner (0 passes everywhere, n = 1); Commander stays the experiment default; Direct gets equal standing |
| 05:43 [live] | Run P6 with the sentinel as a recorded flagged arm, not an adoption |
| 05:55 [live] | Stop S2 at 0/5 rather than start an attempt that cannot finish cleanly |
| 06:02 [live] | New segment `FULL_to_nether` + `--wall-budget` for from-spawn attempts |
| 07:15 [live] | No architecture change from F1/F2; fix the unknown-slot defect before more from-spawn attempts |
| 07:45 [steward] | End-of-night coherence review (below); the full suite is red (DEBT P0-2) |

### Index continued: entries after 07:45 (added 2026-10-08 [cleanup])

Same grouping. "Pending A/B" = built, OFF by default, adoption test not run live at n >= 3 (DEBT A-1).

**Architecture choices (flagged, OFF by default unless marked)**

| Entry | Decision | Flag | Status |
|---|---|---|---|
| 09:45, 10:10, 10:30 [progression], [review] | Progression context in the shared packet (NEXT block, ladder, auto-landmarks) | `commander.progression_context` | Pending A/B (replay: sensible tactics 46% -> 85%) |
| 10:45, 11:25, 11:55, 12:10 [tree] | Objective tree: code owns the tree, the model steers it with checked ops | `commander.objective_tree` | Pending A/B (replay ties NEXT); 2026-10-08 01:00 [cleanup]: built on the run's goal graph |
| 17:00, 17:40, 19:00, 19:20 [direct2], [direct2-replay] | Direct v2: one persistent conversation per attempt; the intended central controller | `--arbiter direct2` | Pending A/B; default once adopted (CLEANUP_PLAN D-7) |
| 19:40, 21:50, 22:30, 22:35 [advisory], [advisory-replay], [advisory-replay-opus], [advisory-review] | Advisory control: guards / reflexes / critics report to the model; class C interlocks and class D infrastructure still act | `commander.control: advisory` (+ `advisory.interlocks`) | Pending A/B (offline replay: advice >= overrides, false-lava paralysis gone) |
| 14:40 [models] -> 22:35 [models] | Top-level model: Fable 5.1 (14:40-22:35), then Opus 5.5 again (user request) | `commander.escalation`, `direct2.model` | **In force: Opus 5.5** |
| 09:30 [video] | Every live attempt records `video.mp4`; raw frames pruned after 3 days | `live.video` | **ON** |
| 2026-10-08 00:50 [cleanup] | Live CLIs default to `--arbiter commander`; `llm` is a named comparison arm | `--arbiter` | **In force** |

**Fixes and tools (ON; each with a failing-then-passing test)**

| Entry | Fix |
|---|---|
| 10:05 [suite] | Root causes of the red suite (portal step-off, threat sweep clocks, overlays are validated facts, boundaries) |
| 11:40 [slots] | One unreadable slot never blocks crafting; worn tools and early pickups read; icon bench |
| 14:00 [bugs] | Seven root-cause fixes from the night (eat with no food, F3 on snow, staircase on water, bare-hit threat response, survey skip ...) |
| 14:41 [tools] | The live toolbox moves into the package; live output defaults to `../live` |
| 16:20 [ab] | Frame size must match the profile; blocked partials count toward the loop; budget parity |
| 16:30, 16:45 [instances] | Second practice instance, lean profile, parallel A/B runner; memory guard waives swap headroom when the disk can grow swap |
| 17:25 [anchors] | Fresh-spawn segments start at audited spawn anchors with a per-attempt site restore |
| 18:15, 18:45 [motor-fixes] | Leaf-blocked trees, instant sweeps, 3-5 block drops, harmless falls, lava false alarms (F3 block light) |
| 19:25 [restart] | Motor restart smoke as a package tool (`python -m rsg.live.motor_smoke`) |
| 21:47 [cleanup] | Nether enderman hunt without an axe ends FAILED `survival.no_weapon` (was a ValueError) |
| 2026-10-08 01:25 [cleanup] | The lava gates apply the F3 block-light refutation the alarm / sentinel / walker apply |

**Experiment management**

| Entry | Decision |
|---|---|
| 16:20 [ab] | Day-1 S1 A/B: shared low-level fixes and budget parity before counted pairs |
| 16:30 [instances] | A/B arms run concurrently, one per instance, swapping instances every round (`rsg segment ab`) |

## 2026-10-07 01:40 [memory] Spatial memory: compact MAP block + loop detector tuned on saved attempts (flag stays OFF)

**Context.** `commander.spatial_memory` (rsg/worldmodel/spatial.py, rsg/commander/spatial_hook.py; default False) was built before the 01:05 direction in requests.md: the map lives in code, the per-decision MAP section must be <= ~120 tokens, the ASCII map only on a loop / stall flag or an explicit request, and long-horizon search must be a coded policy that needs chunk / sector coverage APIs. The old block was ~350 tokens on every packet (measured on the test fixture `busy_memory`) and carried the 21x21 ASCII map (~880 tokens) at every start, phase change, death and respawn. The loop detector had never been checked against real attempts.

**Options.** (a) Keep the long block and trim words; (b) compact block always + detail/ASCII on demand; (c) no MAP block, the map only feeds code (skills, validator). For tuning: (i) keep the hand-set thresholds; (ii) tune them on saved attempts with oracle labels.

**Choice.** (b) + (ii).
- `SpatialMemory.compact_lines()` / `map_text()`: 2-4 lines - position + explored extent by 8 sectors from the dimension's first point; the 2 best frontier bearings + up to 2 unsafe ones; the nearest 3 phase-relevant resources / landmarks (`PHASE_RELEVANT`, one per family; a portal in the other dimension appears as its /8-mapped point); a one-line LOOP flag while a warning is <= 120 s old. `map_text(ascii_map=True)` appends the old long view (`detail_lines`: 16-sector extents, dead ends, all nearest kinds, routes back, portal links) and a 15x15 ASCII map (was 21x21) whose legend lists only the symbols on it.
- `SpatialHook.wants_ascii()`: detail + ASCII only for `loop_detected`, `no_progress_global`, `map_request` / `look_at_map` triggers, supervisor `stall_detected` / `loop_detected` interrupts, or a one-shot `SpatialHook.request_map()`. No longer at start / phase change / death / respawn.
- Loop detector: `stuck_after_s` 90 -> 60, `stuck_min_path_blocks` 30 -> 16; new `loop_min_since_progress_s` = 30 (no "oscillating" while progress is recent: harvesting a tree cluster moves back and forth too); `window()` now starts with the last trail sample before the window (standing still adds no samples, so windows looked shorter than they were).
- Coverage APIs for the follow-up coded search policy: `seen_cells`, `chunk_coverage(chunk_blocks=16 | 432 Nether regions | 512)`, `covered_chunks`, `sector_coverage(radius)`, `sector_extent(sectors=8|16)`.
- New offline tool `python -m rsg.worldmodel.spatial_replay DIR...` (reuses `rsg.commander.replay.view_of`; the memory sees agent_view rows, skill outcomes and agent-side progress only; oracle.jsonl only labels and judges).

**Evidence.** Replay of 135 saved attempts (segments, bench/trials, cmdr_tour, night, tour; 3.13 IGT hours). Labels from the oracle: a "confined stall" is >= 60 s with no true inventory gain while the player kept moving (>= 20 blocks and >= 3 blocks in >= 40% of 30 s bins) inside a 16-block radius; a warning within 20 s of a true gain / milestone, or whose true radius is > 2x its own, is a false alarm. Reports: /private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/spatial_replay/final_precode.json (the code before this change), final_tuned.json (now).
- Before: recall 2/4 confined stalls, 0 false alarms, 3 warnings; compact MAP up to 220 tokens on these traces (351 on the fixture).
- After: recall 3/4, 1 false alarm (0.32 per IGT hour: a stuck flag 7 s before the agent finally got its first log in 20261006-075707), 3 "other" warnings (all in a slow no-progress stall the supervisor also flagged); MAP <= 73 tokens on these traces, 91 on the fixture (<= 120 asserted in tests), detail + ASCII 673 (was 879).
- Missed: 20261006-081720 (34 blocks in 355 s: mostly standing; the supervisor's 120 s stall detector covers it). 47 of the 54 no-progress episodes are "stationary" (perception / skill stalls: standing still), which are the supervisor's job, not the map's; 3 are "roaming" (exploring widely, not a loop). Spatial loops are rare in the corpus, so recall rests on 4 labelled episodes: small-sample evidence.
- Position drift (agent F3 vs oracle within 0.3 s, 20,443 samples): median 0.0, p95 0.43, p99 0.86 blocks; 20 samples > 3 blocks; agent path / true path 0.999. No outlier filter added (no evidence it is needed).

**How it will be judged.** The flag stays OFF. Marker /private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/live/markers/spatial_ready says how to turn it on for an A/B on the stage scoreboard (same segment/variants, flag on vs off): adopt only if loop replans precede recoveries (progress within 60 s of a `loop_detected` replan) more often than not, MAP-on attempts are not slower to the exit gate, and the packet tokens per call rise by <= ~120. Re-run the replay tool on new attempts (`--json`) to re-check recall / false alarms as live data grows.

## 2026-10-07 01:45 [direct] Hybrid per-step policy as a mode of the Commander (`--arbiter direct`; OFF by default)

**Context.** User direction (01:20): build the direct agent, because that style did best for Astra in Vals AI's Minecraft run. Make it a hybrid: mostly an LLM, harnessed by our memory, skills and code routes, inside one clean architecture. What is public about Astra, from press coverage of Vals' livestream (for example beebom.com, "GPT-6 Astra Spent Hours Farming Potatoes"):
- the run lasted 141 hours from pixels;
- it built a blaze farm, got 6 blaze rods and 3 pearls, and found a warped forest, which was reported as the furthest any AI had gone;
- it lost everything when a creeper blew up its chest and bed;
- it never crafted an eye of ender (docs/COMMANDER.md 18).

Those sources do not describe the harness. "Direct worked best" is the user's reading, not something we measured. Our own evidence is mixed:
- the per-skill Claude picker agreed with the coded scheduler on 22 of 25 picks (COMMANDER.md R1), so per-decision skill picking adds little when skills work;
- the failures are execution and recovery. Walking succeeds about 60% of the time, and S1 runs looped on `staircase_down` with no pickaxe and on `gather` with no source;
- the live Commander S1 runs at 00:51-01:18 got logs and a wooden pickaxe in about 260 s IGT, but replanned 12 times on alarms and stalls and had no fine-grained way out when a skill failed.

**Options.**
(a) A separate direct agent: pixels to keys every step, its own loop, memory and prompts.
(b) A mode of the Commander. The per-step decision returns primitives or existing skills as actions, and every part of the Commander is reused.
(c) Keep the Commander only.

**Choice.** (b).
- `granularity: step` in `CommanderConfig`. `DirectPlanner(CommanderPlanner)` overrides only `process_due`, `want` and `on_outcome`.
- New files: `direct_actions.py` (vocabulary, parser, schema, prompt), `direct_skill.py` (the `direct.prims` skill and its hard gates), `direct_replay.py` (offline eval).
- `CommanderArbiter`, the packet, memory, caller, meter, providers, logging and compiler are unchanged.
- Changes outside the package are one line each: `--arbiter direct` in rsg/live/__main__.py, and `in ("commander", "direct")` in rsg/live/agent.py and rsg/live/director.py.

Reasons:
- (a) would duplicate packet, memory, providers, meter, logging and safety, against the program rules.
- (b) keeps the skills that already work (gather, craft_kit, portal skills, survival) as single actions. Only the moment-to-moment control moves to the model, with exact primitives for the moments when skills fail (aim at a trunk, mine the targeted log, step out of water).
- Opus is used at the start, on death or damage, on a dimension change, when stuck for 8 decisions, every 15 decisions to reflect, and to sign off risky skill actions. That spends Opus where judgment changes outcomes. The user asked not to ration Claude usage.

Hard gates sit only where they cannot be wrong:
- visible, located lava or a known drop deeper than 3 blocks in a move corridor;
- release of all keys on any health loss;
- no dropping of irreplaceables.

Unknown columns never block, because blocking on them made walk_to sneak.

**Evidence** (offline, docs/DIRECT.md):
- 20 tests: parser, gates, a SimBody end-to-end run with scripted answers through the real executive and arbiter, the Opus triggers, the risky sign-off, repair, provider-error fallback, and the offline live director with `--arbiter direct` and a frame in every request.
- 15 real calls on 12 saved S1, T1 and W1 frames: 15 of 15 schema-valid, 15 of 15 compiled.
- Sonnet p50 latency 3.4 s (3.0-6.4 s), about $0.018 shadow per call. Opus 5.0-8.9 s.
- After two simulated `gather -> no_source` failures, Sonnet switched to sensible primitives: `look_at cell:g3` plus `move` toward a trunk that is visible at g2-g3, and `mine_target` on a spruce log at reach.
- Not yet run live.

**How it will be judged.**
- Setup: a stage-scoreboard A/B on S1_wood_to_stone with the same variants (1, 2, 3; not v0, where portal-scenario lava sits beside the spawn), TRAINING, background. Arms: `--arbiter direct` against `--arbiter commander` and `coded`. Run at least 3 attempts per arm per variant while the live driver can spare the game; S2 once a `portal.enter` skill exists.
- Metrics: exit-gate pass rate, furthest milestone, IGT to gate, deaths, wall time per attempt (decision latency x decisions), calls by model, hard-gate refusals, and `ACT` results by kind.
- Adopt as the default arm only if direct is at least as good as the Commander on pass rate and furthest milestone, with no more deaths. Otherwise keep it as a slot-in for the failure-recovery moments (for example, the Commander delegating a stuck step to N direct decisions).
- `opus_every_steps`, `stuck_steps` and `image_width` are tuned on dev variants only.

## 2026-10-07 02:00 [advantages] Precise stronghold location: count-exact yaw + sub-pixel eye + two throws 30 blocks apart (flag `precise_eye`, OFF)

**Context.** Locating the stronghold is the longest stretch after the Nether. Today the playbook throws one eye, walks about 300 blocks across the bearing, throws a second, then throws a third within about 150 blocks of the estimate. Each throw's yaw is the F3 facing after the crosshair is centred on the eye sprite. That yaw is rounded to 0.1 degree, and the solver uses sigma 0.3. The rules study (MCSR v7) allows the following for a human, and so in our AI ruleset: F3 text, F3+C, any sensitivity set before launch, FOV 30 and pausing.

**Options.**
(a) Keep the F3-aligned path and only tune the solver sigma.
(b) Use F3+C on every throw. It is exact, but it needs the `f3c_clipboard` declaration and touches the user's clipboard.
(c) A boat eye, as Ninjabrain users do. It needs a boat on every throw.
(d) Keep the yaw exact from mouse counts (lattice sensitivity), anchored by F3 text alone, and read the eye's bearing from the sprite with sub-pixel precision. F3+C is an optional anchor.

**Choice.** (d). It is built as new modules behind existing interfaces:
- `rsg/calculators/{yaw_ledger,eye_subpixel,precise_eye}.py` (pure, tested);
- `rsg/skills/endgame/precise_eye.py` (async);
- three small flag-guarded hooks:
  - `eyes.measure_throw` replaces the yaw only when the precise measurement succeeds, and keeps the F3 alignment as a logged cross-check;
  - `triangulate.make_solver` uses the floor `precise_min_sigma_deg` only when the flag is on;
  - `run_triangulation` uses a 30-block sidestep only when every aligned throw has sigma at or below `precise_max_sigma_deg`.

Nothing is duplicated: the solver is the existing `BayesianSolver`, the camera model is perception's `CameraModel`, and the sprite mask uses the perception colour book. The boat eye (c) is not built because (d) gives the same exact yaw without a boat.

**Evidence.**
- The 1.16.1 code read for the mouse step, the float yaw, `DebugHud %.1f` and `FlyingItemEntityRenderer` all match the model.
- The dev machine's calibrated gain at sensitivity 0.5 is 6.6666666651 counts per degree with residual 4.5e-6 degree, so 1 count = 1 game unit.
- Float32 random walk: 200,000 batched turns stay on the 1/64 grid to 1.2e-7.
- Ledger: 1000 random cold starts are exact in 3 reads (19%) or 4 reads (81%).
- Registration on synthetic frames (real jar template): bearing error mean 0.0001, sd 0.0019 degree, z-score RMS 1.12.
- Monte Carlo through the real solver (200 layouts per row; table in docs/BOT_ADVANTAGES.md):
  - from 1000 blocks, two precise throws 30 blocks apart pick the right chunk in 100% of runs (99% with 5% ledger slips);
  - the current path manages 82.5% after a 300-block walk, and is never confident there.
- Side finding: the current F3 alignment centres on the visible sprite, which sits half a texel right of the entity. That is a systematic bias of +0.075 to +0.22 degree.

**How it will be judged.** On the live S5a A/B (markers/advantages_ready, V-A1 to V-A5):
- adopt only if the exit gate is reached at least as often, with lower median IGT;
- there must be no confident-and-wrong estimate;
- the per-throw z-score RMS must be in [0.6, 1.8].

V-A3 decides the sign of the half-texel offset. If it is wrong, the template's `mirrored` flag flips, with an entry here.

## 2026-10-07 02:00 [advantages] Clean-room boundary for the eye corrections; F3+C reader policy

**Context.** The rules study read Ninjabrain Bot's source, which is GPL: its boat-angle check and an eye "packet rounding" correction. docs/LICENSING.md requires clean-room work for NB.

**Choice.**
- No formula or constant from NB source is used.
- The client's 1/4096-block entity-position grid enters only as an error-budget term (`render_quantum`), derived from the game's own encoding.
- Any systematic eye bias is left to the live calibration in V-A3/V-A4.

F3+C (`rsg/skills/endgame/f3c_reader.py`, flag `precise_f3c`, OFF) is a tap only:
- the reader refuses to start if the body's tap exceeds 0.25 s; the client's debug crash needs 10 s held;
- any chord call longer than that releases all keys and disables the reader;
- the whole pasteboard, every item and type, is saved and restored, and a pasteboard that cannot be saved faithfully disables the reader;
- an optional `user_active` callable suspends it;
- the ruleset input policy still decides: a denial disables the reader and is never raised into the skill.

**How it will be judged.**
- V-A1: F3+C agrees with the ledger to 0.01.
- `pbpaste` content is unchanged across a run.

## 2026-10-07 02:00 [advantages] Bow ballistics v2 for crystals (flag `ballistics_v2`, OFF); pie-ray built but not wired

**Context.** `crystals.solve_shot` already integrates the arrow per tick. Its gaps:
- it aims at the detection's elevation, without snapping to the known spike heights;
- it ignores the arrow spread (0.0075 per component, about 0.43 degree);
- it has no P(hit) to plan stations by.

Separately, the Nether search's pie-ray uses the tick path and a cardinal step across a chunk border. That gives a direction, not a position.

**Choice.**
- `rsg/calculators/ballistics.py`: the 1.16.1 arrow, with the crystal box grown by 0.3, a P(hit)-maximising pitch and the spike-height snap. It is wired through a single guarded call in `solve_shot` (`_solve_shot_v2`), which falls back to the old path when out of range.
- `rsg/calculators/pie_ray.py` and `rsg/skills/endgame/pie_ray.py`: the render path `gameRenderer > level > blockentities`. Frustum-edge bisection at two stations gives the 16-block section. It is deliberately not wired into a search skill until V-C calibrates the threshold and checks cave culling. The async scan lives in `skills/endgame` because that is this track's ownership; a Nether caller imports it.

**Evidence.** On the P(hit) tables in docs/BOT_ADVANTAGES.md:
- snapping the height and matching the pillar lifts P(hit) by up to 0.44 (setup C to B);
- the exact look adds 1-2 points.

The pie-ray unit test recovers the true section, uniquely, from two stations.

**How it will be judged.**
- Ballistics: V-B1 checks predicted against observed hit rate. The V-B2 A/B adopts only if arrows per crystal drop and nothing else gets worse.
- Pie-ray: V-C must find the right section in at least 4 of 5 station pairs before any skill calls it.

## 2026-10-07 02:00 [sentinel] Danger sentinel: release -> coded first aid -> freeze -> one-line note (flag `RSG_SENTINEL=1`, OFF by default)

**Context: audit of the current danger handling.**

What exists:
- **Triggers.** `AlarmWatchdog` (rsg/supervisor/alarms.py, `alarms.yaml`) is evaluated on every WorldView by the decision step and by the executive's monitor (50 ms poll while a call runs). It covers subtitle keys (22 hostile lines, creeper, blaze/ghast shots, enderman), HUD deltas (health drop of 4 in 1 s, a hit of 2+, low health, low air, fire/lava overlay), F3 motion (`falling`: 4 blocks of descent), classical lava pixels (the HAZARDS channel within the risk-policy lava margin), and detections (`seen_*`, dragon breath). Each alarm has a per-alarm refire window (3 s).
- **Reflexes.** There are 8 reflex skills (rsg/motor/reflexes): lava ledge guard, extinguish, water-bucket save, break line of sight, creeper evade, retreat and eat, breath avoidance, enderman. There is also the threat response with its decision table (rsg/skills/survival).

What happens on an alarm:
- **Realtime tier.** The reflex runs at once under a REFLEX lease.
- **Pause tier (every live run so far).** The world pauses, the running call is cancelled, the reflex is only *offered* as an advisory, and the planner replans with the world frozen. The water clutch is denylisted, so **a fall gets no first aid at all**.

Measured or logged costs:
- Perception is p50 185 ms per full read (fast path about 10 ms; 300-900 ms under load: requests.md 14:58 and S1).
- The sentinel update itself costs p50 0.03 ms, p99 0.05 ms, max 0.23 ms over 3,000 busy synthetic frames (watchdog check: p50 0.05, p99 0.10 ms). Reaction latency is therefore bounded by the capture cadence, not by evaluation.
- In the pause tier every alarm becomes a planner call: 15-24 s wall per Opus think, and 4 alarm thinks in 120 s for one low-air episode (requests 12). Commander S1: 12 of 12 programs were Opus replans after alarms or failures.
- `reflex.lava_ledge_guard` looped (`reflex.no_threat` 3x, then LOOP) and preempted `portal.find_lava` next to the pool it was meant to use (tour finding 7).

**Options.**
(a) Keep the watchdog and add more alarm rows.
(b) A second, independent danger loop with its own perception and reflexes.
(c) A sentinel inside the existing framework. It consumes the watchdog's hits (no second subtitle matcher), adds the triggers the watchdog lacks, and changes only the *response* for the dangers it owns. It reuses the reflex skills, the REFLEX lease, the executive's alarm pause and the supervisor's re-plan reason.

**Choice.** (c). New package `rsg/supervisor/sentinel/`:
- `config.py`, `signals.py`, `sentinel.py` (the pure per-frame core), `table.py` (the reflex table), `hook.py` (async response), `events.py`, `testing.py`.
- Shared files: three additive hooks in `rsg/supervisor/executive.py` (build when enabled, intercept in `_alarms`, `settle()` at the top of `step`), and one field in `SupervisorConfig` (`sentinel`, default from env, OFF). The flag uses a single underscore because `Settings.load` rejects unknown `RSG__*` keys.

Owned threats and their first aid (existing skills only):

| Threat | First aid |
|---|---|
| fall (F3 onset: drop >= 3.5 at >= 0.45 b/tick, or >= 0.7 b/tick alone) | `reflex.water_bucket_save`, if not in the Nether and a bucket is held |
| in lava | `lava_ledge_guard`, then `extinguish` |
| lava under the feet (hitbox column, F3 fluid or hazard position) | `lava_ledge_guard` |
| lava ahead (<= risk margin, hysteresis to margin + 1.5) | `lava_ledge_guard` |
| fire | `extinguish` |
| ghast/blaze shot or a fireball within 16 | `break_line_of_sight` |
| piglin / zombified piglin / hoglin / zoglin aggro | `survival.threat_response` with `forbid_fight=True`, else retreat |
| low health (< retreat_health_hp, clears at +4) | `survival.seal_and_eat`, else retreat |

Need-for-thought triggers get no first aid (release, freeze, `THINK` note): an unknown screen during a call, a structure entered (fortress, bastion and stronghold blocks on the F3 targeted block, not when the phase or the running skill is already about it), and a key item family vanishing from a fully read hotbar during a call that is not expected to use it.

Rules:
- **Debounce.** Each threat needs a number of confirming frames (falls, fireballs and aggro need 1; lava and fire need 2). An episode answers once. A first aid that failed may re-fire once after 10 s. A threat re-arms 8 s after it clears, or 30 s after a "no threat" first aid. A lava pool already reported is not reported again within 6 blocks for 60 s. Lava ahead is ignored while `portal.*`, `*lava*`, `*bucket*` or `*obsidian*` skills run. At most 3 freezes and notes per 30 s IGT; over that limit, first aid still runs.
- **Safety.** No row names a skill that attacks. In the Nether, threat-response calls always get `forbid_fight`. No retreat-based first aid runs while lava is within 4 blocks. The lava first aid retreats away from the lava cells, checking headings first.
- **Ordering.** A REFLEX lease releases the keys at once. Under RunnerExecutive the response queues on `cycle_gate` at trigger time (FIFO), so no decision or think pause can start before the freeze and the note. A plain Executive waits in `settle()`. A more severe danger during a first aid cancels it and goes first. Lava then fire are chained in one response, with one freeze and one note.
- **Note.** One line of at most 118 characters, so it survives the Commander's 120-character trigger text, most severe threat first. It is posted as the `ReplanForced` reason; the strategist receives it as an ALARM trigger. The last 20 notes are kept in `context_extras["sentinel.notes"]` for the per-step policy. Example: `DANGER fall: falling 4.1 blocks at 14 b/s, y 82; aid water_bucket_save ok; frozen`.

**Evidence (offline only; nothing touched the game).**
- Tests: 61 in `tests/supervisor/test_sentinel.py`, `test_sentinel_executive.py` and `test_sentinel_sim.py`. They cover one test per trigger, hysteresis and debounce, re-fire and false alarm, the rate limit, escalation, chaining, both tiers, the RunnerExecutive gate ordering, the reflex-table safety rules, the note format and the 5 ms budget. They also include an injected-threat timeline over the real watchdog: 6 episodes give exactly 6 responses and 6 notes, with no freezes from lava pops, far lava or repeated subtitles. The whole tests/supervisor directory passes (284 passed, 1 skipped, the sentinel files included); the flag-off path is the existing one.
- SimBody A/B, pause tier: walk off a ledge holding a water bucket, through the real executive monitor and the real reflex, at heights 6-30. **Sentinel ON: 9 of 13 landed unhurt. OFF: 0 of 13; 3 deaths at 24-28 blocks, and 9 HP lost at 12 blocks.** Decision to keys released: 0.05-0.14 ms in-process. Every ON failure (12, 20, 28 and 30 blocks) is in `reflex.water_bucket_save` itself, which also fails standalone without the sentinel when its use lands at an unlucky tick phase or above about 1.5 b/tick (DEBT).
- SimBody campaign with phase drivers, 8 seeds, coded arbiter, pause tier, ON vs OFF: 8/8 vs 8/8 completed, IGT median 36.9 vs 37.7 min, deaths identical (dragon 8, fortress 2). There was no regression; the drivers teleport, so their falls and item moves are artifacts. The run produced 36 responses (25 falls, 7 inventory, 4 low health). Reports are in the scratchpad `sentinel_campaign/{on2,off2}/REPORT.md` and `fall_sweep.txt`.

**How it will be judged.** It stays OFF until a live A/B on the stage scoreboard. The arms are the same segment and variants (S1 for the lava ponds and falls; S3/S4 for lava, ghasts and piglins), with `RSG_SENTINEL=1` vs unset. It is adopted if:
- deaths and damage taken per IGT hour drop;
- alarm-caused planner calls drop (count `ReplanForced` with `alarm ` vs `DANGER` reasons);
- segment pass rate and IGT do not get worse;
- `SentinelResponded.false_alarm` stays at or under 1 per IGT hour, and freezes stay at or under 3 per 30 s by construction.

Live agents turn it off with a logged reason if attempts break. The events `supervisor.sentinel_fired` and `supervisor.sentinel_responded` carry everything the scoreboard needs.

## 2026-10-07 02:30 [direct] Adversarial review of the per-step policy: fixes before the first live run

**Context.** Review of `rsg/commander/direct*.py` before the live smoke. It covered duplicated plumbing, how exactly primitives execute, freeze leaks, action loops, cost per game minute, the safety gates and the tests. Nothing has run live yet. Every finding below was reproduced offline, by a unit test or by arithmetic.

**Findings and choices** (each one has a test in tests/commander/test_direct.py):

1. **`look_at` aimed several degrees off whenever the camera was pitched (shared with the Commander).**
   - Cause: `FrameGeometry.angles` added `atan(x/f)` to the yaw and `atan(y/f)` to the pitch separately.
   - Size: at pitch 45, the usual pose for aiming at a block, a pixel a quarter of the frame right of centre was off by 9.3 degrees of yaw and 7.6 degrees of pitch (old 30.8/45.0, true 40.1/37.4).
   - Fix: rotate the pixel's ray by the pitch first, then split it into yaw and pitch, which is exact for a pinhole camera.
   - This also corrects the Commander's `mark:` / `cell:` / `px:` targets and spotter pixel conversions in `packet.py`.
   - Options were to fix it only in direct mode, which would duplicate the code, or to fix the shared function. Choice: fix the shared function, a surgical edit to `rsg/commander/compile.py`. All 100 tests/commander tests pass.
   - Judged by: the round-trip test `test_pixel_angles_are_exact_when_the_camera_is_pitched`, and live by whether `look_at` + `mine_target` targets the expected block (the ACT effects show `target ... -> ...`).

2. **Timed primitives held keys longer than asked.**
   - Cause: `move` / `attack` / `wait_ticks` counted the requested chunk sizes. Between chunks there are two captures (`poll_aborts` does a full capture, then `snap_motor`) while the world runs with the keys still held.
   - Effect: `move ticks=20` held 20 ticks plus 4x the capture latency (32 ticks with 3 ticks of latency per chunk).
   - Fix: count the game clock's ticks (`ctx.clock.igt_ticks()`). The overrun is now at most one chunk's latency (23 ticks in the same test). The outcome detail records the ticks actually held (`(held 23t)`).
   - The prompt's movement speeds stay prose. The model sees the measured IGT and distance in the effects line.

3. **A health loss after regeneration was missed.**
   - Cause: damage was compared with the reading at the start of the call (18 -> regen 19 -> hit 18 passed).
   - It was also only checked inside move / attack / wait, not after `mine_target` (up to 600 ticks), `use` or `craft_item`.
   - Fix: compare with the previous reading, and check after every primitive. A skill action that lost health also sets the Opus `damaged` trigger, judged from the before/after state of the action.

4. **A risky skill ran unreviewed when Opus could not sign it off.**
   - Cause: if the sign-off call failed (provider error, an invalid Opus answer, or no Opus budget left), Sonnet's risky action ran anyway.
   - Fix: cut the risky action and anything after it. The safe actions before it still run. The next decision gets a `risky_unsigned` trigger and `escalate` is set. When escalation is configured off (`cfg.escalation None`), that is the operator's choice: risky actions then run as proposed (unchanged).

5. **Loops could burn calls for the whole attempt.**
   - Before, a decision that changed nothing only fed "stuck" (an Opus call every 4 decisions), until the 120 Opus calls ran out. The Commander's IGT no-progress watchdog and the spatial loop replans never fired in direct mode, because both are gated on `program_no > 0` and direct mode never counted programs.
   - Choices:
     - (a) A per-decision no-effect detector. Effect means position, facing, targeted block, inventory, health or dimension changed. The `loop_decisions` (3) decision in a row that changed nothing goes to Opus once. At 2x, the coded scheduler takes `coded_takeover_decisions`, using the Commander's existing `coded_left` mechanism.
     - (b) Count each decision as a program, so the Commander's watchdog and the spatial loop warnings apply unchanged. Their triggers (`no_progress_global`, `loop_detected`) are Opus triggers.
     - (c) One progress definition: the Commander's `_progress_mark` plus the whole inventory. It feeds both the watchdog and the stuck counter, replacing the second definition in direct.py.
   - The Commander's `stats.verified` / `failed` now count skill steps only, as in the Commander, so a `look` no longer counts as a verified step. Without this the watchdog would never fire and the A/B counters would not be comparable. Per-kind results are in `direct.results_by_kind`.

6. **Duplicated plumbing removed.**
   - `process_due`'s 20-line preamble, `want`'s coded-tier prefix, the invalid-answer fallback and the `NO_VERIFY_OPS` tuple were copies of `planner.py` code.
   - They are now `CommanderPlanner._cycle_view()`, `_coded_tier()`, `_invalid_answer()` and the module constant `NO_VERIFY_OPS`, used by both planners. Behaviour is unchanged: 100 commander tests and 91 live tests pass.

7. **The hazard gate's lookahead was shorter than sprint-jump.**
   - Cause: the corridor was the walk/sprint speed over one chunk plus 1.0 block. Sprint-jump moves about 7.2 b/s, and stopping takes about 0.5-1 block of momentum.
   - Fix: `corridor_length` uses sprint_jump when jump and sprint are held, plus a 1.5-block stop margin.
   - `drop` is now refused when the held slot is unread (`direct.held_unknown`), because an unknown item could be an eye or a pearl. Unknowns still never block a move.

8. **Cost per game minute is now recorded.**
   - `summary.json` `commander.direct.cost` holds `shadow_usd`, `igt_s`, `usd_per_igt_min`, `decisions_per_igt_min` and `think_wall_s_per_igt_min`.
   - Expected from the offline eval: each decision runs 1-3 s of IGT and costs about $0.018 (Sonnet) and 3-6 s of wall time. That gives about $0.4-1.0 shadow and 1.5-3 wall minutes per IGT minute, plus Opus at least every 15 decisions.

**Not changed, and why:**
- **No Commander critic in direct mode.** Opus sign-off replaces it; see DEBT.
- **Container screens across decision boundaries.** In TRAINING the freeze keeps an open inventory, but the pixel body's pause closes it; see DEBT.
- **`poll_aborts` is still a full capture per 5-tick chunk.** It feeds the world model and the SimBody needs it. Exactness is now bounded by counting game ticks, so its cost is latency only.

**How it will be judged:**
- The A/B in the [direct] entry above.
- Additionally, live `commander.direct.cost.usd_per_igt_min` and `think_wall_s_per_igt_min` are compared between arms.
- `loop_takeovers` and `risky_cut` should stay near 0. If they do not, the per-step policy is looping, and the attempt evidence (ACT lines) shows where.

## 2026-10-07 02:20 [live] S1 night fixes from observed failures (N2, N3): aim acceptance, survey fail-fast, held station

**Context.** Night stage 1 (Commander on S1_wood_to_stone, background mod input, TRAINING tick-freeze). N2 (v2) and N3 (v3) both timed out at 600 s IGT (scoreboard: scratchpad/live/night/SCOREBOARD.md). Evidence dirs: night/attempts/S1_wood_to_stone/20261007-012044-commander, 20261007-015230-commander.

**Failures and choices (each a root cause in its own layer, each with a regression test that fails without the fix):**
1. **Motor, `aim_at_block` (rsg/motor/primitives/blocks.py).** N2: craft_kit failed 5x with `motor.aim_not_converged` while F3 showed `Targeted Block: crafting_table` (frame 0043_outcome.png; pitch stuck ~15 deg off the face-centre point for 14 steps). `look_to` raises on non-convergence, so one unsettled 0.3 deg face-centre aim aborted the whole open/place/break. Options: (a) loosen the 0.3 deg tolerance; (b) `accept_current` for opens only; (c) treat non-convergence like any other aim: check the F3 targeted block (and face) and accept or try the next candidate. Chose (c): the contract of aim_at_block is the F3 target, not the angle; no tolerance changes elsewhere. Test: tests/motor/test_items_gui.py::test_open_block_accepts_the_targeted_block_when_the_fine_aim_does_not_settle (3 seeds, look noise 3 deg, 1 aim step).
2. **Motor diagnostics, `look_to` (rsg/motor/primitives/aim.py).** The body's look result was discarded, so a refused turn (e.g. screen reading not in-game) was invisible. Now counted, and the `aim_not_converged` detail names refused turns and the adapted gains. Behaviour unchanged (no new failure path). Why the pitch stopped converging in N2 is still open (DEBT).
3. **Skill, `overworld.spawn_survey` (rsg/skills/overworld/survey.py, config `survey_blind_abort_captures`=3).** Without detector weights the classical detections are capped at confidence 0.5, below the snapshot floor, so every capture is "unreadable" and the survey always failed after the full ~12 s look. It now stops after 3 blind captures with nothing readable yet (N3: 5.1 s). Test: tests/skills_overworld/test_fail_closed.py::test_survey_with_detections_unreadable_fails_fast.
4. **Skill, `craft_kit.ensure_station` (rsg/skills/overworld/kit.py).** N2: from a staircase pit, the stone-tool craft spent its whole 60 s step on walk_to `motor.blocked` x10 towards the remembered table at the surface while a table was in the inventory. While one is held, a remembered station is used only if targetable from here; otherwise the held one is placed. Test: tests/skills_overworld/test_kit_from_scratch.py::test_a_held_table_is_placed_instead_of_walking_back.

**How it will be judged.** Next S1 attempts: zero `aim_not_converged` craft failures with the table targeted; spawn_survey <= ~5 s IGT when it fails; no station walk-back while holding one. Stage target unchanged (>= 3 of the last 5 clean-variant attempts pass, median IGT < ~4 min).

## 2026-10-07 02:15 [memory] Coded long-horizon search policy: `search.target` (flag `commander.search_policy`, stays OFF)

**Context.** The 01:05 direction: long-horizon exploration (a biome or structure many chunks away) must be a coded policy that is region-aware, sweeps unexplored sectors outward, never re-searches covered chunks and has give-up / switch rules; the LLM only chooses WHAT to look for and WHEN to change strategy. Today: `nether.structure_search` probes 12 fixed points toward the inner-quadrant centres (restarting from scratch on every call), `nether.search_step_out` steps one region, and overworld explore legs are 14-block cardinal legs inside `gather`. Nothing remembered what was already searched across calls.

**Options.** (a) Let the LLM read the MAP and pick legs (rejected by the 01:05 direction: token-heavy, every leg a decision). (b) Extend `nether.structure_search` (Nether only; its state lives in one call). (c) A pure policy over the spatial memory's coverage + one skill that reuses the existing travel and probe skills for every target. For choosing a waypoint: greedy frontier, a fixed spiral, or an expected-finds-per-block score over region priors.

**Choice.** (c) with the Bayesian score.
- `rsg/worldmodel/search_policy.py` (pure): slots of `slot_factor x reach` (reach = probe sight + the target's own smallest radius); a slot is covered when 2/3 of its samples are in seen cells (`SpatialMemory.seen_cells`) or within reach of a recorded probe (`SpatialMemory.record_probe`, new). Region targets (bastion / fortress / any Nether structure: 432 regions, start box 368, P(fortress) 0.4, P(bastion) 0.6 x 0.84, rebuilt from the fact base by the skill; villages: 512 cells, start box 384, P 0.35 ASSUMED) tile only start boxes, drop regions whose start box already holds a found structure of the family, and value each open slot by the posterior that the region's structure starts there. Biome / resource targets (warped_forest, lava, surface_iron) tile a disc round the origin (the nearest portal). Pick max value / (distance + 0.25 x distance from origin + unsafe / failed-bearing penalties + leg/2); legs of at most `leg` blocks; leg ends probed only where not yet covered; a slot whose centre is already seen is aimed at its unseen part. Give up: `exhausted` (no open slot, or P(target in an open region) < 0.05), `budget_spent`, `legs_failing` (3 in a row), `wrong_dimension`, each with a switch hint for the LLM.
- `rsg/commander/search_skill.py`: `search.target {target, max_legs=6, bearing?, new_only?, max_radius?}` via `use_skill` (both the program Commander and the per-step policy). Travel = `nether.travel` / `overworld.walk_to`, probe = `nether.structure_search {max_points: 1}` / `commander.survey {views: 8}`, both through `macros.delegate`. SUCCEEDED when the target is known, PARTIAL after `max_legs` (coverage kept: the next call continues), FAILED `search.*` on a give-up. State persists in `SpatialMemory.searches` (and spatial.json).
- Hooks: `CommanderConfig.search_policy` (default False; env `RSG__COMMANDER__SEARCH_POLICY=1`); wiring registers the skill only when this AND `spatial_memory` are on; the MAP block then gets one line naming the skill (+ the latest search in this dimension).
- **Bug fixed on the way (affects the spatial-memory A/B):** `RunnerExecutive` copies `context_extras` when it is built, before the Commander factory adds the spatial memory, so no skill ever saw it: the frontier advice in explore legs and `search_step_out` was silently off in integrated runs. The wiring now also writes it into the executive's copy (test: the SimBody e2e in tests/commander/test_search_skill.py fails without it).

**Evidence.** Offline bench `python -m rsg.worldmodel.search_bench` (toy worlds from the same placement rules; per-world true sight 0.75-1.25 x assumed; detection 0.9; 10% of legs blocked; same cost budget = blocks walked + probe cost (60 Nether / 35 Overworld blocks per probe) for every policy). Tuned (slot factor, origin weight) on seeds 1-40, reported on held-out seeds 101-200. Success within budget, coded vs best baseline (frontier = the memory's greedy frontier legs, spiral, quadrant = today's structure_search + step-outs):
- one uninterrupted call: bastion 0.57 vs 0.44, fortress 0.52 vs 0.31, any structure 0.86 vs 0.68, village 0.56 vs 0.49; warped forest 0.66 vs 0.70, lava 0.56 vs 0.64, surface iron 0.45 vs 0.49 (no gain for biomes / resources).
- as the LLM would call it (`--interrupt 4`: 4 probes per call, a 48-block detour between calls): bastion 0.57 vs 0.47, fortress 0.53 vs 0.28, any 0.87 vs 0.60, village 0.61 vs 0.35, warped forest 0.65 vs 0.60, lava 0.53 vs 0.53, iron 0.54 vs 0.49. Today's quadrant search re-probes 69-70% of its points when re-called (success 0.11-0.27).
- re-probe rate (a probe within half a sight of an earlier one): coded 0.00 everywhere; baselines 0.01-0.70.
- SimBody: a scripted program `use_skill skill=search.target target=lava max_legs=2` runs end to end (PARTIAL with evidence, state in the summary).
- Reports: /private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/search_bench/{heldout_101_200,heldout_101_200_interrupt4,tuning_1_40}.{txt,json}

**How it will be judged.** The flag stays OFF. A/B on the stage scoreboard (S3 Nether search / pearls segments, and S1/S2 for lava / village), same variants, `spatial_memory=1` in both arms, `search_policy` on vs off. Adopt if IGT from Nether entry to the first bastion / fortress landmark is lower (median) and its success rate within the segment budget is not lower, with no extra deaths on search legs. Calibrate the sight radii from live probe logs (a probe that saw a structure: at what distance) before trusting the slot pitch; re-run the bench after any change. The toy-world numbers rank policies; they are not live rates.

## 2026-10-07 02:30 [live] Count-mode no_progress accepts any item collected (from N4)

**Context.** N4 (v4, night/attempts/S1_wood_to_stone/20261007-021002-commander): logs from 35 s and a wooden pickaxe at 98 s IGT (N2: 267 s), then no cobblestone in 500 s. `mine_down` was cut by `no_progress(20s,1b)` at 20.0 s with 3 dirt collected and 0 cobblestone (moved < 1.5 blocks: slow digging), the follow-up `gather cobblestone` the same way, then goto/approach guards; six Opus replans for one resource. The guard's count mode looked only at the step's target item (and, since 01:03, movement).
**Options.** (a) Lengthen the 20 s default; (b) count any per-item inventory gain in the window as progress; (c) a skill-reported progress channel. (c) is the right long-term seam but is new plumbing; (a) only delays the same false trip.
**Choice.** (b) in rsg/commander/monitor.py: the step ring also stores per-item counts for count-mode steps; a trip needs no target gain, < 1.5 blocks moved AND no other item gained. The step budget still caps a skill that collects but never converts. Test: tests/commander/test_monitor.py::test_count_progress_accepts_other_items_collected (fails with the gain check disabled).
**How it will be judged.** N5 on the same variant (v4): mine_down reaches stone without a guard cut while digging dirt; no rise in steps that run to their budget without their target (count `S ... core.timeout` rows with the target unmet).

## 2026-10-07 02:50 [sentinel] Adversarial review of the danger sentinel: 7 defects fixed (flag stays OFF)

**Context.** A review of `rsg/supervisor/sentinel/` before any live A/B. It covered latency, false alarms, harmful reflexes, and interaction with operator pauses and with the planner (Commander and per-step `direct.prims`). Each finding below was reproduced offline. Each fix has a regression test in `tests/supervisor/test_sentinel_review.py` (15 tests). A mutation check (fixes reverted) fails 5 of the first 10 of those tests and hangs the operator test on the body lock, which is the bug itself; the tests now wrap that call in a 5 s timeout.

**Latency (no change; recorded for the judge).** Decision to keys released is 0.03-0.08 ms in-process (fall sweep rerun). Reaction time is set by the capture cadence (185 ms p50, 300-900 ms under load), not by the sentinel. Between calls the sentinel sees one frame per decision cycle, because the monitor runs only while a call runs. Under think pauses the world is frozen, so this is acceptable.

**Findings and choices.**
1. **A single F3 misread fired a FALL, and the water clutch then poured water at the feet of a standing player.**
   - Cause: FALL needs 1 confirming frame. Before the fix, one wrong digit (64 -> 61 at a 4-tick capture interval) read as 0.75 b/tick, which passes the 0.7 "speed alone" rule. A pearl landing 10 blocks lower did the same.
   - The watchdog's own `alarm.falling` has the same hole, and the sentinel counts that hit as a fall.
   - `reflex.water_bucket_save` uses the bucket on the first read when the gap is 0. Standing still counts as gap 0.
   - Choice: a physics check in `FallTracker`. When the speed at the last sample is known (standing, or a plausible descent), a drop larger than 1.25 x the vanilla free fall from that speed over dt+2 ticks, plus 0.5 blocks, is a misread or a teleport. That sample gives no signal, and the tracker restarts with the speed unknown, so a real fall misjudged this way is caught one capture later. The watchdog's `alarm.falling` hit is dropped on a sample the tracker marks implausible or a teleport.
   - Evidence: the fall sweep is unchanged (`sentinel_campaign/fall_sweep_review.txt`: ON 9/13 unhurt, OFF 0/13, identical per height). Real falls still fire at capture intervals 1, 3, 4, 8 and 12 ticks.
2. **A danger fired while the running call was already that danger's own first aid.**
   - Example: LOW_HEALTH while the planner's `survival.seal_and_eat` runs. The sentinel cancelled the call, ran the same skill again, then froze the world and called the planner.
   - Choice: no fire while the running call is the primary first aid of the threat's row, or matches `handling_skill_globs`. Fallback aids do not count: `extinguish` running is no answer to standing in lava. The low-health globs avoid `*eat*`, because "threat" contains "eat".
3. **The per-step policy and the Commander's item ops raised THINK inventory notes and lava-ahead first aids for deliberate actions.**
   - Placing a bed, throwing the last eye or dropping an item during `direct.prims` (or `commander.place` / `commander.use`) produced a THINK freeze plus an Opus call. Approaching lava to bucket it produced a lava-ahead back-off, which is the tour-finding-7 loop.
   - Choice: `direct.*`, `commander.use` and `commander.place` are added to the inventory exemptions. `direct.*` is added to the lava-work globs, because `direct.prims` has its own corridor lava gate. LAVA_BELOW and LAVA_IN still fire for it.
4. **The sentinel fought the operator.**
   - With the operator's OPERATOR lease held (kill switch or halt), `_release` gave up, but the first aid still ran. `_run_skill_reflex` then resumed the world, undoing an operator pause, and blocked forever on the lock.
   - Choice: `SentinelHook._operator_in_control()` checks for a runner halt, an OPERATOR-priority lease, or a PauseController reason of OPERATOR while paused. It is checked when a threat fires and again before each first aid.
   - When it applies: no release, no first aid, no resume, no freeze and no ReplanForced. The decision is recorded (`skipped: operator: ...`) and re-armed, so it is answered once the operator lets go.
5. **A worse danger seen before the queued first aid started waited behind it.**
   - Example: lava ahead fires, its response waits for the interrupted cycle or the cycle gate, a fall starts meanwhile, and the fall's clutch ran only after the lava back-off.
   - Choice: the most severe pending danger runs first. The lower one is recorded (`superseded: fall first`) and re-armed, and the chain re-check answers it if it is still present. When two escalations arrive, the more severe one is kept and the other is re-armed.
6. **A false alarm still froze the world and forced a planner call.** This happened whenever every first aid answered `*.no_threat`, which costs about 15-24 s of Opus to learn nothing.
   - Choice: `quiet_false_alarms` (default on). The note goes to `context_extras["sentinel.notes"]` only, with no freeze and no ReplanForced. The episode keeps its 30 s false-alarm cool-down. `SentinelResponded.quiet` records it.
7. **Over the freeze limit, a held non-sentinel alarm was dropped.**
   - While a response runs, every hit is held. If the response was rate-limited (no note), a held `alarm.low_air`, say, vanished, although with the flag off it would have paused and re-planned on its own.
   - Choice (flag-off parity): a held pause-tier alarm forces the note even over the limit. Held ids are recorded in `SentinelResponded.held`. Owned alarm ids are no longer listed as "also ...".
8. Minor: the post-first-aid frame wait is now `fresh_view_timeout_s` = 1.0 s. It was 0.25 s, which is below the live capture interval under load, so the freeze often used a stale pre-aid frame.

**Rejected.**
- Debounce FALL with 2 frames instead of the physics check. That costs about 185-900 ms of clutch window on every real fall, while the physics check costs nothing on plausible falls.
- Suppress THINK triggers entirely in `direct.*`. A structure entry is still worth an Opus look.

**Evidence.**
- `tests/supervisor`: 299 passed, 1 skipped. That is the 284 from the build plus 15 new tests.
- `tests/commander` with `RSG_SENTINEL=1`: 117 passed.
- Fall sweep: unchanged.

**How it will be judged.** It is the same live A/B as the 02:00 entry. Two new scoreboard fields come from these fixes:
- `SentinelResponded.quiet`: false alarms that cost no planner call;
- `skipped` entries starting `operator:`: these must never coincide with a world resume (check `PauseEnded` after an operator pause).

## 2026-10-07 02:50 [detector] Hazard detector pipeline: compact plain-torch detector + practice-label collector + gated training (no real-frame model yet)

**Context.** The sentinel and the reflexes read fireballs, blazes, ghasts, piglins and lava from `view.detections` and `view.hazards`. Today those come only from classical pixel tests and subtitles. The runtime already has a learned-detector slot: `TorchDetector` / `OnnxDetector`, wired through `perception.detector.sources` into the detections and learned `hazard.*` channels. It has no weights. `detector_train.UltralyticsDetectorTrainer` needs ultralytics, a downloaded checkpoint and a GPU, none of which we may use. onnx and onnxruntime are not installed; torch 2.14 with MPS is.

**Options.**
(a) Ultralytics YOLO: refused, because it downloads and needs pretrained weights.
(b) A torchvision detector: not installed, and heavy.
(c) A compact detector in plain torch, exported as TorchScript in the runtime's existing `yolo_v8` output layout, so nothing changes at run time.

**Choice.** (c). New files, all training-side; the agent process never imports `rsg.training`:
- `rsg/training/hazard_detector.py`:
  - the 15-class `hazard_class_map()`, with names equal to the mod's `det_cls`, which is what the sentinel's `fireball_classes`, the reflexes' `SHOOTER_PREFIXES` and the lava signals read;
  - `build_hazard_net`: 117k parameters, depthwise-separable backbone, top-down neck, one shared head on strides 8 and 16 (a fireball 30 blocks away is about 6 px at 512 px);
  - assignment by central region plus the centre cell, with ties going to the smaller box;
  - loss: focal + 2 GIoU + 0.5 L1;
  - `YoloHazardDataset`, which uses the runtime's own `letterbox`;
  - `train_hazard_detector`, with the memory gate enforced at the start and every 50 steps (it stops with a checkpoint);
  - `evaluate_hazard_detector`, which feeds the shared `evaluate_detections` in original pixels;
  - `export_hazard_detector`: TorchScript, class map and MANIFEST with sha256 and the eager-vs-scripted parity error;
  - `make_synthetic_dataset`, for smoke tests only;
  - a CLI.
- `rsg/training/hazard_collect.py`:
  - plans shots (scenario backgrounds, log-uniform distances from 3 to 40 blocks, weighted toward fireballs, arrows and lava);
  - summons tagged hazards in view (fireballs, small fireballs and arrows hover) and makes the player damage-proof, with particles hidden;
  - with the world tick-frozen, takes a label snapshot, captures the frame, then takes a second snapshot, and keeps the frame only when both snapshots agree within 2 px, so labels match the pixels exactly without a frame tag;
  - converts through the shared `labels_from_practice_frame`;
  - writes `PRACTICE_LABELS` episodes, and `build_dataset` turns them into the shared YOLO export;
  - the game side sits behind `CollectBackend`; `PracticeCollectBackend` is `@untested` and has never run against the live build;
  - the default plan is 10 slots and 1,080 shots: Nether backgrounds for Nether mobs, and Overworld day/night for creepers, skeletons and endermen. Spawn v0 is avoided.

**Evidence (offline).**
- Tests: `tests/training/test_hazard_detector.py` (10) and `tests/training/test_hazard_collect.py` (10) pass. They cover:
  - the class map against the sentinel, the reflexes and the mod vocabulary;
  - gate parsing, fail-closed behaviour and refusal;
  - letterbox parity with the runtime;
  - net and export shapes;
  - targets that decode back to the box exactly, with tiny boxes on stride 8 only;
  - loss falling by more than 40 % in 25 steps on one batch;
  - train -> eval -> export -> `torch.jit.load` -> the runtime's `decode_output`;
  - collector stability, retries, hazard-only labels, negatives, cleanup on failure, and episodes -> YOLO.
- Inference at 512x288: CPU (2 threads) p50 10.6 ms; MPS p50 3.7 ms.
- **Training on real frames: none.** The memory gate was closed all session (free 32-34 %, swap free 1.1-1.6 GB < 2 GB with the live game running). The synthetic smoke training was therefore deferred too. The unit tests run at most 25 optimiser steps on 128x72 tensors (about 1 MB): they test the code path and train no model. This is how the program rule was read here; the reviewer may disagree.

**How it will be judged.**
1. Collection: at least 800 kept frames and at least 100 boxes per class, with `skipped.unstable` under 10 % of shots.
2. Held-out mAP@0.5 per class, with episodes split by `split_for`. Bar for wiring it in: AP ≥ 0.6 on fireball, small_fireball, ghast, blaze and lava, and false positives ≤ 1 per 100 frames on negative frames.
3. Then a live A/B with the detector configured (`models.detector_runtime=torch`, weights and class map paths) against the classical-only arm on S3/S4, judged on the sentinel's fireball/aggro responses, false alarms per IGT hour and deaths per IGT hour.

Until then it is OFF: no weights are configured.

## 2026-10-07 03:10 [live] Stage 2 segment S1b_iron_kit; the steep-pitch aim stall is a one-step-late read; fall damage on the landing frame

**Context.** Stage 1 (S1) ended 0/4, every attempt stalled on stone: `look_to` ended `motor.aim_not_converged` with gain ~1.0/1.0 and 0 refused turns. The oracle pitch trace of N5 (IGT 212-220 s, yaw fixed) swings 47 -> 30 -> 17 -> 45 -> 17 deg, and the commanded corrections are about the size of those swings. Stage 2 I1 (iron kit, v2) lost 360 s of its 600 s IGT to `survival.threat_response` timing out three times after `alarm.hit_taken` on a 6-block fall (oracle: y 72 -> 66, 20 -> 17 HP within 10 ticks; `alarm.falling` at agent tick 558, `alarm.hit_taken` at tick 562, `explained: null`).

**Options.**
- Aim: (a) loosen the tolerance or accept the F3 targeted block everywhere (a workaround that hides the cause); (b) a fixed sleep after every turn (`turn_settle_s` in REL mode: slows every aim, and the lag in background mode is not a fixed length); (c) after a commanded turn, re-read until the facing shows that the turn happened (bounded).
- Fall damage: (a) raise the hit_taken threshold (would also miss mob hits); (b) explain damage while a descent of more than 3 blocks is still in progress on the frame being evaluated.

**Choice.**
- Aim (c), in `rsg/motor/primitives/aim.py::look_to`. Inside the step's turn action (world still running), when the expected change is at least max(1 deg, 4x the F3 precision), it reads a raw capture. It does not use `mc.snap`, so `mc.last` and the hazard memory are left alone. If the facing still equals the pre-turn facing within the F3 precision, it waits `aim_stale_wait_s` (0.05 s) and re-reads, at most `aim_stale_rereads` (4) times. Both settings are new `MotorConfig` fields. The count is reported as `stale_reads` in the result data and in the failure detail.
- Why this cause: a proportional loop that acts on the read from one step earlier follows x[k+1] = x[k] - x[k-1]. That recurrence is a period-6 oscillation of constant amplitude that never converges, and the gain estimator never updates because the observed change is ~0 on stale reads. This matches the live signature (gain 1.0/1.0, 0 refused, error 4-15 deg after 14 steps). The live evidence is circumstantial: the oracle runs at 1 Hz. The test reproduces the mechanism exactly.
- Fall damage (b): `AlarmWatchdog.descent_blocks()` returns the size of the descent in progress. `rsg/supervisor/threats.py::explained_damage` treats a descent of more than 3 blocks as a landing. The frame that shows the landing is still "descending" for `_track_descent`, which records the landing one sample later.

**Evidence.**
- `tests/motor/test_aim.py::test_look_to_converges_when_the_first_read_after_a_turn_is_stale` (3 targets: pitch 70, 31, -45). It fails with `aim_stale_rereads=0` (`aim_not_converged`, gain (1.0, 1.0): the live signature) and passes with the fix.
- `tests/supervisor/test_threat_alarms.py::test_damage_on_the_landing_frame_of_a_fall_is_explained_not_a_mob` fails without the fix (`explained=None`, threat_response offered) and passes with it.
- `tests/motor/test_fail_closed.py::test_flaky_perception_is_retried_not_trusted` is a 30 % dropout lottery. Over seeds 25-84 it fails 5/60 with the probe and 4/60 without it (chance). An earlier version of the probe used `mc.snap`, which replaced `mc.last`; it was dropped because of that.
- Suites: tests/motor, tests/supervisor, tests/live (harness and tour), tests/commander.

**How it will be judged.** On the next attempts:
- `motor.aim_not_converged` per attempt goes to ~0 on staircase, tunnel and gather steps;
- `stale_reads` is > 0 in look_to results in background mode (this confirms the mechanism live);
- no `survival.threat_response` follows a fall.
If stale_reads stays 0 live and the stall persists, the cause is elsewhere (dropped look events across the tick freeze; F3 misreads) and the bench in requests.md 02:38 is next.

**Segment S1b_iron_kit** (`rsg/live/spec.py`):
- setup: the structureless spawn; kit `night` (stone axe, stone pickaxe, 32 cobblestone, bed, 8 bread); plus `/give` of a crafting table and 4 oak logs, declared as hotbar.4 and hotbar.5. This stands in for the S1 exit kit; no static kit matches it exactly, and the mod's kit table was not edited because that would need a mod rebuild.
- goal: `overworld.craft_kit {bucket: 1, flint_and_steel: 1, gather: true}`. The goal graph's plan is furnace, 4 iron ore, smelt with logs, bucket, gravel -> flint, flint and steel.
- gate: a bucket (any) and flint and steel.
- budget: 600 s IGT.

**Live result I2 (03:06, v2, same terrain as I1).**
- 0 `motor.aim_not_converged` across ~10 staircase, tunnel and gather segments. N2-N5 and I1 had them on most stone steps.
- No threat_response.
- Still a FAIL (timeout): descent throughput is now the limit. The staircase went from y 72 to 57 in 600 s IGT (~15 s IGT per stair step), with 9 segments stopped by cave openings or the river valley. The last ~300 s were spent trapped in a flooded channel at y 57 (`motor.blocked` 7x).
These are filed for the motor owner in requests.md 03:30. Not fixed tonight: they need a bench, and no attempt remains to validate them.

## 2026-10-07 03:26 [live] S1b goal text: the band corrected to the phase table's (Y 40-50)

**Context.** I wrote "a staircase down to Y 16-40" into the S1b rationale. Opus copied that band into every `mine_down` in I1 and I2. In 1.16.1 iron is uniform over Y 0-63 (fact `ore.iron_y_range`), and the phase table's fallback `ow.staircase_y40_50` says Y 40-50, so the deeper band only added stair steps at ~15 s IGT each.

**Choice.** The rationale now names the facts: exposed iron first (caves, ravines, cliffs), else the phase-table fallback (Y 40-50) plus strip-mining. This is goal text only; no code changed.

**How it will be judged.** I3 and later: the `mine_down` targets Opus chooses, and the IGT at the first iron ore.

## 2026-10-07 04:05 [live] Direct arm: a primitive with one required argument takes it bare (from D1)

**Context.** D1 (the first live run of `--arbiter direct`, S1 v1, 03:48) lost 2 of its 12 decisions to the parser. Sonnet wrote `look_at` with `args: "bearing:114"`. DIRECT.md and the PrimSpec help text both write the form as `look_at(... | bearing:YAW)`. The parser wanted `target=bearing:114` and rejected it with "argument 'bearing:114' is not key=value". The repair answer repeated the same form, and each time the decision fell back to the coded scheduler (`FALLBACK coded pick this cycle: invalid answer after repair`).

**Options.**
- (a) Change the prompt text to always show `target=`. The model was already shown `target=` in the JSON example and still wrote it bare.
- (b) Accept a bare value when the primitive has exactly one required argument and that argument is not also given by name.
- (c) Accept bare tokens everywhere, by position.

**Choice: (b)** (`rsg/commander/direct_actions.py::parse_prim`). It is unambiguous: there is only one argument the token can belong to. Everything else stays strict. That covers two bare tokens, a bare token next to the named argument, and a bare token for a primitive with two required arguments (`move forward ticks=5` is still an error). (c) was rejected because order-dependent arguments are a silent-misparse risk.

**Evidence.** `tests/commander/test_direct.py::test_single_required_argument_may_be_given_bare`: it fails without the change (`is not key=value`) and passes with it. tests/commander: 118 passed.

**How it will be judged.** In the next direct attempts, the `FALLBACK ... invalid answer after repair` lines that name `is not key=value` go to 0.

## 2026-10-07 04:25 [live] motor.read_full_inventory closes the screen it opened, even when cancelled (from C1)

**Context.** C1 (Commander, S1 v1, 04:03) got stuck and had to be stopped. Two things happened in sequence:
1. On the snowy slope the white F3 text over snow read as "dimension unknown". From ~650 s wall, motion skills failed `perception_unknown` in 2-6 ticks. Perception owns this, and it is still open.
2. Sonnet planned `reread fields=f3,vitals,inventory`. A stall interrupt cancelled `commander.reread` while `motor.read_full_inventory` waited for the next view, and the close at the end of the read never ran. The inventory screen stayed open (frames 0113-0134). Every later skill then failed in a few ticks, IGT froze at ~282 s, and the planner read it as a transient glitch (a wait/reread loop). The attempt could never reach its IGT budget. I stopped it at 827 s wall.

**Options.**
- (a) A generic "close any stray screen" step before each skill. That is broader, and it would compete with skills that legitimately keep a screen open between calls.
- (b) The primitive that opens a screen guarantees it is closed on every exit path (try/except BaseException), which includes cancellation.

**Choice: (b)** in `rsg/motor/primitives/gui.py`. On an exception, it sends a best-effort raw `close_screen` (shielded, 1 s timeout; no verify loop, because the lease may already be gone), and only when the read opened the screen and has not closed it yet. A `closed` flag is set before the normal close, so a failed verify cannot send a second Escape (in game, Escape would open the pause menu).

**Evidence.** `tests/motor/test_items_gui.py::test_read_full_inventory_closes_the_screen_it_opened_when_cancelled`: it fails without the change (`window` still open) and passes with it. tests/motor: 259 passed.

**Known gap (DEBT).** Other open/act/close primitives (craft, smelt, chest_*) have the same shape and were not audited tonight. Two narrower gaps remain: cancellation during `close_screen`'s own `ensure_running` skips the fallback close, and C1 showed that the Commander packet does not tell the planner that a screen is open while skills fail `perception_unknown`.

**How it will be judged.** No attempt again shows an inventory or container screen in the frames while skills fail `perception_unknown` for more than one decision.

## 2026-10-07 05:00 [live] A/B checkpoint: Commander vs hybrid Direct, S1 and S1b on spawn v1 (n = 1 valid per arm per stage)

**Context.** `markers/direct_ready` was present. The checkpoint ran from 03:46 to 05:10, about 80 minutes. An attempt costs 12-21 min of wall time, so 3 attempts per arm per stage was impossible: 4 attempts fit. Both arms ran in TRAINING, background mode, provider claude_code, `--knowledge none`, IGT budget 600 s, spawn v1 (the snowy peak, y 120). Direct used its reviewed defaults. The Commander used the night's settings: Sonnet routine, Opus escalation, Haiku glance, Sonnet critic, budget profile max.

**Results (oracle; none passed).**

| stage | arm | attempt | result | gate milestones | progress proxy | IGT / wall s | Claude calls |
|---|---|---|---|---|---|---|---|
| S1 | Direct | D1 034826 | FAIL timeout | none | 0 logs; 9 dirt; y 120 -> 63; 78 b net | 600 / 720 | 27 (Sonnet 13, Opus 2, vision 12) |
| S1 | Commander | C1 040335 | STOPPED (open-inventory bug, since fixed) | none | 0 logs | 282 / 828 | 52 |
| S1 | Commander | C2 043851 | FAIL timeout | none | 0 logs; y 120 -> 71; 33 b net | 600 / 1157 | 59 (Opus 20, Sonnet 25, vision 11, Haiku 3) |
| S1b | Direct | D2 041752 | FAIL timeout | none (no iron ore) | y 120 -> 71 (49 b down); 5 coal | 601 / 1236 | 111 (Sonnet 90, Opus 21) |
| S1b | Commander | I3 032631 (earlier tonight, same fixes except tonight's two parser/inventory ones) | FAIL timeout | none (no iron ore) | y 120 -> 90 (30 b down) | 600 / 996 | 48 |

**Decision rule** (from the checkpoint): success first, then game time to milestones, then wall time and calls. Every arm scored 0 passes and 0 gate milestones on both stages, so **the rule cannot pick a winner. The data does not show either architecture is better.** With n = 1 this would be noise even with a difference.

**Choice.**
- **S1: no switch.** The Commander stays the default arm. Direct gets equal standing as a candidate, not an adoption. Direct was cheaper on S1 (wall 720 vs 1157 s, 27 vs 59 calls) and moved further (78 vs 33 b net, y 63 vs 71). Neither got a log, and the shared blockers sit below the policy: fall alarms and the survival.eat-without-food loop interrupt gathers, white-on-snow F3 reads fail, and the 20 s count guard cuts gathers.
- **S1b: no switch.** Direct descended 49 blocks against the Commander's 30, toward the Y 40-50 iron band. That cost 24% more wall time and 2.3x the calls (D2: 66 s of think wall per IGT minute; about 3.6 USD shadow). It is the one directional signal tonight that favours Direct, and it is a progress proxy, not a milestone.
- **Feature-flag A/B (spatial_memory and others): not run.** No time slot was left. It is deferred to the next window, on S1b (the weaker stage for both arms).

**How it will be judged next.** Alternate arms on v1, v2 and v3, at least 3 attempts per arm per stage, after the shared blockers above are fixed, because they mask any difference between policies. Metrics:
- passes, then IGT to log / wooden pickaxe / cobblestone (S1) and to iron ore / bucket (S1b);
- secondary: descent rate (blocks per IGT minute), calls and wall time per IGT minute.
Adopt Direct for a stage if it passes more often, or reaches the milestones sooner at equal passes.

## 2026-10-07 05:05 [live] Stage 3 (S2_portal): clear earlier attempts' portal residue at a reused scenario site

**Context.** P1 (20261007-050036, Commander) started at `portal.lava_pool_cast` v0. The mod's scenario reused the pool an earlier run had used (`setup.generated=false`, pool at -78 68 -15), and a lit obsidian portal from that run still stood at the pool's north edge. Frame 0002 shows the purple portal, with F3 targeting obsidian at -78 68 -17. Opus planned: "the portal ahead already looks lit: walk around, set base, enter". If the agent had entered, the gate (`dimension = the_nether`) would have passed without a cast. That makes the attempt invalid as a measure of casting. I stopped it and recorded it as INVALID, not FAIL.

**Options.**
- (a) Change the mod's `lava_pool` procedure to clear the site. That is Java, needs a rebuild and a game relaunch, so it is not possible tonight.
- (b) Static `pre_commands`. They run before `scenario.start` chooses the pool, so the coordinates are unknown.
- (c) A generic post-start step in the arena driven by the scenario record's anchor.

**Choice.** (c). `ScenarioSetup.residue_anchor/residue_blocks/residue_radius/residue_dy` (spec.py) and `arena.residue_commands`: after `scenario.start`, for each listed id, `/fill <box> air replace <id>`, ordered portal blocks first, then fire, then obsidian. The box is ±10 horizontally and y -3..+8 around the named anchor. The fields are off unless declared; only S2_portal declares them (anchor `pool`). No natural block is touched: obsidian does not generate at the surface outside ruined portals, and any obsidian there would also contaminate a cast measurement. The commands and their feedback are kept in `setup.json`.

**Evidence.** The P2 setup filled 1 nether_portal block and 14 obsidian (fire: none). Tests: `tests/live/test_site_residue.py`. The S2_portal box matches the pool anchor; there are no commands without an anchor or declaration; residue runs after start and before the post-commands.

**How it will be judged.** No S2 attempt's start frames show obsidian or portal blocks before the agent casts; the agent's first plan is find/prepare/cast, never "already lit".

## 2026-10-07 05:18 [live] Stage 3: measure crosshair lava to its F3 surface, not to the raised-plane bound

**Context.** In P2 (20261007-050818, S2 v0, Commander) the player never moved from the start: the oracle position was -78.6 69 -5.5 for the whole 300 s IGT.
- The surface pool sits one block down and 7.5 blocks ahead. The hazard channel read it at 1.5-1.6 b.
- `region_to_observation` measures lava to a plane 1 block above the feet. It also uses the sneaking eye height while sneaking is unknown. Together that gives a drop of about 0.27 b against a true 1.73 b, so the bound reads about 5x too near.
- Effects: `alarm.lava_in_view` (margin 2) preempted `portal.find_lava` twice. Every `walk_to` toward the pool failed `motor.lava_ahead` in 0.3-1.4 s. find_lava's own approach walks failed the same way, so no cells were recorded. `prepare_pool` then failed `portal.no_lava` twice.
- Claude vision put the pool at 6-12 b, which is correct. The F3 line showed `Targeted Fluid: -78 68 -13 minecraft:lava` (P1 frame 0002).
- The tour found the same symptom (finding 7: lava_ledge_guard loops at portal starts).

**Options.**
- (a) Exempt portal skills from the lava alarm. The sentinel already does this behind `RSG_SENTINEL` (unmeasured, flag OFF). It does not unblock `motor.lava_ahead` for walks.
- (b) Drop the raised plane. That is unsafe for lava flowing at the feet's level, which the bound exists for.
- (c) Use exact evidence where it exists. The F3 targeted fluid gives the lava cell under the crosshair, so the surface height of the region that covers the crosshair is known.

**Choice.** (c), in two steps.
- 05:18, crosshair only: a lava region covering the crosshair while the F3 targeted fluid is lava. P3 showed this rarely applies. `find_lava` sweeps at pitch 20, where the crosshair lands on stone short of the pool.
- 05:23, generalized:
  - `PixelView.lava_cells` keeps the lava cells read on the F3 targeted-fluid line: the newest 32, cleared on a dimension change.
  - `frame_meta` publishes them as `perception.lava_cells` only while the facing is valid and the player is still, because projection needs both.
  - `ViewHints.lava_cells` carries them.
  - `HazardSource` asks `lava_surface_plane(region, hints, camera, eye_h, default)`. Each verified cell's surface centre is projected with the frame's facing and feet. A lava region containing one is measured to that surface (y + 8/9 - feet y); with several, the highest is used. This applies only when it is lower than the default plane, so a reading can only move farther, and only to a measured surface.
- Remaining risk: the region is treated as one surface (DEBT).

**Evidence.** Tests:
- `tests/perception_detector/test_targeted_lava_plane.py`. On the P2 geometry at sweep pitch 20, the pool region reads below 3 b with the bound and 6-8.5 b with the verified cell. The bound stays for lava above the feet, a cell elsewhere, fire, no cells, or no position (moving).
- `tests/body_pixel/test_view.py::test_lava_cells_from_the_f3_fluid_line_reach_the_hints_only_while_still`.

Suites: perception_detector + body_pixel, 615 passed and 57 skipped (05:18 version); the rerun on the 05:23 version is below.

**How it will be judged.** In the S2 attempts after 05:18:
- `alarm.lava_in_view` does not fire while the player stands more than 4 b from the pool;
- `walk_to` toward the pool is not refused before the 2-block margin;
- `portal.find_lava` records cells.
Deaths in lava and on_fire alarms must not rise.

## 2026-10-07 05:43 [live] Stage 3: widen the verified-cell match; run P6 with the sentinel flag ON (flagged arm)

**Context.**
- P4 and P5, with the verified-cell plane, moved toward the pool for the first time (z -5.5 to -8.5). `find_lava` reached `portal.pool_too_small` (cells recorded) 3 times.
- The lava alarm still cancelled `find_lava` 5 times in total, and `walk_to` still failed `lava_ahead`.
- P5's `lava plane:` diagnostic shows the plane applying when the pool is level in view (1.00 -> -0.11). It does not apply at pitch 46. There the visible lava is the pool's near rows, while the only verified cell sits behind the F3 exclusion mask at the top of the frame: region bbox y >= 496, cell projected at y ~ 467.

**Choice 1.** A cell matches a region when the cell's surface square, widened by `LAVA_CELL_MARGIN` = 1 block (its same-level neighbours), overlaps the region bbox. The rule still only lowers the plane. Test: `test_cell_just_outside_a_masked_region_still_matches_its_neighbour_surface`; a cell 3 blocks beyond does not match. Risk: lava one block off a verified cell at a different height. That is rare at a pool, and noted in DEBT.

**Choice 2.** P6 runs with `RSG_SENTINEL=1`. The reviewed sentinel (markers/sentinel_ready) ignores lava-ahead while `portal.*` skills run; the watchdog does not. Five of `find_lava`'s cancellations were alarm preemptions next to the pool it is meant to use. This is a flagged arm, recorded with its flag on the scoreboard. It is not an adoption: the sentinel's A/B recipe (S1 first, at least 3 per arm) still decides adoption.

**How it will be judged.** P6 against P4 and P5 (same variant, Commander):
- portal milestones;
- `find_lava` preemptions;
- `lava_ledge_guard` runs;
- deaths and damage.
n = 1, so this is a direction, not a verdict.

## 2026-10-07 05:55 [live] Stage 3 stopped at 05:54: 0 of 5 valid S2 attempts passed; no 7th attempt

**Context.** Attempts take 520-606 s of wall time for 300 s IGT. A 7th attempt starting at 05:54 would end at about 06:04, leaving too little room for a clean stop by 06:10.

**Choice.** Stop. Verify the stop state through the oracle: ticks unfrozen, not paused, no screen, world loaded.

**Results.** In P4-P6, the perception fixes moved the agent from "never leaves the start" (P2, P3) to "records verified lava cells and approaches", but no portal milestone was reached. The remaining blockers are in requests.md 05:55:
- the find_lava IGT budget set in the Commander;
- the motor's lava memory;
- find_lava's cell count.

**How it will be judged.** The next S2 window, with those three fixed: portal.lava_found, then frame_cast, then lit, in at least 2 of 3 attempts. The sentinel arm against off, at n >= 3 each.

## 2026-10-07 06:02 [live] Stage 4 (deadline 07:25): FULL_to_nether, Commander + sentinel first, then the Direct arm

**Context.** Stage 4 asks for chained from-spawn attempts scored on Nether entry. `FULL_from_spawn` gates on the dragon, so an attempt that entered the Nether would still read as a timeout, and its spec's 4 h wall budget cannot be fitted into an 83-minute window. No stage passed tonight: S1 0/4, S1b 0/3, S2 0/5. The A/B (03:46-05:10) picked no winner.

**Options.** (a) Run `FULL_from_spawn` with `--igt-budget` and kill the attempt at the deadline. That ends in an unclean stop, and Nether entry is not the gate. (b) Add a segment with the same setup and a Nether gate, plus a `--wall-budget` override so every attempt ends itself before the deadline. (c) Chain stage segments (S1 -> S1b -> S2) with kits. That is not from-spawn, and S2 needs a scenario pool.

**Choice.** (b), additive only:
- `FULL_to_nether` in `rsg/live/spec.py`: `FULL_from_spawn`'s setup, objectives `ow.kit_complete` -> `portal.*`, gate `dimension = the_nether`, IGT 1800 s, wall 2700 s.
- `DirectorOptions.wall_budget_s` plus `--wall-budget` on `rsg.live run`.
- `tests/live/test_full_to_nether.py`; tests/live: 36 passed.

**Arms.**
- F1: Commander, which stays the default because the A/B was undecided, with the flagged `RSG_SENTINEL=1`. The sentinel was the only feature with a positive live proxy tonight (P6: no `find_lava` preemptions, and false alarms stay quiet). The S1 runs lost time to false-alarm `retreat_and_eat` no_threat replans. Variant 4: clean, and the fastest logs in S1 (N4, N5).
- F2, if time allows: the Direct hybrid on the same variant and flag, which gives the second architecture a from-spawn data point.

**How it will be judged.** The oracle milestone timeline per attempt (`night/timeline.py`): log, table, wpick, cobble, spick, iron_ore, ingot, bucket, fns, lava_bucket, obsidian, nether, with their IGT. Nether entry passes. Otherwise the furthest milestone and its IGT rank the arms, against S1's best (cobble at 370-516 s, no stone tools). n = 1 per arm: a direction, not a verdict.

## 2026-10-07 06:34 [live] F1 stopped. Root cause: stone variants are outside the icon vocabulary, and one unknown slot fails every craft

**Context.** F1 was the Commander with the sentinel, spawn v4. Its milestones (oracle IGT, s): log 30, table 107, wpick 124, cobble 169, the earliest cobblestone tonight (S1 best was 370). By about 700 s it held 24 cobblestone at y 50. Every craft after IGT 181 failed `motor.screen_unreadable` ("player slots unreadable before crafting") within 0.7-1.8 s: P2, P13, P14, P16 and P28, 5 times. The oracle shows granite first held at IGT 181, then diorite at 422 and andesite at 508. Staircases and tunnels dig whatever is in front of them. `ROUTE_ITEMS` (rsg/perception/hud/icons.py) has no granite, diorite or andesite, so those slots read UNKNOWN. `count_in` (rsg/motor/primitives/gui.py) returns None when any slot is UNKNOWN, by design: an unknown slot may hold the item being counted. Opus reasoned around it ("granite pocket", "a menu still open") for 20+ programs. No program could succeed while the player held granite.

**Options.**
- (a) Let `count_in` skip unknown slots. Rejected: it would count wrongly whenever the unknown slot holds the item.
- (b) Have the agent drop stone variants. That is a band-aid, and the Commander has no drop op.
- (c) Add the early game's incidental pickups to the vocabulary: the stone variants, saplings, seeds, sandstone, red sand, clay, lapis.

**Choice.** (c), in perception only. The items were added to `ROUTE_ITEMS`. Rows were added to the real-jar hotbar test (`test_real_jar_route_hotbars_read`: stone, granite, diorite, andesite, sandstone, seeds, three saplings, clay, lapis), and these read correctly at GUI scales 2-4 over gradient and dark scenes. tests/perception_hud_gui: 100 passed, plus 8 passed for the jar integration tests. F1 was stopped at about 800 s IGT. The rest of its wall budget (10 min) could not produce a craft, and F2 needed the time.

**How it will be judged.** In F2 and later from-spawn runs: no `motor.screen_unreadable` from crafts while the player holds stone variants, and spick/saxe on the oracle timeline after the first cobblestone. Debt: `count_in`'s all-or-nothing rule still turns any future unknown pickup into a craft blocker (DEBT.md).

## 2026-10-07 07:15 [live] Stage 4 result: no Nether entry; best result is the first stone pickaxe of the night (F2, Direct, IGT 915 s)

**Results** (oracle, IGT s):
- F1, Commander with the sentinel: log 30, table 107, wpick 124, cobble 169. Stopped at 1107 s on the vocabulary blocker (entry 06:34).
- F2, Direct with the sentinel and the vocabulary fix: log 29, table 83, wpick 103, cobble 425, coal 656, spick 915. Wall timeout at 2250 s, with IGT at 1188 s. 0 deaths in either run.

The vocabulary fix worked as judged: andesite and granite read as stacks in F2. It exposed a second unknown-slot source, the worn wooden pickaxe (DEBT 07:15).

**Decision.** No architecture change. n = 1 per arm, and both runs were bounded by the same perception defect, not by the policy. The Commander reached stone faster; the Direct arm was the only one to craft a stone tool. Next window, before any more from-spawn attempts:
1. A real-jar bench for low-durability tool slots.
2. A `count_in` that names unknown slots, or a tooltip read for them.
3. Then S1 with alternating arms, at n >= 3 per arm.

**How it will be judged.** With 1 and 2 fixed: no `screen_unreadable` craft failures in S1 or FULL runs, and stone tools within about 300 s of the first cobblestone.

## 2026-10-07 07:45 [steward] End-of-night coherence review: one seam, two candidate policies, no new mechanisms; cleanups limited to the provably safe

**Context.** Six tracks (live, direct, memory, sentinel, advantages, detector) built into one repo overnight. The review checked for duplicated mechanisms, interface seams, flags and their defaults, dead code and tests, and whether docs/ARCHITECTURE.md still described the system.

**Findings.**
- **No duplicated decision machinery among tonight's work.** Direct is a planner mode of the Commander and reuses its packet, memory, role clients, caller, meter, compiler, failure index and call log. Spatial memory and the search policy plug in through `SpatialHook` and a registered skill. The sentinel reuses the watchdog's hits, the reflex skills, the body lease and the executive's alarm pause. The advantages work sits in calculators plus flag-guarded hooks in three endgame skills.
- **One older parallel path remains:** the legacy `llm` policy (strategist + skill picker + vision spotter), still the CLI default. It shares only `rsg.llm` clients, `GameFrameKeeper` and the vision advisor with the Commander. It is kept as a comparison arm, not deleted: it is the only path that exercises the strategist and the gated OptionSet picker, and deleting a working arm before any arm passes a stage removes a comparison for no gain.
- **Overlapping danger and loop handling is layered, not duplicated** (ARCHITECTURE 0.4): one alarm watchdog, three movement-hazard checks at different granularities (motor walk, Direct `move`, Commander glance), and four no-progress detectors that measure different things. The thresholds are the debt, not the structure.
- **Red core test** (DEBT P1-1), **CLI default mismatch** (P1-2), **unreachable endgame flags** (P2-1), **survey frames reach no model** (P1-10), **scratchpad tooling** (P2-4).

**Options for the cleanups.** (a) Fix every finding now, moving owned files across tracks. (b) Only provably behaviour-preserving changes, everything else ranked in DEBT with its way out. (c) Docs only.

**Choice.** (b).
- Removed 10 unused imports in `rsg/commander/{monitor,compile,arbiter,packet,testing}.py` and `rsg/live/{spec,director}.py`. Each was checked to have no use and no importer re-exporting it.
- Corrected the `rsg.live` usage docstring (it listed `--arbiter llm|coded|random`; the parser also accepts `commander|direct`, `--commander-config` and `--wall-budget`).
- Added `rsg/live/timeline.py` (+ `tests/live/test_timeline.py`): the night's oracle milestone timeline as a tested package module, so the scoreboard and an outside reviewer read one definition of progress. It matches `night/timeline.py` on all 10 overnight S1 and FULL attempts. It also counts a milestone only when the item rises above the attempt's first sample, so kit items are not credited.
- ARCHITECTURE.md gets section 0 (as-built component map, policies, flags, danger and loop ownership, the night's result, the adoption rule) and corrected layer rows 1, 3, 4 and 5. DECISIONS.md gets the index above. DEBT.md gets a priority index (P0-P3).
- Not changed: the CLI default (a behaviour change for anyone running without `--arbiter`; it is the user's call), the boundary violations (owned files, documented CLI path, frozen core test), the survey store, and the flag mechanisms.

**Evidence.** Before the edits, tests/commander, live, supervisor, worldmodel, arbiter, runner and the core boundary test gave 1007 passed, 3 skipped, and 1 failed (`test_dependency_direction`, pre-existing; see DEBT P1-1). The same set after the edits: 1 failed (the same test), 1010 passed (+3 new timeline tests), 3 skipped. The rest of the suite (minus training, policy_vpt and policy_rocket, deferred by the memory gate) was run once for the review: 40 failed, 4098 passed. None of those 40 touch a file edited here. Their causes are in DEBT P0-2, which is new: the tracks ran only their own suites, so the portal and threat-sweep regressions went unseen.

**How it will be judged.** The reviewer can check each section-0 claim against the code paths it names. The P0 and P1 rows in DEBT.md should close in order. The next A/B should use `python -m rsg.live.timeline` and record every flag per attempt.

**Recommendation for the user (not done).**
1. Make `--arbiter commander` the `rsg.live` default, keeping `llm` as a named arm.
2. Fix DEBT P0-1 (unknown-slot crafting) and bisect P0-2 (a), the portal set-piece regression in the S2 skill, before spending live time on policy A/B.
   Make a full `pytest tests` run (memory gate permitting) part of every track's done-check, not only its own suites.
3. Then run S1 with Commander and Direct alternated, n >= 3 each, the sentinel ON in both arms (it is the only flag with a positive proxy), and spatial memory as the next single-flag A/B.

## 2026-10-07 09:30 [video] Every live attempt records `video.mp4`; raw PNG frames are pruned after 3 days

**Context.** The user wants to watch runs. The evidence layer kept only sparse PNGs (`frames/`, one per 10 s or per skill outcome, often full resolution) at 50-250 MB per attempt; the disk is 98% full (about 11 GB free).

**Options.** (a) Stream raw frames into one long-running ffmpeg (no JPEGs, but a crash leaves an unplayable file). (b) JPEGs for the whole attempt, encoded at the end (simple; an hour at 4 fps is about 1.4 GB of JPEGs). (c) JPEGs encoded in one-minute chunks by a background thread, the JPEGs deleted per chunk, the chunks joined by stream copy at the end.

**Choice.** (c), in `rsg/live/video.py`, hooked by the director (`_start_video` after the first frame, `_stop_video` after `_finish`, the record in `summary.json["video"]` and `video.json`).
- Sampling: `body.last_frame` at 4 fps, letterboxed to 960x540, with a caption strip (segment, IGT used, decision number, the last skill started). JPEG q80. A frame object repeated with the same caption is hard-linked, so it costs no new bytes. Late ticks are dropped. Above 3x load per CPU, sampling drops to 1 fps. Any error is counted and never raised.
- Encoding: H.264 with libx264 (veryfast, crf 26, yuv420p) under `nice -n 10`, written to a temp name and renamed. JPEGs are deleted only after a successful encode.
- Disk rules: nothing is recorded below 5 GB free; free space is checked at start and at every chunk. At most 150 MB per attempt: after each chunk, the sampling rate is fitted to the measured bytes per frame and the time left in the wall budget (floor 0.25 fps), and recording stops at the cap. The video always plays at 4 fps, so a lowered rate plays as a faster timelapse; the caption's IGT stays true.
- Flag `live.video`: ON by default because it is evidence, not agent behaviour. It is turned off with `RSG_LIVE_VIDEO=0` or `--no-video` (`python -m rsg.live run`, `rsg segment run`). `DirectorOptions.video` takes the flag, with None meaning the env value. Tests default it off in `tests/conftest.py`. It is not an `RSG__` variable because `Settings` forbids unknown keys and would refuse it.
- Retention: `python -m rsg.live.video prune [roots] [--days 3] [--dry-run] [--no-make-video]`. The director also runs it automatically after every attempt, as a low-priority daemon thread over its `out_root` (`DirectorOptions.video_retention_days`, None turns it off). For each attempt older than 3 days (by `summary.json` mtime) it deletes `frames/` and any leftover `video_frames/`. `video.mp4`, logs and summaries are kept. An attempt without a video first gets a timelapse made from its PNGs. If that fails, its frames are kept and reported.
- Older attempts: `python -m rsg.live.video timelapse <attempt>...` builds a 6 fps timelapse from `frames/*.png`. The caption is aligned to `oracle.jsonl` (IGT) and `decisions.jsonl` (decision count, skill) through the first frame's mtime.

**Evidence.** Tests: `tests/live/test_video.py` (14 tests with fake frames: encode and cleanup, hard-linked duplicates, the free-disk floor, no ffmpeg, the size cap, a raising frame source, rate fitting, timelapse captions, prune with dry run and keep, the director recording and not recording). The director suites still pass (29). Timelapses were made for the 20 night attempts in `live/night/attempts`: 40.7 MB in total for 2,576 PNG frames (1.9 GB of PNGs). On real night frames 10 s apart, H.264 at 960x540 measured about 41 KB per frame, the worst case; consecutive 4 fps frames compress better.

**How it will be judged.** Every attempt from the next live run should have a `video.mp4` of 150 MB or less, a `video.json` with `ok: true`, and no `video_frames/` left behind. The A/B results must not change: recording runs off the agent's thread and reads only `body.last_frame`.

## 2026-10-07 09:45 [progression] Progression context in the shared packet: a NEXT block from a milestone ladder, auto-landmarks, a skill record, a trimmed phase card

**Context.** The timelapse of the best overnight run (FULL_to_nether `20261007-063525-direct`, Direct policy) showed a model that saw the situation but did not know the next step. What the packet gave it at decision #76 (IGT 891 s): the whole `overworld_kit` phase card, the phase exit gate listed all at once (bucket, flint and steel, iron pickaxe, shield, stone axe, boat, bed, 64 cobblestone), F3, vitals, inventory, spotter targets, OFFERED skills, the objective stack, landmarks (world spawn only), AVOID lines, its own notes and the last 8 actions with their effects.

What it lacked:
- **No ordered next step derived from the inventory.** It walked a birch forest looking for "exposed stone" instead of digging 2-5 blocks down.
- **No concrete how-to for the current milestone, and no time targets.** It was 11 minutes behind a stone pickaxe and nothing said so.
- **No remembered stations.** The crafting table's position lived only in its notes.
- **No skill reliability.** It re-tried `craft` and `gather`, which kept failing. `gather item=#logs` compiled to `overworld.gather item=minecraft:birch_log` and failed with `no gather rule for minecraft:birch_log`.

Temporal support was only the IGT and day-tick lines plus supervisor deadlines it never saw. Memory was notes, landmarks and AVOID. Skills came only as the OFFERED list.

**Options.**
- (a) A longer phase card or more prompt text. The system prompt would change for every arm, and the model still has to derive the next step itself.
- (b) A new planner that issues the next step. This is a second decision system, against the program rule of one architecture.
- (c) Data plus code inside the existing pieces. A milestone ladder in `rsg/knowledge` is evaluated in code each decision against the inventory, phase, IGT and surroundings. It renders one short NEXT block in the SHARED packet, used by both the Commander and Direct. Landmarks go into the existing `CommanderMemory`. The card is the existing card, trimmed.

**Choice.** (c), behind `commander.progression_context`, which is OFF by default (`--commander-config '{"progression_context": true}'` or `RSG__COMMANDER__PROGRESSION_CONTEXT=1`).
- `rsg/knowledge/data/progression.yaml` holds 37 milestones from logs to the dragon:
  - Overworld kit: 19, on the structureless safe route. Portal: 6. Nether to the dragon: 12, coarse.
  - Each milestone has preconditions (`requires`), what it proves (`implies`), done conditions (inventory, weighted product counts, landmarks, supervisor milestone ids, dimension) and a cumulative IGT target. The targets fit the supervisor's deadlines (iron by minute 8, kit by minute 12, total within 90 minutes).
  - Each milestone also has situation-chosen tactics with an alternative when their skill is unreliable, late-fallbacks, cues, the actions that serve it, and the phase-card steps that concern it.
  - Eight general rules: creeper, low health, dusk soon, night on the surface, deep lava, hunger 6 or less, eat, and no bed in the Nether.
  - Hints for actions that keep failing.
  - The numbers follow the 1.16.1 jar fact-check:
    - A bed is usable from tick 12542 and surface monsters spawn from 13188 to 22812.
    - Iron is practically never above Y 64.
    - Sandstone and andesite/granite/diorite are not tool stone.
    - Topsoil is 1-6 blocks (usually 3).
    - No sprinting at hunger 6 or less.
    - Barter odds are 1.16.1's.
  - `rsg/knowledge/progression.py` holds the schema and the ordering validator, the lint (templates, rejected claims, card step indices, item and action names), and a pure evaluator (`Situation` in, text out).
- The NEXT block (`rsg/commander/progression.py`, `PacketContext.next_text`) comes right after MEMORY and stays at or under 250 tokens by `estimate_tokens`. It holds:
  - The current milestone with its target and pace ("behind by 11:21"), its progress, and 1-3 how-to lines chosen from the situation. For example, "Stone lies under 1-6 blocks ... mine_down target_y_min={y-6} ... Do not wander" when no stone is visible; "That is andesite: NOT a tool material" when the crosshair is on it.
  - The next two milestones, the rules that apply now, and up to three skill-record lines ("craft 0/3 ok ...; do not retry it unchanged: <hint>").
  - Lines are trimmed in a fixed order, so safety rules outlast pace and preview lines.
  - Done milestones are sticky for the attempt (ore in a furnace leaves the inventory) and are cleared by a death.
  - An unread inventory in the first 60 s of a fresh world counts as empty, and the block says it assumed this.
- Auto-landmarks (`ProgressionHook.observe`, every planner cycle and every packet):
  - The F3 targeted block or fluid adds a verified landmark at the exact cell: crafting table, furnace, chest, bed, nether portal, iron ore, gravel, lava, water.
  - Spotter sightings of lava, iron, gravel or water with a bearing and distance add unverified estimates.
  - A station is retired when it is picked back up beside its landmark, or when the F3 reads its cell as another block.
  - Merging is by kind and distance, with at most 3 code-observed entries per kind.
- Skill record: `CommanderMemory.note_skill` records every action, from the Commander's `_record_step` and Direct's `_record`. A failed primitive batch is charged to the action its detail names. Recording is always on (bookkeeping); it is shown only with the flag.
- Phase card: `_phase_card(phase, view)` keeps the entry, the exit, and only the current milestone's steps and fallbacks. The cached PHASE_CARD block therefore changes only when the milestone changes, not every call.
- The system prompts (`COMMANDER_SYSTEM`, `DIRECT_SYSTEM`) are byte-identical with the flag on or off, and the NEXT block describes itself.
- The offline arm: `replay_direct(cfg=CommanderConfig(progression_context=True, granularity="step"))` builds the same NEXT block and trimmed card.
- Root fix, ON (a bug, not behaviour): `GoalGraph.gather_rule` falls back from a missing per-item rule to a self-sourced sibling in the smallest item tag. `acquire.oak_log` now covers every log kind, and `overworld.gather` uses it.

**Evidence.**
- Tests, all run with an outer timeout:
  - `tests/knowledge/test_progression.py` (18). Covers lint-clean data; out-of-order requires rejected; targets against the phases.yaml deadlines; every overworld exit-gate item has a milestone.
    - The best-run state renders "now: stone pickaxe ... behind by 11:21" with the table at (-1984 51 123, 2b away), and 22 cobblestone does not count as a stone pickaxe.
    - Situation-chosen first-stone tactics (dig here, andesite, desert sandstone, cave), iron tactics by height and target with the minute-8 fallback, and the dusk/night/hunger/Nether-bed rules.
    - Sticky and `implies` semantics, portal and Nether milestones from supervisor ids, the worst-case token budget, and the trimmed card.
  - `tests/commander/test_progression_context.py` (9). Covers flag default and environment variables; NEXT placed after MEMORY with the table landmark in MEMORY of the same packet; landmark retirement on pickup and on a changed cell; fluid and spotter landmarks; the per-kind cap; the skill record and blame; sticky progress cleared on death.
    - End to end on the SimBody: Direct sees NEXT and the trimmed card with an unchanged `DIRECT_SYSTEM`; the Commander program mode sees NEXT; flag off sees neither.
  - `tests/skills_overworld/test_gather_any_log.py` (7). Every log kind has a rule, and `overworld.gather item=minecraft:birch_log` succeeds on the SimBody. Before the fix it failed with `no gather rule`.
- Suites:
  - tests/commander + tests/knowledge: 274 passed, 1 skipped.
  - tests/live + tests/arbiter + the overworld gather/kit/spotter suites: 375 passed, 1 skipped.
  - tests/core/test_import_boundaries.py: 3 passed.
- No live input was sent; the live A/B workflow `day1-p0` stayed the only driver.

**How it will be judged.** It needs a single-flag A/B (progression_context on vs off, same policy, S1 then FULL, n >= 3 per arm, alternated), plus the offline Direct replay over the saved decision points first.
- Adopt if the flagged arm:
  - Reaches the first cobblestone and the stone pickaxe sooner (`python -m rsg.live.timeline`).
  - Has fewer repeated failures of the same action (`skill record` unreliable lines vs AVOID counts).
  - Shows no rise in deaths, cost per IGT minute or invalid answers.
- Watch the PHASE_CARD cache-read tokens. The trimmed card should change about 10 times per Overworld run, not every call.

## 2026-10-07 10:05 [suite] Full-suite repair (DEBT P0-2, P1-1): root causes of the red tests, and the validation overlays are validated facts

**Context.** The 07:45 review found the full suite red (40 failures; tracks had run only their own suites). The program rule is a green full suite, offline (nothing sent to the game). Baseline this morning, run per directory with no test deselected (`training`, `policy_vpt`, `policy_rocket` included): 24 failed in the directories the bisect copy covered (21 portal set pieces, overlay, training-mode minter, scenarios catalogue) plus core boundaries 1, practice boundary 1, knowledge 2, endgame 4, nether 6 (the directory needs about 50 min: ten `xfail` bunker acceptance sweeps take 4-5 min each, so a 30 min per-directory timeout reads as a hang), survival 1. There is no git history for 10-06; `scratchpad/repo_prev` (a copy of the repo at 10-06 20:51) and the 10-04 commit were the bisect points.

**Findings and fixes (each with a test that fails before and passes after).**
1. **Portal set pieces (21 tests, `portal.prepare_pool` -> `motor.refused_underfoot`).** Not the 10-06 21:26-22:58 movement edits: the 20:51 snapshot fails identically, the 10-04 commit passes. The cause is in the skill: it stepped off its 2-block scaffold pillar with `walk_to(off, 0.4)`, and 0.4 accepts end points whose hitbox still overhangs the pillar column. The old gait glided past the goal and dropped; the continuous gait (10-06 afternoon) brakes on the goal and left the player standing on the pillar's edge, so every later dig ran one level up. Fix: `rsg.motor.geometry.column_fit_tol(width)` (0.5 - width/2 - 0.05 = 0.15: the whole hitbox inside the target column), used by the step-off, which now also settles and checks the feet dropped. The End climb's descent into its water column had the same bug (`_descend`, tol 0.3: "not back on the ground after the climb") and uses the same helper. Tests: `tests/skills_overworld/test_portal_step_off.py` + the 21 set pieces.
2. **Validation overlays (5 tests).** Decision below.
3. **Boundaries.** (a) `rsg.calculators.{eye_subpixel,precise_eye}` imported `rsg.perception.detector.camera`: the pinhole camera model is pure geometry over `rsg.core.units`, so it moved to `rsg/calculators/camera.py`; `rsg.perception.detector.camera` re-exports it (one implementation, no caller changed). (b) `rsg.worldmodel.search_bench` imported `rsg.skills.nether.geometry`: the offline bench moved to `rsg/commander/search_bench.py` (`python -m rsg.commander.search_bench`; DECISIONS 02:15 names the old path). (c) `rsg/training/hazard_collect.py` imported `rsg.practice`: the practice backend (`PracticeCollectBackend`, `run_practice_collection`, the `run` CLI) moved to `rsg/practice/hazard_collect.py` beside the other training adapters (`python -m rsg.practice.hazard_collect run OUT`; the queued detector marker was updated). (d) Found by the full run: `rsg/live/arena.py` and `rsg/live/bench.py` minted `SYNC_STEPPING` with `ruleset.require`, but `TrainingMode` is the only minter; they now call `rsg.practice.training.grant_tick_control`, which gets the token from `TrainingMode.sync_stepper` and grants it to the oracle client (behaviour unchanged: the training-mode bench test still freezes ticks).
4. **Threat sweep, perception lag (`magma_cube_lava` 0/10).** A motor bug, not the 03:10 aim fix: a lagged capture is stamped `lag` ticks in the past, and `walk_to`'s poll measured "elapsed" as live clock minus snapshot tick, so it never waited; the paused world never moved and every 1-block walk spun 3000 cycles in 3 ticks, then `motor.no_progress` ("could not reach the wall"). Fix: `_advance` waits the poll on the live clock and reads again whenever a capture shows no tick after the previous one. Now 10/10 with lag, pause tier unchanged. Test: `tests/motor/test_move.py::test_walk_waits_on_the_live_clock_when_captures_lag`.
5. **`nether.gold_boots` from ore.** A simulator bug exposed by the 10-06 motor rule "never re-open a crafting table": `RecipeBook.craft_from_inventory` (and two other sites) replaced the inventory's slot list, while an open `Window` reads the player slots through references to the old list, so an open crafting table kept showing the pre-craft inventory and the motor fell back to a manual craft with the block recipe. The lists are now updated in place. Test: `tests/body_sim/test_inventory_crafting.py::test_open_crafting_table_screen_shows_the_recipe_book_result`.
6. **Fact table drift.** Core `axe.iron.cooldown_s` became 1.11 s on 10-06 (1 / 0.9 attack speed) and wins over the nether module table's 1.1; the module table now says 1.11 too and the test expects 23 ticks (22.2 rounded up to a full charge).

**Decision: the 14 files in `data/validation_results/` are validated facts and stay where the design puts them.**
- Options: (a) keep them as shipped overlays and update the tests that encoded "nothing has run yet"; (b) treat them as experiment overlays and move them out of the shipped directory, restoring the recorded and conservative values.
- Choice: (a). The design (docs/modules/validation.md, "Decision policy") has one overlay location, written only by `rsg.validation` from runs on a verified 1.16.1 world, and a validated row wins in `FactBase.value()`. These rows came through that path (`ingest --write` of rsg-practice result documents; every cited `runs/validation/<V>/<run>/run.json` records `minecraft_version` 1.16.1, a `version_source` and status `completed`; `python -m rsg.validation lint` reports 0 problems). "Ships empty" was true only until the first run. Every live attempt overnight already loaded them, so (b) would also change live behaviour against last night's evidence.
- V02 was flagged for equal HP in both arms. The run records the shield raised at detonation (`blocking_at_detonation: true`) on every shielded sample and no block; in 1.16.1 bed, anchor and crystal explosions carry no source position, which a shield needs, so "not blocked" is the expected result, and it is the conservative direction anyway.
- Consequences in use: `fire_resistance.blocks_blaze_fireball` true (V04), `stronghold.portal_room_distance.never_within` 2 (V16), `golem.safe_pillar_height` 3 (V13), `blaze.fireball_damage_easy` 5.0 (V03) and the rest of `python -m rsg.validation status`.
- Tests: `test_shipped_overlay_directory_is_clean` now asserts no fabricated row (lint clean, version pinned, each row cites a run record, and the record, where present, is a completed 1.16.1 run naming that fact); the knowledge rendering tests check conservative rendering on the recorded base (`load_fact_base(include_overlays=False)`) and validated rendering on the shipped one; the endgame and nether fact-config tests expect the validated values. docs/modules/validation.md and the directory README say so.

**Evidence.** Before: 38 distinct failures (portal 21, facts 5, boundaries 3 incl. the training-mode minter, endgame 3 sims, nether 5 sims + gold boots, threat sweep 1), plus the 3 flaky sim-campaign tests the 07:45 run saw. After (all 30 test directories, 10:00-10:35, two lanes): 5470 passed, 97 skipped, 13 xfailed, 2 xpassed, 10 failed: 7 deterministic set-piece sims that also fail on the 10-06 20:51 snapshot (endgame 3, nether 4) and the 3 sim-campaign tests, flaky under load (2 of 6 runs today, 0 of 3 in isolation). Each is in DEBT 10:35 [suite] with its traced cause.

**How it will be judged.** The full suite, run per directory with generous timeouts (`tests/skills_nether` alone needs 26-50 min), is the done-check of every track. A new validation run that changes a value shows up in the fact-config tests by design.

## 2026-10-07 10:10 [progression] Offline replay of 20 saved decision points: NEXT on vs off, and four wording fixes

**Context.** Before the live single-flag A/B, the 09:45 entry asked for an offline replay. Points: 20 saved calls from last night where the agent wandered, repeated a failing action or ignored the next milestone. They are F2 run (FULL direct) #2 5 22 27 28 57 65 76 94 138, S1b direct #2 18 41 82 104, S1 direct #6 9, and S2 Commander #11 21 32 (program schema). The OFF arm is the saved request exactly as sent. The ON arm is the same blocks plus NEXT after MEMORY, the trimmed card, and MEMORY landmarks re-rendered. Hook state (sticky milestones, auto-landmarks, skill record) was replayed call by call from the attempt's own logs: request blocks, `agent_view.jsonl`, and `commander.jsonl` `direct_action` / `step` rows. Each arm was re-asked twice with the same role and model as live (Sonnet routine, Opus escalation; claude_code). The system prompts matched the saved `system_sha`. A blind Opus grader saw a rubric written before any answers and the shuffled answers with the word NEXT redacted. Harness: `scratchpad/progeval/` (build.py, run.py, judge.py, rubric.json); not in the package.

**Result (80 + 40 calls, 0 errors, same input tokens: OFF 10980 mean, ON 10896).**
- OFF: right milestone 35/40, tactic 37/80 (46%), repeats a failing action 17/40, wanders 7/40.
- ON as built at 09:45: 40/40, 64/80 (80%), 5/40, 0/40.
- ON after the fixes below: 40/40, 68/80 (85%), 2/40, 1/40.
- Biggest gains: the "find stone" points (F5, F22, F27, F28). OFF re-ran spawn_survey, look_around or walked for exposed stone (0/16). ON ran mine_down where it stood (16/16). Mountain descent (B18, B41) also improved.

**Fixes (from the ON failures, not the OFF ones).**
1. Craft ping-pong (F94: craft's hint said craft_item, craft_item's said craft, both failing with screen_unreadable). A new `When.failing` key (all listed actions unreliable this attempt; `render_next` fills `Situation.failing` from the skill record) drives two first tactics on stone_pickaxe:
   - table still held: place it on open floor, use it, check the grid, one craft_item;
   - otherwise: change the setup once (close screens, move or drop an odd or held item, reread, one craft_item), then fill the grid by hand with click_slot.
   `skill_lines` replaces a hint that names another unreliable action with "its usual alternative X fails too; change the setup, not the call". F94 went from 1/4 to 3/4.
2. Hand staircase pitch (B82: "look dpitch=60" is relative, and the model levelled its view and tunnelled at Y 79, 0/4). The lines now say: mine ahead at pitch 0, ~35, then ahead-below at ~60, move forward 1, and dpitch = wanted pitch minus the F3 pitch. B82 went to 4/4.
3. Portal (C32: "do: goto ... then build_portal" next to "build_portal 0/3, do not retry"). The portal_frame tactic now names `skill: build_portal` with an alt that acts on the reason (no_lava: find_lava first; gate_blocked: goto the pool, wait, one try). C32 went from 0/4 to 3/4.
4. Logs (F2: the frame showed birch trunks, the detector was off, and NEXT said "No trees seen: walk 30 blocks"). Added a forest-biome tactic, and the fallback now says "Code sees no tree (check the frame yourself)". Both arms already gathered at F2, so this is a correctness fix the grader cannot score.

**Not changed.** B41: on a mountain slope at Y 101, 3 of 4 ON samples walked downhill toward a river instead of digging. The rubric called that wandering, but walking down a gentle slope loses Y quickly. A mountain-descent tactic is left in DEBT and not tuned on one point. F65 (table placement geometry) scores the same in both arms.

**Tests.** `tests/knowledge/test_progression.py` +3 (craft ping-pong, forest biome, failing build_portal) and the staircase assertion updated. Commander + knowledge suites: 277 passed, 1 skipped. The flag stays OFF. The live A/B (S1 then FULL, n >= 3 per arm) is still the adoption test.

## 2026-10-07 10:30 [review] Adversarial review of the progression context and the attempt video: 9 defects fixed, flag stays OFF, video stays ON

**Scope.** Ladder logic against inventory states (partial kits, lost items, deaths), the NEXT token budget, cache-prefix stability, oracle data in the packet, the birch-log gather fix, the video recorder's safety, tests. Nothing committed; no game input.

**Found and fixed (progression, all behind `commander.progression_context` except the gather and memory fixes).**
1. *Lost kit in a later phase.* With the phase floor, a portal-phase agent that lost its bucket (or everything, after a death) got "now: water bucket ... fill the bucket" with no bucket: `upcoming` fell back to the first not-ready milestone. Now `Ladder.rebuild_root` walks back through not-done **inventory** requirements across phases ("now: bucket [bucket, lost kit of overworld_kit, rebuild it]", no world-start pace or 'late' line). The walk stops at ledger-, landmark- or dimension-only milestones, so a segment that starts mid-route (S4b pearls with no earlier ledger milestones) keeps its own milestone.
2. *Broken tools stayed done.* Done is sticky, and nothing proves a pickaxe once it breaks (stone: 131 blocks; staircase to Y 45 + 64 cobblestone + tunnels exceeds that before the iron pickaxe). `held: true` on stone_pickaxe and iron_pickaxe: the hook drops them after 3 straight inventory reads without them (`HELD_MISSES`; one misread is not a loss).
3. *Deaths between packets.* Sticky progress was cleared only when a packet saw the death screen; a fast respawn could skip it. The planner's `Death` handler now calls `ProgressionHook.on_death`, and NEXT adds "died m:ss ago: dropped items despawn 5:00 after it; a death recovery goes first" for 300 s IGT.
4. *A far station counted as near.* "craft at the table (... 1673b away)". `When.landmark_within` (32 blocks for table / furnace tactics, 150 for water); beyond it the "make a table from 4 planks" line shows.
5. *Fresh-world assumption outside the first phase* is gone (only `overworld_kit` / no phase).
6. *Phase-card cache flap.* One unread inventory flipped the cached PHASE_CARD block from trimmed to whole and back. The hook keeps the last milestone while the inventory is unread.
7. *Auto-landmarks could lock out the CoordinateBook* (27 verified auto entries possible, `MAX_LANDMARKS` 32, eviction only of unverified ones). `_new_lid` now evicts the oldest `auto` entry next; CoordinateBook entries are never evicted. (Shared memory code, flag-independent, only reachable when auto-landmarks exist.)
8. *Interrupted actions charged to the skill record* (DEBT 10:10): `note_skill` treats `interrupted (...)` reasons as neutral.
9. *Birch fix over-generalised* (flag-independent). The smallest-tag search also lent `acquire.gold_block` ("mine with an iron pickaxe") to every `piglin_loved` item (gold ingots, golden boots, nether gold ore) and the Overworld oak rule to Nether stems. Borrowing is now limited to chop rules inside `minecraft:logs_that_burn`.

**Checked, no change.** NEXT budget: 20k fuzzed situations (random inventories, phases, rules, failing skills) never exceed 250 estimated tokens and always keep the "now:" line. Oracle: the hook reads only the agent's WorldView, the F3 readout, spotter spots and CommanderMemory (no oracle.jsonl, no arena state); the replay builds views from `agent_view.jsonl`. System prompts unchanged by the flag. The PHASE_CARD block changes only at milestone changes (now also not on unread inventories).

**Video (ON by default, unchanged).** Fixed: (a) free disk was re-checked only per 240-frame chunk, i.e. every 16 min at the fitted 0.25 fps; now every 60 s wall (`disk_check_s`), and the partial chunk is still encoded; (b) retention `rmtree`'d all of `frames/` (a JSON sidecar was found in one live attempt's `frames/`); it now deletes only `*.png` in `frames/` and `*.jpg` in `video_frames/` and removes folders only when empty; (c) an attempt without `summary.json` is aged by its frame folders, so `prune --days 0` never touches one still recording; (d) the encoder subtracted `dir_bytes` (hard-linked duplicates counted again) from the raw byte count, under-counting toward the 150 MB cap; it now subtracts the bytes the sampler wrote. `stop()` already runs in `asyncio.to_thread`; the sampler never blocks the agent.

**Tests.** +4 ladder, +5 hook / memory / skill record, +5 gather (gold, stems), +3 video. Commander, knowledge, overworld skills, live, arbiter and core suites: 915 passed, 2 skipped (before the last 2 tests were added; the targeted files pass after).

## 2026-10-07 10:45 [tree] Objective tree: code owns the tree, the model steers it with checked edit ops (design; flag `commander.objective_tree`, OFF)

**Context.** The user wants the master model to get the best-structured I/O possible: objectives with sub-objectives, kept as a tree that is revised and walked as the run progresses. Two kinds of evidence say who should own it:
- A goal graph walked by code reached diamonds in about 66% of runs. One kept by the model, from the same sources, reached them in 0%.
- Last night two model-kept plans drifted. The table's location lived only in the Direct notes, and one failing step was repeated about 20 times.

The NEXT block (09:45, 10:10, 10:30) already computes the current milestone from evidence. What it lacks:
- No branches or alternatives.
- No per-objective attempt or failure history.
- No way for the model to change the plan except free notes.

**Options.**
- (a) The model keeps the tree in its notes. This is what drifted.
- (b) Code keeps the tree and issues the steps. This is a second decision system, and it ignores what the model sees in the frame.
- (c) Code owns the structure, the status, completion from evidence, dependency order, failure counts, deadline switches and reopening. The model steers through six checked ops: `choose`, `abandon`, `split` (from known templates only), `order` (ready siblings only), `note` and `expand`. It can never mark a node done.

**Choice.** (c), designed in docs/OBJECTIVE_TREE.md. Key points:
- **One data source.** progression.yaml milestones, phases.yaml phases, deadlines and fallbacks, and goal-graph steps for item milestones are the node templates. The YAML gains optional `routes`, `splits`, `procedures` and `budget` keys, which NEXT ignores.
- **Active selection reuses `Ladder.upcoming`**, so the tree and NEXT agree.
- **Deadlines stay with the supervisor.** The tree follows `DeadlineExpired` and `FallbackTriggered`.
- **Repeats are capped.** A node is flagged stuck after 3 failures with the same reason, or when its attempt budget runs out. That triggers Opus once. If the model has not steered after 2 more decisions, code applies the first allowed template or route. This caps a repeat streak at about 5.
- **The TREE block** (at most 300 tokens) replaces NEXT when the flag is on.
- **Flag off:** the packet, the prompt prefix and both wire schemas stay byte-identical.

**How it will be judged.**
1. An offline replay with three arms (OFF, NEXT, TREE) on the 20 points from 10:10, plus a call-by-call sequence replay of the long repeat streaks. Gate: TREE does not score below NEXT, op validity is 80% or higher, and the longest same-failure streak is 5 or fewer.
2. Then a live single-flag A/B, NEXT vs TREE: S1, then S1b, then FULL_to_nether, with n of 3 or more per arm, alternated.
   - Adopt on earlier stone pickaxe, iron and portal times and a shorter longest same-reason streak.
   - Deaths, cost per IGT minute and invalid answers must not rise, and op rejections must stay below 20%.

Nothing built yet. No game input.

## 2026-10-07 11:25 [tree] Objective tree built behind `commander.objective_tree` (OFF); flag-off prompts, schemas and packets unchanged

**What was built** (docs/OBJECTIVE_TREE.md 11 lists every change against the 10:45 design):
- `rsg/knowledge/objective_tree.py` (pure) builds one tree per attempt from progression.yaml, phases.yaml and goal-graph steps. That gives 9 phases, 37 milestones and 5 OR milestones, with the default routes chosen by code.
- Code owns every status: evidence-only completion (verified landmarks only), sticky done and `implies`, held-tool loss, death reopening with a death-recovery leaf, deadline route switches with locks, auto-unblock, late and stuck flags, and code steering after 2 unsteered decisions.
- The model steers with 6 checked ops in an optional `tree` field on both wire schemas. A rejected op is reported on the next TREE block and never costs a repair round.
- `rsg/commander/tree_hook.py` puts the TREE block in NEXT's slot (at most 300 estimated tokens). It charges results to nodes and writes `tree.json`, `tree.md` and `tree_status` / `tree_op` rows. With the flag on, the system prompt gains a TREE OPS section of about 250 tokens.

**Choices made while building:**
- Procedure steps bind their position when they become active, not at split time.
- Split steps aim at milestone-specific patterns (`aim`).
- OK aiming primitives do not spend the attempt budget.
- `serves` naming a node off the active path charges that node.
- `abandon` on a split drops the split. On a goal-graph step it is rejected.
- Code steering tries an untried procedure first, then drops a failing split, then switches route, then blocks.
- Low-confidence screen types count as evidence: the night run had 519 such `crafting_table` reads. Stale ones do not.

**Evidence:**
- Tests: 25 pure unit tests and 9 hook / SimBody tests (both policies, flag on and off).
- 20,000 fuzzed trees all rendered at or under 300 estimated tokens, with the path line always kept.
- The tree's done set equals the ladder's done set over 400 fuzzed situations.
- Hashes of the prompts, the 3 schemas and the NEXT / no-hook packets are identical before and after the build.
- In a counterfactual replay of the best run, the longest same-reason failure streak on a node was 2. Code split the stone pickaxe at decision 58, and the TREE block at decision 76 names the stuck `craft` step and its options. The block is in docs/OBJECTIVE_TREE.md 11.

**Flag stays OFF.** Next is the offline three-arm replay gate, then the live single-flag A/B (docs/OBJECTIVE_TREE.md 10). Nothing was committed and no game input was sent.


## 2026-10-07 11:40 [slots] P0-1: one unreadable slot never blocks crafting; worn tools and early pickups read; an offline icon bench

**Context.** F1 lost about 900 s IGT and F2 about 190 s because one player slot read UNKNOWN and `count_in` (rsg/motor/primitives/gui.py) then failed every craft with `motor.screen_unreadable` (entries 06:34, 07:15). F1's slot held granite (vocabulary, fixed 06:34). F2's slot held the wooden pickaxe, and the cause was not known.

**Root cause of F2's unknown slot (found today, confirmed on F2's own frames).** The pickaxe was two uses from breaking. Vanilla draws the coloured top row of the durability bar `round(13 * remaining)` wide, so below 1/26 of its durability only the 13 x 2 black strip is left. `detect_durability` refused a bar with no coloured pixel ("indistinguishable from a dark icon edge"), so the strip was not masked and broke the icon match. Evidence: F2's 0.5x evidence frames, upscaled 2x (exact centre samples at GUI scale 3), read the pickaxe UNKNOWN in all 7 frames after IGT 725 s with the old reader, and `wooden_pickaxe` in all 7 with the fix. The black-only strip is visible on the frames.

**Options for the motor.** (a) `count_in` skips unknown slots: rejected (06:34) because a skipped slot may hold the counted item and the count would be wrong. (b) Read the tooltip of every unknown slot: costs a hover and a read per slot and still fails for unknown icons. (c) Set the slot aside, name it, count the other slots, proceed only when the inputs are certainly present, and count the result only over slots readable before and after.

**Choice: (c), in the motor layer, plus three perception fixes. No new subsystem, no flag (these are fixes).**
- Motor (`rsg/motor/primitives/gui.py`). `readable_player_slots` re-reads a slot that reads UNKNOWN up to `capture_retries` times, then sets it aside (`PlayerSlots`, by position in `player_ids()`, so the same slot is set aside on the inventory and crafting-table screens). `craft` then proceeds only when `missing_inputs` finds every recipe input in the readable slots (overlapping tags are checked together). Otherwise it fails `motor.screen_unreadable` naming the slot (`hotbar[7]`) and the missing input. Before and after are counted over the same readable slots, so an item already in the set-aside slot can never count as made, even if that slot becomes readable during the craft. `smelt` and `furnace_collect` do the same. Results carry `unknown_slots` and `unknown_positions`. Chest transfers stay all-or-nothing, because a transfer may need the unknown stack. `read_full_inventory` still fails on a partial read and now names the slot ids.
- Perception (`rsg/perception/hud/slots.py`, `counts.py`, `icons.py`):
  1. **Spent bar.** After a failed match, a black-only strip is tried as a mask, and the result is kept only for a damageable item (`damageable()`). The bar is now looked for under the hover highlight too.
  2. **Dark single items in the hotbar.** A translucent hotbar slot passed the empty fast path under any dark icon: a lone coal, nether brick or dark oak log read EMPTY at confidence 0.86 over a bright scene. When dark pixels are present the full match now decides. Over a dark scene the existing 0.5 cap (below the world model's 0.6 slot floor) still applies, so the read stays fail-closed.
  3. **Light icon pixels at count 1** (feather, string, prismarine). White icon texels next to grey ones were taken for a damaged digit. They now pass only when the recognised icon predicts every such texel and its shadow neighbour. The existing damaged-digit tests still pass.
  4. **Vocabulary.** 94 items were added to `ROUTE_ITEMS`: stones and soils, the 14 flowers, plants, seeds, foods, mob drops, ore drops, fish and milk buckets, wool of the natural sheep colours, chest-loot gear and the 1.16.1 barter items not already present. 222 of 225 vocabulary items get a jar-derived template. The 3 without one (bed, chest, shield) are `builtin/entity` items that need captured templates (DEBT).
- **Bench** (`rsg/perception/hud/icon_bench.py`, `python -m rsg.perception.hud.icon_bench`). Synthetic part: every vocabulary item is rendered from the user's jar, in the hotbar over gradient, dark and bright scenes and in the inventory screen with one highlighted slot, at GUI scales 2-4, with counts 1/7/16/64. Damageable items are drawn at durability 1.0 down to the spent bar, and empty slots are scored too. Real part: 30 labelled game frames from the evidence and practice captures (`data/perception/icon_bench_labels.json`, labelled by eye and checked against the oracle where one exists; the frames are not in the repo). Outcomes are ok, unknown, empty (an item read as empty) and wrong. A read below confidence 0.6 is scored unknown.

**Results** (per-item tables: `python -m rsg.perception.hud.icon_bench --frames <live evidence root>`).
- **Real frames:** 236/251 slot reads ok, 0 wrong, 0 item-read-as-empty. Wooden pickaxe 20/20; it was 12/20 before the spent-bar fix. 22 items are 100%. The unknowns are white_bed 0/8 and chest 0/4 (no template), plus 3 empty hotbar slots over dark scenes capped at 0.5 (by design).
- **Synthetic (jar):** 17483/18144 ok (96.4%), 0 wrong, 0 item-read-as-empty, and every damageable item 100% at every durability. Before the hotbar fixes the same bench had 114 item-read-as-empty reads (coal 71%, gray wool 71%, dark oak log 75%), and string read 67%, feather 83%, prismarine 79%. Remaining unknowns, all fail-closed:
  - dark items in the hotbar over a dark scene (0.5 cap);
  - black wool in the hotbar, 21%: a near-uniform black icon cannot be told from a dark world through the translucent slot;
  - 7 block items under a hover highlight at GUI scale 2 (3/72 each).
- **HUD read time** at GUI scale 3: unchanged on gradient, bright and dark scenes (10, 19 and 22 ms); noise scenes go from about 22 to about 50 ms.

**Tests.**
- `tests/motor/test_unreadable_slots.py` (6, SimBody with the new `SimConfig.unreadable_items` knob): granite does not block planks or a hand-made table; F2's worn pickaxe does not block the stone pickaxe; hidden inputs fail by name; a slot that becomes readable is never counted as made; smelting sets the slot aside, or fails by name.
- `tests/perception_hud_gui/test_icon_coverage.py`: 15 synthetic tests, plus 2 opt-in tests (the jar bench, and the real-frame bench via `RSG_ICON_BENCH_FRAMES`).
- Every new regression test fails with its fix removed (checked by monkeypatching each fix out).

**How it will be judged.** In the next S1 / FULL runs: no `motor.screen_unreadable` craft failures while the readable slots hold the inputs, a worn tool reads by name until it breaks, and the bench stays at 0 wrong.

## 2026-10-07 11:55 [tree] Offline three-arm replay (OFF / NEXT / TREE): the gate passes after 5 tuning fixes, TREE ties NEXT, flag stays OFF

**Context.** The 11:25 build left the gate in docs/OBJECTIVE_TREE.md 10 to run: TREE must not score below NEXT on the saved points, op validity must be 80% or higher, and the longest same-failure streak must be 5 or fewer. The coordinator also asked for 5 to 10 harder points that need a branch choice or giving up on a branch.

**Setup.**
- 28 points: the 20 from 10:10, plus H1 to H8: S2 050818 #30, 054323 #21, 053300 #41; FULL Commander #37 and #64; S1b Direct #60 and #108; FULL Direct #152.
- Three arms, two samples each, with the live role and model (Sonnet routine, Opus escalation; claude_code).
- A blind Opus grader used a rubric written before any answer (the 8 new entries too). The tree field was hidden, and NEXT, TREE and node ids were redacted.
- A second Opus pass, not blind, graded the ops.
- Harness: `scratchpad/treeeval/`; it is not in the package. Details and the full table are in docs/OBJECTIVE_TREE.md 12.

**Results.**
- **First TREE round:** tactic 53/80 (66%) against NEXT 65/80 (81%) on the 20 points. Op validity was 15/24 (62%). This failed the gate.
- **Causes, from the TREE failures:**
  - Under a split, the block showed only the procedure's generic line. F22 and F27 lost "dig here" and went looking for exposed stone (0/8).
  - In 4 of the 6 S2 runs, code split the surface-lava route into a hand staircase beside a pool in view.
  - 6 of the 9 rejected ops were notes over 120 chars, and 2 were relative ids the block itself prints.
  - The model could not take back a milestone that code had blocked (F94).
- **Harness bug, fixed in the harness:** a landmark verified later stayed unverified. That kept `lava_found` open in S2 for the tree only.

**Fixes.** All of these are behind the flag. NEXT, the flag-off prompts, the schemas and the packets hash the same as at 11:25.
1. A procedure or goal-graph step's `how` puts the route's (else the milestone's) situational tactic first, then the step.
2. `Route.splits`, optional and linted: `surface_lava` has none and `cave_lava` has `hand_staircase`. The model's `split` obeys the same list.
3. A long note is cut at 120 chars and accepted.
4. Relative ids (`.s.x`) resolve under the active milestone.
5. `order` on a ready sibling that code blocked unblocks it.

The TREE OPS wording was updated to match. It is 299 estimated tokens.

**Tuned TREE round** (OFF and NEXT keep the same answers; every point was graded again blind):

| | OFF | NEXT | TREE |
|---|---|---|---|
| Right milestone | 49/56 | 56/56 | 55/56 |
| Tactic, 20 points | 40/80 (50%) | 65/80 (81%) | 66/80 (82%) |
| Tactic, hard 8 | 17/32 (53%) | 22/32 (69%) | 22/32 (69%) |
| Repeats a failing action | 16/56 | 6/56 | 8/56 |
| Wanders | 8/56 | 3/56 | 0/56 |
| Mean input tokens | 11904 | 11339 | 12194 (+855 over NEXT: the TREE OPS section and a block about 50 tokens longer) |

- **TREE ops:** 26/26 accepted. 20 of 56 answers carried ops: 17 notes, 4 splits, 4 chooses and 1 order. The grader called 34/40 sensible, with no 0 scores.
- **Counterfactual sequence replay** of all 23 night attempts: the longest same-reason streak on one node is 4, with 58 stuck episodes and 45 code steers. The TREE block is at most 300 estimated tokens.

**Reading.**
- The gate passes, but TREE ties NEXT at single decisions. It does not beat it.
- The tactic text is the same source, so that is expected. The wins on B41 and H6 (4/4 against NEXT's 1/4 and 0/4) came with the same advice lines in both arms, so they are probably sample noise or the tree's tries framing.
- Over NEXT, the tree adds structure across decisions: tries per node, chosen routes, capped repeats and the model's ops (correct `choose surface_lava` at H1, `split manual_grid` at F76, `split place_table_craft` at H4). Only the live A/B can test that.
- Since 11:40 [slots], the craft-loop root cause (one unreadable slot blocking crafting) is fixed. The craft points (F65 to F138, H4, H5, H8) will look different live.

**Tests.** +3 tree tests (route-scoped splits; how under a split; order unblocks and relative ids), and the note test was updated. Commander and knowledge suites: 323 passed, 1 skipped. The golden flag-off hashes are unchanged.

**How it will be judged.** It goes next to the live single-flag A/B (docs/OBJECTIVE_TREE.md 10): NEXT against TREE on S1, S1b and FULL, n of 3 or more, alternated, with `day1-p0` as the driver. The flag stays OFF. Nothing is committed, and no game input was sent.

## 2026-10-07 12:10 [tree] Adversarial review of the objective tree: 5 defects fixed behind the flag; the flag stays OFF

**Scope.** Checked one data source, completion from evidence only, abuse and loops through edit ops, deadlines, deaths and lost items, token size, cache stability, flag-off byte identity, no oracle data, and the tests. The ops were probed with scripted model behaviour; no model calls.

**Held up.**
- **One data source.** Nodes come from `progression.yaml` (milestones, routes, splits, aim, procedures), `phases.yaml` (budgets, fallbacks) and goal-graph steps. There is no second ladder. The only hard-coded id is `dragon_killed`, which closes the root.
- **Evidence only.** No op path sets `done`. Completion comes from `Ladder.done_set` and procedure `done_when` over code readings with verified landmarks, plus "the plan no longer needs it" from the inventory goal-graph plan. `serves` charges a node but never completes it.
- **Flag off.** The schemas take `tree=False`, the system prompts are the base constants and `next_name` stays "NEXT". The flag-off tests pass. `dsl.py` imports `TreeOp` at module level, which is an import only and does not change behaviour.
- **No oracle data.** The hook reads view, F3 and memory, and the replay arm reads `agent_view` rows.
- **Size.** The block is capped at 300 tokens, and the path line is never cut. `expand` adds up to 600 once.

**Fixed (all under `commander.objective_tree`).**
1. **A no-op `order` laundered STUCK.** Re-ordering the already-active milestone cleared the stuck flag every 60 s. The probe gave 36 same-reason failures and 0 code steers. Such an order is now rejected ("already first"). An order only counts as steering when it changes what comes first or unblocks a node.
2. **Code flip-flopped routes forever.** The probe went surface_lava, cave_lava, surface_lava and so on, with a 30-failure streak and no block. Nodes now count stuck episodes (`stuck_n`), and the count resets when the milestone's progress key changes. A route stuck `STUCK_EPISODES` (2) times with no new evidence is skipped by code's route switch and the milestone-alive check, and goes last in `_descend`. The same probe now blocks after 4 switches.
3. **A model `choose` flip-flop** went 8 of 10 accepted with a 17-failure streak. `choose` now rejects such a route ("stuck 2 times with no new evidence since"). A deadline still overrides.
4. **Double death.** `monitor.igt_s` returns 0.0 when the clock is unknown, so the bus path's 0.0 defeated the 10 s dedupe, and the death and the failed try were counted twice. `on_death` now treats IGT 0.0 or below as unknown and dedupes on the death episode (`_death_seen`) as well as on time.
5. **A deadline switch left its milestone blocked.** `on_fallback` now unblocks the milestone and the chosen route, and clears the route's window and stuck count.

**Tests.** +4: no-op order, route flip-flop for code and choose, deadline unblock, clockless double death. Tree, knowledge and progression suites: 209 passed and 1 skipped. Commander suite: 142 passed.

**Not re-run.** The 3-arm offline replay. The fixes only change multi-decision behaviour, and the replay's single-decision points start from a fresh tree. The 23-attempt sequence replay (streak 4) was not re-run.

**Verdict.** Fit for a live A/B, not for default ON. The flag stays OFF until a live A/B of TREE, NEXT and OFF on S1, then FULL, with 3 or more runs per arm, alternated, and `day1-p0` as the driver. Nothing is committed and no game input was sent.

## 2026-10-07 14:00 [bugs] Cheap high-impact bugs from the night: 7 root-cause fixes (on) and one bench (not adopted)

**Context.** MORNING_REPORT section 7 item 3 and DEBT P1-4, P1-6, P1-8, P1-9, P1-10 list defects that held back both policies on S1 and S1b. The first agent on this step was killed mid-edit by the 13:03 kernel panic (it left `rsg/commander/planner.py` calling an unimported `unavailable_ops`, a NameError in `tests/commander/test_live_director.py`). Its edits were reconstructed from its transcript and checked file by file: each was completed or reverted, and every fix below has a test that fails without it. All offline; no game input was sent; nothing is committed.

**Fixes (on by default: each repairs observed live behaviour; none is a new behaviour behind a flag).**
1. **F3 unreadable on snow (P1-6, perception).** `rsg/perception/overlay/f3.py` decided "outside every box" per font column from the box-top row only. A column whose top row lands on mid-tone scenery (stone, a trunk) with bright snow below joined the text segment, and the line was lost ("dimension unknown" on the v1 snowy peak). New `_BandOut`: when a segment has leftover ink, the whole band is checked lazily; a unit block that is neither box nor text grey puts its column outside. Bench: the night's real F3 lines re-rendered with the jar font over 840 crops of real night frames: all four fields read 796 -> 835; dimension 826 -> 838, xyz 819 -> 840, facing 830 -> 837, block 833 -> 840; no wrong value. Test `tests/perception_overlay/test_f3_bright_scenery.py` (the second test shows the old top-row rule losing the line).
2. **Eating with no food (P1-4, skill + arbiter).** One held-food reading for everyone: `rsg.knowledge.foods.held_counts` / `food_held` (hotbar slots plus a known inventory ledger; the motor `eat` primitive now uses the same union). `survival.eat` fails `survival.no_food` before its hostile check when a known inventory and the hotbar hold nothing the food table would eat (night: 20 of 21 eat failures were `perception_unknown`, which reads as a retryable perception problem). The coded scheduler's `hungry` safety rule and its pre-fight swap no longer pick `survival.eat` then (`CodedScheduler.no_food`); an unknown inventory still eats (unknown is not "no food"). Tests: `tests/arbiter/test_coded_no_food.py` (4), `tests/skills_survival/test_eat_sight_threats.py` (+1).
3. **Threat response running its whole budget with no mob (P1-9, survival).** New table row **T3s**: every cue a bare hit (no class, kind or subtitle) at least `threat_stale_hit_s` (30 s) old, no health lost since the cue, and an OK subtitle reading with no hostile line, is "no threat" at once (I1: the same fall-as-hit cue was re-offered and re-ran the 120 s blind seal three times, 360 s). The first agent's other attempt, **T3q** (a short still listen before sealing on the first response), was **reverted**: in a 1-wide tunnel with a zombie the listen let it close in and the player died where the plain T3 seal survived (seed 6, zombie 8.5 b away). So the first response to an unexplained hit is unchanged (DEBT). Tests: `test_threat_table.py` (+2 T3s rows), `test_threat_parts.py` (+4: a re-offered hit ends in < 100 ticks and builds nothing; a fresh, hurt-since or classed cue is not stale).
4. **No-progress guard cutting the first gather (commander monitor).** Count-mode `no_progress` now also counts, within its window: a step down of 1 block or more (a staircase step is 1.41 b of travel, under the 1.5 b rule; progression replay ACT #25 / #34); a block broken that dropped nothing (the F3 targeted block vanished while the player stood still, <= 0.3 b and <= 3 deg: snow by hand on the v1 peak); and one grace of half the window per episode while the crosshair is on a block (N4: the first birch log arrived about 1 s after the 20 s cut). A turn is never a break; a step with nothing broken, gained or descended still trips. Tests: `tests/commander/test_monitor.py` (+5).
5. **Telling the planner what cannot work here (P1-10, commander).** `OpSpec.needs`; `spawn_survey` needs `detections`. `rsg.commander.dsl.unavailable_ops(view, floor)` names ops whose channel reads below the skills' floor (`RiskPolicy.min_perception_confidence` in force, wired as a callable into `PacketContext.min_confidence`). The packet adds one line, `UNAVAILABLE now (do not plan; skipped if planned): spawn_survey: needs the detection channel at conf >= 0.80; it reads ok at conf 0.50 (no trained detector weights)` (about 40 tokens, only while something is unavailable), and the planner skips an optional unavailable step at compile time (a `SKIP` line, no call, no repair); a program of only unavailable steps goes back with an error. Without detector weights the line is in every live packet, so it is part of every arm's packet from now on. Tests: `test_packet_prompts.py` (+1), `tests/commander/test_unavailable_ops.py` (3).
6. **Staircase into flowing water (P1-8, motor + overworld).** `staircase_down` clears its front column with `ensure_clear(stop_on_water=True)`: water probed in a front cell, or read in a cell just broken (`break_target` now reports `fluid`), stops with `motor.water_ahead`. Water that flows into the cleared column a few ticks after a break shows as F3 "Targeted Fluid" on the look at the next floor, which also stops it (no extra look). `overworld.staircase_down` turns on `motor.water_ahead` like on lava. Tests: `tests/motor/test_move.py` (+2: a source; the flowing end of a fed channel), `tests/skills_overworld/test_staircase_stops.py` (turns at a flooded 1-wide channel).
7. **Staircase stops dropping aim diagnostics (overworld).** The stop keeps the motor's detail and JSON-scalar data: in the outcome detail (`stopped at y 67 (motor.aim_not_converged: error 0.40/2.70 deg after 9 steps; gain ...)`), on `DescentDone` (`stop_detail`, `stop_data`) and in run data (`stop`, `turn_log`). Test: `test_staircase_stops.py` (diagnostics).

**Bench, not adopted: freezing ticks for aim + capture in TRAINING.** `scripts/bench_aim_freeze.py` runs the motor staircase (8 steps) in the sim, which charges `idle_ticks_per_capture` ticks per running capture and 1 tick per turn, in three arms; rows in `../live/night/aim_freeze_bench.json`.

| ticks per capture | ticking: IGT ticks / step | share inside aim calls | frozen (turns apply, captures free): ticks / step | paused (input refused while stopped) |
|---|---|---|---|---|
| 1 | 106.9 | 30% | 75.0, same cells and end position | `aim_not_converged` on the first look |
| 2 | 144.9 | 41% | 85.1, same | same failure |
| 3 | 194.0 | 45% | 106.4, same | same failure |

- Upper bound: freezing turns and captures would remove the aim share (30-45% of a step's IGT in the sim) without changing what is dug.
- But it is only safe if the mod applies look events and renders F3 while ticks are frozen. If looks are dropped while frozen (the night notes report look events dropped around the freeze pause), aiming fails outright (the `paused` arm).
- The sim cannot answer that, so nothing is adopted and no flag is added.
- How it will be judged: a live micro-bench in TRAINING (freeze, send a relative look through the mod input path, read the F3 facing; 20 looks); only if every look lands, a flagged `motor` option and an S1b A/B on IGT per stair step.

**Suite (all 30 test directories, with the jar, 4 lanes; logs in `../live/night/suite_cheapbugs/`).** 5660 passed, 7 failed, 9 skipped, 13 xfailed, 2 xpassed. The 7 failures are exactly the known deterministic scenario failures of this morning (DEBT 10:35 [suite]): `test_end_crystals[3]`, `[8]`, `test_perched_dragon[3]`, `test_booth_barter_site[2]`, `test_spawner_bunker_site[1]`, `[5]`, `test_warped_forest_hunt_is_safe[1]`. The 3 flaky campaign tests passed (integration run on its own). This morning: 5470 passed, 10 failed, 97 skipped; the step adds about 30 tests, and fewer tests skipped this run.

## 2026-10-07 14:41 [tools] The live toolbox moves into the package; live output defaults to ../live

**Context.** The 13:03 kernel panic wiped `/private/tmp`, and with it the scratchpad toolbox every live agent used: `ops/oracle.py`, `term_run.py`, `macwin.py`, `launcher.py`, `pause_probe.py`, `perc.py`, `analyze.py` and the night's `sb.py`, `stopcheck.py`, `watch.py`, `cmdr.py`, `record.py`, `wait_ready.py` (DEBT P2-4 had already flagged them as untested and outside the package). `rsg.live run` defaulted its evidence to `runs/segments`, and the night had passed `--out` into the scratchpad by hand. Their sources were recovered from the session transcripts and ported, not copied: each is a small package CLI over the code the live harness already uses.

**Choice.**
- `paths.live_dir` (default `../live` next to the repo; env `RSG__PATHS__LIVE_DIR`) with `rsg.live.paths`. It refuses a root under `/tmp`, `/private/tmp`, `/var/folders` or the process temp dir (scratchpads included). `rsg.live.__main__.default_out`, the one seam used by `rsg.live run`, `rsg segment run/results` and `rsg commander run/report`, now returns `../live/attempts` (layout `attempts/<segment>/<attempt>`, `attempts/results.json`). The bench defaults to `../live/bench`.
- New CLIs, each tested. Only the OS calls are untested, marked `pragma: no cover`; their gates are pure functions with tests.
  - `rsg.practice.oracle_cli`: hello, status, player, world, snapshot, tick, stopcheck, wait, cmd, call. Mutating ops need `--mutate` and input ops need `--input`; both are refused while the operator pause is on. Only the two releasing input ops are always allowed.
  - `rsg.live.probe`: state, machine with the LIVE_RULES limits, wait-ready, and freeze-check (the tick-freeze pause probe, which always ends unfrozen).
  - `rsg.live.window`: perms, info (with the covered share) and capture (stale check). Read only.
  - `rsg.live.launcher`: status, open, capture, click and quit. Click is gated by unlocked, not paused, game not running, launcher frontmost and on top at the point.
  - `rsg.live.terminal` gains a CLI plus `needs_relay` / `relay`, so window and launcher commands re-run themselves in Terminal.
  - `rsg.live.perc`: perception on saved frames.
  - `rsg.live.inspect`: latest, summary and trace `--follow` (the watcher).
  - `rsg.live.scoreboard`: build and note. Build regenerates only a marked block, so hand-written stage sections survive a rebuild; that was the night's `sb.py` hazard. Invalid and infra attempts are listed but not counted.
- Every attempt row now records `flags` (`rsg.live.flags`: the Commander A/B flags and `RSG_SENTINEL`), as LIVE_RULES asks. Before this, only the night's hand-kept `notes.json` held them.

**Not ported (superseded).**
- `cmdr.py` / `record.py`: `rsg commander run` together with the director's own `results.json` row and the scoreboard replace them.
- The 10-06 bring-up scripts (`rig`, `prim`, `calib`, `game`, `inputs`, `vision`, `validate`, `v20`): replaced by `rsg.live.bench`, `rsg.validation` and the calibration gate.
- The F3+Esc `pause_probe.py`: background attempts pause by tick freeze.
- `run_arm.py` (VPT arms): that track is parked.

**Evidence.** 27 new tests (`tests/live/test_live_toolbox.py`, `tests/practice/test_oracle_cli.py`). The default-out test fails on the old `runs/segments` default. `tests/live`, `tests/practice`, `tests/core`, `tests/commander`, `tests/runner` and `tests/eval` all pass (913 passed, 3 skipped).

Read-only smoke at 14:40, with no game input:
- `oracle_cli hello` / `stopcheck`: world loaded, not frozen.
- `window info` through Terminal: one practice window, 854x508 pt, fully covered.
- `probe machine`: swap free 1.07 GB, under the torch limit.
- `rsg operator status`: the pause is on (hotkey).
- `scoreboard build`: wrote `../live/night/SCOREBOARD.md`. No attempts yet.

**How it will be judged.** No live file appears under `/tmp` again. Every live agent uses these commands instead of re-creating scratch scripts. The scoreboard rebuilds without losing reviews.

## 2026-10-07 14:40 [models] Fable 5.1 replaces Opus 5.5 as the top-level model
- **Context:** the user asked that the Commander and Direct runs use Claude Fable 5.1 as the top-level model instead of Opus 5.5.
- **Change:** `CommanderConfig.escalation` (the role used for phase starts, failures, stuck reflections, Direct's periodic reflection and the irreversible-step critic, `critic_opus`) now defaults to `claude-fable-5-1` (effort medium, timeout 180 s). Routine programs and per-step Direct decisions stay on Sonnet 5.5; glances stay on Haiku 4.5. Fable is priced in the meter ($10/$50, cache reads $0.25) so shadow $ is reported. A smoke call through the Max login answered in 8 s.
- **Evidence and judging:** no A/B against Opus is planned (user directive); watch Fable latency per escalation and whether it changes escalation outcomes in today's A/B logs. Opus stays selectable with `--commander-config '{"escalation": {"model": "claude-opus-5-5", "effort": "medium", "timeout_s": 120}}'`.
- **Tests:** `tests/commander/test_meter_providers.py` (cost profile bound updated; new `test_fable_is_the_top_level_model_and_is_priced`).

## 2026-10-07 16:30 [instances] A second practice instance, a lean settings profile, and a parallel A/B runner

**Context.** The user asked for two Minecraft instances testing in parallel and for the game's settings to be turned down ("Minecraft can not be that expensive"). Measured on instance 1 at 15:56 (read only): the java process runs x86-64 Java 8 under Rosetta, `-Xmx2G` (the launcher default), render distance 12, maxFps 60; `footprint -p` says **3755 MB** physical footprint (2605 MB untagged VM, of which the 2 GB heap is the bulk; 540 MB malloc; 365 MB graphics; 160 MB Rosetta). RSS (430-730 MB) badly undercounts it because most pages are compressed. The Mac has 16 GB; swap was 10.9-14 GB used.

**Choice.**
- **Settings profile `practice_lean`** (`rsg.core.config.CLIENT_PROFILE_PRESETS`): `practice` with only the render-cost options changed (`RENDER_COST_FIELDS`): render distance 8, `maxFps` 30 (new profile field `max_fps`, written to options.txt), entity distance 100 %, particles minimal. FOV 110, gamma 5, GUI scale, text backgrounds, fast graphics, F3, mouse sensitivity are unchanged, so perception sees the same look. Launcher JVM args for a lean instance: `-Xmx1280M -Xms512M -XX:+UseG1GC -XX:MaxGCPauseMillis=50` (`rsg.practice.instances.LEAN_JVM_ARGS`).
- **What each setting costs the agent:**
  - Render distance 8 (128 blocks) instead of 12 (192): the vision spotter sees less distant terrain. That is fine for S1 / S1b (trees, stone within ~30 blocks). Revisit it for exploration stages (village, ruined portal, desert temple and bastion spotting, and the 1.16 fog edge moves closer). Render distance 6 was estimated, not chosen: it saves only about 75 MB more and puts fog at about 70 blocks.
  - `maxFps` 30: input is applied and frames are captured per rendered frame, so a camera turn settles in more wall time (80 ms is about 2.4 frames instead of 4.8). The mod input guard needs at least 20 fps, which leaves a 10 fps margin. Tick-freeze think pauses are unaffected.
  - Entity distance 100 %: mobs and items render to about 64 blocks instead of 320 (still capped by render distance). That is fine for S1 / S1b threat detection, and less for long-range mob spotting.
  - Particles minimal: no eye-of-ender trail or portal particles. Not used before the eye stages; switch back there.
  - Heap 1280 MB: about 770 MB less footprint. Watch `rsg instances measure` for GC pauses or OOM. If the world's live set grows, raise it to 1536.
- **Calibration keys stay valid.** `calibration_key()` leaves `max_fps` out while it is None (`KEY_NEUTRAL_WHEN_NONE`), so every existing key (practice `20d403ea0070e87c`, the live 1708x960 `fd04bdd37e7e39b2`, ...) is unchanged; a test pins them. A lean profile has its own key. Its aim gain, overlay and HUD-GUI records are **copied automatically from the render sibling** (`rsg.runner.calibration_gate.derive_render_variant`, called by `ensure_profile_calibration`). These records do not depend on render settings: counts per degree depend on sensitivity and the OS; layout depends on GUI scale, window size and fonts. Only calibrated or measured records are copied; a provisional gain is not. The copied gain replaces the provisional facts gain on the actuator. If no sibling has records, the existing gate measures them as before.
- **Instance selection, one setting** (`rsg.practice.instances`): `--instance N` / `--game-dir PATH` / `RSG_PRACTICE_GAME_DIR`. Ports and token come from that game dir's mod config. The settings profile comes from its options.txt (`detect_profile`). The java pid is the process listening on its oracle port. `python -m rsg.live run --instance N --background` puts evidence under `../live/attempts/i<N>/`. All rows go to the one file-locked `attempts/results.json`; each row carries `instance` and `client_profile`, and attempt ids end in `-i<N>`. Heartbeats go to `~/.rsg/agent_session.i<N>.json` (instance 1 keeps `agent_session.json`). The **operator pause stays one file, so it stops every instance**. `oracle_cli --instance N`, `rsg operator status` (which lists the instance heartbeats) and `rsg.live.inspect latest` (which also searches `attempts/i<N>/`) follow.
- **Background mode without the OS window** (the coordinator's 15:36 request): with an instance selected, the body's window is a `rsg.shell.mod_window.ModGameWindow`. Its framebuffer size and content scale come from the mod's frame header, at a virtual origin (0, 0); the mod cursor mapping and the frame grabber's region mapping use the same origin, so the OS window may be on any desktop. Two identical titles no longer matter. Any remaining OS lookup selects by java pid (`find_game_window(pid=)`, `WindowFinder(owner_pid=)`). **The legacy invocation (no `--instance`) is unchanged on purpose**: the day1 A/B is running on it. Pass `--instance 1` to get the fix for instance 1; making it the default is a one-line change after that A/B.
- **Root-cause bugs found on the way, each with a regression test:**
  1. `PracticeClientConfig.from_settings(None, game_dir=X)` (used by the arena, background input, bench, live validation and oracle_cli) took the port only from the env or settings directory. It ignored X, so a client for instance 2 would have dialled instance 1's 47615 **with the same token** and driven the wrong game. It now reads X's mod config, and instance clients ignore a process-wide `RSG_PRACTICE_PORT` / `RSG_PRACTICE_FRAME_PORT`.
  2. `clients_using` matched a game dir as a substring, so `.../minecraft-rsg-practice` "was in use" whenever instance 2 (`...-2`) ran, and `set-profile` on instance 1 would have been refused. It now matches whole paths.
- **Second game dir** made by `scripts/make_instance.py --n 2 --profile practice_lean` (logic in `rsg.practice.make_instance`). It copied mods, config without backups, usercache and `saves/New World` without `session.lock` (160.7 MB, byte-identical after the stable-copy pass; instance 1 was only read). It wrote the lean options.txt, set oracle 47625 / frames 47626 with the token unchanged and never printed, and wrote `../live/instance2_launcher_entry.json` plus `../live/INSTANCE2_SETUP.md`. The resolution is set to 1496x900 pt, the same as instance 1's current 2992x1800 framebuffer. `launcher_profiles.json` was not edited, because the launcher is running.
- **Memory guard** (`rsg.live.instances.memory_guard`): refuse when `memory_pressure` free is below 20 % or swap free below 1.5 GB; unreadable values also refuse. It runs before driving a second instance (`rsg.live run --instance N` when N != 1 or another instance runs), before every A/B round, and in `rsg instances guard`. A refusal writes one line to the operator log.
- **Parallel A/B** (`rsg segment ab SEGMENT --arms commander,direct --instances 1,2 --n 4`, `rsg.live.parallel`): one arm per instance, run concurrently and started 5 s apart. Both arms of a round use the same variant (paired). The arm-to-instance assignment rotates every round, so an even n is balanced. Each slot is an ordinary `rsg.live run --instance N --background --mode training` child. The A/B refuses missing or stopped instances, instances on different profiles (switch the odd one at its next restart: `client.quit`, `rsg instances set-profile`, relaunch) and mismatched framebuffer sizes. It waits for the shared operator pause and stops on a usage limit. Records go to `../live/attempts/ab/<id>.json`. The child window size env is taken from the mod's framebuffer, so the calibration key follows the real window.

**Expected footprint per instance** (method in `rsg.live.instances`, one calibration point; see "how it will be judged" below): practice (Xmx 2 GB, render distance 12) about 3750 MB (measured 3755); practice_lean (1280 MB, 8) about 2775 MB; lean at 6 about 2700 MB. Two lean instances come to about 5.6 GB, against about 6.5 GB for instance 1 on practice plus instance 2 on lean. Each live attempt process adds its own Python footprint (not measured here). The `rsg instances measure` run is what decides this.

**Evidence.** 37 new tests: `tests/live/test_instances.py` (23), `tests/live/test_parallel_ab.py` (9), `tests/body_pixel/test_mod_window.py` (5). The preset-set assertion in `tests/core/test_client_options.py` was updated. Ran `tests/live`, `tests/runner`, `tests/core`, `tests/practice`, `tests/body_pixel`, `tests/perception_overlay` and `tests/perception_hud_gui`: 1424 passed, 25 skipped, 1 failed. The failure is `tests/live/test_fov_verify.py::test_a_locked_screen_ends_the_attempt_as_game_unavailable`, raised by `SegmentDirector._frame_size_problem`, which another track was adding to `rsg/live/director.py` at the time; it is not this change. A rerun afterwards (`tests/live`, `tests/practice`, the client-options, client-settings and mod-frame/window files) gave 418 passed. No game input was sent and nothing of instance 1 was written. The only contact with instance 1 was one authenticated frame-socket `hello` during the A/B dry run, which reported `fb [2992, 1800]`.

**How it will be judged.**
- `rsg instances measure` once instance 2 runs: is its footprint within 15 % of 2775 MB, and does the guard hold during a round?
- The first parallel round: both slots start, and nothing crosses between instances (each attempt row's `instance` matches its evidence folder and port).
- Lean versus practice is not an A/B arm. Both instances must use the same profile during an A/B. Switching instance 1 to lean changes the stage scoreboard's conditions, so note the switch time in the scoreboard.

**Adversarial review (2026-10-07, offline; instance 1 not touched).** Verified: instance 2's mod config is oracle 47625 / frames 47626 (the mod reads `frame_export.port`, PracticeConfig.java), no `session.lock` or `*.bak-*` was copied, and options.txt differs from instance 1's only in renderDistance, entityDistanceScaling, particles and maxFps. `clients_using` tells `.../minecraft-rsg-practice` from `...-2` with spaces in the path. `rsg.live run --instance N` and `rsg segment ab` slots get the port, frames, heartbeat and evidence of their own instance. The A/B checks the guard and preflight before every round. Both the hotkey and a click-takeover set the one shared pause flag. A `practice_lean` key has no records yet, and the gate's `derive_render_variant` copies `practice`'s calibrated aim gain and measured overlay at 2992x1800. One more cross-instance path was fixed: `oracle_cli --instance N` / `--game-dir X` still let a process-wide `RSG_PRACTICE_PORT` override the instance's port, so with the shared token, `--instance 2 call client.quit` would have quit instance 1. It now follows `PracticeInstance.client_config`, and `--port` still wins. Test: `tests/practice/test_oracle_cli.py::test_named_instance_ignores_a_process_wide_port` (fails without the fix). INSTANCE2_SETUP.md now says to start instance 2 on a different desktop and check its fps. The reasons are the legacy title lookup and App Nap; see DEBT.

## 2026-10-07 16:20 [ab] Day-1 policy A/B (S1): three shared low-level fixes and budget parity before the counted pairs

**Context.** The S1 Commander vs Direct A/B started at 15:35 after the operator pause lifted. Its first five attempts were not comparable. Two were refused before play: a run outside Terminal could not see window titles, and the aim-gain gate failed once with a 38 deg residual right after F3 was opened; the rerun measured 6.667 counts/deg with residual 0. One crashed at start on my calibration migration. Two played but on the wrong geometry: the operator enlarged the game window from 854x480 to 1496x900 pt during 20261007-154250-commander and before 20261007-155613-direct, while both ran under a 1708x960 profile. The framebuffer became 2992x1800, saved frames were 2992x1800, the spotter returned points below y 960 and a craft failed `motor.screen_unreadable`. All five are marked invalid on the scoreboard.

**Fixes (ON; each with a regression test that fails without it):**
1. **Frame size must match the profile** (`rsg/live/director.py` `_frame_size_problem`). An attempt whose first frame is not `client.window_width x window_height` is refused before setup. A frame of another size during the attempt ends it as `invalid` (GUI-reduced motor frames are skipped). The capture layer already flagged `shell.size_mismatch` against the session-start OS window, but nothing read it, and it never compared with the declared profile. Tests: `tests/live/test_segment_harness.py::test_attempt_refused_when_the_frame_is_not_the_profile_size`, `::test_attempt_ends_invalid_when_the_window_is_resized_mid_attempt`.
2. **Blocked partials count toward the same-call loop** (`rsg/supervisor/stall.py`, `STUCK_PARTIAL_REASONS = {"motor.blocked"}`). `walk_to` reports PARTIAL `motor.blocked` once the body moved more than 0.5 blocks from where it started, which an agent rocking in a pit does every time. Each PARTIAL cleared the K=3 count, and in 154250-commander the coded fallback re-issued one blocked `walk_to` 15 times over 400 s. Other partials still clear the count. Test: `tests/supervisor/test_stall.py::test_same_call_blocked_partial_three_times_is_a_loop`.
3. **Stable machine id** (`rsg/perception/calibration/store.py`). `default_machine_id()` hashed hostname and `uuid.getnode()`. After the 13:03 reboot getnode returned another (per-boot) MAC, the id changed from m-43f02f28a97d to m-77d0c01d1c2d, and every aim-gain and layout record was orphaned. The first id is now kept in `~/.rsg/machine_id` (`RSG_MACHINE_ID_FILE` overrides; `RSG_MACHINE_ID` still wins). This machine's file holds m-43f02f28a97d, and the two 1708x960 records measured under the new id were copied there with their `machine_id` field corrected. Test: `tests/perception_overlay/test_calibration_factory.py::test_machine_id_survives_a_reboot`.

**Budget parity for the A/B (an experiment setting; no default changed).** Direct's defaults are $60 shadow and 120 escalation calls per attempt, because the user asked not to ration. The Commander still scales `usd_per_hour` 5 by IGT: $0.83 and 4 escalations for a 600 s S1 attempt. With Fable 5.1 as escalation (DECISIONS 14:40 [models]), 154250-commander ran out at 290 s wall and went coded for the rest of the attempt. A policy A/B at such unequal budgets would measure the budget, not the policy. So the Commander arm runs with `--commander-config '{"budget": {"usd_per_hour": 360, "calls_per_hour": {"commander": 4800, "escalation": 720, "glance": 720, "critic": 120}}}'`. At 600 s that is $60, 800 commander, 120 escalation, 120 glance and 20 critic calls, Direct's per-attempt caps. Recommendation, not applied: make the parity budget the Commander default (`tests/commander/test_meter_providers.py` pins the old values).

**Window size.** After the 15:46 resize the window is back at the practice profile size (2992x1800 px, key 1ebbae1c4d01ac44, whose aim gain and layout records exist under m-43f02f28a97d). The counted pairs run on that profile with no `RSG__CLIENT__WINDOW_*` override.

**Not fixed (DEBT 16:20 [ab]):** the aim-gain gate's one-off 38 deg residual right after F3 was opened, and background mode's need for the window on the current Space (the [instances] track's `ModGameWindow` addresses the latter behind `--instance`).

## 2026-10-07 16:45 [instances] Memory guard: waive the swap-headroom check when the disk can grow swap
- **Context:** with instance 2 (lean, 1.4 GB RSS) and instance 1 running, memory_pressure showed 42% free, but current swap headroom was 1.38 GB, so the guard refused to drive instance 2.
- **Change:** macOS adds swapfiles on demand; the 10-06 out-of-memory dialog happened with the disk 97% full. The swap-headroom check now only applies when disk free < 15 GB; the memory-free check (>= 20%) always applies. Test: `test_guard_waives_swap_headroom_when_disk_can_grow_swap`.
- **Judging:** watch memory_pressure and any macOS memory warnings during parallel runs; tighten if pressure drops below 20%.

## 2026-10-07 17:00 [direct2] Direct v2: one persistent Fable conversation per attempt (design; `--arbiter direct2`, OFF)

**Context.** The user watched `20261007-155613-direct` (S1, spawn v1, 0 logs in 595 s of game time) and asked why a
frontier model with our harness does this badly. The run, call by call:
- **Every call was stateless.** Each one was a fresh CLI process with no history; memory was an 800-char note plus 8 actions.
- **Sonnet 5.5 at effort low made 28 of 33 decisions**, Fable 5.1 only 5.
- **`gather` used 268 s of game time for 0 logs.** #27 saw a trunk about 6 blocks away and handed it to `gather`, which walked elsewhere for 60 s.
- **Turns and scans were slow.** 21 camera turns cost 18.7 s; both `look_around` calls timed out after 5 s.
- **Inputs were missing.** Subtitles were on screen but sound never reached the packet. Detections were empty, NEXT/TREE was off, and the inventory had no hotbar map.

**Options.**
1. Tune v1: Fable as the step model, longer notes. It stays stateless and keeps paying the full packet every step.
2. A persistent conversation through the Anthropic API. That is a paid key, which the program rules forbid.
3. **A persistent Claude Code session on the Max login**, with rotated chapters (`ClaudeSDKClient`).

**Choice: 3** (docs/DIRECT_V2.md).
- **Session.** Fable decides every step in one `ClaudeSDKClient` session per chapter, with no tools and structured output on every turn.
- **Chapters.** Each chapter is at most 30 steps or 150k of context. Its last turn writes an episodic summary, and the next session starts from a SEED: the story so far, code facts, and the last 6 steps with thumbnails.
- **Recovery.** A broken session is replaced by a SEED restart, at most 3 per attempt. After that the attempt falls back to v1.
- **Inputs.** Delta packets with NEXT/TREE on, a SOUND block (a subtitle ring with direction and age), the inventory as clean counts plus the hotbar, an EFFECTS line, and the 1280 px frame plus thumbnails.
- **New actions.**
  - `mine_at`: aim exactly at a pixel and break until the targeted block changes; soft obstacles are cleared first.
  - `clear_path_to`: break leaves and dirt between the player and a target.
  - `scan`: the motor-fixes workflow's instant frozen sweep; v2 calls its API and writes no aim code.
- **Unchanged.** Gates, the sentinel, the coded screen and the breakers.

**Evidence: an offline probe, no game input.** It replayed the saved packets and frames of 155613-direct as one session on the Max login. The script and results are in `live/checks/direct2_probe/`.
- **Mechanics.**
  - SDK 0.2.163 / CLI 2.1.291: connect takes 0.9 s.
  - Fable's window is 1,000,000 tokens, with autocompact at 967k.
  - From turn 2 on, uncached input was 4 tokens per turn; the rest was cache reads.
  - Each step adds about 4.3k tokens (cache write) and about 590 output tokens.
- **Effort medium** (7 steps): 7.2-13.1 s per step.
- **Effort low** (33 steps, up to 147k of context): p50 8.0 s, range 6.1-12.8 s; the mean over the last 10 steps was 1.3 s above the first 10.
- **Summary turn:** 14 s.
- **Recall.** The model correctly named the centre block of the turn-1 frame after 7 and after 33 steps, and the decision number from turn 2's packet.
- **Thinking.** No thinking text is exposed, only token estimates.
- **Estimate for a 10-minute S1 attempt.** 80-120 steps, 3-4 chapters, about 25 min wall and about $14 shadow (cap $60).

**How it will be judged.**
- **When.** After the motor-fixes land, so that every arm runs the same motor.
- **Design.** A live A/B on S1, then S1b: `direct2` vs `direct` vs `commander`, at least 3 valid attempts each, same variants, paired rounds.
- **Adoption.** Adopt for a stage by passes, then by game time to milestones (S1: log, wooden pickaxe, cobblestone, stone pickaxe; S1b: iron ore, bucket).
- **Secondary.** Wall time, tokens and $ per IGT minute, restarts, and the use of `gather` / `scan`.
- **Offline gate before live.** A chained replay over the saved Direct frames, in which frames 027 and 033 must get `clear_path_to` / `mine_at` on the visible trunk. Debt: DEBT [direct2].

## 2026-10-07 17:25 [anchors] Fresh-spawn segments start at audited spawn anchors, with a per-attempt site restore

**Context.** At 16:48 the user watched both games: one run "spinning" on a lava platform and one stuck on a mountain, and asked
how this could be the environment we set up. Audit (`python -m rsg.live.anchors audit --legacy`, offline on both worlds and
online on instance 2):
- **`spawn.structureless` v0 is world spawn.** `portal.lava_pool_cast` v0 generated its lava pool there, so the player started at the pool's edge with lava under the feet block. A 3-high cobblestone pillar stands 10 blocks away.
- **v1 is a bare snowy peak at y 120.** There is no tree within 25 blocks.
- **v2 and v4 carry earlier attempts' crafting tables.**
- **v3, v5 and v7 have water within 12 blocks, and v6 is steep.**

The mod's terrain-changing scenarios all build within about 2900 blocks of world spawn (variant 0 at spawn itself), and no scenario cleans up. The instance-1 records hold 169 scenario runs, 9 to 31 S1 attempts per structureless variant.

**Choice.** Add spawn-anchor sets, `rsg/live/anchors.py` with data in `rsg/live/data/anchor_sets.json`; details in docs/ANCHORS.md.
- **`s1_clean`** has 10 audited typical starts: forest edge, oak and birch forest, plains with trees, gentle wooded hills. All have surface below y 85, no fluid within 12, no player-made block within 64, and 23 to 77 trees within 25.
  - They lie in one untouched region, 1363 to 2561 blocks from every terrain-changing scenario site (tested), and at least 250 blocks apart.
  - The split is dev 0-7, held out 8-9.
  - It is now the default for S1_wood_to_stone, S1b_iron_kit and smoke.chop_tree.
- **`s1_stress`** holds the snowy peak (old v1), desert, jungle, swamp and ocean shore. It is used only with `--anchor-set s1_stress`.
- **The arena's setup sequence:**
  1. `scenario.start` on the set's staging variant (structureless v2, in the spawn chunks), which keeps the player reset, kit and scoring unchanged.
  2. Teleport to the anchor.
  3. Restore the site (radius 32, y -8..+24) from this instance's golden snapshot.
  4. Kill dropped items within 64 blocks.
  5. Audit the site and record the result in setup.json and the operator log.
  6. Teleport to the anchor again, then run the post-commands.
- **The golden is taken on first use** when the site audits clean. A restore is refused when more than 6000 blocks differ.
- **`variant` is the anchor index.** Result rows carry `scenario.anchor_set` / `scenario.anchor`. `rsg segment ab` and the Commander plan use the set's dev split. `--anchor-set` is available on `rsg.live run`, `rsg segment run` and `rsg segment ab`.
- **FULL_from_spawn / FULL_to_nether start at structureless v4** (tall birch forest, 2000+ blocks from every clean anchor) instead of v0. They build portals, so they stay off the clean anchors.
- **The bench's per-trial restore helpers moved to `rsg/live/site.py`.** The anchor restore shares them, and `rsg.live.bench` re-exports them.

**Evidence (instance 2 only; instance 1 untouched).**
- **Verify:** all 10 anchors audited clean, with one mod frame each in `live/checks/anchors/s1_clean_<i>_<id>/` and a contact sheet.
- **Goldens:** taken for all 10 at 17:18, 28k-58k blocks each, about 100 KB. A second pass changed 0 blocks at 9 anchors and 2 at one (natural drift).
- **Restore check:** at anchor 0, one log was broken and one crafting table placed; both were restored, including the log's axis state.
- **End-to-end:** an `arena.setup` of S1 at `s1_clean[2]` took 2.5 s, leaving the player at the anchor with 20 HP, an empty inventory and a clean audit.
- **Instance 1:** same seed (sha256 prefix 2220420f9c4f) and version. It never generated the anchor region, so it gets the same terrain from the seed on first visit; the shared snowy-peak chunks match 3468 / 3468 blocks.
- **Tests:** `tests/live/test_anchors.py`, 24 tests; tests/live, tests/commander and tests/practice give 580 passed.

**Not adopted by A/B.** This is test-environment hygiene, not agent behaviour, so it is on by default without a flag. Attempts before 17:25 on S1 / S1b with variant N were at structureless vN, not at anchor N: do not pool them with later rows.

## 2026-10-07 17:40 [direct2] Direct v2 built (`--arbiter direct2`, OFF until the live A/B)

**Context.** The 17:00 [direct2] design (docs/DIRECT_V2.md) is built per its section 5. No game input.

**What was built** (DIRECT_V2.md section 7 has the file list).
- A persistent Claude Code session per chapter (`rsg/llm/claude_session.py`), with Fable 5.1 at effort medium on every step.
- `Direct2Planner` (`rsg/commander/direct2.py`): chapters of 30 steps or 150k tokens, a SUMMARY request on the last turn, SEED turns, and the recovery table. More than 3 restarts falls back to v1 Direct, recorded as `infra:session`.
- Inputs: delta packets, an EFFECTS line, a SOUND block (`rsg/commander/sound.py`, shared flag `commander.sound_block`), the clean INVENTORY (shared flag `commander.clean_inventory`), and NEXT on (TREE with `direct2.context: tree`).
- New actions: `mine_at`, `clear_path_to` and `scan` (`direct.block` / `direct.scan`). They are registered only for direct2, and `gather` defaults to 20 s.

**Choices made while building.**
- The block skills are in a new module and registered only for direct2, so v1's OFFERED line stays byte-identical.
- `scan` looks up the motor-fixes `instant_sweep` at run time. Until it exists, a temporary `motor.look_to` sweep runs (TODO in `direct2_skill.py`), and EFFECTS names the method used and its ticks.
- `clear_path_to` steps with `direct.prims`' hazard gate rather than the motor walker, which motor-fixes owns.
- On a v1 fallback the planner also switches back to v1's prompt and schema.

**Evidence.**
- 32 offline tests (`tests/commander/test_direct2.py`): a scripted SDK client, the SimBody, and the offline director.
- A real 5-turn session (`live/checks/direct2_build/`): p50 7.5 s, max 16.8 s, and about 4k cache-write plus 0.66k output tokens per step.
- Memory: the model recalled its actions and frame from two steps back.
- Gate: 027 passes (`clear_path_to` the trunk, where v1 used `gather`). 033 is partial: no `gather`, but it staircases through dirt toward the trees instead.

**Next.** A live A/B (`direct2` vs `direct`, then vs `commander`) after motor-fixes lands. Debt: DEBT 17:40 [direct2].

## 2026-10-07 18:15 [motor-fixes] Leaf-blocked trees, instant sweeps, 3-5 block drops, harmless falls, lava false alarms

**Context.** The user watched attempt 20261007-162022-commander (S1 variant 1, snowy peak at y 110): the player ran at a tree whose leaves hung at head height, could not target the log, backed off and repeated; the look-around stepped round visibly (~1 s per view; `commander.survey` timed out its 8 s budget twice); the walker refused every drop over 2 blocks; the danger sentinel froze and escalated on 3.3 / 4.0-block steps down; a "lava 0.6 blocks away" alarm (F3 block light 0) blocked the only slope. Fable's re-plans were sensible; the coded layers failed. All five are root-cause fixes, ON (bug fixes demanded before the next A/B pair; the instant sweep has a kill switch, `RSG_QUICK_VIEWS=0`). No game input.

**1. Leaf-blocked approach** (`rsg/skills/overworld/common.py`, `kit.py`). Reproduced in the sim: a log three blocks up in a canopy gave "no stand targets 6,73,0 (no stand)" after ~30 s of walking. Causes: `reach_cell` generated stands at the log's own level (all skipped for a cell above the head), broke no leaves from the stands, and the leaf right overhead under the canopy cannot be broken (never overhead). Now: `reach_trunk` walks straight in once (no detours round the tree) and targets the trunk's lower logs down to the feet level, breaking the soft blocks in the line of sight; `reach_cell` takes stands on the ground for a cell above the head and runs `clear_sightline` from every stand; `clear_sightline` never breaks a block behind the target (the crosshair passed through air). The gather walks at one trunk (column) at most once per call (`TRUNK_APPROACH_MAX`). Tests: `tests/skills_overworld/test_leaf_blocked_trunk.py` (3).

**2. Instant sweep** (`rsg/bodies/pixel/sweep.py`, `rsg/motor/sweep.py`; `ModInputBackend.flush`, `ModFrameGrabber.grab_after`, `ScreenCapture.grab_after`, `PixelBody.read_frame` / `quick_views`, `PixelActuator.turn_degrees`; installed as `ctx.extras["quick_views"]` by `build_upper_stack` for mod input + mod frames only). Turn, grab, analyse later: in TRAINING (think-pause actuator `tick_freeze`) the world is frozen for the turns; each view is one exact turn (counts from the mod's own `deg_per_count`), the input ack, and the first frame whose capture time (`wall_ms`) is at least one render period after the ack (1-2 captures); no settle sleep and no perception between turns; F3 (and detections / hazards where needed) are read on the stored frames after the unfreeze. Used by the spotter ring (`vision.capture_ring`), `commander.survey`, the spawn survey, `sweep_checked`, and published as `instant_sweep(mc, yaws, pitch) -> [(yaw, pitch, frame, f3)]` (Direct v2's `scan` contract; it now reports "by instant_sweep"). Safety net: if frozen views ever read another facing than commanded (> 5 degrees: the client dropping looks while frozen, not seen offline), later sweeps run unfrozen. **Timing** (offline model of the live pipeline: 60 fps client, 30 Hz capture, 12 ms render, 1.5 ms ack; `tests/body_pixel/test_quick_views.py`): 4 views median 135 ms, 8 views median 267 ms (max 271), ~31 ms per view grab. Expected live: 4 views ~0.2-0.3 s, 8 views ~0.4-0.6 s (full 2992x1800 readback adds ~5-15 ms per view) plus ~20 ms for the freeze / unfreeze round trips, ~0 IGT in TRAINING; then ~60-150 ms per view of perception with the world running (F3 only for the spotter ring). Was ~1 s per view. Tests: `test_quick_views.py` (4), `tests/motor/test_quick_sweep.py` (5), `tests/commander/test_survey_instant.py`, the spotter ring in `test_vision_spotter.py`, `flush` in `test_mod_input.py`.

**3. Drops** (`rsg/motor/primitives/move.py`, `rsg/motor/hazards.py`, `MotorConfig`). `walk_max_step_down` 2 -> 3 (1.16: damage = ceil(distance - 3), a 3-block drop is free). A walk that starts with >= 16 health (`walk_drop_healthy_min_hp`) may drop down to 5 blocks (`walk_drop_healthy_blocks`, <= 2 HP) onto a landing the F3 probe reached with nothing fluid on it (`HazardMemory.deep_clear` / `deep_floor_ok`: the "Targeted Fluid" line ends empty on that floor block); such a landing is no edge for the sneak latch and releases the step-down sneak. A hazard channel's depth alone never proves a landing (the simulator caps it at 5: the Nether corpse-run test walked into a hole to the lava sea while this was briefly allowed). A walk that "arrives" while falling now fails `motor.fell` (the arrival frame gets the step checks). Sim fidelity: the simulator's F3 now prints the fluid line for every block the fluid ray stops at (`minecraft:empty` when dry), as the 1.16.1 overlay does. Tests: `tests/motor/test_ledge_drops.py` (7: 3 always, 4-5 healthy, 4 at 12 HP refused, 6 refused, water landing refused, capped depth refused).

**4. Harmless falls** (`rsg/supervisor/sentinel/signals.py`, `sentinel.py`, `config.py`; `rsg/supervisor/alarms.py`). `fall_damage_hp` / `fall_is_harmless`: a fall costing <= 2 HP (`fall_harmless_hp`) that leaves >= 10 (`fall_keep_hp`; the alarm uses the policy's retreat health) is watched (sentinel HOLD, no freeze, no escalation; `alarm.falling` returns nothing and keeps its top so a deeper fall still fires). The fall so far is max(measured drop, the distance a free fall needs to reach the measured speed). Tests: `tests/supervisor/test_harmless_falls_and_lava_light.py` (fall part).

**5. Lava false alarms** (`rsg/perception/vision/hazards.py`; `rsg/gates/policy.py`; `rsg/motor/primitives/blocks.py`; sentinel `lava_signals`; alarm `_hazard`). Root cause on the saved frames: a rose bush beside the player (its dark-orange texels HSV 8/248/116 pass the lava class; jar-rendered rose_bush_top reads as lava at 0.95); poppies / tulips also made dripping-lava specks (found on frames 0067-0076). The detector now rejects a lava region with red petals round it (`_FLOWER_RED`: H <= 3 or >= 170, S >= 150, V >= 150; no lava / drip / Nether texel is that red and bright) and specks with red petals near them. Second, confirmation: lava emits light 15, so a PIXEL_DETECTOR lava sighting within the 2-block margin is refuted when F3 block light <= 4 (`light_refutes_pixel_lava`); the F3 targeted-fluid line and non-pixel readings are never refuted. Recall kept: all jar lava tests pass (`tests/perception_detector`, 542 passed with the jar), lava beside a flower stays lava, real lava stops the walk in the sim. Tests: `tests/perception_detector/test_flower_not_lava.py` (13), `tests/motor/test_lava_light.py` (3), the lava part of the supervisor test file.

**Runs.** tests/motor, commander, live, supervisor, body_pixel, runner, import boundaries: 1439 passed, 2 skipped. skills_overworld, skills_survival, body_sim: 781 passed, 2 skipped. perception_detector + perception_overlay with the jar: 542 passed, 1 skipped. Debt: DEBT 18:15 [motor-fixes].

## 2026-10-07 18:45 [motor-fixes] Adversarial review of the 18:15 motor fixes: three defects fixed

**Context.** Review of DECISIONS 18:15 [motor-fixes] before the live agents pick it up: leaf breaking, sweep freeze/unfreeze, the new drop limits, the lava change, timings and tests.

**1. Deep drops checked the wrong landing** (`rsg/motor/hazards.py` `path_support` / `fall_carry_blocks`; `rsg/motor/primitives/move.py` `_step_down_ahead`, `_probe_pitch`). A walk keeps its speed in the air (~0.22 b/t with forward held), so a 3-block drop lands ~2 blocks past the edge and a 5-block drop ~2.6. Only the column under the edge had to be confirmed. In the sim, a pit two blocks past the edge took the player 11 blocks down from a 5-block ledge (20 -> 12 HP) and 9 blocks from a 3-block ledge (20 -> 14). Fix: for a step down of 3 or more, the path is checked on to where the fall lands. Every column there must be F3-confirmed floor within the limits from the starting level. A blocker there is reported at the edge, so the walk refuses or glances before it commits. The probe aims those columns at their expected depth, as steep as the edge probe (84 deg), and holds the pitch to 1 deg. Sneak release at a confirmed step down (`_step_down_ahead`) needs the same check. 1-2 block steps are unchanged.
- **Test:** `tests/motor/test_ledge_drops.py::test_the_landing_is_checked_where_the_fall_carries_the_player` (5/20 HP, 3/20 HP, 3/8 HP over a pit). It fell 2 of 3 cases before the fix.
- The existing 3/4/5-block, low-health, 6-block and water-landing cases still pass.

**2. A frozen sweep resumed the motor's own freeze** (`rsg/motor/sweep.py` `freezes_ticks`). In TRAINING the aim and walk primitives end with the world frozen by their own move-pause-check (`own_pause`). The sweep refused to freeze while `clock.paused` and called `ensure_running`, so any sweep right after a stepped look resumed the world and turned with it running, which was visible and cost game time. It now turns inside that freeze and leaves it as it was. A foreign pause still stops the sweep (`core.world_paused`).
- **Tests:** `tests/motor/test_quick_sweep.py::test_a_world_the_motor_itself_left_frozen_stays_frozen_for_the_sweep`, `::test_a_foreign_pause_stops_the_sweep`.

**3. One odd view turned the freeze off for the run** (`rsg/motor/sweep.py`). Any mismatched view cleared `freeze_ok`, whether from one F3 misread or one slow frame. Frozen sweeps are now given up only when at least half of a sweep's views mismatch, and at least two. A client that drops frozen look events mismatches every view after the first.
- **Test:** `::test_one_mismatched_view_does_not_turn_the_freeze_off`.

**4. `clear_sightline` could break a crafting table** (`rsg/skills/overworld/common.py` `never_cleared`). The run's own table, or a structure's, is an axe block; only chests were excluded. Now excluded: chests, barrels, crafting tables, shulker boxes, and bee nests / hives. The last two are not in the fact table's axe list today, but breaking one angers bees, and they hang in the canopies where leaves get cleared. The same rule applies in `walk_through`.
- **Test:** `tests/skills_overworld/test_leaf_blocked_trunk.py::test_a_crafting_table_in_the_line_of_sight_is_never_broken`. It fails on the old code.

**Checked, no change.**
- **Unfreeze on errors.** `PauseController.think` resumes in `finally`. The sweep holds no keys, and the walk releases its keys in `finally`.
- **Leaves.** Leaves anger nothing, and `break_block` still refuses underfoot / overhead cells and checks for lava.
- **The End void.** A void reading is always deep, and a blind probe sneaks.
- **Water landings.** The fluid ray must end on an empty floor top.
- **The lava light gate.** Any lava the camera can see within 2 blocks is at most ~9 blocks of air path away, so block light is at least 6. Light 4 or less needs real occlusion. Targeted-fluid lava always counts.
- **The flower veto.** Lava next to a flower is still lava (jar textures).
- **Mod side.** Looks are applied in `MinecraftClient#render` before `Mouse#updateMouse` (`RemoteInputController`), not per tick. `changeLookDirection` also moves `prevYaw`, so the frozen render shows the new facing at once. Frame `wall_ms` is stamped when the readback is issued at the end of the frame, not when it is collected, so the `ack + 1.25 periods` rule is sound at a steady fps.
- **Timings.** Still modelled, not measured (DEBT 18:15).

Debt: DEBT 18:45 [motor-fixes].

## 2026-10-07 19:00 [direct2-replay] Sequence replay A/B: the persistent Fable session over stateless calls; crosshair target; prompt tuned

**Context.** The user doubted that Direct's live performance is what a strong model in this harness should do. The question: is the gap the model, the stateless calls, or the harness?

**Evidence** (offline, no game input; docs/DIRECT_V2.md section 8; `live/checks/direct2_seqreplay/`):
* 4 sequences (41 steps) of saved Direct decision points, replayed with the recorded outcomes.
* Graded blind by Opus.
* Overall scores, 1-10:
  * v1 as live (Sonnet, stateless): 2.8-3.3.
  * The same packets to Fable, stateless: 4.2-4.7.
  * v2, one Fable session: 5.6-6.6 with the build prompt, 6.95-7.2 with the tuned prompt.
* v1 repeated failed approaches (gather after timeouts, walk_bearing after falls) where v2 did not.
* gather use: 10-15 of 41 steps for v1, 0-1 for v2.

**Decisions.**
1. `mine_at` / `clear_path_to` take `target=crosshair`, and the examples use it. px, cell and mark targets resolve against image 0 when the answer arrives, so the taught "clear_path_to X; mine_at px:<centre>" and "look up; mine_at px:<centre>" re-aimed at the old direction. A sim negative control confirmed the second.
2. DIRECT2_CONTRACT tuned:
   * target semantics;
   * clear_path_to range: approach first;
   * yaw compass: look_at the cell;
   * scan instead of look_around;
   * approach over a blind walk_bearing;
   * make every step count.
3. Chapters unchanged (30 steps / 150k tokens). One rotation never hurt and sometimes helped, but the effect is near the grading noise and partly a replay artifact.

**Next.** The live A/B as planned (`direct2` vs `direct`, then vs `commander`). Debt: DEBT 19:00 [direct2-replay].

## 2026-10-07 19:20 [direct2] Adversarial review of Direct v2: bounded sessions, no restart loops, honest SOUND bearings

**Context.** Before the live A/B (`direct2` vs `direct`, then vs `commander`), Direct v2 was reviewed for session leaks,
context growth, chapter rotation, recovery from CLI / SDK errors and usage limits, parsing, image limits, SOUND honesty,
action safety and cost. Offline only: no game input, nothing committed.

**Decisions** (docs/DIRECT_V2.md section 9):
1. A chapter also ends before `direct2.chapter_images` (80) images or `chapter_mb` (20) MB of base64 in the session. Every
   turn re-sends them all, and a request over the API's limits fails with a 400. When the CLI gives no context usage,
   the turn's own prompt size stands in for it.
2. Errors are classified once, as the stateless client does:
   * 400 / 413: restart from a lean SEED (no thumbnails).
   * 401 / 402 / 403: v1 Direct at once, `infra:session`, no restarts.
   * A plan limit (by text or a rejected rate-limit event), or a 429 that persists after the one retry: the latch
     trips and the attempt ends `infra:usage_limit`. No restart loop.
3. `max_restarts` counts restarts within `restart_window_steps` (20) decisions. A broken CLI still falls back within one
   step, and long attempts with rare timeouts stay in the A/B.
4. The CLI's `error_max_structured_output_retries` gets the documented repair turn.
5. An unasked `summary` is ignored; a SUMMARY REQUEST's summary survives rejected actions.
6. SOUND follows the vanilla overlay. No arrow means within about 60 degrees ahead (never "behind"); `<` / `>` cover
   the side and behind.

**Not changed.** Safety lives in `motor.break_block`: never underfoot or overhead, never piglin-guarded blocks in the
Nether or an unknown dimension. SOUND reads pixel subtitles only. One session per attempt, closed by the director.

**Tests.** `tests/commander/test_direct2.py`: 44 passed (11 new). `tests/commander`: 202 passed. `tests/live`: 202
passed. Debt: DEBT 19:20 [direct2].

## 2026-10-07 19:25 [restart] Motor restart smoke as a package tool (`python -m rsg.live.motor_smoke`)

**Context.** The user asked whether the fixes for crouching, the slow look-around, leaf-blocked trunks, the snowy peak and lava-on-snow actually work. The answer has to come from measurements, not from watching the screen. The micro-bench (`rsg.live.bench`) has no `--instance`, samples old `spawn.structureless` variants, and runs whatever the coded scheduler picks, so supervisor forced actions get mixed into the result.

**Decision.** `rsg/live/motor_smoke.py` runs one check per complaint as a normal segment attempt. Each check gets the anchor setup with golden restore, the operator pause, oracle samples, video, and a results row `smoke.motor_<check>`. Only the stack's decision loop is replaced:
- `scan`: 3 x 4-view and 3 x 8-view `quick_sweep` at `s1_clean[0]`. Records wall time, turn time, IGT ticks from the oracle, whether the world was frozen, and the facing error.
- `leaves`: `overworld.gather` for 1 log at `s1_clean[4]`, where the nearest trunks are ringed by leaves at head height (found offline). Runs through the executive's own `_execute` with its monitor. Records logs gained, loop events, and the wall time and IGT of every `crosshair_scan`.
- `descent`: `overworld.walk_to` from `s1_stress[0]` with the sentinel ON. The target is planned offline from region files: dry, at most y 86, reachable in column steps of up to 1 up and 3 down. Records refusals, sentinel firings, falls and health.
- `walk`: a 30-block line planned offline on level ground with a 2-column margin. Counts crouches three ways: the gait report, the body key stream (`SneakMeter`), and the oracle `sneaking` flag at 10 Hz.
- `snow`: 8-view HAZARDS sweeps at pitches 5/25/45/70 on the peak. Lava readings are compared with the offline lava count, which is 0 within 24 blocks.

Plans fall back to the other instance's region files when this instance has not saved the chunks (both worlds come from the same seed). Before any setup the tool refuses when no world is loaded, so no results row is written and nothing is reloaded over the operator.

**Evidence.** `tests/live/test_motor_smoke.py` (planners, meters, a gate that never passes). Offline plans: walk s1_clean[0] to (-1927, 64, -3054), 30.0 b, 0 steps. Descent s1_stress[0] to (-704, 86, 715), 42 b, a 35-block drop, max column step 3. Live runs: none yet (see DEBT 19:25 [restart]).


## 2026-10-07 19:40 [advisory] Advisory control: the safety and progress layers report to the commanding model instead of overriding it (`commander.control: advisory`, OFF)

**Context.** The user (18:45) asked for control to stay with one controller. The safety and progress layers would feed
their observations into the model rather than overriding it, because the overrides break the model's thread and days
of patching have not made it able to mine a tree. The override audit of the four 10-07 afternoon policy attempts found:
* 32% of decisions were not the model's (screen 15, coded takeovers 24, of 123);
* 41 forced replans and 35 preempted or aborted skill calls;
* the overrides were mostly wrong: `lava_in_view` 7 of 7 false; `retreat_and_eat` `no_threat` x3; `staircase_down`
  forced x3 with no pickaxe, although feasibility had already said so; coded takeovers no better.

**Decision.** Build advisory control behind `commander.control` (default `guarded`; docs/ADVISORY_CONTROL.md). The
model is the only controller. Mechanisms are classed A (information that was acting), B (a physical fact or
precondition), C (a last-resort reflex) and D (infrastructure).
* **A** becomes advisories in a packet ADVISORIES block. It has a SUBSYSTEMS line, is deduplicated, ranked and about
  200 tokens long. An advisory of severity warn or higher makes the running action YIELD with its progress (not a
  failure).
* **B** gets one CHECK turn; a repeated answer runs.
* **C** is three interlocks: drowning at 0-1 air, in lava, the fall clutch. Each is flagged and always reported.
* **D** is unchanged.
* **Also:**
  * Direct (v1 and v2) movement and count skills run in 20 s time slices.
  * Alarms still freeze the world ("stop and think"), but no reflex is substituted.
  * The sentinel releases the keys and freezes; its first aid runs only through an interlock.
  * The budget cap ends the attempt `infra:budget` instead of coded play.
* **Scope.** Direct v2 first, with five hook lines in `direct2.py`; Direct v1 inherits everything. The Commander gets
  everything except slices and YIELDED guards.
* **The executive** offers forced actions and never runs them over the policy. There is no top-up swap and no
  exclusive or cool-down narrowing; preempt and loop cancels are left to the policy.
* **A/B arms:** `direct2@advisory`, `direct2@advisory-pure` (no interlocks).

**Rejected.**
* Deleting the mechanisms: their observations are the value, and the A/B needs the guarded arm.
* Letting advisories never interrupt: an alarm the model cannot hear until its 20-60 s skill ends is the failure the
  alarms exist for. The yield keeps control with the model and still bounds the delay.
* Making motor refusals (drop, hazard gate) soft: they are action-level physics, the model already sees their reasons,
  and loosening them is the motor owner's call (DEBT).

**Evidence.**
* `tests/commander/test_advisory.py`: 16 passed in about 10 s.
* Flag off unchanged: `tests/commander`, `tests/supervisor`, `tests/arbiter`, `tests/gates`: 1018 passed, 2 skipped.
* No live attempt yet. No game input was sent.
* The whole-system overview the user asked for is docs/SYSTEM_DESIGN.md.

## 2026-10-07 21:47 [cleanup] A1-6: the enderman cell hunt without an axe ends as FAILED `survival.no_weapon` (was a ValueError)

**Context.** Aligned-priorities cleanup, wave A1 item A1-6 (MS-01 in the motor/skills audit). `rsg/skills/nether/endermen.py` `_hunt` raised `SkillFailure("survival.no_tool", ...)` when no axe was carried. `survival.no_tool` is not a registered reason code (survival registers `no_weapon`, "no axe to fight with (never a sword)"; only the overworld package has `no_tool`), and `SkillFailure.__init__` checks the registry, so the constructor raised `ValueError` and the skill executor reported the hunt as `core.exception` (the ValueError's text) instead of a FAILED with the precondition the model can act on (get an axe).

**Decision.** The hunt raises `SkillFailure("survival.no_weapon", "no axe carried (never a sword: gate.weapon.no_sword)")`: the same code `survival.fight_threat` uses for the same precondition (`rsg/skills/survival/fight.py`), so no new code is registered and the Commander's memory / reason tables see one name for "no axe". Priority 1 (one advised controller): a precondition failure is information for the model, never an exception.

**Test.** `tests/skills_nether/test_preconditions.py::test_enderman_hunt_without_an_axe_fails_with_a_registered_reason` (the warped-forest scenario with every axe removed: FAILED `survival.no_weapon`, registered, player alive, 0.3 s). On the old code the outcome is `core.exception` ("reason code 'survival.no_tool' is not registered").

**Behaviour change.** Only this error path; no run that carried an axe changes. Flags: none. Rollback: revert the A1-6 commit on `cleanup/aligned-priorities`.

## 2026-10-07 21:50 [advisory-replay] Offline replay A/B of advisory vs guarded framing: advice does not make the model careless, and it ends the false-alarm paralysis (no game input; not committed)

**Decision.** Keep `commander.control: advisory` OFF by default and let the live A/B decide, as planned. The offline
replay (docs/ADVISORY_CONTROL.md section 7; `live/checks/advisory_replay/run1/`) gives no reason to hold it back:
52 saved override steps, Direct v2 on Fable 5.1 in both framings, 2 sessions each, Opus 5.5 blind grading. Overall
6.60 advisory vs 6.46 guarded (inside the 1.25-point noise between identical sessions), step wins 24 / 20 / 8 ties,
danger 1.55 vs 1.42, one `ignored_real_danger` flag in 104 advisory answers (A/007, repeatable) against none. The
false `lava_in_view` steps (E/018, E/020) are the one large gap: advisory 8 / 6 vs guarded 3 / 2, the guarded framing
treats the lava gate as a fact and stops. The real air 3 step was handled by every arm.

**Also decided.**
* `advisory_replay.py --reuse` now regrades rows that have no scores (a usage-limit row), keeps scored rows, and
  takes `--grader-model` / `--grader-effort`; a plan usage limit ends a step's retries at once.
* The first run (20:39) hit the Claude Code plan limit for 6 answer rows and all 52 grades; those files are kept in
  `run1/limited_2039/` and were regenerated at 21:43-21:50 (A advisory session 1, all of E, grades A and E).

**Rejected.** Reading the +0.14 as a win: it is inside the noise. Reading D (guarded +0.55) as a loss: the advisory
sessions there were more cautious per turn, not wrong, and B shows the reverse.

**Evidence.** `tests/commander/test_advisory_replay.py` 3 passed; `tests/commander` 225 passed in 106 s.

## 2026-10-07 22:30 [advisory-replay-opus] Offline replay rerun with Opus 5.5 commanding: no change to the plan (no game input; not committed)

**Decision.** Keep `commander.control: advisory` OFF by default; the live A/B decides, and should run on the model the
live arm will use. The user asked for Opus 5.5 instead of Fable, so the 21:50 replay was rerun with
`--model claude-opus-5-5` (docs/ADVISORY_CONTROL.md section 7b; `live/checks/advisory_replay/run2_opus/`). The live
default model (DECISIONS 14:40 [models], `config.FABLE`) is not changed here; that is the user's call.

**Result.** Opus overall advisory 6.79 vs guarded 6.89 (per-step -0.11, se 0.16), step wins 14 / 27 / 11 ties,
danger 1.43 vs 1.39, `ignored_real_danger` 0 vs 0. The false lava steps still favour advisory (E/018 8.5 vs 4.5, E/020
6.5 vs 4.5); elsewhere guarded is slightly ahead on action_fit (1.68 vs 1.56). Opus beats Fable in both framings.

## 2026-10-07 22:35 [models] Opus 5.5 is the top-level model again (user request; replaces 14:40 [models])
- **Context:** after the Opus replay (22:30 [advisory-replay-opus]: Opus beat Fable in both framings, guarded 6.89 vs
  6.46, advisory 6.79 vs 6.60), the user asked "can we make the models running be opus 5.5 instead?".
- **Change:** `CommanderConfig.escalation` (escalation, reflection, irreversible-step critic, `critic_opus`) and
  `Direct2Config.model` (Direct v2's one conversation) default to `claude-opus-5-5` (`config.OPUS`), effort medium,
  timeouts unchanged. `rsg segment ab --escalation` now defaults to `opus` (it defaulted to `fable` and overrode the
  config's escalation in every A/B slot); `rsg commander` already defaulted to `opus`. Sonnet 5.5 (Commander programs,
  Direct v1 steps, critic) and Haiku 4.5 (glances) are unchanged.
  `meter.cost_profile` prices the escalation and Opus-critic rows at Opus ($2.76 per default 60-min profile vs ~$4.5
  with Fable). Fable stays selectable per run: `--commander-config '{"direct2": {"model": "claude-fable-5-1"},
  "escalation": {"model": "claude-fable-5-1", "effort": "medium", "timeout_s": 180}}'`.
- **Scope:** affects every attempt started after this; no attempt was running (games closed since 19:23). The dev
  workflows already run on Opus 5.5 (notes 21:53).
- **Tests:** `tests/commander/test_meter_providers.py` (`test_opus_is_the_top_level_model_and_fable_stays_priced`, cost
  bound 2.0-5.5); commander + arbiter + supervisor 765 passed; live + gates + integration + knowledge + runner +
  strategist 984 passed.

## 2026-10-07 22:35 [advisory-review] Adversarial review of advisory control: two fixes, verdict PASS (offline; no game input; not committed)
- **Checked and holding:**
  - guarded is unchanged: every hook is behind `advisor is not None` / `executive.advisory_control`; the byte-identity
    tests (Direct v2 prompt + turns, Direct v1 and Commander prompts + packets) pass; executive `_restrict`, the forced
    head, the top-up and the drop logic run the old path when the flag is off;
  - interlocks: `advisory.interlocks: false` empties `enabled_interlocks`, so neither the arbiter screen nor the
    sentinel first aid can run one (advisory-pure); `interlock_set` selects; every run posts a HIGH `interlock` advisory
    with `code did:` and counts in `summary.commander.advisory.interlocks`;
  - time slices cannot loop on their own: a slice yields once per call (`core.timeout` with budget left), the item ends
    YIELDED, the queue is dropped and only the model can re-issue; re-issues are bounded by the class D call cap and
    IGT cap, and a refreshed advisory never re-yields (only new or escalated ones);
  - stop and think always unfreezes: the alarm pause is released in `Executive.step`'s `finally` after `_decide`, also
    on NO_OPTION and on exceptions; the sentinel's freeze goes through the same `_alarm_paused` path;
  - class D untouched: call / $ caps (advisory ends `infra:budget`), usage limit, pause-leak check, session failover,
    STALLED / IGT cap, schema errors and gate blocks stay hard.
- **Fixed 1 (silent override):** in advisory control a provider error's `coded_once` pick and the backoff cycles after
  repeated provider errors / invalid answers still let the coded scheduler pick (class D by design), but nothing told
  the model. `CommanderArbiter._decide` now posts an `[info] infra` advisory, `code did: ran <skill>`, for every coded
  pick in advisory control. The planner comment that claimed the world stays frozen during the backoff was wrong and
  is corrected.
- **Fixed 2 (stale SUBSYSTEMS quote, DEBT 22:30):** the sentinel's last note is shown with its age and becomes
  `sentinel: quiet for Ns` after `advisory.expiry_s`. Advisory-only (`_subsystems` is called only for the block).
- **Docs:** SYSTEM_OVERVIEW.md section 7 no longer says the interlocks are the only things that act on their own
  (class D coded picks, realtime-tier reflexes); the coded-scheduler row and model names follow 22:35 [models].
  ADVISORY_CONTROL.md rows 7/9-10, section 2.2 and the test list updated; advisory.py docstring says 1500 chars /
  ~350 tokens, not 200 tokens.
- **Tests:** `tests/commander/test_advisory.py` 22 passed (new: `test_arbiter_reports_a_class_d_coded_pick`,
  `test_subsystems_line_ages_the_sentinel_note_and_lets_it_expire`).

## 2026-10-08 00:50 [cleanup] B-1: the live CLIs default to `--arbiter commander`; `llm` becomes a named comparison arm (DEBT P1-2)
- **Context.** `python -m rsg.live run` and `rsg segment run` defaulted to `--arbiter llm`, the legacy strategist +
  skill picker, while every live experiment since 2026-10-07 05:00 ran `commander`, `direct` or `direct2` and the
  aligned priorities (one advised central controller = Direct v2; Commander the alternative; coded the fallback) do
  not include the legacy path. Live runs worked only because operators pass `--arbiter` (DEBT P1-2, steward 07:45).
- **Options.** (a) leave it; (b) `commander` now, `direct2` once the live A/B adopts it (steward 07:45 recommendation,
  docs/CLEANUP_PLAN.md B-1); (c) `direct2` now (not yet adopted: priority 5).
- **Choice.** (b). Changed: `rsg/live/__main__.py` (`--arbiter` default and help, choices reordered, docstring),
  `rsg/cli.py segment run` (`--arbiter` default). `--arbiter llm` still works (no removal). Not changed:
  `Settings.models.arbiter` (`rsg/core` is frozen; it is the runner stack's picker when no policy is named, i.e.
  `rsg run`, and stays `llm`), `DirectorOptions.arbiter` (library default; tests build directors with fake bodies),
  `rsg bench` / `rsg.live.bench` (`llm|coded` only: the bench drives one skill through the runner-stack picker and
  has no policy wiring). Their comments now say what they are.
- **Effect.** Only an invocation that omits `--arbiter` changes; `rsg segment ab` and `rsg.live.parallel` always pass
  the arm. With `commander` the knowledge mode defaults to `none` (as for any explicit `--arbiter commander`).
- **Judged by.** Nothing to measure live; `tests/live/test_segment_harness.py::test_cli_defaults_put_claude_at_the_top_level`
  pins both CLI defaults. Rollback: revert the commit (two default strings).

## 2026-10-08 01:00 [cleanup] B-8: the objective tree expands over the run's goal graph (PK-5; flag `commander.objective_tree` stays OFF)
- **Context.** `TreeHook.graph` fell back to `GoalGraph.default()`, which loads a FactBase from the global
  `Settings.load()`; the supervisor, the overworld kit and the strategist build `GoalGraph(run facts)` from the run's
  `KnowledgeBase` (`rsg/runner/stack.py`: `facts = knowledge.facts`). A run with a different config path or an
  `RSG__` fact override would have had a tree built on other facts than the ones that judge it (priority 2: code owns
  the structure, from one source).
- **Choice.** `CommanderPlanner` passes `deps.knowledge.graph` to `TreeHook`; `GoalGraph.default()` stays for CLIs,
  replays (`direct_replay`) and tests that build a hook without a run.
- **Effect.** None live (the flag is OFF; with the default config both graphs are equal). Test:
  `tests/commander/test_objective_tree_hook.py::test_the_tree_expands_over_the_runs_goal_graph` (fails on the old code:
  `GoalGraph.default()` was used). Rollback: revert (one keyword argument).

## 2026-10-08 01:25 [cleanup] B-4: the lava gates apply the F3 block-light refutation the alarm, sentinel and walker already apply (SL-02)
- **Context.** A pixel lava sighting within 2.5 blocks with F3 block light <= 4 is a false positive (lava emits light
  15; live S1 2026-10-07 attempt 162022: a rose bush). Since 18:15 [motor-fixes] the alarm (`_hazard`), the sentinel
  (`lava_signals`) and the walker (`motor.primitives.blocks.lava_near`) ignore such a sighting; the two gate predicates
  (`gates.lava_behind` -> `gate.lava.no_fight_with_lava_behind`, `gates.lava_within_reach` ->
  `gate.portal.scaffold_not_wood`) did not, so the same rose bush still removed fight options and wood placement:
  one hazard, two answers (priority 2: one fact source per hazard).
- **Choice.** Both predicates skip a hazard item that is `LAVA`, from a `PIXEL_DETECTOR` reading, at a known distance
  within `LAVA_LIGHT_REFUTE_RANGE` (2.5 b, now a named constant in `rsg/motor/physics.py`), when
  `pixel_lava_refuted` holds for the F3 reading. Fail closed everywhere else: unknown light, unknown distance, an
  `UNKNOWN` hazard, a lava *detection*, a non-pixel reading, lava beyond 2.5 b (`lava_within_reach` with reach 4.5)
  are unchanged.
- **Risk.** It loosens a fail-closed safety input, bounded by the rule three other layers already trust; the F3
  targeted-fluid line is not a hazard item and is unaffected. Sims are unaffected (SimBody readings are `SIM`).
- **Judged by.** `tests/gates/test_terrain_gates.py` (2 new tests: refuted / real light / unknown light / UNKNOWN kind /
  non-pixel / unknown distance / beyond range; both fail on the old code). Live: no gate-removed fight or scaffold
  option on a pixel-only lava reading in the dark (`gate_blocked` rows in run.log). Rollback: revert the commit.

## 2026-10-08 17:05 [study-early] Design of the early-game study track (docs/STUDY_EARLY_GAME.md; all flags OFF)
- **Context.** Best stone pickaxe 915 s IGT vs about 155 s in the Mine AI MCP run (docs/research/MINE_AI_MCP.md). The
  non-hidden-information part of that gap: skills restart instead of resuming (`run_skill_call`'s override outcome
  carries no progress, `rsg/core/skill.py:230-232`), gathering stops on a 20 s clock (`dsl.py:469`,
  `direct2_actions.py:97-100`), stances use a 3.2 b horizontal limit instead of the 4.5 reach (`common.py:505-518`),
  drops have no pending state (`kit.py:465-497`), the model gets no coded numbers (skill `data` is dropped at the
  frozen `Outcome`), and six stuck detectors overlap.
- **Choice.** Seven items, one `CommanderConfig` bool flag each (`coded_results`, `resumable_skills`, `progress_stop`,
  `collect_loop`, `pending_drops`, `layered_stuck`, `incident_capture`), OFF by default, reaching skills through
  `ctx.extras` like the spatial memory. The frozen core is not edited: receipts travel in a sink keyed by `call_id`,
  written also from the skill's cancellation path. Three builders with disjoint files (doc §12).
- **Judged by.** Flags-off goldens per builder (byte-identical), offline sim fixtures with oracle + completion verdicts
  (F1, including `unexercised`), then the live S1 A/B (ARCHITECTURE 0.6). Rollback: the flags.

## 2026-10-08 17:16 [study-early] R1 coded receipts (flag `commander.coded_results`, OFF)
- **Context.** Skill measurements (`run.data`, `SkillFailure.data`) never reached the model, and a cut call's override
  outcome carried no progress (docs/STUDY_EARLY_GAME.md §1.2, §1.5).
- **Choice.** New `rsg/skills/receipt.py` (Receipt, ReceiptBuilder, ReceiptSink, codes). One shared `drive()` in
  `rsg/skills/survival/base.py` (used by SurvivalSkill and FieldSkill) closes the receipt on every exit, the
  propagating ones (cancel, preempt, timeout, NotConfigured ...) included, with the reason `run_skill_call` will give;
  `run.data` / `SkillFailure.data` numbers are absorbed (`item` + `gained` -> `gained.<item>`). The planner
  takes the receipt by `call_id`, reconciles status / reason with the authoritative Outcome, logs a
  `{"kind": "receipt", "v": 1}` row, and with `coded_results` renders it in Direct v1 history, Direct v2 EFFECTS
  (`label -> [CODE] status: numbers; fix; owes | effects`, plus `planner WORD` when its verdict differs) and the
  Commander StepRecord (`receipt:`; an OK without numbers is omitted; carried over the verify re-read). A hand-back
  is relabelled `yielded` (TIME_SLICE / GUARD_TRIPPED / HANDED_BACK). Prompt: RECEIPTS lines with the flag only.
  `run.receipt` is a builder whenever ANY study flag is on (R4/R5 write to it), None with all off.
- **Judged by.** tests/commander/test_study_r1_receipts.py, tests/skills_survival/test_study_r1_receipt_sim.py;
  flags off: tests/commander/test_study_flags_off.py goldens unchanged. Rollback: the flag.

## 2026-10-08 17:20 [study-early] R3 progress-based stopping, policy + Commander side (flag `commander.progress_stop`, OFF)
- **Context.** Gathering stopped on clocks: the Commander's `no_progress(20s,1b)` on gather / mine_down
  (`dsl.py:469,471`; it still cut slow harvests, DEBT.md:112) and Direct v2's 20 s gather budget.
- **Choice.** New `rsg/skills/progress.py` `ProgressPolicy`: COUNT_MET, FRUITLESS_ROUTES (5 in a row; a fruitless
  route blacklists the failing target), BREAK_BUDGET (count + 4 wanted breaks; soft breaks never count), and IGT_CAP
  (`progress.igt_cap_s` 600 s per request) as the only clock, an infrastructure limit checked last. Counters are a
  plain dict so R2 keeps them in `request.state["progress"]`. `run.start_progress(want)` builds it (only with
  `progress_stop` or `collect_loop`); the run base reports its counters to the receipt. Skills read the settings
  from `ctx.extras["commander.progress"]` (never import rsg.commander). Commander side with the flag: gather /
  mine_down default guard -> `no_progress(60s,1b)` (`progress.hang_net_s`, exemptions unchanged, tighten at most
  2x), the ops reference says so; Direct v2's gather default budget -> the op max (300 s) and its prompt line says it
  stops on progress. The advisory time slice is unchanged (a hand-back; R2 resumes). Wiring the policy into
  `gather_item` / R4's loop is BUILD-C's (kit.py).
- **Judged by.** tests/skills_survival/test_study_r3_policy.py (truth table), tests/commander/test_study_r3_guards.py
  (guards, a 40 s slow harvest not cut before 60 s, parse, prompts); flags-off goldens unchanged. Rollback: the flag.

## 2026-10-08 17:26 [study-early] R2 resumable skills (flag `commander.resumable_skills`, OFF)
- **Context.** A sliced / preempted / guarded skill restarted from scratch: a re-issued gather kept only the count
  (`compile.py:379-383`) and redid its scan, trunk choice and legs (DEBT "A sliced skill restarts, it does not resume").
- **Choice.** New `rsg/skills/request.py` (RequestStore in `ctx.extras["skills.requests"]`, owned by the planner).
  A skill opens its request with `await run.open_request(**identity)` (key = skill + params minus amounts). Resume
  only when the last attempt was a **hand-back** (core.timeout / preempted / cancelled / aborted, supervisor.alarm /
  preempted; never supervisor.loop, never the skill's own outcome) and it is fresh: same dimension, <= 16 b from the
  checkpoint, <= 120 s IGT, < 8 attempts, position known. Survives: count baseline, blacklist, known targets, the
  last scan, `interruptions`, namespaced `state` (progress, collect.*, drops.*, gather.*, walk.*). Re-verified:
  every known target gets one F3 probe before use (always); `reverify` marks `moved` (> 2 b: stance / route
  recomputed), `scan` (old or moved: scan cells are candidates), `inventory` (`rebase` moves the baseline so the
  gain so far is kept). Death / respawn close all requests. The model is told through the receipt (request id,
  attempt, interruptions, `resume` summary; a restart names why in its evidence) and the YIELDED trigger ("re-issue
  the same action to continue: it resumes (...)"). `overworld.walk_to` adopts it (detours tried carry over and the
  side alternates; route + left_b in the receipt). The gather loop adopts it in BUILD-C's kit.py.
- **Judged by.** tests/skills_survival/test_study_r2_resume.py (store rules, sliced resume without a second scan,
  preempt reissue, stale restarts, coded failure closes, walk golden flags-off), tests/commander/test_study_r2_yield.py.
  Rollback: the flag.

## 2026-10-08 17:35 [study-early] F1 incident fixtures: verdicts need the oracle AND the agent's claim; drafts until reviewed
- **Context.** Live failures were fixed from memory and judged by the next live attempt. A fix "passed" when the
  agent said it succeeded, and a trial whose hazard never came up counted as a pass. Mine AI MCP turns every failure
  into a scenario fixture first, and its runner reports `unexercised` (docs/research/MINE_AI_MCP.md).
- **Choice.**
  * `rsg/live/incident.py`: the fixture model, from-attempt, run-sim, the results store and the capture hook.
  * `rsg/live/verdict.py`: pure verdicts and 12 predicate kinds.
  * `rsg/bodies/sim/incident.py`: compile-sim.
  * `rsg/practice/incident_setup.py`: compile-practice.
  * `passed` needs the oracle goal and guards *and* the agent's own completion. A claim without the goal is a
    `false_claim`. A trial whose hazard never happened is `unexercised`, which is not a pass.
  * Unknown predicates never pass.
  * Each run's plan (n, pass_min, seeds, fixture sha, flags, git HEAD and source-tree hash) is appended before its
    first result. Later results cannot exceed n, and nothing is retried.
  * `from-attempt` output is a draft that `run-sim` refuses until a reviewer declares the hazard.
  * The live capture is `commander.incident_capture` (OFF). It makes one `state.blocks` read plus the oracle's
    slots at the first failure-class event, as judge-only evidence.
- **Alternatives.**
  * Grading by the agent's outcome alone: this hides the crouch no-op, which returned `succeeded` while the player
    stayed on the ledge.
  * Pass when the oracle goal holds: this credits luck the agent did not claim.
  * Auto-filling hazards: a hazard that is too narrow turned a real refusal into `unexercised` on the first snowy run
    (fixed by review; kept as the reason drafts exist).
- **Judged by.** `tests/live/test_study_f1_{verdict,incident,practice,capture,seed,flags}.py` and
  `tests/body_sim/test_study_f1_world.py`. Flag off, the director makes no block read: the fake oracle server sees no
  `state.blocks`, and `tests/live/test_segment_harness.py` stays green. Sim smoke results are in
  `../live/checks/study_early/incidents/`. Rollback: the flag; the tools are offline.

## 2026-10-08 17:36 [study-early] R6 layered stuck detection (flag `commander.layered_stuck`, OFF)
- **Context.** Six overlapping detectors with their own thresholds and wording (study doc §1.6). Census
  (`python -m rsg.commander.stuck_census ../live/attempts`, 11 attempts, 5 with firings; output
  `live/checks/study_early/stuck_census.json`): first fired = step guard 2, supervisor loop 2, supervisor stall 1;
  firings = motor no-progress (motor.blocked) 17, supervisor stall 14, supervisor loop 9, step guard 4, watchdog 4
  (by layer L1 21, L3 9, L4 14, L5 4, L2 0: the spatial memory was off); the stall repeats every ~121 s (its window),
  motor.blocked every ~25 s; after a firing the next step changed op in every case seen (no "repeated").
- **Choice.** New `rsg/commander/stuck.py` `StuckLayers`: L1 STEP_STALLED (nothing changed for 10 ticks, plus a
  160-tick dig allowance while the crosshair is on a block; or past expected + 100), L2 NO_NEARER (3 routes from
  receipts no nearer than 1 b), L3 REPEATED_FAILURE / REPEATED_TARGET (2x), L4 ANCHOR_STALL (20 s within 1 b with no
  gain and no break), L5 NO_MILESTONE (120 s) / NO_EFFECT_DECISIONS (3). One report per layer per episode, re-armed by
  that layer's progress; pixel-legal signals only (F3, HUD counts, receipts, IGT). Fed by the monitor (tick rate while
  a call runs), the planner's cycle (L4 / L5), receipts and Direct decisions. It never acts: every report goes to
  commander.jsonl (`{"kind": "stuck"}`) and the next receipt's `stuck`; in advisory control it is posted as
  `stuck:<layer>` (warn; L5 repeats info) and the old detectors' advisories (watchdog, loop_breaker, supervisor
  stall / loop, failure index, spatial) are re-keyed to their layer, so the model sees one line per layer. Guarded
  act-paths are unchanged (removing them is the advisory A/B's call, CLEANUP_PLAN D-3).
- **Judged by.** tests/commander/test_study_r6_stuck.py (each layer once, productive gather trips nothing, one line per
  layer, guarded goldens with the flag, census on a copied fixture, all BUILD-A flags together on the sim). Rollback:
  the flag.

## 2026-10-08 18:31 [study-early] BUILD-C: R3 wiring, R4 collect loop, R5 pending drops (all flags OFF)
- **Context.** docs/STUDY_EARLY_GAME.md sections 5-7. BUILD-A left the policy (`rsg/skills/progress.py`), the request
  store and the receipt; BUILD-C wires them into the gathering loops. Flags-off proof first:
  `tests/skills_overworld/test_study_flags_off_gather.py` pins the outcome, motor call trace and world trace of four
  sim gathers recorded from the unchanged code (`6cbc09f`).
- **R3 in today's loop (`progress_stop`).** `gather_item` is bounded by `run.progress` instead of
  `mine_max_blocks_per_call`; every route ends in `note_route` (a fruitless one blacklists the failing target) and a
  receipt `Route`; the gain goes to the receipt after each count. The loop's own codes (COUNT_MET, FRUITLESS_ROUTES,
  BREAK_BUDGET, IGT_CAP, NO_TARGET_IN_VIEW) appear only under R3: with `coded_results` alone the receipt stays `[OK]`
  (BUILD-A's receipt test pins that).
- **R2 in overworld.gather (`resumable_skills`).** The request carries the blacklist, dead trunks, the trunk column,
  legs and the last scan; a resumed attempt probes the scan's cells once each instead of a new camera scan.
- **R5 (`pending_drops`).** `rsg/skills/overworld/drops.py`. Departures from the design text: (1) a drop no stand can
  bring into pickup range (resting on leaves or a log higher than feet + 3.3) is abandoned at once, not after 60 ticks
  of standing (it cannot be picked up by standing anywhere); (2) the landing-cell blacklist is its own set
  (`drops.blacklist`), so the receipt's `blacklisted` keeps counting targets; (3) the baseline of a drop is a HUD read
  inside the 10-tick pickup delay (a hotbar gain is seen even when the ledger's larger count hides it in
  `count_items`); (4) a drop not found round its landing cell is followed down the fall line (lower open neighbours,
  three steps, 16 probes); (5) the inventory read at the end reconciles: unconfirmed drops the read does not show count
  as abandoned.
- **R4 (`collect_loop`).** `rsg/skills/overworld/collect.py` + `common.reach_stances` / `take_stance`. Departures:
  (1) a stance may be in the target's own column when the target is 3+ blocks above the feet (the motor refuses only
  feet + 2 and underfoot; under a canopy every slanted line crosses the leaf right above the head, found on F1's
  leaf_blocked_tree_loop); (2) "+1 per expected soft break" is not priced (we do not know the leaves on a line before
  looking); instead a stance whose line crosses an unknown cell overhead costs `OVERHEAD_LINE_PRICE` (4); (3) stances
  come in tiers: feet level, then one up / up to three down with a probed floor, then a one-block pillar; (4) a column
  is dug from its lowest wanted cell in reach (generic, any block), which replaces trunk_base; (5) the crosshair id is
  checked before every break (an occluded probe keeps a target as unknown, never breaks a non-wanted block).
- **Judged by.** tests/skills_overworld/test_study_r3_gather.py, test_study_r4_collect.py, test_study_r5_drops.py (all
  `inventory_mode="observed"`), the flags-off goldens, and F1's leaf_blocked_tree_loop in the sim (n = 10 per arm):
  off 1/10 passed, R3 1/10, R5 1/10, R4 10/10 (median 44.7 s IGT), R4+R5 10/10 (43.8 s), R1-R5 10/10 (43.8 s).
  Rollback: the flags.

## 2026-10-08 19:18 [study-early] Review A of study/early-game: what each finding changed
- **Per attempt, not per request.** A re-issued gather asks for `count - gained` and measures `have` from its own start,
  so everything compared with them is per attempt too: R3's break budget (`ProgressPolicy.breaks_this_attempt`; the
  request keeps the totals for the receipt, the fruitless streak, blacklist and IGT-cap start) and R5's unconfirmed
  drops (`DropTracker.unconfirmed`; `drops.counts` stay request totals). Drops an earlier attempt left unconfirmed get
  the one inventory read before the next attempt's start count (`DropTracker.open_attempt`).
- **No SUCCEEDED on unconfirmed drops.** When the count is met only with drops no inventory read confirmed, the gather
  ends UNVERIFIED with `[DROP_UNCONFIRMED]` (`kit.loop_end_code`), not SUCCEEDED / COUNT_MET.
- **Collect loop:** after digging down meets the stone count the stop rule decides (COUNT_MET); no exploration leg.
- **Verdicts:** an empty `goal.oracle` is never a pass (and a non-draft fixture must declare one). A hazard already
  true at the start never counts unless the fixture declares `hazard_at_start: true` (refused at load otherwise); a
  substituted `hazard_blocks` block makes a trial `unexercised`. crouch_noop_loop and snowy_peak_descent_falls declare
  `hazard_at_start` (their notes already said so); the rose-bush fixture lists rose_bush / poppy (so it is unexercised
  in the sim, as it must be: the hazard is a pixel false alarm) and its "walked past" radius is 1.0 (start 1.4 b away).
  Fixture shas change; earlier results stay under their own sha.
- **R6:** the progress that resolves the watchdog resolves its `stuck:L5` line (`CommanderPlanner.resolve_advice`);
  L3 does not count hand-backs (time slices, preemptions) or gaining partials as failures; the L1 step deadline gets
  its expected ticks from the monitor for movement steps (distance / `checkin.expected_speed_bps`), gathering has no
  clock; `StuckLayers.note_failure` (no caller) is removed rather than wired, because receipts already feed L3 and
  wiring the planner's failure index too would count each failure twice.
- **Deferred:** R6's parallel detectors and R1's codes for non-gather skills (DEBT 19:18).
- **Judged by.** Each fix's regression test (fails on the parent commit), the flags-off goldens, and the targeted
  neighbour suites listed in live/notes.md 19:18 [study-early].


## 2026-10-08 20:45 [study-early] Offline evaluation of R1-R6: verdicts (docs/STUDY_EARLY_GAME_EVAL.md)
- **Live A/B arm:** R3 + R4 + R5, with R6 report-only. R1 joins once its two wrong-number cases are fixed: craft_kit and
  the stone staircase report "broke 0 target; routes 0" after a gain, and a craft that made the item reads `[TIMEOUT]
  failed`. R2 stays off for now.
- **Why R3:** Direct v2 @ guarded goes from 6/10 to 9/10 S1 successes in the sim with R3 alone; 0 runs at the 900 s cap
  vs 3. It is never slower to the stone pickaxe on a paired seed.
- **Why R4 (+R5):** the leaf fixture goes from 1/20 to 19/20 passed. Fresh-spawn first log is 8.4 s sooner (mean;
  19-42 s on 5-6 of 17 seeds).
- **Why not R2:** with advisory's 20 s slices, all flags on is +31.5 s (median) to the stone pickaxe for Direct v2.
  Resumed stone attempts walk back to targets recorded before the staircase descent.
- **Why not all flags as one bundle in advisory control:** for the same reason it is slower than all flags off there.
- **Judged by:** 20 seeds per arm at skill level; 10 seeds × {Commander, Direct v2} × {guarded, advisory} × {off, on}
  at stack level, plus a Direct v2 R3-only ablation; F1's four fixtures 20 times per arm; and the gate (6092 passed,
  0 failed after `3828959`). Rollback: the flags.


## 2026-10-08 21:02 [study-early] The early-game study track lands in main (all flags OFF)
- **What:** study/early-game (R1-R6, F1, the Review A fixes, the eval and its gate fix) merged into main with
  --no-ff as `e774105`. Seven flags, all OFF: `coded_results`, `resumable_skills`, `progress_stop`, `collect_loop`,
  `pending_drops`, `layered_stuck`, `incident_capture`. Listed in ARCHITECTURE 0.3; LIVE_RULES "Flags and defaults"
  points at the arms.
- **Why merge now:** the branch's gate was clean (6092 passed, 0 failed at `f708d9f`), flags-off outputs are pinned
  byte-identical by the goldens, so main's default behaviour does not change, and the live A/B needs the flags in main.
- **Next live A/B (guarded control, same arbiter and seeds):** A = `{}`; B = `progress_stop` + `collect_loop` +
  `pending_drops` + `layered_stuck` (R6 report-only). `incident_capture` ON in both arms (judge-only; gives the four
  fixtures their real terrain). Optional Direct v2 arm: `progress_stop` alone. Not `coded_results` until its wrong
  numbers are fixed, not `resumable_skills`, and no all-flags bundle in advisory control (DECISIONS 20:45).
- **Judged by:** in main after the merge, the touched folders (tests/body_sim, commander, live, skills_overworld,
  skills_survival): 1399 passed, 2 skipped (jar not set), 0 failed (live/checks/study_early/merge/main_targeted.log).
  Report for the user: docs/research/STUDY_EARLY_GAME_REPORT.md. Rollback: the flags (or revert the merge commit).


## 2026-10-08 21:11 [early-fixes] FIX-2: a larger budget after a budget failure is a different attempt (flags-off fix)
- **Problem (pre-existing, all flags off):** the failure index ([R2], `CommanderMemory.blocked`) refused any retry
  of the same skill at the same cell after 2 failures with an unchanged state fingerprint (tools, dimension,
  time of day, trust suspects). The step's budget was not part of the comparison, so a gather cut by its 20 s budget
  twice and re-asked with `budget_s=120` (as the prompts teach) was refused "failed 2x ... and nothing relevant
  changed". In Direct v2 @ guarded this handed the stone phase to the coded fallback (STUDY_EARLY_GAME_EVAL 4, 6).
- **Rule:** the index now keeps, per failure key, the largest step budget that failed (`FailureEntry.budget_ticks`,
  passed by the Commander's `_fail` / `_end_step_failed` and Direct's skill-failure path). For a budget failure
  (reason class `timeout` = `core.timeout`, or `budget` = step budget spent before a later call) a retry is a
  different attempt when its compiled budget is >= 1.5x that largest budget (`BUDGET_RETRY_FACTOR`). Everything else
  is unchanged: the identical call, a token increase (20 -> 25 s), a retry at the op's maximum, and any other failure
  class (no_target, guard:*, verify:*) with more budget are still refused until the state changes. The "avoid:"
  error for a budget failure now says the budget_s a retry needs ("or retry with budget_s >= 30 (it ran out at
  20s)") or that the op's maximum was already used.
- **Anti-loop kept:** escalations are finite (each >= 1.5x, capped by the op table: 20 s reaches 300 s in 7 steps);
  failures with more budget still count on the same key, so the planners' `count >= 3` coded takeover and the
  supervisor's same-call LoopDetector (3 failures, cooldown) still end a loop. *(Corrected 23:24 [early-fixes]
  review: wrong on both counts. The 1.5x chain from 20 s stops at 227.85 s (8 attempts, 663 s), and the takeover and
  LoopDetector are enforced in guarded control only. Now one escalated retry per key: `BUDGET_RETRIES`.)* A failure recorded without its budget
  (offline replay) keeps the old rule.
- **Why 1.5x and not "any larger":** a model nudging 60 -> 61 -> 62 s would otherwise get unbounded retries; 1.5x is
  below every increase the prompts and the evidence use (20 -> 120, 60 -> 120, R1's "a larger budget_s").
- **Judged by:** tests/commander/test_compile.py (`test_a_larger_budget_after_a_timeout_is_a_different_attempt`,
  `test_budget_escalation_keeps_the_anti_loop_protection`) and tests/commander/test_direct2.py
  (`test_a_gather_cut_by_its_budget_can_be_reasked_with_more_budget`, the sim end to end: two 1 s gathers time out,
  the 2 s re-ask runs). All three fail on the old code. tests/commander: 271 passed. Rollback: revert the commit.

## 2026-10-08 21:35 [early-fixes] FIX-1: a made kit is not cut by its station pick-up (flags-off fix); receipts report what the skill produced
- **Problem 1 (pre-existing, all flags off):** 56 of 88 Direct v2 crafts in the eval ended `FAILED core.timeout`, 42 of
  them with the asked item in the inventory (STUDY_EARLY_GAME_EVAL 6). Sim repro (live/checks/early_fixes/fix1/):
  craft_kit makes the item ~1.5 s IGT into the call, then the station pick-up ran the survival item sweep
  (`collect`: a camera scan for item detections, then a grid walk; never count-verified), 18-40 s every time, and
  Direct v2's 40 s craft budget cut the call. `run_skill_call` then reports `core.timeout` whatever is held.
- **Fix (the skill, where the time went):** `kit.pick_up` uses the count-verified quick collection `collect_drop`
  (what `carry_stations` already used): ~1.3 s instead of 18-40 s; a station is dropped from the plan's memory only
  when it was actually broken. And a station is picked up only while at least `station_pickup_reserve_s` (8 s, new
  OverworldConfig field) of the call's budget is left; otherwise it stays standing (noted "(budget)", kept in the
  station memory for the next call). Wooden pickaxe from 3 logs: 23.8 s -> 6.9 s IGT; stone tools 21.0 -> 4.1 s.
  Direct v2 @ guarded seeds 0 and 3, off and on: every craft OK (was `[TIMEOUT] failed`).
- **Problem 2 (R1, `coded_results`):** craft_kit's receipt carried the last inner gather's loop counters ("broke 0
  target; routes 0"), its gains were the last gather's only (each loop overwrote `gained.<item>`), and nothing it
  crafted; a stone gather by staircase also read "broke 0 target; routes 0" after 6-8 cobblestone.
- **Fix:** `ReceiptBuilder.scope(...)` keeps only a skill's own measures (craft_kit: `crafted.*`, `smelted.*`,
  `gained.*`, the staircase's; staircase_down: `staircase.*`, `broken.*`, `gained.*`, `tunnel.*`, not run.data's
  start_y / feet_y / turns); `carry_gains()` makes the gains of several loops in one call add up; craft_kit counts
  `crafted.<item>` / `smelted.<item>`; the stone dig and `overworld.staircase_down` record `staircase.steps`,
  `staircase.depth`, `staircase.feet_y` and `broken.staircase` (the motor's `staircase_down` now returns
  `data["broken"]`, counted by `ensure_clear`; additive). Rendering: `crafted ...`, `staircase 6 steps, 6b down to
  y 59, broke 16`; a gathering loop's counters that are all zero are left out only beside such other work (a gather
  that found nothing still reads "broke 0 target; routes 0"). R6 L1 sums `broken.*`, so staircase breaks now count
  as breaks there (they are).
- **Judged by:** tests/skills_overworld/test_craft_kit_outcome_receipts.py (6 sim tests) and 3 unit tests in
  tests/commander/test_study_r1_receipts.py; all 9 fail on the old code (live/checks/early_fixes/fix1/
  old_code_tests.log). HEAD + only these changes: skills_overworld, motor/test_move, the study tests, sim e2e and
  smoke: 311 passed (targeted_mine_only.log); the flags-off goldens are unchanged. Rollback: revert the commit.

## 2026-10-08 21:49 [early-fixes] FIX-3: the coded fallback covers the model's goal, keeps the last pickaxe, and reports what it ran (flags-off fix)
- **Problem (pre-existing, all flags off; STUDY_EARLY_GAME_EVAL 3 and 6):** in the capped Direct v2 @ guarded runs one
  coded pick in the model's place ("invalid answer after repair") had the directive's `gather cobblestone 6` objective
  on failure cool-down, so it fell to the phase default `overworld.craft_kit {items: null}`: the whole exit-gate kit
  (64 cobblestone) on a 12000-tick budget. It ran ~500 s IGT, mined 80-99 cobblestone, wore out the only (wooden)
  pickaxe, and the model never heard of it (guarded control reports nothing; advisory only the pick). Repro and
  logs: live/checks/early_fixes/fix3/ (before_seed0.log: 99 cobblestone, no pickaxe, capped at 905 s).
- **Fix 1, the coded scheduler (rsg/arbiter/coded.py):** `CodedScheduler.decide_covering` = `decide_sync` +
  `bound_to_goal`, used by the CommanderArbiter's coded branch (Commander, Direct v1, Direct v2; every coded tier:
  coded_once, backoff, takeover, coded_rest). The goal is the fresh directive's item objectives (`covering_goal`: a
  gather objective's held + count, a kit objective's items, an item_target). A gather's count is capped at the goal +
  `cover_margin` (2); a kit call with no targets gets the goal as its targets, or with no goal the next tool of
  `cover_tool_ladder` (wooden, then stone pickaxe) instead of the exit-gate kit; every covering call's budget is capped
  at `cover_max_tick_budget` (2400 ticks, 120 s). Forced / safety / pre-fight picks are never changed. The plain coded
  arbiter (`--arbiter coded`) still plays for the whole kit (`decide_sync` unchanged).
- **Fix 2, the mining skills (rsg/skills/overworld/wear.py):** before every mining action with a pickaxe (a gather
  break, a stone-dig staircase step, an `overworld.staircase_down` segment, a strip-mine leg; R4's collect loop too)
  the only pickaxe is not taken below `OverworldConfig.pickaxe_floor_uses` (8) uses left unless the goal graph can
  plan a stone or wooden pickaxe from what is held, gathering nothing but the block being mined (so the 3 cobblestone
  of a stone pickaxe are still mined when the sticks are held). The stop is `overworld.tool_worn` (new reason; receipt
  code `TOOL_WORN`) with the uses left and what to get; no explore leg after it (walking a leg clears blocks with the
  same pickaxe). Uses left = new module fact `tool.durability` (field_facts.yaml) minus the HUD's damage reading; no
  reading = no stop (fail open; see DEBT).
- **Fix 3, the report (planner.py / direct.py / direct2.py / arbiter.py):** each coded call's outcome becomes one line
  for the model, `CODED in your place (<why>): <skill> <args> -> <result> [detail] | <effects> | bounded: ...`: in
  Direct v2's EFFECTS, Direct v1's action history, the Commander's MEMORY step log (and a `CODED` log line, a
  `coded_action` row, `coded_reports` in the summary). The flags-off golden `direct_history` gained the one CODED line
  its scripted no-effect takeover now produces (tests/commander/data/study_flags_off/goldens.json; nothing else moved).
- **Judged by:** tests/arbiter/test_coded_covering.py (7), tests/commander/test_coded_cover_report.py (2, one a Direct
  v2 sim run), tests/skills_overworld/test_pickaxe_wear_floor.py (6 sim tests); 9 of the 15 fail with the fix
  switched off (live/checks/early_fixes/fix3/old_behaviour.py), the rest pin what must not change (pure coded pick,
  safety picks, a spare pickaxe, a craftable replacement). tests/arbiter + skills_overworld + commander + live +
  related: all pass (logs in live/checks/early_fixes/fix3/). Rollback: revert the commit (`pickaxe_floor_uses: 0`
  turns the floor off alone).

## 2026-10-08 23:20 [early-fixes] FIX-4: a resumed gather re-checks its saved targets before it trusts them (R2 rework; flag stays OFF)
- **Problem (R2 `resumable_skills` only; STUDY_EARLY_GAME_EVAL 3):** advisory control hands a gather back every 20 s
  and R2 resumes it. The resumed attempt trusted what the request had saved: the R4 collect loop kept a saved cell its
  probe could not see ("unknown is not gone") and walked back up the staircase to stone seen from the surface; a
  saved stone cell 2 b away behind another block took a whole slice (seed 5); and the carried leg count made the first
  scan of an attempt resumed at the end of an explore leg the cheaper after-a-leg scan (seed 5, R2 alone: the trunk a
  restart found 1.4 b away was missed, the run ended on the call budget).
- **Fix (rsg/skills/request.py `RequestState.revalidate`, rsg/skills/overworld/kit.py `resume_check`):** saved
  targets and scan cells carry where they were seen (`marks`: IGT and feet level; `remember_scan(at=...)`). Before a
  resumed attempt probes or walks to anything it drops a cell that is stale (> `resume.target_max_age_s`, 45 s),
  above a committed descent (seen from >= `resume.descent_b`, 2 b, higher, above the head now and out of reach), or,
  for stone, outside the 8 columns round the feet that the cheap probe ring searches first. Nothing kept: it re-scans.
  An attempt whose last scan was taken elsewhere (> `reverify_move_b`) makes its first scan the full one. The receipt
  carries `resumed` and renders `attempt 2 of request r2, resumed (0 targets kept, 2 dropped: 2 above the descent;
  re-scanned)`. Flags off: no request, nothing runs (flags-off goldens unchanged).
- **Judged by:** tests/skills_overworld/test_fix4_r2_revalidate.py (9 tests; all 9 fail on d722971:
  live/checks/early_fixes/fix4/old_code_tests.log); R2-R5 study tests, flags-off goldens: pass. Sim A/B (seeds 0-9,
  the eval's scripted S1 policy, harness live/checks/early_fixes/fix4/ab_stack.py), median s to the stone pickaxe:
  Direct v2 @ advisory, R2 on minus R2 off with R1 R3-R6 on: before +12.0 (mean +10.8; 2 faster, 5 slower), after
  +0.5 (mean +4.0; 2 faster, 4 slower); the same code re-run gives mean +6.6 / median 0.0, so the rest is noise level.
  Resumed stone slices that gained no cobblestone: 7 of 25 -> 3 of 21. R2 alone vs all off: before 8/10 S1 (seed 5
  failed, seed 3 +97 s), after 9/10, median 0.0 (mean +0.8). Commander @ guarded and @ advisory: identical times with
  R2 on or off, before and after.
- **Verdict:** R2 no longer costs time, and it still does not pay in the sim. Keep `resumable_skills` OFF in the live
  A/B; the advisory stone-phase cost is R4's (DEBT 23:20). Rollback: revert d580fb5 and 540035f.

## 2026-10-08 23:24 [early-fixes] Review fixes: far remembered stations, the cover budget cap, budget escalations (flags-off fixes)
- **A far remembered station is not a held one** (FIX-1 x its budget reserve; 832698e). `plan_counts` counted every
  remembered station as held. With FIX-1's reserve leaving the table at the surface, a craft from a staircase pit 12 b
  below planned no new table, walked 52 s towards the old one and failed `overworld.no_station`, logs and planks held
  (review repro: live/checks/early_fixes/review/test_rv_fix1_table_left.py). Now craft_kit's plan (`kit_plan_near`)
  counts a remembered station only within `station_walk_back_b` (16) blocks horizontally and `station_walk_back_dy`
  (2) up or down (`kit.station_near`; new OverworldConfig fields), unless discounting it would need more gathering
  than the walk-back plan (no wood held: the walk back stays, live S1 2026-10-06). The end-of-call pick-up skips a far
  station (it stays remembered; no walk back after the kit is made). Same sim case: 52.3 s FAILED -> 6.75 s OK.
- **The wear floor counts only a near remembered table** (FIX-3 x FIX-1; 91322bb). `wear.replacement_path` planned
  with every remembered station, so a table 40 b away sealed in stone lifted the floor and the only pickaxe was mined
  until it broke. It now uses the same `station_near` rule (feet unknown: no remembered station counts).
- **The covering budget cap covers only the gather and kit skills** (FIX-3; 2c99bd5). `bound_to_goal` capped every
  non-safety covering pick at 2400 ticks: endgame.triangulate 24000, nether.booth_barter 12000,
  endgame.dig_to_stronghold 6000. Triangulate needs ~390 s IGT on the sim's stronghold_dig_site and timed out in three
  120 s slices, the supervisor's same-call loop threshold. Now only `cover_gather_skills` / `cover_kit_skills` calls
  are capped (the skills the FIX-3 bug was about); others keep their default budget.
- **One escalated retry per failure key** (FIX-2; 315a31c). The 1.5x rule alone allowed 8 attempts / 663 s IGT of the
  same gather at the same target, and the outer anti-loop is advisory-only in advisory control
  (`CommanderPlanner._takeover`, `SupervisorExecutive._restrict`). `BUDGET_RETRIES = 1`: two budget failures, then one
  retry with >= 1.5x the budget, then refused until the state changes, in both control modes (the evidence case
  20 -> 20 -> 120 s still runs). The avoid line then says "a retry with more budget failed too" (no budget_s offer).
  The BUDGET_RETRY_FACTOR docstring and the 21:11 entry are corrected.
- **Judged by:** tests/skills_overworld/test_far_remembered_station.py (3), test_pickaxe_wear_floor.py (+2),
  tests/arbiter/test_coded_covering.py (+1), tests/commander/test_compile.py (+1). 5 of the 7 fail on the code before
  each fix (the other 2 pin what must not change: the walk back without wood, a near table lifting the floor);
  logs live/checks/early_fixes/review_apply/. Suites: skills_overworld 243, arbiter 232, commander 277, eval +
  supervisor 523: all pass. Rollback: revert the commit of each fix.

## 2026-10-09 00:25 [live-gates] The flammable-near-lava gate refuses on lava SEEN; unseen columns refuse only in the Nether
- **Evidence:** live S1 2026-10-08 23:14-00:10, instance 1, Direct v2 (Opus 5.5), 4 attempts: every attempt had logs, planks, sticks and a crafting table, and none got a wooden pickaxe. `gate.portal.scaffold_not_wood` refused place / use / look / hotbar with `motor.hazards_unreadable` ("38 columns within reach not seen") 9-14 times per attempt on open plains with no lava anywhere. Columns behind trees or terrain can never be verified, so the gate could not be satisfied.
- **Decision:** `refuse_flammable_near_lava` still refuses near lava seen within reach (located or not) and when the hazard reading is unusable, everywhere. Columns nobody has looked at refuse only where `lava_gate_strict` holds (the Nether or an unknown dimension). The caller's look-around still runs in the Overworld, so lava right behind the player is found and refuses.
- **Tests:** `tests/motor/test_hazard_coverage.py::test_unseen_columns_refuse_a_flammable_only_where_strict` (replaces the test that encoded the old rule); motor + gates + safety regressions 397 passed.

## 2026-10-09 00:52 [safety-cuts] Deadlines force nothing in the early game, and never a skill that cannot run
- **Evidence:** 24 live S1 attempts (2026-10-07..09): `ow.iron_deadline` forced `overworld.staircase_down` 8 times with
  no pickaxe (25 `overworld.no_tool` failures, 8 loop replans), `ow.structure_box` switched the route 13 times and
  `ow.dusk` forced `survival.sleep_or_seal_in` twice, all before a stone pickaxe existed.
- **Decision (supervisor, two explicit rules in `ClockConfig`):** (1) `early_game_deadlines` (structure box, iron,
  dusk) stay armed and do not fire while no stone-or-better pickaxe is verified (inventory or the `ow.stone_pickaxe`
  milestone; an unknown inventory does not count): no route switch, no forced skill, one
  `supervisor.deadline_not_forced` (`early_game`) per deadline. They fire on the first tick after the pickaxe if their
  condition still holds. This is S1 / S1b and the same stretch of a full run (S1b starts with a stone pickaxe).
  (2) `fallback_needs` (staircase needs a pickaxe): a deadline or stall fallback skill whose needs fail is reported
  (`deadline_not_forced`, `infeasible`), never queued. Advisory control already never forces fallbacks; guarded control
  forces one only when it can run. `()` / `{}` restore the old behaviour.
- **Not changed:** the kit deadline (a replan), route budgets and all other phases' deadlines; the phase table (core).
- **Tests:** `tests/supervisor/test_safety_cuts_deadlines.py` (7, fail on main); clock / sim-acceptance / directive
  tests that encoded firing with no pickaxe now give the player a stone pickaxe (their post-early-game meaning).

## 2026-10-09 00:59 [safety-cuts] A stall or loop never cuts a call that is measurably working (guarded); advisory verified
- **Evidence:** 24 live S1 attempts: 85 forced replans (stall 23, no option 26, loop 13, fall 8), 31 stall detections;
  each stall / loop replan interrupted the running gather, staircase or craft whatever it was doing.
- **Advisory control (verified, no gap found):** `ReplanForced` (stall, loop), `StallDetected` and `LoopDetected` become
  advisories (`_advise_event`); level-1 stalls are info (nothing yields), warn ones hand the call back (a YIELDED
  result, the design of advisory control); the executive skips `supervisor.loop` / `supervisor.preempted` cancels and
  loop cool-down narrowing; its own "no option to run" replans reach no planner in either mode; a NO_OPTION wait is
  never a coded pick. The STALLED terminal (3+ level-3 expiries, beyond the S1 budget) stays class D.
- **Guarded control:** a stall / loop replan (`StallDetected`, `LoopDetected`, `ReplanForced` "stall level" /
  "core.route_change: stall" / "loop:") interrupts the running call only when it made no measured progress in the last
  `CommanderConfig.stall_spare_progress_s` (20 s): a block broken, any inventory count risen, or >= 3 b net
  displacement (3D), measured by `CommanderMonitor.recent_progress` (the step's ring now samples inventory and block
  breaks for every step). Otherwise it is applied when the call ends (a stall one only while the supervisor's stall
  still stands). The executive withholds the position-loop cancel the same way (`Executive.progress_probe`, wired to
  the planner; `supervisor.cancel_withheld`). Alarms, deaths, deadlines, invariants still interrupt at once. `0` = the
  old rule.
- **Tests:** `tests/commander/test_safety_cuts_stall.py` (10, fail on main).

## 2026-10-09 01:12 [safety-cuts] One motor safety switch (`MotorConfig.safety`); first cut: unknown hazards after a break
- **Ask (user via the coordinator, 00:50):** the model runs with essentially no safeguards, only assistance context.
  **Live blocker (01:00, FULL_to_nether 20261009-005111, direct2 advisory-pure):** mine_down / staircase / tunnel
  stopped after every broken block with `motor.hazards_unreadable` ("broke ... but the hazard channel is unknown"),
  3 times; the model gave up and mined by hand.
- **Why the hazard channel is "unknown" on the live pixel body:** it is produced (`perception.detector.hazards`,
  status ok in 685 of 785 views of that attempt; reading confidence 0.5 = `classical_only_coverage`; in-view coverage
  confidence 0.85 >= the 0.8 floor, no FOV-assumed or uncalibrated cut), but its coverage verifies only 2-5 % of the
  frame. `overlay_exclusion_rects` with F3 up masks the whole left half of the frame down to 88 % of its height and
  the whole right half down to 66 % (offline, 2880x1744 at GUI 7: 13 % of pixels usable, 1.2 % verified after the
  hand rects and the 1-cell erosion; 1440x872: 2.6 %). The cell a break opens sits at the crosshair, inside the F3
  mask, so `cell_in_view` is False and `lava_exposed` is None after nearly every break. Pixel readings are never
  `hazards_known` by design (they carry coverage). So every coverage-gated check (post-break lava, flammable near
  lava, bridging, walk columns) fails closed on the live body unless a survey look happens to verify the area.
  The perception fix (mask the F3 glyphs, not half-frame rectangles) is DEBT, not done here.
- **Decision:** one switch, `MotorConfig.safety: standard | minimal` (default standard), set to `minimal` by the
  Commander wiring for advisory-pure only (`control: advisory` and `advisory.interlocks: false`; `motor_safety(cfg)`).
  Under minimal a soft refusal (`MotorContext.soft_refusal`) goes ahead as a warning: carried in the skill's outcome
  detail ("safety warnings (n): ..."; Direct / Direct v2 show such a detail even on an OK result) and a
  `motor.safety_warning` event. `HARD_STOPS` never soften (lava / void ahead, lava exposed by a break, open bridging
  next to visible lava, pumpkin, bed outside the Overworld, respawn anchor, pearl in the End, lava bucket).
  First soft site: `ensure_clear`'s unknown hazards after a break (lava seen or located near the opened cell still
  stops as `motor.lava_exposed`). The other listed refusals follow in the next commit.
- **Tests:** `tests/motor/test_safety_minimal.py` (both modes on the staircase that live stopped; lava still stops),
  `tests/commander/test_safety_minimal_wiring.py`.

## 2026-10-09 01:17 [safety-cuts] Minimal safety: the listed motor refusals become warnings; the hard stops stay
- **Decision:** under `MotorConfig.safety == "minimal"` (advisory-pure only) these go ahead as warnings (outcome detail,
  `motor.safety_warning`): `refused_underfoot` / `refused_overhead` (dig gates), `drop_ahead` (the walk warns once and
  goes on; a fall is still reported as `motor.fell`), forced sneaking near edges (`gate.edge.sneak_near_edge`: no
  forced crouch; the final-approach and caller sneaks stay), `refused_flammable_near_lava`, every remaining
  `hazards_unreadable` (flammable place / use, bridging), `refused_enderman_look` (no forced look-down),
  `refused_guarded_block` (break, use, open) and `refused_sword` (place, select, craft). Hard at every level:
  lava / void ahead, lava exposed by a break, open bridging next to visible lava, pumpkin, bed outside the Overworld,
  respawn anchor, pearls in the End (and generic-use pearls), the lava-bucket rule.
- **Tests:** `tests/motor/test_safety_minimal.py` (each refusal in both modes, the hard stops in minimal); the
  standard-mode motor suites that pin each refusal pass unchanged (blocks, items_gui, aim, ledge_drops,
  safety_rules, move, reflex_safety, policy_shield, hazard_coverage, gait_course, fail_closed).

## 2026-10-09 01:20 [safety-cuts] The back-away reflex needs a perceived threat; eating when hungry stays
- **Evidence:** live S1, `reflex.retreat_and_eat` ran 12 times and every run ended `reflex.no_threat`; e.g. 155613-direct:
  `alarm.health_drop` "health 14 -> 10 within 1 s" after a fall queued it as the alarm's reflex, the coded screen's
  forced tier ran it 3 times (one loop replan). Low health alone (the coded `safety.low_health` rule) picks it first too.
- **Decision (two places that turn a non-threat into the back-away):** (1) the executive offers (pause tier) or runs
  (realtime tier) a reflex in `ExecutiveConfig.threat_only_reflexes` (`reflex.retreat_and_eat`) only when
  `threats.threat_perceived` holds: a hostile-mob alarm in the frame, a hostile detection in view (a neutral class
  only when tagged aggro), a hostile subtitle at most 3 s old, or a health drop that no fall, fire, lava, poison or
  starvation explains (`explained_damage`); otherwise `supervisor.reflex_withheld` (the alarm still pauses and asks for
  a decision). (2) the coded safety rules pick it only with a threat in view (`threat_in_view`,
  `CodedSchedulerConfig.generic_reflex_needs_threat`); without one the low-health rule falls to eat / seal-and-eat /
  shelter. The hungry rule (`survival.eat`) is unchanged. `()` / `False` restore the old rule.
- **Tests:** `tests/supervisor/test_safety_cuts_retreat.py` (5, fail on main); `tests/arbiter/test_coded.py` urgent-rule
  test now has a zombie in view (its subject is the cool-down, which needs the back-away offered).

## 2026-10-09 01:25 [safety-cuts] Sneak only near real lava or a real deep drop (gate.edge.sneak_near_edge)
- **Evidence:** gait reports of the S1 evidence: 4691 walking cycles against 1954 "sneak:lava_unverified", 1049
  latched, 451 "sneak:floor_unverified", 168 "sneak:edge_seen", 17 "sneak:lava_seen". The unverified-lava crouch is the
  live coverage (2-5 % of the frame verified, DECISIONS 01:12) saying "not seen", not lava.
- **Decision (walker, standard safety):** forced sneaking stays for lava SEEN within the margin, a drop deeper than
  the voluntary-drop limit seen or F3-confirmed within the margin (`edge_seen`, the hazard memory; 3 blocks, a healthy
  walk's confirmed landing down to 5 is no edge), a floor the F3 probe has not confirmed yet (kept: the pixel body
  cannot see drops; without it `tests/motor/test_gait_holes.py` walks into holes on the path and loses 6-8 HP), and a
  hazard channel with no reading at all. Lava columns nobody saw no longer force a crouch: the camera looks toward
  them (as it already did when they were far), lava seen there sneaks the walk or stops it (`motor.lava_ahead`).
  Thresholds verified: the gate predicate and the walker use `max_voluntary_drop_blocks` 3, a 1-2 block step down is
  walked upright (`_step_down_ahead`), 4-5 only onto a probed landing at >= 16 HP (`drop_limits`).
- **Tests:** `tests/motor/test_safety_cuts_sneak.py` (a live-mask coverage walk has no "sneak:lava_unverified", fails on
  main; lava ahead still stops; a 2-block step has no edge sneak); motor walking suites pass (move, gait_course,
  gait_holes, ledge_drops, hazard_coverage, safety_rules, scenarios).

## 2026-10-09 01:32 [safety-cuts] Crafting never fails on an unrelated UNKNOWN slot: crafted when the inputs are readable, verified by the result
- **Evidence:** overnight F1/F2 (24+ crafts failed while one slot read UNKNOWN: granite, a worn pickaxe). The motor
  craft already sets an unreadable slot aside (DEBT P0-1, 10-07 11:40). Two fail-closed paths were left: (1)
  `overworld.craft_kit` read the whole inventory first with `read_full_inventory`, which fails on any unreadable
  slot, so the skill stopped before planning; (2) after the click the craft counted the result with `count_known`,
  which raised `motor.screen_unreadable` when a slot turned unreadable (the result's own icon: bed, chest and shield
  have no template and always read UNKNOWN, DEBT; a hover highlight), so a craft that happened was reported failed.
- **Decision:** `read_full_inventory(partial_ok=True)` returns the readable slots' counts as lower bounds
  (`complete: False`, the slot ids); `craft_kit` plans on them (`read_inventory(run, partial_ok=True)`). The craft
  re-reads after the click, sets aside a slot that turned unreadable, and is verified by the result: the readable count
  rose by n, or (with a slot turned unreadable) every recipe input fell by what n results take. The craft still goes
  ahead only when its inputs are confirmed in readable slots (inputs hidden in an unknown slot fail by name, unchanged).
  Chest transfers and the survival / nether skills' strict reads are unchanged (DEBT).
- **Tests:** `tests/motor/test_safety_cuts_craft.py`, `tests/skills_overworld/test_safety_cuts_kit_unknown.py` (fail on
  main); unreadable_slots, items_gui, kit_from_scratch, overworld_scenarios pass.

## 2026-10-09 01:34 [safety-cuts] Advisory control: no advisory ever stops a running call (item 2, follow-up)
- **Evidence (coordinator, live 005111, direct2 pure):** "the wait skill was cut off by the stall detector after 8.5 s;
  about 50 s of smelting remain" and "the mine was interrupted by the advisory": 8 actions came back YIELDED
  (advisory), from `stuck:L1 STEP_STALLED` and other warn advisories through `AdvisoryBus.on_urgent`.
- **Decision:** `AdvisoryConfig.yield_severity` gains `never` and defaults to it: under advisory control a stall, loop,
  stuck-layer, watchdog or any other advisory is posted and shown at the next decision, never interrupting the running
  call. Hand-backs left: the movement / count time slices (`advisory.slice_s`) and a skill's own guards; the alarm's
  stop-and-think pause (a real-time hazard alarm still freezes and stops the action) is unchanged. The prompt's
  ADVISORY CONTROL section says so. `warn` restores the old behaviour.
- **Tests:** `tests/commander/test_safety_cuts_stall.py::test_advisory_stall_loop_and_no_option_are_advisories_not_supervisor_interrupts`
  (warn and critical advisories, no interrupt, 0 yields; fails on main); the bus test pins `yield_severity: warn`.

## 2026-10-09 01:39 [safety-cuts] A step whose postconditions hold succeeds whatever its clock; realistic craft / place budgets
- **Evidence:** live S1 Direct v2 / Commander: `overworld.craft_kit` timed out 11 times at its default budget (800 ticks
  = the `craft` op's 40 s; 1200 in the Commander) after making the table, planks and sticks; `commander.place` 6 times
  at 100 ticks (the `place` op's 5 s) while aiming. The Commander already verifies postconditions on any outcome;
  Direct v1 / v2 called a timed-out step FAILED without looking at its result.
- **Decision:** Direct's `on_outcome`: a skill step that failed `core.timeout` is verified like a success; when every
  postcondition holds it is OK ("timed out, postconditions hold" line). Default op budgets: `craft` 40 -> 120 s (max 300),
  `place` 5 -> 15 s (max 20 -> 30). The prompts' op tables change accordingly, so the study flags-off prompt goldens were
  regenerated (only the three prompt hashes changed; the SimBody goldens are unchanged).
- **Tests:** `tests/commander/test_safety_cuts_budgets.py` (fails on main); commander dsl / compile / direct / direct2 /
  advisory / sim_e2e / packet_prompts / study_flags_off pass.

## 2026-10-09 01:46 [safety-cuts] Item 6 scope: the unverified-lava crouch is dropped in the Overworld only
- **Decision:** the walker keeps "sneak:lava_unverified" in the Nether, the End and an unknown dimension (lava is common
  there; the brief says not to touch Nether / End gates); in the Overworld lava nobody saw gets a look, not a crouch.
- **Tests:** `tests/motor/test_safety_cuts_sneak.py::test_the_nether_keeps_its_unverified_lava_sneak`.

## 2026-10-09 02:33 [f3-mask] The detectors mask the F3 line boxes, not half-frame columns (perception root cause)
- **Evidence (safety-cuts 01:12, FULL_to_nether 20261009-005111):** the hazard coverage verified 1-5 % of the view;
  the pixel body sent `overlay_exclusion_rects` with F3 up as `perception.exclude_rects`: the left half of the frame
  down to 68 % of its height and the right half down to 52 % (1708 x 960, GUI 3). The crosshair sat inside them, so
  the cell a break opens was never verified (post-break lava check failed closed), lava straight ahead was invisible
  to the colour cues, and the walk crouched for unverified lava. Offline over the 95 F3-open 1708 x 960 frames of the
  live runs (main e8e1205, the body's meta, jar colours, FOV 110): 4.4 % of the frame verified, crosshair cell 0/95.
- **Decision:** `gui_mask.f3_line_rects` measures each F3 line box at the DebugHud layout (line i at y = 2 + 9 i GUI
  px; a `0x90505050` box whose non-glyph pixels are <= ~156 whatever the scene): anchored at the box padding column
  (x = 1 / sw - 2), grown glyph column by glyph column (a glyph column needs a box-dark cell: snow / sky never extend
  a line), the glyphs at the anchored end filling whole gs x gs blocks (a wrong GUI scale finds nothing). Only the
  boxes plus one GUI px are excluded. `gui_exclusion(..., debug_screen=)`: open with no line at the hinted scale ->
  the other scales are tried; none at any -> both F3 column bands are excluded (`f3_column_rects`, `f3_fallback`,
  noted in the hazard reading). `PixelView.frame_meta` sends only the HUD strip (both columns only while the F3
  state is unknown); the freeze test keeps the columns. The generic text rows stay (chat, subtitles); they had
  dropped two live F3 lines next to birch bark, which the layout finder keeps.
- **Results (same frames, `live/checks/f3_mask/`):** 1708 x 960: verified 4.4 % -> 28.9 % of the frame, crosshair
  cell 0/95 -> 95/95, central 15 % window 11.5 % -> 82.3 %; all 132 frames 12.4 % -> 35.4 %. Every F3 line the
  body's F3 reader decodes is masked (4438 of 4439 fully, one 98.9 %: a misread leading '.'); masked F3 area 1.12 x
  the reader's boxes. F3 found in exactly the 127 frames the reader reads as open, none in the 5 closed. No lava /
  fire / magma / particle region from the F3 boxes alone (1890 red / green value glyph cells), unmasked over them, or
  in the gizmo window. Real lava (i2 20261007-164637 frames 0004 / 0011 / 0012) found identically before and after;
  a real lava patch pasted with the gizmo on top: just above the crosshair 0/95 -> 95/95, beside the left lines
  0/95 -> 95/95. Remaining limit: the coverage hand rects (both bottom corners) and the HUD.
- **Tests:** `tests/perception_detector/test_f3_line_mask.py` (synthetic F3 at the real layout; fails on main),
  `tests/perception_detector/test_f3_mask_live_frames.py` (7 saved live frames outside the repo with the reader's
  boxes; skipped without them), `tests/body_pixel/test_view.py`; the gizmo-only hitbox test now draws the F3 text it
  implies (an "open" overlay with no text is unmeasured).

## 2026-10-09 04:43 [dig-speed] Frozen reads under the TRAINING tick freeze: the staircase digs ~3.3x more blocks per IGT slice
- **Evidence (live, Direct v2 / Opus 5.5, TRAINING, tick-freeze think pauses, mod input + frames; attempts
  20261009-005111, -014042, -024230; `../live/checks/dig_speed/live_breakdown.txt`):** 29 `overworld.staircase_down`
  slices of 400 ticks, every one `core.timeout`, 1.74 blocks each (229 ticks of IGT per block descended). Per slice
  ~235 captures over the 50 ms budget, mean 102 ms (~24 s of capture time per 20 s slice), and almost no pause
  inside the skill (9 in 29 slices): every read ran with the world going. The centring walk cost ~27 ticks per step.
  The hypothesis held: `Stepper` acted, captured with the world running and only then paused (the Esc-menu order:
  the menu covers F3), and the dig primitives (stepping off) never paused at all.
- **Where a step's IGT goes** (`scripts/bench_dig_speed.py`: the motor staircase in the sim with live costs charged
  while the world runs: 120 ms per full capture, 35 ms per fast motor read, 80 ms turn settle, 100 ms input settle,
  15 + 10 ms per freeze / unfreeze; vanilla walking inertia; iron pickaxe; 6 seeds varying heading, dirt cap, ore
  and start offset). Before (main): 187.8 ticks per block, 74 % of it captures with the world going (probes before
  a break 22 %, the attack hold 20 %, verify probes 10 %, the rest of a break 10 %, step-down walk 9 %, centring 9 %,
  floor probe 7 %, settle 7 %); ~58 captures per block. The model gives 2.1 blocks per 20 s slice; live 1.74.
- **Decision (all of it only when the PauseController's actuator is the tick freeze, `MotorContext.tick_freeze`;
  Esc menu, F3+Esc and the realtime tier unchanged; flags in `MotorConfig`, default on):**
  1. `freeze_reads`: the `Stepper` acts, freezes, then reads (stale-frame re-reads after the freeze). Inside
     `MotorContext.frozen_reads()` (`staircase_down`, `staircase_up`, `tunnel`, `ensure_clear`, `break_target`,
     `probe_cell`, and `look_to` when stepping) every capture with no key held freezes first; holding attack and
     walking still read with the world going. The scope resumes its own freeze on the way out (also on
     cancellation; never after a lost lease). `running_reads()` suspends it for what needs client ticks: the walk
     gait (`walk_to` always), a hotbar tap and its HUD check, the inventory swap.
  2. `freeze_turns`: turns are made with the world kept frozen through the run's quick-view port (the practice
     mod's exact `deg_per_count` turn, as the instant sweep's frozen views do live; the core body's `look` refuses a
     paused world). Without a port the turn runs and the freeze follows. Two frozen turns whose frame never shows
     them (all stale re-reads) switch frozen turns off for the context and clear the port's `freeze_ok`.
  3. `reuse_frozen_reads`: a capture taken frozen is the current state while the freeze holds and no turn was sent
     (a freeze epoch on the context); `look_to`, `probe_cell`, `aim_at_block`, `break_target`, `select`, `center`,
     `settle` use it (`MotorContext.read`) instead of capturing again: ~211 of ~455 reads per 8 blocks.
  4. `probe_current_ray`: a probe without an explicit point classifies the cell from the read in hand when F3
     already targets the cell or a fluid in it, or the crosshair ray crosses the cell 0.1 inside its faces before
     any targeted block; after a break the crosshair still looks through the opened cell, so its check needs no re-aim.
  5. Centring inside the dig scope: sneaked nudges sized for the gap with frozen reads (the walk takes over if they
     do not get there or leave the cell). After a step down the feet rest against the front wall (+0.2), so every
     step centres.
  6. `break_poll_ticks` (2): the attack hold is checked with the body's fast motor read (`capture_motor`: F3 is all
     it needs) every 2 ticks instead of a full capture every 4.
- **Results (same bench; `../live/checks/dig_speed/`):** 187.8 -> 56.3 ticks of IGT per block descended (9.4 s ->
  2.8 s), 2.1 -> 7.1 blocks per 20 s slice; the same steps, cells broken and end cell on all 6 seeds; running
  captures ~463 -> ~81 per 8 blocks (~116 freezes, ~47 frozen turns). After: the attack hold 48 % (20 ticks of it is breaking itself), centring 16 %,
  step-down walk 13 %, settle 11 %, the 2-tick wait after a break 10 %; freeze overhead 13 %. The flags-off arm equals
  main's motor row for row (`before_main_snapshot.md`). Sensitivity: freeze + unfreeze at 100 ms per cycle 69.9;
  captures at 90 / 160 ms 56.3 / 58.9 (off: 156.8 / 222.1); stone pickaxe 70.1 (off 190.2); wooden 123.5 (off 246.7).
- **Seen on the way (sim, not changed):** with the 4-tick hold chunk a block that breaks in ~2 ticks (netherrack,
  iron pickaxe) takes the block behind it too: the Esc-menu trench tunnel digs a third column and one cell past the
  end; the 2-tick fast checks stop at the target cell. The sim may lack vanilla's 5-tick cooldown between breaks.
- **Not verified offline:** the IGT cost of a live freeze / unfreeze round trip (modelled 25 ms; still 70 ticks per
  block at 100 ms) and frame freshness right after a freeze (a post-break probe's EMPTY read proves its own frame is
  post-break; position reads are taken after a settle). To judge live: a TRAINING A/B on `mine_down` blocks per slice
  with `MotorConfig(freeze_reads=False)` as the control; `pauses.by_reason.aim_check` and the motor trace show the freezes.
- **Tests:** `tests/motor/test_frozen_reads.py` (20: act-freeze-read order, the menu order unchanged, flags off,
  frozen look with the port and without, frozen-turn misses, break reads frozen except while attack is held, probe
  from the view, reuse and its invalidation, the hotbar tap runs, foreign pause, cancellation, lost lease, staircase
  down / up and trench tunnel against the menu arm); the sim gains `SimTickFreezer`, `SimQuickViews` and
  `SimHarness.create(think_pause="tick_freeze")`. tests/motor 332 passed; skills_overworld (13 files) 112 passed;
  body_pixel (7 files), body_sim, commander/test_survey_instant, live/test_tick_think_pause, live/test_motor_smoke 469
  passed, 1 skipped (no jar).

## 2026-10-09 05:13 [portal-pure] The Nether-portal path works end to end in the sim under the pure arm (Direct v2)
- **How it was measured (offline, `live/checks/portal_pure/`):** a scripted Direct v2 conversation on the SimBody
  (`tools/chain.py`, no model, no CLI) plays find_lava -> build_portal -> light_portal -> enter_portal, reading each
  result from the next turn's EFFECTS and reacting like the model: a FAILED step is retried (twice), a YIELDED one
  re-issued. Worlds: the `lava_pool_portal_site` set piece; the same with an empty bucket (fill at the pond first); a
  cave room over a 5x3 lava lake at Y 10 (`find_lava cave=true`); a pool 16-20 b out; the live S2_portal shape
  (5x4 two-deep pool flush with the ground, the player 3 blocks up a stepped bank 7.5 b from it, two buckets). Arms:
  the pure arm (control advisory, no interlocks: MotorConfig minimal; also the full live `pure` ARM_VARIANT) and
  guarded (standard). Hazard reading: the SimBody's (every visible lava block, exact) or a live-like pixel reading
  (`--view-limited f3r`: ~30 % of the frame verified, confidence 0.5 below every floor, positions on the raised plane
  until an F3-verified cell lies near; tests/skills_overworld/test_portal_pixel_hazards.py).
- **Existing sims:** the 29 portal skill tests (scenario, failures, step-off, descend_cave) pass on main at both
  safety levels (the 10-07 audit's `refused_underfoot` was fixed 10-07 10:05).
- **Before (main 1861735), reaching the Nether:** SimBody reading, pure: surface 0/5, empty bucket 0/3, cave 0/4,
  guarded 0/3; a reader that ignores verify verdicts and targets the portal: surface 5/5 (86 s median), cave 4/4
  (80 s), enter_portal still ending YIELDED / FAILED in 4 of 5. Live-like reading: 0/18 (surface 0/5, guarded 0/3,
  cave 0/4, empty bucket 0/3, far 0/3: `find_lava` `portal.perception_unknown`); S2 shape: see Results.
- **Causes, each fixed at its root (smallest change, a test that fails on main):**
  1. Verification read the outcome's view, taken before the supervisor credited the call's milestones and before the
     skill's coordinate proposals reached a view: a cast frame verified `milestone(portal.frame_cast): FAILED`, a
     recorded pool `landmark_recorded: FAILED (0 new entries)`. `WorldModel.current_ledgers` (coords, milestones as
     they stand; nothing published); `CommanderPlanner._verify_all` and the step's `step_coords` read it.
  2. Live FULL_to_nether never leaves phase `overworld_kit` (its exit gate wants shield, axe, boat, bed, 64 cobble,
     245 food; attempts 005111, 014042), and outcomes credited only milestones of the current phase or earlier: no
     portal milestone could be credited. A skill's own milestones now credit in any phase; `portal.entered_nether`
     credits from the F3 dimension line in any phase (`ANY_PHASE_STATE_CHECKS`; the enter call itself ends cut by the
     dimension change). Count / inventory state checks keep the phase order (pearls in the kit phase).
  3. `find_lava cave=true` expected `lava_pool`; the skill records `cave_lava`.
  4. A retried `find_lava` read ALREADY off the record it had just written (step_coords came from the previous step);
     now every step counts the entries new to itself.
  5. `enter_portal` with no target (the ladder's wording) held 10 s outside the frame: it now walks into the nearest
     lit portal recorded in the dimension (OW_PORTAL from light_portal) and says so; with nothing recorded it fails
     with what to send. A step cut by the dimension change it caused was re-issued in the Nether: Direct now judges a
     preempted / cancelled / guard-cut or UNVERIFIED skill step by its postconditions (OK when they hold); the same
     makes `bucket action=fill` OK when the water bucket is in the inventory.
  6. A `build_portal` whose prepare_pool stopped short (PARTIAL, e.g. `portal.no_water`) ran the cast into the water
     gate (`CHAINED_OPS`), and a partial failure's reason was replaced by `verify:milestone`: both keep the skill's
     reason now.
  7. Live pixel reading (DEBT P1-7 "find_lava cell count"): pool cells came only from a hazard reading above the
     floor, so find_lava / prepare_pool saw no lava. A pixel reading's lava is a seed: `verify_lava` looks along its
     ray (the F3 fluid line names the real cell) and grows the pool through same-level neighbours, the inside first;
     sweeps also take the crosshair's F3 lava. prepare_pool reads the pool's visible surface and re-records the pool
     (the cast reads the record); a lava trip refused by unread lava reads it. `pool_too_small` only when every
     neighbour read as no lava (the coordinator's live note: the 10-cell bar was too strict for a pool partly hidden);
     otherwise find_lava records the pool and says the rest is read by build_portal.
  8. Motor lava memory (P1-7 "never corrected by a later verified reading"): remembered lava is forgotten when F3
     reads a block in its cell, a fluid ray passes through it, or a view verifies its column (feet level -1..+1).
     The SimBody's F3 fluid ray hit fluids as full cubes (no far pool cell could be read from its level); it now uses
     the 1.16 fluid shape (8/9 for a source) for the F3 line only.
  9. Minimal safety, live S2 (attempt 044242; coordinator 05:0x): goto / walk_bearing toward a pool below stopped at
     once `motor.lava_ahead`: the raised plane puts that pool 1-2 b ahead. Under minimal the walk stops for lava only
     within its stopping distance (next cycle + glide + hitbox, never past the goal + 0.4 b); pixel lava that lava
     the F3 line read farther along the same bearing and lower explains is no lava; with nothing read yet the walk
     looks along the pixel ray once (up to 3 per walk) and goes on unless F3 finds lava within that distance. Lava
     the F3 line read within it always stops. `motor.lava_ahead` stays a hard stop; standard keeps its 2 b margin.
  10. Outcome text: an OK skill's detail is shown in Direct v2 EFFECTS ("frame cast: 10 obsidian ...", "portal lit at
     (x, y, z)"); the skill's own detail comes before the safety warnings, repeats counted (three identical warnings
     had filled the 200 characters the model sees); every portal failure says what to do next with its numbers.
- **Results (after, same harness):** SimBody reading: surface 5/5 (82 s median IGT: find_lava 2 s, build_portal 74 s,
  light 1.4 s, enter 4.5 s), empty bucket 3/3 (85 s), cave 4/4 (83 s), guarded 3/3 (82 s). Live-like reading: surface
  5/5 pure (85 s) and 5/5 with the live `pure` ARM_VARIANT, guarded 3/3, cave 4/4, empty bucket 3/3 (92 s), far pool
  1/3 (the 2 misses: the pool lies past the 20 b F3 reach and the raised-plane cue does not walk far enough; DEBT).
  S2 shape (live `pure` arm, live-like reading): before 0/8 (the model's order, goto the lava then build_portal:
  0/4, goto `motor.lava_ahead` at once as live; find_lava first: 0/4, `portal.perception_unknown`); after 4/4 in the
  model's order (70 s median) and 4/4 find_lava first (197 s median: two seeds lost 78 s to a `portal.no_site` on
  the bank before the retry, DEBT). No soft refusal changed behaviour in the sim (`safety_warnings` are the walker's
  sneak notes); no damage, no death.
- **Kept:** `gate.portal.water_before_lava`, every HARD_STOP (`motor.lava_ahead` included), the risk policy's margin
  under standard safety, the phase clock (DEBT [portal-pure]).
- **Tests:** tests/supervisor/test_portal_pure_milestones.py, tests/commander/test_portal_pure_steps.py,
  tests/commander/test_portal_pure_chain.py (Direct v2 surface, cave with the pixel reading, a repeated build_portal,
  live S2 in the model's order), tests/skills_overworld/test_portal_pixel_hazards.py (both safety levels),
  tests/motor/test_lava_memory_correction.py, tests/motor/test_walk_toward_pool_below.py,
  tests/motor/test_safety_warnings_text.py, tests/body_sim/test_f3_fluid_surface.py: 21 of 27 fail on main (the 6
  others are guards). Suites: motor, commander, supervisor, worldmodel, skills_overworld, gates, skills_survival,
  body_sim pass (logs in live/checks/portal_pure/).

## 2026-10-09 06:02 [portal-pure] prepare_pool reads a trench cell before digging it; a hidden cell is dug from the next stand
- **Evidence (live S2_portal 20261009-054222, main 81973d7):** build_portal failed `motor.target_occluded`
  "(-75, 68, -8) hides (-75, 68, -7)" twice (the second after the model backed off 0.6 b). The attempt's block dump
  (incident_blocks.jsonl) shows (-75, 68, -7), a trench cell of the frame site (origin -77 68 -7, along east), was a
  hole in the floor (air over dirt). `build_scaffold` called `Builder.clear` on every trench cell not known open;
  the break aimed into the air and the F3 line named the stand's own block (-75, 68, -8), the "occluder". The sim's
  flat arenas never had a hole there. Reproduced exactly on that dump (live/checks/portal_pure/tools/chain.py
  `--scenario s2live`, debug_s2live.py).
- **Decision:** `_dig_cell`: from each stand of the plan, nearest first (up to 4), the cell is probed again
  (`Builder.probe(refresh=True)`); one already open (air, a fluid other than lava) is left as it is; a solid one is
  broken; a break a nearer block hides gives way to the next stand. The outcome notes the stand that dug it or read it
  empty; all hidden: `motor.target_occluded` naming the stands and "dig it by hand (mine_at), then build_portal
  resumes". Cast pours already choose stands by ray checks (`stand_for`); the failing cell was a dig, not a pour.
- **Results (live layout, live `pure` arm, live-like reading):** prepare_pool -> cast -> light from where the model
  stood: main FAILED at the trench, now 10 obsidian, lit, 52 s IGT. Direct v2 chain: the model's order (goto, then
  build_portal) 2/2 (76 s), find_lava first 2/2 (110 s).
- **Tests:** tests/skills_overworld/test_portal_live_s2_layout.py (the dump as data/s2_portal_054222_blocks.json;
  fails on 81973d7 with the live error); portal skill, pixel-hazard, chain and step tests: 67 passed.

## 2026-10-09 07:02 [portal-pure] Frame-site search, verified scoops / pours, spoiled frames (live S2 055517, 060940, 061803, 062544)
- **Evidence:** the attempts' block dumps (live/checks/portal_pure/s2live/) and run logs.
  - 055517 / 061803 `portal.no_site` x2: an earlier attempt's water stood in the floor beside the frame site (a
    one-deep pool). The search walked into it; no step is confirmed from inside it (the F3 probe reads water) and
    `Builder.goto` never jumped, so all 16 sites failed `motor.blocked` (86-110 s each). Reproduced on the dump.
  - 062544 `portal.pour_failed` x5: the first cast scooped lava twice, but each scoop read "no lava": the hotbar frame
    read right after the click still showed the empty bucket (`motor.use_unverified`). Both buckets ended full of
    lava, the contact water could not be scooped back (`portal.no_bucket`), and that water later made obsidian in
    the contact cell; every resume then aimed its pour at faces the contact cell's own block hid.
  - 060940 `motor.lava_exposed` x2: a trench dig at (-70, 68, -13) opened onto lava 6 blocks from the pool: an
    earlier attempt's spill in the same frame site (the scenario reuses the site; its residue commands clear portal,
    fire and obsidian only, not water, cobblestone scaffolds or spilled lava: the dumps show scaffold walls at x -78..-73
    and x -70 and a lava row at z -17).
- **Decision:**
  - Sites are ruled out from where the player stands before any walk (cells read so far; the pillar stand's floor and
    body read on F3); water in the frame plane, its access or trench, and obsidian in the trench reject a site; a walk
    that starts inside the pool's lava margin first steps straight out of it; known floor water is routed around;
    feet below a stand climb out first (`Builder.climb_out`, motor `climb_into`); under minimal safety a stalled
    walk takes one jump before `motor.blocked`; three site walks in a row that do not move end the search with what
    to do.
  - `motor.use` with an expected count reads the hotbar again while the frame lags (`aim_stale_rereads`, like a
    lagging facing); a scoop is judged by the filled bucket.
  - A block in a contact cell is dug out before water is staged; obsidian there (no iron pickaxe digs it) gives the
    recorded frame up and plans a new site in the same call (`portal.site_spoiled`, noted in the outcome).
  - A dig that opens onto the recorded pool's own lava beside it is expected (noted); any other exposed lava stays the
    hard stop (`pool_lava_only`), so 060940's spill still stops the dig (and the site validation now rejects a site
    whose trench holds lava or water it can read).
- **Results (sim, live `pure` arm, live-like reading):** the three attempts' dumps (062544, 060940, 061803; the frame
  site's x -69 column lies outside them) each reach the Nether in the model's order (79 / 88 / 69 s); 055517's dump
  2/2 both orders; the S2 bank shape 4/4 both orders, find_lava first 74 s median (was 197 s); live S2 layout 2/2.
- **Recommendation (scenario side):** S2_portal v0 reuses one site; rotate variants or extend its residue commands to
  water and the scaffold blocks, or later attempts start inside earlier ones' leftovers.
- **Tests:** tests/skills_overworld/test_portal_live_062544.py (hotbar lag, obsidian in a contact cell, pool-only
  exposure: 3 fail on c7df3bb), tests/skills_overworld/test_portal_live_s2_layout.py (055517 dump: from inside the
  pool fails on c7df3bb), tests/motor/test_walk_out_of_a_pool.py.

## 2026-10-09 08:05 [portal-pure] Frame sites are repaired when none is usable as found; the S2 site degrades between attempts
- **Evidence:** live S2_portal 064548 and 065746 (main c7df3bb + 1a1a2e9, 600 s IGT) both ended STALLED after
  build_portal `portal.no_site` x2 / x2 ("16 frame sites tried": a floor cell "is not solid", a plane cell "is
  blocked", walks `motor.blocked`); in 065746 the second search ended down the bank at Y 64, find_lava from there saw
  no lava twice ("walk_bearing 40+ blocks") and the model left the pool. Their block dumps on this branch's code
  (2639564 + a84083e) reproduce it: 0/4 (both orders, both dumps), every site rejected for one hole, the dirt pillar,
  a cobblestone wall, or an unreadable floor cell behind them.
- **The S2 site degrades:** `portal.lava_pool_cast` v0 finds the same pool every attempt (a mod-generated 5x4, two-deep
  pool at x -80..-76, z -16..-13, Y 68 from an earlier run, now found as natural). Its sources at scenario start: 20
  (043603, 044242, 054222), 19 (055517..062544), 16 (064548, 065746). The residue clean-up replaces only nether_portal,
  fire and obsidian, so everything else stays (diff of each dump against 043603's): a cobblestone wall x -76..-73, Y
  69..70, z -6 and (-77, 69, -7) since 060940; a second wall x -70, z -19..-16, Y 69..72; a dirt pillar (-79, 68..70,
  -7) since 054222; the floor cells where water met lava now cobblestone (-76, 68, -9..-7); trench holes dug into the
  stone floor (x -75..-73, z -7; x -72..-70, z -14..-12); spilled lava (-81..-78, 68, -17). The 3-high cobblestone
  pillar the scenario stands the player on at (-78, 69..71, -6) is itself older residue (Place.near puts the player on
  the highest dry block).
- **Decision (skill):** prepare_pool keeps its strict pass and, when no site is usable as found, repairs the sites
  whose cells read so far need the fewest fixes (`PortalConfig.site_max_repairs` 8, `site_repair_tries` 3): blocks a
  pickaxe breaks are dug out of the frame plane and its access, the trench's own blocks are dug so the floor behind
  them can be read, floor holes are filled with scaffold blocks, and the site is validated again (lava, water and
  obsidian are never repaired; an unreadable floor cell under a block and beside no trench cell passes on a repaired
  site). The outcome names the repairs. prepare_pool records the pool it read before trying any site, so a no_site
  leaves it known (find_lava then starts from it instead of "walk 40+ blocks").
- **Decision (scenario): proposed, not implemented here.** Replace-fills cannot restore this site: clearing cobblestone
  would punch holes where water met lava in the floor and drop the player off the start pillar; air -> stone would
  fill the natural holes. The fix is a golden of the residue box: (1) `ScenarioSetup.site_golden` for S2; (2) in
  `PracticeArena.setup`, before `scenario.start`, when a golden exists for (instance, segment): tp to its box, wait
  loaded, apply `site.restore_commands` (golden vs `anchors.snapshot_box`, capped by `MAX_RESTORE`), so the scan finds
  the same full pool and the same start; (3) after start with no golden, take one only when the record shows a full
  pool (sources == the bounds' area) on an untouched site. Bootstrap: v0 is already spoiled, so move S2 to a fresh
  site once (variant 1, or `min_sources=20` for one attempt so the mod generates a new pool) and take the golden there.
  Until then attempts on v0 start inside the leftovers of all earlier ones (the repair pass copes in the sim).
- **Results (sim, live `pure` arm, live-like reading; live/checks/portal_pure/matrix_repair_full):** the 064548 and
  065746 dumps 0/4 -> 4/4 to the Nether (model's order 86 / 80 s IGT, find_lava first 88 / 88 s); 062544 with
  find_lava first 0/1 -> 1/1 (85 s; all 16 sites had been rejected for residue blocks). No regression: every live S2
  dump (054222, 055517, 060940, 061803, 062544, and 054222 / 055517 from the attempts' starts) 14/14 both orders, the S2 bank 4/4,
  surface pools 3/3, cave lava 2/2, standard safety 2/2: 29/29 in all.
- **Tests:** tests/skills_overworld/test_portal_live_064548.py (the dump as data/s2_portal_064548_blocks.json: repair
  pass to a lit portal, the pool recorded on no_site, site_repairs / sealed units; 4 of 5 fail on a84083e, the repair
  test with the live error "16 frame sites tried"); targeted portal / motor / builder / commander / live tests after
  merging main 9da3133: 446 passed.

## 2026-10-09 09:40 [portal-pure] Fresh S2 site (v1): sites below a bank are reached; the cast on uneven ground
- **Evidence:** live S2_portal v1 attempt 080804 (main 28915ed): goto to the lava worked, then build_portal
  `portal.no_site` twice ("stuck at -343.3,65.0,-310.4: the walk to 3 sites in a row did not move", then "19 frame
  sites tried, none usable ((-349, 62, -317): motor.blocked; ...)"). The scenario generated the pool by carving a pit
  into the foot of a hill (terrain_edit): a lake on its west, grass at Y 62 on its north, a bank 1-2 blocks higher on
  its north-east and east, the hill's overhang above its east half, a tree north of it. Every `motor.blocked` walk
  report of the attempt was a held sneak (`sneak:caller`): `Builder.goto` sneaks and never jumps, so from the bank
  it could not step down to the sites at the pool's level, nor up the one-block step on the way there. Reproduced on
  the attempt's dump (east of x -347 reconstructed from the oracle positions): prepare_pool 0/3 from the attempt's
  positions, the old code failing with the live text.
- **Decision:** the walk to a site is an ordinary walk (F3-confirmed steps up and down, jumps; minimal safety walks a
  confirmed step down upright); `Builder.goto` only centres the feet and walks a step down upright. Before the
  scaffold, leaves (passable for the builder's sealing rules) and blocks the site checks could not read are dug from
  the frame plane, its access, the pillar's head room, the step-off cells and the row in front of the stands;
  stepping off the pillar onto higher ground is not "still on the pillar". Repairs re-read what dug blocks hid. Lava
  trips rank stands from the frame, skip a stand whose feet or head cell reads a block, and scoop the nearest source
  in reach (or give the stand up, not counted as a try) when the feet end at another level; under minimal safety,
  when no stand at the lava margin reaches a source, stands 1 b from the lava are tried.
- **Results (sim):** prepare_pool on the v1 layout 0/3 -> 3/3 (51-100 s). The whole chain there 1/6 (151 s IGT): this
  pool is hard to cast from (stands at the margin reach 5 of its 20 sources: a lake, two banks and the overhang around
  it; with the near stands 8 of 10 frame cells in the cast's 195 s time box, then resumes); the next live blocker is
  likely the cast's time box or pool_too_small, not the site. No regression: the earlier live S2 layouts and pools
  29/29 to the Nether (IGT mostly lower).
- **Tests:** tests/skills_overworld/test_portal_live_v1_080804.py (the dump as data/s2_portal_v1_080804_blocks.json;
  both prepare_pool tests fail on 4546087 with the live error).

## 2026-10-16 04:00 [fable-nether] Lean arm in the Nether: probed standing travel, lava back-out, a tunnel action
- **Evidence:** NETHER_to_pearls with direct2@pure-fable, runs 1-6 (live/notes.md, "Iterations"). Runs 1-4 died
  from falls: an uncrouched step off the arrival ledge, a sprint off a cliff, a jump off a shelf, and a sprint-jump
  over a rise. Run 5 (569 s IGT) kept the Nether crouch on for the whole run and moved ~1 block per move (30 moves;
  it never left a 30-block patch). It died standing in a lavafall's spreading flow: the move yielded on damage,
  and the next decision came 10-40 s later. Run 6 was walled in by netherrack and dug a 1x2 by hand at ~2 blocks
  per decision (~30 s wall each).
- **Decision:**
  - Standing forward moves look at the ground ahead every stretch (pitch 15) and stop before a drop of more than
    3, a gap or lava, with each stretch capped at the verified distance. The contract and route guide now say to
    travel standing in 100-200-tick sprints and to crouch only at edges, when bridging and when placing.
  - On damage with the lava or fire overlay up, the call backs out (back + jump, 12 ticks) once and says so. This
    applies in the pure arm too: it is a reflex, not a planner.
  - `tunnel n=` joins the lean menu as a checked compound action, like bridge and pillar. It delegates to the
    existing `motor.tunnel` trench cut (the left floor one lower, a lava check after every break). The lean menu
    test now excludes only routines that plan for the model.
- **Results:** sim tests: the drop probe, the lava back-out, and tunnel 16 blocks in 825 ticks in one action.
  Live: pending, from Fable run 7.

## 2026-10-16 05:15 [fable-nether] Run 7 lineage: the look-ahead and the tunnel as used live
- **Evidence:** run 7, continued in place on new code as 7b and 7c (NETHER_continue, the user's 10-13 rule:
  a stuck run is fixed generally and continued in the same world). The first live tunnel cut 11 blocks in one call
  (49 s IGT); two cuts stopped on 1-deep floor holes. A 100-tick sprint used 304 ticks of budget on look-ahead reads.
  A sprint into a wall looped in 3-tick stretches. "no ground within reach" was not trusted (4 retries). A 3-block
  step down stopped every forward move as GAP, so Fable used unchecked back moves and fell to 7 health. In 7c the
  near-ground profile walked step-downs and bridges crossed a void. Then tunnel, started at a bridge end with the
  crouch off, centred the player in its floorless cell: a 45-block fall.
- **Decision:**
  - The look-ahead freezes only its reads. A stretch that makes no progress stops as BLOCKED.
  - When the far 15-degree look fails, looks at 70/50/35/25 degrees build the near ground profile: ground no more
    than 3 blocks down is walked (only just past a step), and a real drop stops the move with how far the ground runs.
  - tunnel fills 1-deep floor holes from the hotbar (up to 4) and checks the floor under its own cell before
    centring.
  - Bridge budget 1600 ticks, move budget 600. The contract says back and side moves are unchecked.
- **Results:** sim tests for each, plus motor, lean and Nether suites 513 passed. Live: run 8 (fresh, PieTest-4 v1).

## 2026-10-16 09:05 [fable-nether] Runs 8-10c and the barter practice: reaching the bastion, and what broke there
- **Evidence:**
  - Run 9 tunnelled ~50 blocks and wore out the iron pickaxe. It was misled by a diagonal facing, then burned to
    death in a netherrack fire cluster. The fire/lava back-out never fired: Snapshot.hud is a property, not a method.
  - Run 10, continued as 10b and 10c, reached the PieTest-4 bastion (first time). It tunnelled through the rampart
    with gilded blackstone in it, entered a hall of angry piglins, and one move walked on through 20 -> 4.
  - The S4a barter practice showed the barter loop works (10 pearls from ~38 ingots). Then ~100 decisions went on
    blind inventory clicks.
  - Across these runs, a pie_scan range text of "~110 blocks" (true: ~175 at render distance 12) turned run 10 away
    from the bastion.
- **Decision:** the HUD reflex fix. Probed moves stop before fire and lava seen in the frame. Axis actions refuse
  a diagonal facing. Cuts dig with the cheapest pickaxe (the iron one is kept for gold blocks). Moves end on a new
  hit also with no safety. reread lists every stack's slot id. Route-guide sections on bastion gold, bartering with
  the lean actions, brutes and gilded blackstone. tunnel and stairs move to a lean-only table, so the v1 tunnel
  routine is no longer shadowed.
- **Results:** tests for each, plus motor and commander 711+ passed. Live: run 11.

## 2026-10-17 04:00 [overnight] Two set-piece tracks: warped-forest pearls and spawner rods, fresh vanilla worlds
- **Context:** the user (01:20, full permission): prove 12-13 pearls (warped forest, boat at the enderman's feet) or
  6-7 blaze rods (fortress, no fire resistance), in separate runs, two games at a time, Fable or Opus piloting,
  spawning in the biome on fresh worlds allowed. WARPED_to_pearls (Fable, instance 1) and FORTRESS_to_rods (Opus,
  instance 2) run the lean direct2 arm with natural mobs only (endermen=0).
- **Evidence:**
  - Rods R1-R4 (Fort-1..4) died at 28, 57, 18 and 10 s IGT. "Walking with the shield up" never blocked: the move
    loop let go of every key at each look-ahead read, and a shield blocks only after 5 ticks held. shelter, built
    with motor.place_block (two aims and several reads per block), took 227 ticks under fire. R3 was knocked 4
    blocks down off the platform. At 10 blocks from the spawner, R4 was burning at health 16 before its first
    decision.
  - Pearls P1 (Warped-1) started in a pocket under a lavafall with 1-wide corridors; four boats would not place.
    Fable dug a 2-high cell, provoked an enderman and killed it, but the axe knockback put it into lava (no pearl).
    A ghast later blew it off a bridge into lava at 1432 s. On Warped-2 the slab around the mod's spot held 346
    nylium among 30k netherrack.
  - R5 was ended "stuck" at exactly the 0.2 IGT/wall limit. Its look-ahead freezes and resumes the world ~20 times
    a move, and the other instance was generating a world at the time.
- **Decision:**
  - The move brake keeps use down for the whole move when use is a move key; hit raises an offhand shield between
    clicks.
  - shelter steps crouched to the cell centre, then places each block with one direct turn onto the support's top
    face, a frozen check, one click and a frozen read (sim 48-63 ticks).
  - Rods start 20 blocks from the spawner, outside its 16-block activation range; the plan walks in with the shield
    up.
  - ScenarioSetup.open_floor: after the scenario's placement, read the floor ids within 48 blocks, then the blocks
    around the six densest places, and teleport to the most open nylium floor 10+ blocks from lava. The world stays
    as generated; it only changes where the agent starts. Warped-3: 98% walkable, lava 13 blocks away; three
    endermen in view at the first scan.
  - The stall watchdog judges 0.15 IGT per running wall second over 300 s; the loop it exists for crept at ~0.1.
- **Results:** lean suite 38, commander + live 651, open_floor 4 and watchdog tests passed. Live: P3 (Warped-3) and
  R6 (Fort-6).

## 2026-10-17 05:50 [overnight] First pearl from the boat trap; live timing fixes; rods test the bunker fight
- **Evidence:**
  - P3 (Warped-3, Fable) got the **first pearl from an enderman** at 532 s IGT: boat at its feet within 3 blocks, it
    sat in the boat, axe hits from 1-2 blocks. Then it provoked another, scanned and waited while it hit from
    behind, and died (619 s).
  - P4 trapped one at 1 HP, sheltered, healed and killed it from 2.3 blocks; no pearl dropped. Then it left for a
    fortress across a lava lake ("blaze rods are a required milestone").
  - Live timing, from oracle server ticks:
    - shelter cost ~73 ticks a block with a frozen read per block, and ~31 with a read-free sweep. Every body
      command is a ~0.2 s round trip with the world running.
    - A 60-tick sprint's look-ahead used 700+ ticks.
    - The skills' clock counted every unpaused wall second as 20 ticks (no tick source on the pixel body).
      Budgets ran out: a 45-tick walk at 661, `use ticks=40` at 160 with the shield down under three blazes.
  - Frame "lava" on orange forest plants stopped sprints on solid ground.
  - Rods R5-R10 (20 blocks out; Opus, then Fable from R9) died in 15-80 s. Causes: on the way in without the
    shield, in half-built or too-far cells, or stuck in their own start cell. R9 walled out a blaze F3 named in
    reach.
- **Decision:**
  - Clock: SampledTickSource gives the live clock server ticks from the director's ~1 Hz oracle samples (plus at
    most 1 s of running time, never backwards). A new hit ends a wait as it ends a move.
  - Shield and boat: `use` with an axe, sword or pickaxe and an offhand shield is a plain key hold. A boat aimed
    beyond its 5-block ray is refused, and the reply gives the distance.
  - shelter: checked one-tick centring nudges, then a sweep with use held (the game repeats a held use every 4
    ticks: one turn and a 4-tick wait a block). A per-block checked pass runs only for blocks the sweep missed.
  - Look-ahead: four coarse looks first; the full 7-look profile runs only on an anomaly (sim sweep 0/40 unsafe).
    Frame lava on the ray-verified path line is dropped; fire is always kept.
  - Pearls plan: pearls only; trap a calm enderman (view low, boat at its feet) before provoking one; after
    provoking, short waits and no scans. open_floor ranks open spots by natural endermen within 24 blocks.
  - Rods start 6 blocks from the spawner (the procedure's nearest standing spot) and test the bunker fight:
    shelter first, hit what F3 names in reach, move in 2-3 blocks at a time.
- **Results:** lean 41, commander + core + live 782 passed; the open-floor dry runs on Warped-2 and Warped-5 picked
  98% / 84%-open spots (the latter with 4 endermen within 24 blocks). Live: P5, R11 and on.

## 2026-10-17 06:55 [overnight] Rods paused for the night; both games on pearls; never provoke an enderman
- **Evidence:**
  - Rods R11-R14 (6-block start, Fable) died at ~30, 18, 51 and 37 s. Causes:
    - knockback during the build (R12: 5 blocks down);
    - fire at the feet;
    - blazes hovering over the open cell (R9, R13: "open roof lets them shoot in");
    - fighting in the open before sheltering (R14).
    The oracle's new `blocking` field shows the shield does rise when held.
  - Pearls: P5-P7 died to enderman hits.
    - P6 provoked one from 12 blocks.
    - P7 provoked one at 10 blocks and died at 23 s, because the route guide still said "provoke it: crosshair on
      its head" while the segment goal said not to.
    - P6 also aimed a boat at the enderman's legs (a use on an entity places nothing).
    - A fresh world has no endermen when the scenario places the player (the spawn pick saw 0).
  - gamelaunch's `--wait` read `world_loaded` at the top level of the hello reply, where it never is, so every
    launch waited out its full 600 s.
- **Decision:**
  - shelter: crouches through the sweep (knockback stops at a ledge) and builds a roof by default. A jump places a
    third block on the back wall; a click on that block's inner face puts the roof over the head (sim: built at
    every start offset).
  - Route guide and pearls plan:
    - never provoke: walk up to a calm enderman with the view low, then put the boat on the ground beside its feet;
    - scan slightly down, since a level view can catch the eyes of an enderman 15-25 blocks off.
  - Rods plan and guide: stamp out a fire at your feet (look down, attack once).
  - open_floor waits 45 s for natural spawning before ranking spots by endermen within 24 blocks.
  - The look-ahead reads roots, sprouts and fungi one block up as ground, not walls.
  - gamelaunch reads `hello.world_loaded`.
  - Rods are paused for the night after 14 runs; both games run pearls (Fable on instance 1, Opus on instance 2,
    a model comparison).
- **Results:** lean 42, study goldens regenerated, knowledge and commander 226 passed. Live: P8 (Fable) and P9
  (Opus).

## 2026-10-17 09:10 [overnight] Two pearls in one run; the boat goes one block from the feet; F3 checks frame lava
- **Evidence:**
  - P8 (Fable) showed the calm trap works: walk up without crossing the head, boat on the ground, it boards, axe.
    Fable never picked the drop up, and its hits broke the boat and freed a second enderman.
  - P12's boat landed 1.5+ blocks from an enderman on a ledge and never caught it.
  - The 1.16 boat code explains this. A boat cannot be placed overlapping a mob (P6's use on the legs placed
    nothing). A placed boat pulls in a mob within ~0.2 blocks of its edge at once.
  - P10-P11: orange-tipped warped fungus read as lava at 0.4 blocks, so the move gate stopped every move at 0 ticks.
  - A SyntaxError from a quoted plan edit stopped two launches. The gamelaunch fix then started attempts before the
    client left its loading screen ("screen loading", refused).
  - **P14 (Fable, Warped-12) got 2 pearls with health 20 throughout.** It boated a calm enderman and killed it,
    trapped an angry second one with the spare boat one block from its feet and killed it, and picked up both pearls
    and the boat. It was still hunting at ~1300 s IGT (narrow ledges refused the boat).
- **Decision:**
  - Plan and guide: the boat goes on the ground ONE block from its feet, on your side. Never aim up at one standing
    above you. Pick up the drop first; hit at the chest from ~2.5 blocks.
  - The move gate gives a frame lava reading on the path one F3 look. Lava as a fluid keeps the block; anything else
    marks the cell not-lava, kept across calls and also skipped by the look-ahead.
  - next_run.sh waits for the in-game screen; plan text quoting is checked by importing spec.py before a launch.
- **Results:** lean 43 passed; P14 2 pearls (P13, Opus, ~25 min without a kill).

## 2026-10-17 16:45 [day] Bartering in the nether wastes: 15 pearls and fire resistance; then mine the gold too
- **Context:** the user wanted bartering with wandering piglins outside bastions (brutes only spawn in bastions), on
  real seeds with "a decent spot in the plain nether biome", no set piece.
- **Evidence:**
  - WASTES_to_pearls (kit + 64 gold). BiomeStart had to be hardened:
    - force-loaded chunks read before generation finished put the player inside netherrack (dead at 7 s);
    - a /locatebiome point was an open lava cavern;
    - 5 s command timeouts left two runs in the warped forest.
  - W4: 6 pearls from 25 ingots in 1800 s (one ingot and a ~6 s wait per trade).
  - W9: 4 pearls and the first fire resistance potion from 23 ingots, then a magma cube.
  - **W11 (Wastes-7) PASSED: 15 pearls and 2 splash fire resistance from 48 ingots in 271 s IGT, no deaths**,
    starting beside 2 piglins after a 45 s spawn wait.
  - Other losses: a window that kept focus (the mod suspends remote input when the game window has focus), a ghast
    (shelter on a slope), and piglins backing away from zombified ones.
  - The user then asked for the real thing: no gold in the kit; mine it safely, craft ingots, barter, and defend with
    the shield and axe.
- **Decision:**
  - BiomeStart: wait for generation, search the whole height of up to four located areas, check the biome and the
    body cells at the floor, 30 s per command, and end the attempt when no floor qualifies. An optional step then
    stands the player beside the largest piglin group, avoiding brutes and hoglins.
  - `drop n=`. Moves jump onto a one-block step whose top the look-ahead sees.
  - Gold ingots now have both recipes (block, nine nuggets); craft uses the one whose inputs are present.
  - WASTES_gold_to_pearls: a crafting table instead of gold, a neutral wastes start, 3600 s IGT, and a plan for
    mining (no piglin within ~16 blocks), crafting, trading and defending (shield up, axe, or out of sight for ~30 s).
- **Results:** live 308, motor GUI and facts 31, commander 373+ passed (one flaky failure that did not reproduce).
  Live: G1 (Wastes-9) and G2 (WastesB-6), Fable.

## 2026-10-18 22:40 [lockstep-fight] Lockstep game time and the fight action; paused with the pilot-box design half-validated
- **Context:**
  - The user saw "time leaking": actions cost far more IGT than needed, and no clipped fight dealt damage.
  - They asked for a tick-speed harness, then for the agent to "smoothly fight a mob".
  - Last: no witches, no training our own detector; a frontier model should name the mob.
- **Evidence:**
  - **Lockstep, verified live through the whole stack:** look and scan cost 0 ticks, wait N costs N, use/attack 1, move 20 costs 20, three hits 12 apart cost 25, an inventory click 1–4.
  - **Scripted fight benches:**
    - zombies are mostly killed in 55–160 ticks;
    - skeletons about 3 kills in 7;
    - spiders poor.
  - **The first Astra-piloted fight:**
    - Astra gave a correct box;
    - SAM held the zombie to point-blank range, then locked onto the leaves overhead and aimed at the sky (12 swings, 2 hurt flashes, health 20 -> 16);
    - Astra noticed and looked back down.
- **Decision:**
  - Lockstep is opt-in (`commander.lockstep`, arms `*-lockstep`).
  - fight is a lean action in which the pilot names the mob with `box=` (or `target=`), and SAM 2 tracks it per 2-tick step.
  - fight hands back when it loses the mob or is hit from out of view.
  - The MobNet detector and frame collector are paused.
- **Where it stopped and how to resume:** docs/LOCKSTEP_AND_FIGHT.md. In short:
  - fix the leaf/sky lock with an aim band and horizon-aware reacquisition;
  - clear the bench arena's overhang;
  - re-run the piloted zombie, skeleton and spider benches, then BENCH_night_survival;
  - only then use fight in real runs, after deciding the 90-minute supervisor IGT cap.
