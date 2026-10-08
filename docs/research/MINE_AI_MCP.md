# Mine AI MCP: what the agent that beat Minecraft teaches rsg-agent

Written 2026-10-08 by merging six study notes. This was a read-only study: nothing in their repository or dataset
was run, built or changed.

**Sources.** The code is github.com/aibengineering/mine-ai-mcp at tag `beat-the-game` (`de4fef3`), cloned at
`reference/mine-ai-mcp`. The dataset is huggingface.co/datasets/aibengineering/beat-the-game-minecraft, cloned at
`reference/mine-ai-mcp-dataset`. The six notes go deeper on each area:

| Note | Covers |
|---|---|
| [01 Architecture and tool API](../../../reference/notes/01_architecture_and_tool_api.md) | process layout, 37 tools, async protocol, result shape, prompt |
| [02 Survival reflexes](../../../reference/notes/02_survival_reflexes.md) | six reflexes, the survival policy, combat decision, the death |
| [03 Navigation and memory](../../../reference/notes/03_navigation_and_memory.md) | pathfinder, stuck detection, chunk memory, stronghold, Nether |
| [04 Action skills](../../../reference/notes/04_action_skills.md) | mining, trees, drops, crafting, smelting, hunts, the End |
| [05 Testing and history](../../../reference/notes/05_testing_and_history.md) | test layers, fixtures, qualification, post-win commits |
| [06 The run](../../../reference/notes/06_the_run.md) | timeline, tool usage, the model's reasoning, context and cost |

**Conventions.** Their repo paths are relative to the repo root. `cN` is the 0-based tool-call index in the
transcript. Wall minutes count from the bot joining at 00:43:35 UTC. The server ran at about 18 TPS, so **IGT ≈ 0.9 ×
wall time**.

**Where the notes disagree, the dataset decides:**
* 22 commits came after the tag, not 23.
* Hostile reflex outcomes: 250 in total, of which 232 were fights, not 235.
* The monument episode had 10 refusals in 53 s.
* 10 blaze rods by 01:47, not 9.
* The dragon lost 200 HP over 29 swings, not 194.
* Enderman hunts made 29 kills and 11 pearls, plus 1 pearl from a pickup.
* Death recovery collected 39 of 49 observed stacks (`partial`, inventory full). "Recovered all 47 items" is the
  model's own claim, which notes 02-04 repeat.

---

## 1. What they did, and why it is not a valid run under our rules

Claude Opus 5 (`claude-opus-5[1m]`, effort high), running in one Claude Code session with a 3.3 KB prompt, drove a
Mineflayer bot through 37 MCP tools. It went from a fresh world to a dead Ender Dragon in 3 h 56 min on 2026-09-15.
Under our rules the run is invalid on every axis:

* **Seed:** chosen by the developer (`97996358`, pinned in `compose.beatthegame.yaml`).
* **Difficulty:** Normal (`docker/prepare.mjs:26`); we play Easy.
* **Version:** 1.21.4, not 1.16.1.
* **Hidden information:** the bot is a protocol client. It holds every block and entity the server streams, about 473
  chunks (roughly 160 blocks out) at full height, including caves, ores, mobs behind walls and exact metadata.
* **Server:** a dedicated server with an operator spectator, `aibengineeringl`, who teleported to the bot.
* **Time:** real time, never paused, no IGT target.

**Why it is still our best reference.** It is the only public, fully logged, end-to-end win by an LLM controller. The
logs hold 387 rationales, every result, 293 reflex outcomes and the chunk memory. The code is open, with about 500
fixtures. Most of what made it work is independent of perception: verb and receipt shape, resumption, a
model-editable policy, stop rules and the test method.

---

## 2. The run in numbers

| Milestone | Wall min | ≈IGT min | Calls so far | Note |
|---|---|---|---|---|
| Stone pickaxe ("Getting an Upgrade") | 2.9 | 2.6 (≈155 s) | 6 | 16 logs in 77 s, 32 stone in 65 s, 2 crafts |
| Iron pickaxe, shield, bucket, chestplate, leggings | 17.0 | 15.3 | 25 | one craft call for all of it |
| Full diamond armour | 22.6 | 20.3 | 39 | 27 diamonds at y −54 |
| Portal kit: 16 obsidian, flint and steel, water | 35.0 | 31.5 | 53 | obsidian alone 6.4 min |
| Nether entry | 55.2 | 49.7 | 89 | |
| 10 blaze rods | 63.6 | 57.2 | 108 | fortress found 3 s after arrival by block scan |
| Back in the Overworld | 77.2 | 69.5 | 137 | failed warped-forest search: 13.5 min, about 1,560 chunks |
| Death (creeper) | 131.5 | 118 | 191 | inside an automatic evade |
| 12 pearls | 175.9 | 158 | 235 | 98.7 min of grind, 42% of the run |
| Stronghold confirmed | 199.0 | 179 | 288 | 1,765-block trip, ocean-monument escape |
| Bed respawn set; End entry | 211.4 / 211.6 | 190 | 320 | the End-entry guard forced the sleep |
| All 10 crystals down | 220.7 | 199 | 343 | 8 by bow, 2 caged by melee |
| Dragon dead ("Free the End") | 236.3 | ≈213 | 382 | 13 perch windows, 7 did damage |

