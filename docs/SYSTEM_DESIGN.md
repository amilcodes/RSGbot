# rsg-agent: the whole system on a few pages

Written 2026-10-07 19:45 for the user. This is the short map of what exists and how the parts talk to each other.

* **The plain-language version (no code):** SYSTEM_OVERVIEW.md.
* **The contracts:** ARCHITECTURE.md (section 0 is the as-built component map).
* **The deep dives:** COMMANDER.md, DIRECT.md, DIRECT_V2.md, OBJECTIVE_TREE.md, ADVISORY_CONTROL.md, PRACTICE_MOD.md,
  LIVE_RULES.md.
* **Why things are the way they are:** DECISIONS.md. **What is knowingly left:** DEBT.md.

## 1. The goal and the hard limits

* **The task.** An agent that plays Minecraft Java 1.16.1, Random Seed Glitchless, to the credits.
* **The world.** A random, unseen seed on Easy, with no resets.
* **Perception and input.** It sees **only pixels** (and optionally sound) and acts **only through keyboard and
  mouse**.
* **The pause tier** (the consistency goal). The world may be paused while the agent thinks, and in-game time (IGT) is
  what counts.
* **Training and practice runs** use a privileged practice mod. Through it the agent can:
  * freeze ticks while it thinks (`tick_freeze`);
  * send input in the background;
  * restore a world.

  The oracle that reads true game state only **judges** attempts; the agent never reads it.

## 2. One decision cycle

```
 game window (practice mod in TRAINING)                                     ┌──────────── Claude (the controller) ────────────┐
   │ frames, F3 overlay, HUD, subtitles                                     │ Direct v2: one Fable 5.1 conversation per attempt│
   ▼                                                                        │ Commander: Sonnet programs + Fable escalation    │
 perception ── F3 OCR, HUD/GUI icons, screen class, hazard pixels, sound    └───────────────▲──────────────┬──────────────────┘
   ▼                                                                                        │ packet       │ answer: 1-4 actions
 world model ── WorldView (immutable per tick), ledgers, CoordinateBook                     │ + frame      │ (or a 1-5 step program)
   ▼                                                                                        │              ▼
 planner (rsg/commander) ── memory, landmarks, NEXT/TREE progression, MAP, SOUND, EFFECTS ──┘      compile + checks
   │   before every cycle: process_due() → (think pause) → ask the model → queue the actions      (budgets, guards, CHECK)
   ▼
 executive (rsg/supervisor/executive.py), one cycle:
   supervisor tick (1 Hz) → alarms (frame rate) → option set (gates) → arbiter → ONE SkillCall → run under a body lease
   ▼                                                                    (CommanderArbiter issues the planner's next action)
 skills / macros (rsg/skills, commander.*, direct.prims / direct.block / direct.scan)
   ▼
 motor primitives (look_to, walk_to, break/place, GUI, instant_sweep) → body (mod or OS input) → game
   │
   └─ outcome (evidence) → world model ledgers → planner.on_outcome → EFFECTS for the next decision
```

**While a skill runs,** a monitor watches at frame rate. It runs the supervisor tick, the alarms, the danger sentinel,
and the step's guard predicates (`commander.interrupt`, `no_progress`, ...).

**Every model call happens inside the think pause.** Ticks are frozen, so thinking costs wall time, not game time.

## 3. The parts

