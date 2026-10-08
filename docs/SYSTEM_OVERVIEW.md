# rsg-agent: system overview

As of 2026-10-07, 22:35. This page is a plain-language map of the whole system: what each part does, how the
parts talk to each other, what is on by default, and what is still weak. For more detail, see:

* [ARCHITECTURE.md](ARCHITECTURE.md): the design contract. Its section 0 is the as-built component map.
* [SYSTEM_DESIGN.md](SYSTEM_DESIGN.md): a slightly more technical version of this page, with code locations.
* [ADVISORY_CONTROL.md](ADVISORY_CONTROL.md): the advisory control mode.
* [DIRECT_V2.md](DIRECT_V2.md), [DIRECT.md](DIRECT.md) and [COMMANDER.md](COMMANDER.md): the three decision policies.
* [OBJECTIVE_TREE.md](OBJECTIVE_TREE.md), [PRACTICE_MOD.md](PRACTICE_MOD.md), [ANCHORS.md](ANCHORS.md) and
  [LIVE_RULES.md](LIVE_RULES.md).
* [DECISIONS.md](DECISIONS.md) (why things are the way they are) and [DEBT.md](DEBT.md) (what is knowingly left).

## The picture

```
                    ┌─────────────────────── THE COMMANDING MODEL (one center) ────────────────────────┐
                    │  Direct v2: one Opus 5.5 conversation per attempt, 1-4 actions per step          │
                    │  (alternatives: Direct v1 per-step calls, Commander 1-5 step programs)           │
                    └───────▲────────────────────────────────────────────────────────────┬─────────────┘
                            │ packet: frame + numbers + memory + NEXT/TREE + MAP + SOUND │ actions
                            │ + EFFECTS + ADVISORIES (what the other parts think)        ▼
  Minecraft 1.16.1     perception          state and memory              compile + checks (budgets,
  + practice mod ──▶ (F3, HUD, inventory, ─▶ (world model, landmarks, ──┐    feasibility, one CHECK turn)
  (frames, remote    subtitles, hazard      spatial map, ladder/tree,   │            │
   input, frozen     pixels, instant scan)  skill record)               │            ▼
   ticks)  ▲                                                            │    skills and motor
           │                                                            │    (aim, walk, break, place,
           │          watchers: alarms, sentinel, stall/loop,           │     craft, GUI, instant scan)
           │          watchdogs, guards, critic ── advisories ─────────▶│            │
           │                    (advisory mode: report, never override) │            │
           └─────────── keys and mouse (through the practice mod) ◀─────┴────────────┘
                                         outcome and evidence ──▶ memory ──▶ EFFECTS in the next packet

  Beside the loop, never feeding the agent: the oracle (sets up scenarios, judges attempts),
  the live harness (anchors, A/B, video, scoreboard), operator pause and kill switch.
```

## 1. The goal and the limits

* **The goal.** Play Minecraft Java 1.16.1 Random Seed Glitchless (Any%) to the credits. The seed is random and
  unseen, the difficulty is Easy, and there are no resets.
* **Pixels in, keys out.** The agent sees only the rendered screen (and optionally the sound subtitles). It acts only
  through the keyboard and mouse. It never reads the game's memory or files.
* **Ruleset runs** are the real thing: no mods, no commands, no time manipulation. The world may be paused while the
  agent thinks (the "pause tier"), and in-game time (IGT) is what counts.
* **Practice runs**, which is everything we run today, use a privileged practice mod. It can freeze ticks while the
  model thinks, send input in the background, and restore worlds. A practice run can never count as a ruleset run.

## 2. The game side

* **The practice mod** is a Fabric mod loaded only in the practice copies of the game. It does four things:
  * **The oracle.** It reads the true game state, but only to set up scenarios and to judge attempts. The agent never
    sees it.
  * **Frame export.** The game's own frames are streamed to the agent, so no screen capture is needed.
  * **Remote input.** Keys and mouse events are sent to the game in the background, under a lease. The lease drops
    when the operator touches the game.
  * **Tick freeze.** The world stops during every model call, so thinking costs wall time but no game time.
* **Scenarios and kits** put the player into any phase of a run, such as a fresh spawn, an iron kit, or a portal
  build.
* **Clean spawn anchors.** Each fresh-spawn attempt starts at an audited spot, restored from a golden copy of the
  world. Audited means no fluid nearby, trees within reach, and no leftovers from earlier attempts.
* **Two instances** of the game run side by side, so the two arms of an A/B run at the same time. Each instance has
  its own ports and evidence folder.

## 3. Perception

All perception is code reading pixels. Every reading comes with a confidence.

* **F3 overlay:** position, facing, the block or fluid under the crosshair, biome and light, read by OCR.
* **HUD:** health, food, air, armour and the hotbar, read from icons.
* **Inventory and GUI:** the icon reader names each slot. Unreadable slots are set aside rather than failing a craft.
* **Screen class:** whether the screen shows the world, the inventory, a crafting table, a furnace, the death screen,
  and so on.