**Pace.** Their stone pickaxe came at about 155 s IGT; our best is 915 s. They reached the Nether at about 50 min
IGT. After that, pearls dominated.

**Where the time went.**
* 198 of 236 min were spent inside actions and 17.8 min (7.5%) inside model calls.
* Model gaps: median 2.0 s, p90 5.3 s, flat while the context grew 20×.
* By tool: `collect_mob_drop` 92.5 min (enderman hunts 67.8 min for 11 pearls), `collect_block` 25.1, `navigate`
  23.6, `smelt_item` 14.1, `locate_stronghold` 13.2.
* Worst stalls: pearls 98.7 min, the warped-forest search 13.5, cave camping 7 (0 pearls), shore dirt about 4, the
  monument 2.5 (10 refusals).

**Calls.**
* 388 calls (387 runtime rows) used 34 of the 37 tools.
* Outcomes: succeeded 217, pending 59, failed 49, partial 25, refused 19 (all `ACTION_BUSY` while a reflex owned the
  body), cancelled 13, cancellation requested 5.
* The maximum 120 s wait was chosen on 173 of 259 submissions.

**Reflexes.**
* 293 outcomes ran with no model turn: hostile 250, hunger 28, dragon 7, footing 3, breath 3, fire 2.
* 51 actions absorbed 250 interruptions: `HOSTILE_CONTACT` 210, `HUNGER` 20, `HOSTILE_SETTLED` 10, others 10.
* About 11% of action time was suspended under reflexes.

**Death and recovery.**
* One death: a two-creeper evade dug down a hole and the creeper followed.
* The respawn was 208 blocks away because no bed had been slept in.
* Recovery started 5 s after the death, and hunting resumed 4.4 min after it.
* In the End, one perch window dropped the bot to 0.68 HP.

**Context and cost.**
* One uncompacted session grew from 37k to 779k tokens, a median 1.5k per call.
* The cache hit rate was 99.5%. Output was 148k tokens (67k thinking, about 174 per call).
* The API-equivalent cost was $93.17, with cache reads 87.7% of it, played on a subscription.
* The End cost about $25 in 10.5% of the wall time.

---

## 3. How it works

### 3.1 Architecture and tool API

* **No harness besides the tools.** `docker/entrypoint.sh:69-80` runs `claude --print --tools ''` with only
  `mcp__minecraft__*` allowed. There are no settings or slash commands, and no planner, critic or scheduler. A
  restart resumes the same session with a fixed prompt: reconcile interrupted calls and do not assume they completed.
* **Coarse verbs.** The tools split into 7 information, 3 control or protocol, 14 resumable tasks (`navigate`,
  `collect_block`, `collect_mob_drop`, `locate_stronghold`, the End actions) and 13 one-shot tasks
  (`src/actions/index.ts:90-127`). The server never chooses strategy; the model never steers per tick.
* **Async with a result gate.** A call blocks for up to 120 s. A timeout returns `pending` with progress deltas and
  never cancels the work. The next physical action is refused until the last full result has been read; the run had
  zero gate refusals (`src/session/async-actions.ts`).
* **One body owner** (`src/session/action-runner.ts`). A model action runs; a reflex claims the body; requests never
  queue. Status and policy calls bypass the lock, after the first playthrough had 11 status reads refused mid-fight.
  A resumable action keeps **one executor per request** across reflex takeovers (`src/actions/action.ts:124-133`).
* **The result contract** (`src/actions/action.ts:9-20`, `src/session/request.ts:4-25`):
  * a status of succeeded, partial, failed or cancelled;
  * a bracketed code with numbers and a remedy, for example `[NAVIGATION_HEIGHT_REQUIRED] ... 87, -9, -13, -55`;
  * `baseline`, `checkpoint` and `completion.owes`;
  * counts marked `confirmed: false` until the slot packet arrives.

  The run produced about 40 distinct codes.