| Part | Code | Job | Talks to |
|---|---|---|---|
| Body | `rsg/bodies/pixel`, `rsg/shell` (mod input, mod frames) | capture frames, send input | perception, motor |
| Perception | `rsg/perception/*` | typed readings with confidence: F3 (position, facing, targeted block / fluid), HUD (health, food, air, hotbar), GUI icons, screen class, classical lava / drop channel, subtitles | world model |
| World model | `rsg/worldmodel` | fuse readings into one `WorldView` per tick; the single writer of inventory and coordinates | everyone reads it |
| Planner | `rsg/commander/planner.py` + `direct.py` / `direct2.py` | the policy loop: build the packet, ask Claude, compile, queue, verify, remember | Claude, arbiter, supervisor events |
| Packet | `rsg/commander/packet.py` (+ `sound.py`, `progression.py`, `tree_hook.py`, `spatial_hook.py`) | the model's view: PHASE_CARD, F3 / vitals, INVENTORY + exit gate, SURROUNDINGS, MEMORY / landmarks, NEXT or TREE, MAP, SOUND, ADVISORIES, TRIGGER, the frame with a cell grid and marks | planner |
| Compiler | `rsg/commander/compile.py`, `dsl.py` | turn an action or step into skill calls with budgets, default guards, postconditions and feasibility checks | planner |
| Arbiter | `rsg/commander/arbiter.py` (+ `rsg/arbiter/coded.py`) | each cycle, issue the planner's next call as a `SkillCall` | executive |
| Executive | `rsg/supervisor/executive.py` | the cycle; alarms; forced actions; running one call under a body lease | supervisor, arbiter, skills |
| Supervisor | `rsg/supervisor/*` | milestone clock and phase deadlines (`phases.yaml`), stall and loop detectors, invariants, deaths and respawn, the alarm watchdog (`alarms.yaml`) | executive, planner (events) |
| Sentinel (flag) | `rsg/supervisor/sentinel` (`RSG_SENTINEL=1`) | fast danger detection: release the keys, first aid, freeze, one DANGER note | executive |
| Gates | `rsg/gates` | which skills may run now (ruleset, phase, hazards, risk policy); the option set | executive, compiler (dry run) |
| Skills | `rsg/skills/{overworld,portal,nether,endgame,survival}`, `rsg/commander/macros.py`, `direct*_skill.py` | multi-step behaviours: gather, craft, staircase, portal, ... | motor |
| Motor | `rsg/motor` | primitives with checks: walking with a hazard memory, the drop rule, aiming, block breaking, instant sweeps; reflex skills | body |
| Live harness | `rsg/live` | one attempt (director, evidence, oracle judging), segments S1 ... FULL, spawn anchors, two practice instances, the parallel A/B, scoreboard, timeline | everything above |

## 4. Who decides: the policies

All policies plug into one seam: `StackConfig.arbiter_factory` + `RunnerExecutive.set_before_cycle`. The planner
decides between cycles and the arbiter issues its call.

| `--arbiter` | Decision | Model(s) | Status |
|---|---|---|---|
| `direct2` | per step, 1-4 actions (primitives, `mine_at` / `clear_path_to` / `scan`, any skill op); **one persistent conversation** with chapters and summaries | Fable 5.1 every step | built 17:40, live A/B pending (DIRECT_V2.md) |
| `direct` | per step, 1-3 actions, stateless calls | Sonnet 5.5 steps, Fable on escalations | equal-standing candidate |
| `commander` | 1-5 step verified programs | Sonnet 5.5 programs and critic; Fable escalation (and the critic of irreversible steps); Haiku glances | the program-loop default |
| `coded` | `CodedScheduler`, priority rules | none | the fallback and comparison arm |
| `llm` | legacy picker + strategist | Opus / Sonnet | the CLI default, not used live |

## 5. Safety and progress: two control modes

Around the controller sit many mechanisms that watch for danger and for lack of progress:

* the coded safety screen;
* alarms and the sentinel;
* the supervisor's deadlines, stall and loop detectors;
* invariants;
* the progress watchdog;
* the loop breaker;
* the failure index;
* guards;
* the critic and glances.

The flag `commander.control` decides what they may do.

* **`guarded`** (the default today). They act on their own. They:
  * force reflexes and fallbacks over the model's choice;
  * hand decisions to the coded scheduler after failures;
  * abort skills on guards;
  * interrupt running steps with replans.
* **`advisory`** (built 19:40, OFF until the A/B). The model is the only controller. The other mechanisms:
  * post **advisories** (what they saw, why it matters, recommended options, evidence) into an **ADVISORIES** block
    with a one-line SUBSYSTEMS summary;
  * make a running action **yield** (hand back with its progress) when they are severe enough;
  * report physical blockers once as a **CHECK** turn. The model can insist, and then the action runs.
* **Advisory: what still acts on its own.** A few **class C interlocks**, each behind a flag and always reported:
  * drowning at 0-1 air;
  * standing in lava;
  * the water clutch of a confirmed fall.