* **Hazard pixels:** lava and fire in view, checked against F3. A learned detector slot exists but has no trained
  weights yet.
* **Subtitles:** each sound with its bearing and age, and whether it is hostile.
* **Frames for the model:** the current frame at 1280 px with a cell grid and numbered marks, plus thumbnails of
  earlier views. The **instant scan** turns the camera through several directions while the world is frozen, so a
  360-degree look costs no game time.
* **Vision spotter:** in the legacy policy, the model picks targets on the frozen frame. In Direct the model does this
  itself, by pointing at a pixel, mark or cell.

## 4. State, memory and knowledge

* **World model.** One fused snapshot per tick: position, facing, vitals, inventory, and a coordinate book of places
  seen. It is the only writer of inventory and coordinates, so every other part reads the same facts.
* **Landmarks.** Trees, tables, water, lava and caves, saved with F3 coordinates. Many are saved automatically.
* **Spatial memory** (flagged). A compact map of the explored area, frontiers and dead ends, with warnings when the
  agent is looping.
* **Progression ladder (NEXT).** The milestones of a run in order, with the pace to beat, short how-tos, and the rules
  that matter now.
* **Objective tree (TREE)** (flagged). Code owns the tree of objectives. The model steers it with checked operations,
  for example "this sub-goal is done" or "switch to the other route".
* **Goal graph.** Recipes and prerequisites built from the 1.16.1 game data, walked by code. For example: a stone
  pickaxe needs cobblestone, which needs a wooden pickaxe.
* **Skill record and failure index.** How each action fared this attempt, and which (action, place, reason) failed
  before, shown as an AVOID list.
* **Model memory.** In Direct v2 the conversation itself is the memory. Every 30 steps the model writes its own
  summary, and the next chapter starts from that summary plus the facts code keeps. Code keeps the things that drift
  when a model keeps them: coordinates, inventory, objective status and failure counts.

## 5. The decision layer

There is one swappable seam. Exactly one policy decides, and everything else feeds it.

| Policy | How it decides | Models | Status |
|---|---|---|---|
| **Direct v2** (`direct2`) | Every step, 1-4 actions in one persistent conversation per attempt | Opus 5.5 on every step | Built, the leading candidate; live A/B pending |
| Direct v1 (`direct`) | Every step, 1-3 actions; each call starts fresh | Sonnet 5.5 steps, Opus 5.5 on escalation | Comparison arm |
| Commander (`commander`) | 1-5 step programs, which code compiles and verifies | Sonnet programs and critic, Opus 5.5 escalation, Haiku glances | The program-loop baseline |
| Coded scheduler (`coded`) | Priority rules, no model | none | Fallback when a model call fails (and, in `guarded` control only, after repeated failures, no progress or a spent budget), and a comparison arm |

* **What the model gets each step** is the packet: the frame, the F3 numbers and vitals, the clean inventory, memory
  and landmarks, NEXT or TREE, MAP, SOUND, and EFFECTS. EFFECTS is a measured record of what the last actions
  actually changed. In advisory mode the packet also carries ADVISORIES.
* **The top-level model is Opus 5.5** (Direct v2's conversation, the escalation role, the irreversible-step critic).
  It was Fable 5.1 from 14:40 to 22:35 on 10-07 and went back to Opus at the user's request (DECISIONS 22:35
  [models]). Fable stays selectable per run, e.g. `--commander-config '{"direct2": {"model": "claude-fable-5-1"}}'`.
* **Models and providers.** Calls go through the Claude Max login (the Claude Code SDK). Direct v2 keeps one streaming
  session per attempt. On a hard failure there is a failover, and on the plan's usage limit the attempt ends cleanly.

### Two control modes: who may override the model

Around the model sit many watchers: the coded safety screen, alarms, the danger sentinel, the supervisor's deadlines
and stall and loop detectors, invariants, watchdogs, guards inside skills, the critic, and the coded scheduler. The
flag `commander.control` decides what they may do.

* **`guarded`** (default today). The watchers act on their own. They force reflexes, hand control to the coded
  scheduler after repeated failures, abort skills on guard trips, and interrupt steps with replans. This is what we
  have patched for days, and it still could not reliably chop a tree.
* **`advisory`** (built today, OFF until the live A/B). **The model is the only controller.** Every watcher's opinion
  becomes an advisory: what it saw, why it matters, suggested options and evidence. The model reads all advisories in
  one ADVISORIES block that opens with a one-line summary per subsystem. Advisories never take control:
  * **Hand back, not abort.** A serious advisory stops the running action and returns its progress to the model as
    "yielded", not "failed". Movement and gathering also hand back every 20 s of game time.
  * **Stop and think.** An alarm still freezes the world, but no reflex is substituted. The model decides what to do.
  * **Check turns.** "You have no pickaxe" or "this failed here before" is shown once. If the model repeats the
    action, it runs.