* **A required `rationale`** of 1-200 characters on every call (`src/server/mcp.ts:25-30`), averaging 78 characters.
  Thinking blocks are empty in the dataset, so rationales are the reasoning record.
* **Mechanics in tool text, not the prompt.** About 22k characters of descriptions carry the gotchas ("Name the block
  to break, not the item wanted"). The prompt is a goal plus ten tips, "suggestions, not a checklist".
* **Overridable pre-flight guards with named arguments:** `allow_low_supplies`, `allow_without_shield`,
  `allow_distant_respawn`.

### 3.2 Survival reflexes and the survival policy

* **Six reflexes, every tick, in priority order:** fire, breath, footing, dragon, hostile, hunger. Any reflex preempts
  a model action (`src/survival/control/priority.ts`).
* **How they decide.** Decisions are pure, with recorded inputs (`src/survival/policy/combat/decision.ts`). Budgets
  cannot be renewed: evade 15 s, hide 90 s, surfacing 600 ticks (`src/survival/state/budgets.ts`). A failed response
  is re-armed only when local facts or permissions change (`src/survival/state/answered.ts`).
* **Thresholds that worked:**
  * eat at hunger 14 or below;
  * surface at 12/20 air, or 18/20 with a roof overhead;
  * raise the shield toward a creeper with 7 or fewer fuse ticks left;
  * engage at health 12 or more, hide below 8.
* **The model's only lever is `set_survival_policy`** (`src/actions/set-survival-policy/contract.ts`). It sets typed
  fields for navigation, combat permissions, thresholds and food. Each change needs a lifetime (`session`,
  `encounter`, `until`, or `for` up to 1 h), a reason and the expected revision. Every result restates the policy
  in effect and the responses "withheld by policy ... by <field>".
* **Use in the run: 9 edits.** Bow off after the reflex wasted 9 arrows on piglins; `defend_only` in the Nether;
  stricter floors after the death, partly reverted 11 min later over "repeated failed evade loops". At the monument,
  `retreat=false` with `hide=never` for 3 min was the only way out.
* **Results.** 232 reflex fights, 153 of them kills. About 30 creeper fights each cost under 1 HP.
* **Weak spots.**
  * Long evades succeeded only 4 times in 15.
  * The death traces to `bow=false`, which flipped the two-creeper rule (`decision.ts:219-224`) from fight to evade.
    Nothing named that field, the model kept the setting, and the same evade later cost 20 → 14.1 HP.

### 3.3 Navigation, exploration and memory

* **The pathfinder** is their own port of Baritone's design: tick costs (descent above flat, after cheap descent
  abandoned low canopy targets), 11 movement kinds, compute-time budgets (500 ms after 5 blocks of progress, 2,000 ms
  before) and partial segments. The horizon is the loaded radius.
* **Four stuck layers, each ending in a named reason** (`src/navigation/orchestration/`):
  1. a step deadline of expected + 100 ticks, or 10 ticks without motion;
  2. three routes in a row that start no nearer the goal;
  3. the same search identity, or the same step failure, seen twice;
  4. 20 s without a route or a 1-block move from an anchor (`planning-stall.ts`).
* **Path safety:**
  * maximum drop 3;
  * no landing under gravel or sand;
  * no break with liquid above or beside;
  * settle after a drop before turning (a mid-air turn once carried the bot into lava);
  * hostiles add cost, never prohibition.
* **Half-plane goals.** `advanceGoal` (`src/navigation/goals/index.ts:168-181`) is met by any cell that has gained 16
  blocks along a bearing. It was added after a point goal over a lava sea got bridged instead of walked round.
* **Chunk memory** (`src/runtime/frontier.ts`) stores biomes, water fraction and every non-routine block per loaded
  chunk. The model used 14 SQL queries and only 1 map view: the nearest pumpkins, the nearest dry chunk, and a biome
  census that ruled out a warped forest. It also saved 5 host-stamped notes and read them first.
* **The stronghold.**
  * Two throws 32.7 blocks apart crossed at 1.05°, which only works at packet precision. At a pixel-legal σ = 0.1° it
    would be about 240 blocks off.
  * A refinement throw plus a loaded-column scan found the portal room 99 blocks under an ocean.
  * The straight route crossed an ocean monument.
  * Two long descents failed on budget and then succeeded as five staged legs.

### 3.4 Action skills

* **Mining is one closed loop** (`src/navigation/processes/mining/mine-process.ts`):
  * up to 64 targets in one composite goal, re-scanned every 250 ms;
  * the excavation goal prices digging from any stance in reach (`src/navigation/goals/excavate.ts`);
  * **no wall-clock timeout on a productive route**: stop after 5 fruitless routes in a row, blacklist the failing
    target, keep a break budget of requested + 4, and stop the moment the count is met.