* **Advisory: what is unchanged** (infrastructure safety):
  * budgets and the usage limit;
  * provider failover;
  * the pause-leak check;
  * the IGT cap and STALLED terminals;
  * gates and the motor's hazard and drop refusals.
* **Advisory: alarms.** An alarm still **freezes the world** so the model can think ("stop and think").

Details and the mapping of every mechanism: ADVISORY_CONTROL.md.

## 6. What the model sees and remembers

| Input | Source |
|---|---|
| Current frame (1280 px) with a cell grid and set-of-marks; the previous frame or scan views as thumbnails | frame keeper, `direct.scan` (instant frozen sweep) |
| F3 numbers, vitals, clean INVENTORY with the hotbar map and the segment's exit gate | perception → world model |
| NEXT (milestone ladder, pace, how-to, rules) or TREE (code-owned objective tree the model steers with checked ops) | `progression.yaml`, `phases.yaml`, goal graph |
| MEMORY: landmarks with F3 coordinates, AVOID (failure index), the skill record | `CommanderMemory` |
| MAP (flag `spatial_memory`): explored area, frontiers, dead ends | spatial memory |
| SOUND: every subtitle since the last step, with bearing, age and hostile marks | subtitle overlay → `SoundRing` |
| EFFECTS: what the last actions changed, measured by code (moved, blocks broken, inventory, health, IGT, refusals) | planner |
| ADVISORIES (advisory control) | the advisory bus |

* **Memory across steps.** In Direct v2 the conversation itself is the memory. Every 30 steps or 150k tokens the
  chapter ends with the model's own SUMMARY, and the next session starts from a SEED turn: the story so far, the code
  facts, and the last 6 steps with thumbnails.
* **What code keeps.** Code keeps what drifts when a model keeps it: coordinates, inventory, objective status, failure
  counts.

## 7. Feature flags (all OFF unless noted)

| Flag | What |
|---|---|
| `--arbiter commander \| direct \| direct2` | the policy |
| `commander.control: advisory` (`advisory.interlocks`, `advisory.slice_s`, ...) | advisory control |
| `commander.progression_context` / `objective_tree` | NEXT / TREE (Direct v2 turns NEXT on) |
| `commander.spatial_memory`, `search_policy` | MAP, coded long-range search |
| `commander.sound_block`, `clean_inventory` | SOUND, clean INVENTORY (on in Direct v2) |
| `RSG_SENTINEL=1` | the danger sentinel |
| `RSG_QUICK_VIEWS=0` | turns the instant sweep off (it is ON) |

**Rules for new parts.** A new part ships behind a flag, OFF, with a DECISIONS entry and a DEBT entry. It is
**adopted only by a paired live A/B** on the stage scoreboard: S1 log → wooden pickaxe → cobblestone → stone pickaxe,
then S1b iron and bucket, S2 portal, and so on. An arm is adopted if it passes more often, or reaches the milestones
sooner at equal passes, with no rise in deaths.

## 8. How an experiment runs

* **One attempt:**
  `python -m rsg.live run S1_wood_to_stone --arbiter direct2 --mode training --background --instance N --knowledge none [--commander-config JSON]`
* **A paired A/B on the two practice instances:**
  `rsg segment ab S1_wood_to_stone --arms direct2@advisory,direct2 --instances 1,2 --n 4`
  * Every round starts at an audited spawn anchor, restored from a golden copy.
  * The instances swap between rounds.
* **Evidence** goes to `../live/attempts/<segment>/<id>/`:
  * `run.log`, `events.jsonl`, `summary.json`;
  * `commander.jsonl` and `commander/calls/NNN/`: every model request, response and frame;
  * `video.mp4`;
  * the oracle's judgement.
* **Reading the results:**
  * `python -m rsg.live.timeline` gives the milestone timeline;
  * `rsg.live.scoreboard` gives the scoreboard;
  * `rsg.live.inspect` shows one attempt.
* **Coordination.** Live agents and workflows coordinate through `../live/notes.md`. They drive the games only
  through the oracle CLI and the director, never by hand.