## 6. Skills and motor

* **What is coded:** the reliable mechanics. These are aiming, walking a path, breaking or placing exactly the block
  under the crosshair, crafting through the recipe book, inventory clicks, and the instant scan. Larger skills cover
  each phase: gather, descend, portal, nether, endgame and survival.
* **Exact input.** Direct's primitives run for an exact number of ticks: look by degrees or at a pixel, move with given
  keys for N ticks, attack, use, hotbar, click a slot. The world runs only for those ticks.
* **Pointed actions.** "Mine at this pixel" and "clear a path to this pixel" act on exactly the block the model points
  at, instead of a skill that searches on its own. The search-on-its-own pattern was a main cause of the
  "can't mine a tree" failures.
* **Motor safety.** The motor never breaks the block it stands on or the one above its head. It refuses a drop that
  would land badly, and it remembers where it saw lava.

## 7. Safety

* **Advisories** (advisory mode): everything in section 5, reported to the model.
* **Last-resort interlocks.** Three, each with its own flag and always reported: drowning at 0-1 air, standing in
  lava, and a confirmed dangerous fall (water clutch). Besides them, only infrastructure acts without asking the
  model: when a model call fails, or while repeated failures back off, the coded scheduler picks for that cycle, and
  in advisory mode the model is told what it ran. Advisory mode assumes the pause tier (all practice runs); in the
  realtime tier the executive's alarm reflexes still run on their own (DEBT [advisory]).
* **Infrastructure limits** stay hard in both modes: the time and token budgets, the usage limit, the game-time cap,
  the input policy (no chat or command keys in ruleset runs), and the check that the world never stays paused by
  mistake.
* **Operator pause.** A hotkey, or any click or key in a game window, releases every key and stops every instance.
  Nothing resumes a pause that the user set.
* **Kill switch.** Ctrl+Alt+Shift+K stops all agent input for the rest of the process. Nothing resumes it.

## 8. The live harness and evaluation

* **Segments** cut the run into stages. S1 goes from wood to stone (log, wooden pickaxe, cobblestone, stone pickaxe).
  Then come S1b (iron and bucket), S2 (portal), S3 to S6, and the full run.
* **A/B on the stage scoreboard.** Two arms run on the two instances at the same time, and the instances swap
  between rounds. Every round starts at a clean anchor. An arm is adopted only if it passes more often, or reaches
  milestones sooner at equal passes, with no rise in deaths.
* **Evidence per attempt:** the run log, events, a summary, every model request and answer with its frame, a video,
  and the oracle's judgement. The timeline, scoreboard and inspect tools read this evidence.
* **Rules.** Every new part ships behind a flag, OFF by default, with entries in DECISIONS and DEBT. Live agents
  coordinate through `live/notes.md`. Nothing is committed without the user.

## 9. On by default vs flagged

| On by default | Flagged, off until a live A/B |
|---|---|
| Perception (F3, HUD, icons, screens, hazard pixels), world model, landmarks, failure index, skill record | `commander.control: advisory` (and its three interlock flags) |
| Coded skills and motor, including the motor fixes, the instant scan (`RSG_QUICK_VIEWS=0` turns it off) and pointed actions in Direct v2 | Direct v2 as the policy (`--arbiter direct2`) |
| Supervisor, alarms, gates, input policy, operator pause, kill switch | NEXT ladder (on inside Direct v2), TREE, spatial memory, coded search |
| `guarded` control; Opus 5.5 as the top model; video evidence | Danger sentinel (`RSG_SENTINEL=1`); precise-eye kit; learned hazard detector (no weights) |

## 10. Known weaknesses and next steps

* **Nothing is measured live yet.** Direct v2, advisory control, the motor fixes and the clean anchors were all built
  today, and the games are off until tomorrow. No stage has passed live so far. The best results are a stone pickaxe
  at 915 s of game time (Direct) and cobblestone at 169 s (Commander).
* **Skills restart, they do not resume.** At a 20 s hand-back a gather or a walk loses its scan and its path.
* **Skill-internal give-ups are not yet advisories.** Timeouts, refusals and "no place to stand" inside skills still
  end the skill on their own.
* **Perception gaps.** There is no trained hazard detector, drops are hard to see in pixels, and one false lava alarm
  still costs a model turn.
* **Code debt.** Four no-progress detectors overlap with untuned thresholds. Direct is built on Commander internals.
  Six endgame and nether simulation tests are red (listed in DEBT).
* **Next.** Tomorrow: relaunch both instances and run the motor restart smoke. Then run the S1 A/Bs: Direct v2
  advisory vs guarded, advisory with vs without the interlocks, then Direct v2 vs Direct v1 vs Commander. Adopt
  whatever wins, delete the act-paths that advisory mode makes redundant, then move on to S1b and S2.