* **Drops are targets** (`mine-drops.ts`):
  * a pending drop for 250 ms after each break;
  * 1.5 s for the item to settle into the inventory;
  * blacklisted after 3 s standing in it without gain;
  * a falling top log is waited for.

  While any drop is pending, only drops are targeted.
* **Trees have no special code.** Logs are dug from any valid stance, leaves are priced breaks, and pillaring is
  allowed. The maximum drop was raised to 3 so the bot can leave a mined-out trunk
  (`src/actions/collect-block/collection-movements.ts:29-33`). Both wood runs got 16/16 logs, in 77 s and 127 s.
* **Crafting and smelting.**
  * Crafting simulates the whole batch before consuming anything; one call made a table, pickaxe, axe and sticks.
  * Temporary workstations are placed, used and recovered (`src/actions/temporary-workstation.ts`).
  * `smelt_item` waits at the furnace for the whole cook (240 s for 24 iron).
* **Hunts** chase any loaded quarry and sweep drops after each kill. Endermen are fought under a two-high roof built
  only after they turn hostile.
* **Inventory capacity was the commonest failure.** There were 7 capacity failures, and about 28 calls (7%) went on
  inventory work. Dropped junk got re-collected, so the model invented a sealed disposal pit.
* **The End.**
  * Uncaged crystals: 8 hits from 9 bow shots. Caged crystals: 0 from 3, then taken in melee from a 36-block
    end-stone spiral, about 70 s each.
  * Perch attacks "succeeded" 13 times; 6 of those did no damage.
* **The escape hatch** `raw_action` was 2 of 387 calls, both without effect.

### 3.5 Testing and iteration method

* **Three layers** (`docs/mcp/testing.md`):
  * 1,399 unit tests;
  * 494 scenario fixtures on a real vanilla server, judged from outside the bot;
  * live playtests, about 17 numbered runs before the win.
* **Every live failure becomes a fixture.** The fixture rebuilds world, position and inventory slot by slot
  (`scenarios/src/recorded-loadout.ts`), with the incident in its header. 47 or more fixtures cite dated incidents.
* **Outcome over tactic.**
  * Goals are `all: [hasItem/blockAt/..., completion]`, so the agent's claim and the server state must agree.
  * Anti-false-pass guards, for example "needs all 23 logs".
  * A trial whose hazard never happened is **unexercised**, not passed (`scenarios/COMBAT_TERRAIN.md`).
* **Qualification.**
  * No retry-to-green: "A run that fails is a finding, not a flaky fixture."
  * Repetitions and thresholds are declared before running.
  * A later pass does not erase an earlier failure.
  * Every whole-job run records its source identity (`scenarios/src/source-identity.ts`).
* **Observe-first plans.** `docs/plans/2026-09-13-reliability-and-parity-plan.md` ranks 12 items by live frequency,
  each with four parts: know, observe, change, prove. All 12 shipped in two days, and one fixture overturned its own
  hypothesis.
* **Structural tests.** An import-layering test (`src/survival/control/architecture.test.ts`) and a literal 37-tool
  contract table (`src/actions/catalog.test.ts`).

### 3.6 What changed after the win (22 commits to 2026-10-01)

* **A curated suite.** 34 tagged scenarios replaced about 490 fixtures as the default target. About ten collection,
  obsidian and lava fixes landed with it, including a count bug, a packet-order race, drops falling into lava, and
  "blame the failed target, not the nearest".
* **Beyond the finish line.** The End credits stalled the bot; the win never reached them. A caged-crystal scan also
  blocked the event loop for more than 5 s.
* **Cost and reproducibility.** The schema catalogue was halved, with Claude Code compatibility unverified, and the
  build was SHA-pinned. `run.json` still has no code commit, and `de4fef3` was squashed 2 h after the run.

---

## 4. What depended on hidden information

| Capability | What they read | What a pixels-only agent can do instead | Rough cost to us |
|---|---|---|---|
| Finding logs, stone, ores, obsidian | Block states of every loaded chunk, through walls | Instant 360° scan on frozen ticks, model pointing, depth priors, landmarks of seen resources | **High.** Much of the 155 s vs 915 s gap |
| Fortress and spawner | `nether_bricks` across 193 chunks, 3 s after arrival | Vantage scans, blaze subtitles with bearing, terrain priors, coded search legs | Minutes per run |
| Mobs to hunt or avoid | Entity table at any distance ("22 sheep, 61 blocks") | Mobs in frame plus subtitle bearings; decaying sightings | Minutes for food and pearls; worse at night |
| Routing over caves, lava, drops | A* over full voxels, including under the floor | Plan on seen surfaces, probe then step, refuse unseen drops, lava memory | **High.** Drives terrain drops and stuck walks |
| Creeper fuse, bow draw, attacker, knockback | Entity metadata, head yaw, velocity, explosion packets | Hiss subtitle, visible swell, health drop | Their reflex triggers cannot be ported; advise instead |
| Own air, fire, fluid | Exact metadata (300 air ticks) | HUD bubbles (10 steps), fire overlay, fluid tint | Small; use conservative thresholds |
| Inventory and furnace state | Slot packets, window properties | Icon reader, GUI arrow and flame; wait for frames to settle | Small: occasional misreads and repeats |
| Biome and water memory of unseen chunks | Chunk palettes and heightmaps | F3 biome at the feet; visual tags on far terrain | Medium: no ruling out a biome without walking |
| Stronghold bearing | Eye positions to 1/4096 block (about 0.005°) | F3 yaw, our Bayesian solver, about a 300-block baseline | Medium: one more leg and throw |
| Portal-room confirmation | Full-height scan within 128 blocks | Dig at the 1.16.1 eye target, then a corridor search | Minutes |
| Item drops | Item entity IDs, velocity, pickup packets | Assume the drop is at or below the broken cell; confirm by inventory delta | Small, with lesson 4 |
| Dragon phase and breath | Metadata and particle entities | Boss bar, dragon on the fountain, purple particles | Low: 1.16.1 RSG finishes with beds |

**Legal in principle:** notes, persisted throws, death and transit landmarks, frontier bookkeeping, half-plane goals,
stuck detection, typed failures and the policy mechanism.

---

## 5. Lessons for rsg-agent

The list is ranked by leverage on our current bottlenecks: the slow early game (915 s to a stone pickaxe), tree
chopping, gather slices and timeouts that restart, getting stuck, and terrain drops. Nothing is measured live yet
(SYSTEM_OVERVIEW §10). So every behaviour change goes in behind a flag, off by default, and is adopted only through a
live A/B (LIVE_RULES "Changing the system"). Effort: **S** = hours, **M** = 1-3 days, **L** = more.

**1. Resume skills; do not restart them.**
* *Idea:* split long skills into request state (inventory baseline, cells broken, blacklist, targets, path) and
  per-attempt execution. A yield or hand-back ends the attempt, not the request. "Continue" re-enters the same state
  and adds the reason to an `interruptions` list in EFFECTS.
* *Evidence:* 51 actions absorbed 250 interruptions with no model turn (`src/actions/action.ts:124-133`,
  `src/session/action-runner.ts:314-365`).
* *Changes:* `overworld.gather` (`rsg/skills/overworld/kit.py`), `walk.py` and `route.py`, YIELDED handling in
  `rsg/commander/direct.py` and `direct2.py`, and `advisory.slice_s`. Closes DEBT [advisory] "A sliced skill restarts".
* *Fit:* flag; S1 A/B against `direct2@advisory`, scoring re-scan time per hand-back.
* *Effort:* M-L.

**2. Stop gathers on progress, not on the clock.**
* *Idea:* end a gather when the count is met, or after N fruitless attempts in a row (no block or inventory change).
  Keep a per-cell blacklist and a break budget of count + 4. The 20 s guard becomes a slice boundary only.
* *Evidence:* no wall-clock limit on a productive route (`mine-process.ts:72, 979-1032`). Our DEBT records the 20 s
  count guard cutting slow single-block harvests (acacia, stone with a wooden pickaxe).
* *Changes:* the `gather` default guard `no_progress(20s,1b)` in `rsg/commander/dsl.py`, and `overworld.gather`.
* *Fit:* flag; S1 A/B.
* *Effort:* S-M.

**3. Point once, then close the loop: "chop this tree" and "mine this face to N".**
* *Idea:* the model points at a trunk or face once. The skill then:
  * works from any stance within 1.16 reach;
  * breaks leaves as priced obstacles;
  * pillars one block, or stands on the stump, for high logs;
  * drops 3 or less on the way down;
  * moves on to the next log until the count is met.

  This keeps the pointed target without a model turn per block.
* *Evidence:* no tree code at all. The stance rule (`excavate.ts:25-30`) plus a maximum drop of 3 gave 16/16 logs
  twice. The stone pickaxe took 4 calls and about 155 s IGT.
* *Changes:* `mine_at` / `clear_path_to` (or a new `chop`) in `rsg/commander/direct2_actions.py`, the motor reach and
  stance check in `rsg/motor/`, and the NEXT S1 how-to.
* *Fit:* flag; S1 A/B against the pointed actions alone.
* *Effort:* M.

**4. Treat drops as first-class targets.**
* *Idea:* record a pending drop after each break, and wait about 1 s for a high log to land. Step into the cell (or
  the one below), confirm by the inventory delta, and give up after N ticks. Never break again while a drop is
  pending.
* *Evidence:* the drop timers of 250 ms, 1.5 s and 3 s (`mine-drops.ts`), drops before blocks
  (`mine-process.ts:850-854`), and waiting for a falling log (`:1081-1092`).
* *Changes:* the break primitive in `rsg/motor/primitives/blocks.py`, and the gather loop.
* *Fit:* inside lesson 3's flag.
* *Effort:* S-M.

**5. Give every skill exit one coded outcome envelope.**
* *Idea:* status (succeeded, partial, failed, cancelled, yielded), a `[CODE]` with measured numbers and one remedy,
  `owes`, the measured delta beside the status, and `unconfirmed` on counts until the HUD settles.
* *Evidence:* `[NAVIGATION_HEIGHT_REQUIRED]` was fixed on the next call 3 times out of 3, and `BED_HOSTILES_NEARBY`
  led straight to a move. The weak status words: 6 of 13 "succeeded" perch attacks did no damage.
* *Changes:* `rsg/motor/result.py` and `reasons.py`, the skills' `reasons.py`, and EFFECTS in
  `rsg/commander/packet.py`. Closes SYSTEM_OVERVIEW §10 "skill-internal give-ups are not advisories".
* *Fit:* packet text changes, so flag it; A/B.
* *Effort:* M.

**6. Replace the four overlapping no-progress detectors with one layered scheme.**
* *Idea:* five layers: a step deadline; 3 legs in a row no nearer the goal; the same (goal, cell, threat snapshot)
  twice; the same step failure twice; and a 20 s stall from a 1-block anchor. Each emits one typed advisory and never
  acts. First count from evidence which of today's detectors fired first, and what followed.
* *Evidence:* `src/navigation/orchestration/navigation-run.ts:137-143, 555-611, 922-928` and `planning-stall.ts`.
* *Changes:* DEBT P2-3: the supervisor stall and loop detectors, the Commander watchdog, the Direct no-effect streak,
  and the `rsg/worldmodel/spatial.py` loop warnings.
* *Fit:* flag; A/B.
* *Effort:* M.

**7. Shape movement for terrain.**
* *Idea:*
  * half-plane "advance N blocks along bearing" goals for walk and search legs;
  * settle before turning after a drop;
  * price descent above flat walking;
  * report the closest approach on failure;
  * stage big vertical or water-crossing moves.
* *Evidence:* the bridged lava-sea goal, the mid-air turn into lava (`route-executor.ts:416-434`), and two failed
  97-block descents that succeeded as five legs.
* *Changes:* `rsg/skills/overworld/walk.py`, `route.py`, `descend.py`, `rsg/motor/primitives/move.py`, `gait.py`, and
  a NEXT hint for Δy over about 30.
* *Fit:* flag; A/B on S1 and S2.
* *Effort:* M.

**8. Turn every live failure into a practice scenario, and judge by the oracle.**
* *Idea:*
  * `rsg practice scenario from-attempt <ID>` builds a scenario from the oracle snapshot at the failure, with the
    incident in its header;
  * verdicts need the oracle milestone and the agent's completion, and never score a tactic;
  * hazard-free trials count as **unexercised**;
  * add "no forgiveness" tree fixtures (logs at maximum reach, leaves in the way, a ledge over a drop), run 20 times
    or more.
* *Evidence:* 47 or more incident fixtures, `recorded-loadout.ts`, the `all: [..., completion]` goals,
  `gauntlet-lava-parkour.yaml`, `COMBAT_TERRAIN.md`, and about ten fixes from the curated suite.
* *Changes:* `rsg/practice/scenarios.py`, `rsg/live/scoreboard.py`, the LIVE_RULES "Fixes" rule (a physical failure
  needs a scenario), and a tagged suite grown from `rsg/live/motor_smoke.py`.
* *Fit:* tooling outside the A/B rule. It makes the A/Bs meaningful.
* *Effort:* M.

**9. Keep evidence you can audit.**
* *Idea:* a one-line `rationale` on every Direct v2 action, shown in the timeline. `source: {head, dirty file
  hashes}` in every attempt row. A `plan.json` (N and the adoption rule) written before round 1. No pooling across
  sources.
* *Evidence:* 387 rationales, the only reasoning record. `source-identity.ts`. "Declare repetitions and thresholds
  before running". Their own gap: no commit in `run.json`.
* *Changes:* the direct2 action schema, `rsg/live/evidence.py`, `scoreboard.py`, `parallel.py`, `timeline.py`.
* *Fit:* the rationale is a prompt change, so flag it; the rest is tooling.
* *Effort:* S.

**10. Make interlocks a model-editable policy that names its causes and its way out.**
* *Idea:*
  * typed interlock settings with a lifetime (`session`, `for` up to 1 h, `until`), a reason and a revision;
  * "in effect" echoed whenever one acts, and resets announced;
  * every automatic choice names the setting behind it;
  * while code holds the keys, it states how control comes back.
* *Evidence:* 9 edits in the run. `bow=false` caused the death unseen. The monument took 10 refusals before the model
  found the releasing fields.
* *Changes:* `AdvisoryConfig` in `rsg/commander/advisory.py` and `config.py`, the SUBSYSTEMS line, and a Direct v2
  `set_policy` action.
* *Fit:* a third arm beside advisory and advisory-pure.
* *Effort:* M.

**11. Name override arguments instead of "repeat to insist", and guard irreversible steps.**
* *Idea:* CHECK turns become refusals that name an override argument, so the log records a deliberate choice. Add RSG
  guards for portal or lava work without a bucket, Nether entry without gold, and the End without beds or blocks.
* *Evidence:* `allow_low_supplies` was used deliberately twice. The bed guard, never overridden, set the respawn 2
  blocks from the portal before the 0.68 HP moment.
* *Changes:* ADVISORY_CONTROL §2.5, `_check_errors` in `rsg/commander/planner.py`, and the Direct v2 schema.
* *Fit:* flag; A/B.
* *Effort:* S-M.

**12. Spend context on news, not boilerplate.**
* *Idea:* one short constant footer (vitals, danger, policy in effect, inventory delta); delta-only EFFECTS;
  deduplicated, aging advisories with no running counters. Separately, test longer cache-stable chapters that keep
  text receipts instead of past frames.
* *Evidence:* with the footer on every reply, 24 status reads sufficed in 388 calls. 287 notifications went unread. Waits averaged 6.4k characters.
  Latency held at a 2 s median up to 779k tokens with 99.5% cache hits.
* *Changes:* `rsg/commander/packet.py`, `advisory.py` (`max_chars`, `expiry_s`), and `chapter_steps` (30) and
  `chapter_tokens` (150k) in `config.py`.
* *Fit:* flag; A/B. Frames change the arithmetic, so measure it.
* *Effort:* S-M.

**13. Use code-stamped memory and small queries.**
* *Idea:* a `note` action whose position and IGT come from the world model; persisted transit, death and bed
  landmarks; and `spatial.py` answers to small questions (the nearest cell with a resource, the nearest dry cell to
  (x, z), coverage by biome).
* *Evidence:* 5 notes read first; 14 queries against 1 map view; recovery 5 s after the death; their respawn
  knowledge lost on restart.
* *Changes:* `rsg/worldmodel/spatial.py`, `coords.py` (CoordinateBook), `rsg/skills/survival/deathplan.py`, and the
  chapter summaries.
* *Fit:* flag (spatial memory is already flagged).
* *Effort:* M.

**14. Make inventory and workstation hygiene code-owned.**
* *Idea:* check free slots before gathers and hunts; keep per-phase keep lists, a junk policy and discard landmarks;
  record placed tables and furnaces and reuse them; load a furnace and leave.
* *Evidence:* 7% of calls went on inventory work. The death recovery stalled on a full inventory. An abandoned
  furnace was recovered from its coordinates. Their wait-at-furnace smelt took 240 s.
* *Changes:* `rsg/skills/overworld/kit.py`, landmarks, and the craft and smelt skills.
* *Fit:* flag.
* *Effort:* S-M.

**15. Raise earlier, pixel-legal danger advisories.**
* *Idea:*
  * a creeper hiss subtitle raises a high advisory with short-range options: back off 3-4 blocks, sprint-hit,
    shield, break line of sight;
  * a breath advisory at about 6 of 10 bubbles in the open, or about 9 under a roof;
  * the drowning interlock stays at 1 bubble.
* *Evidence:* they never drowned with early surfacing (`src/survival/policy/environment.ts`). Close creeper fights cost
  under 1 HP each, and long evades caused every large loss.
* *Changes:* SOUND perception, advisory sources, `interlock_air`, and `rsg/skills/survival/combat.py`. Verify the
  1.16.1 subtitle strings first.
* *Fit:* flag; A/B.
* *Effort:* S.

**16. Harden the session and never replay after a crash.**
* *Idea:* run the Direct v2 SDK session with no built-in tools and a strict tool list. Persist session pointers. On
  a crash, mark the running skill interrupted, and resume with "re-observe; do not assume it completed".
* *Evidence:* `docker/entrypoint.sh:69-80`, `[RUNTIME_INTERRUPTED]` (`async-actions.ts:100-117`), and our DEBT "No
  resume after a CLI crash".
* *Changes:* the session setup in `rsg/llm/`, and `rsg/commander/direct2.py`.
* *Fit:* infrastructure (class D).
* *Effort:* S-M.

**17. Persist every eye throw, and keep our wide baseline.**
* *Idea:* write each throw immediately (F3 position, yaw, σ, frame, outcome) and rebuild from the saved throws on
  resume. Add a refinement throw near the estimate and the sinking-eye rule. Do not copy their 33-block sidestep.
* *Evidence:* the append-only `stronghold_throws` table, and the error analysis in §3.3.
* *Changes:* `rsg/skills/endgame/eyes.py` and `rsg/calculators/triangulation.py`.
* *Fit:* flag.
* *Effort:* S.

**18. Make the rules structural.**
* *Idea:* an `ast` test that fails if watcher modules import the motor or input layer (the three interlocks
  excepted); a literal table of the Direct v2 primitives; and a model-view page of real packet, EFFECTS and ADVISORIES
  text, with byte counts.
* *Evidence:* `architecture.test.ts`, `catalog.test.ts`, and `scenarios/flat/evidence/action-catalog.yaml`.
* *Changes:* `tests/`, `rsg/commander/direct2_actions.py`, and the attempt evidence.
* *Fit:* tooling.
* *Effort:* S.

### Things to avoid

* **A long flight from creepers.** Evades succeeded 4 times in 15. A 44-block flight with digging led down a hole with
  the creeper behind.
* **Settings with hidden tactical side effects.** `bow=false`, set to save arrows, turned two-creeper fights into
  evades, and nothing said so.
* **Automatic control with no stated way out.** At the monument there were 10 refusals in 53 s, and health fell from
  20 to 13.9.
* **Silent resets.** Overrides reset on death and on dimension change, and the model had to notice and re-apply them.
* **Counters and boilerplate nobody acts on.** 287 unread notifications, repeated previews, waits of 6.4k characters
  on average (34k at most); cache reads were 88% of the cost.
* **Status words that overstate.** "Succeeded" sometimes meant only that something was attempted. The model's "all 47
  items" against the runtime's 39 of 49 shows why code-owned receipts must be the record.
* **Checklist guards on optional items.** The carved-pumpkin line caused a futile `raw_action` detour.
* **Open-ended searches.** The warped-forest search ran 13.5 min with no budget set up front.
* **Leaving respawn unset.** The bed was carried from 5.8 min but first slept in at 211 min. The death cost a
  208-block walk.
* **Waiting through real-time processes.** A 240 s furnace wait is harmless for them and fatal for IGT.
* **Docs that drift from code.** A "16-block segment" with no such constant; `limitations.md` understating block
  search; a shipped plan still marked "not implemented".

---

## 6. Open questions worth checking later

* **Win rate.** It was one run on one seed with a 1M-context model. About 17 earlier live runs are cited but not
  published.
* **Perception or verb shape?** Split our S1 IGT into finding a tree, approaching, breaking, drops and model-turn
  overhead before betting on lesson 3.
* **Does resumption pay under tick freeze?** Our turns cost no IGT, so the only gain is avoided re-scans and re-paths.
  Measure that per hand-back first.
* **Does a model-editable policy beat advisory-pure?** That is lesson 10's arm.
* **What do long sessions cost with frames?** They grew about 2k tokens per call with text only.
* **What reach is valid for us?** They use `DIG_REACH` 5.1 on 1.21.4; check the reach we can use in 1.16.1 from
  pixels.
* **Did the observer matter?** The spectator earned "Eye Spy" 14 min before the bot. Their throw code refuses throws
  with another player within 6 blocks.
* **What caused the 0.68 HP, and the last 13 s before the death?** The incident captures are withheld, "available on
  request".
* **Timing gap.** Why is `result.duration_ms` (3 h 33 min) shorter than the 3 h 56 min transcript?
* **Which code ran?** Only the tool-list match links the run to the squashed `de4fef3`.
