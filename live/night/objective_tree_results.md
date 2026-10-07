The design for the objective tree is written to `docs/OBJECTIVE_TREE.md`. Nothing is built or tested yet, and no game input was sent. I also added a decision entry and a debt entry; nothing is committed.

**Core idea.** Code owns the tree: its structure, every status, completion from evidence, dependency order, failure counts, deadline switches and reopening. The model can steer it through six checked ops but can never mark anything done. With `commander.objective_tree` off (the default), the packet, the cached prompt prefix and both answer schemas stay byte-identical to today. With it on, a TREE block replaces NEXT in the same slot.

**One data source.** Node templates come from `progression.yaml` (milestones, routes, split procedures, budgets) and `phases.yaml` (phases, deadlines, fallbacks). Item milestones expand into goal-graph steps when they become active. The YAML only gains optional keys that NEXT ignores, so there is no second ladder.

**Node fields.**
- **Identity:** id (dotted, e.g. `lava_found.cave_lava`), kind AND/OR/LEAF, and the template it came from.
- **State:** status (pending, active, done, blocked, abandoned), the evidence predicate, and preconditions.
- **Budget:** time target, a late allowance, and an attempt limit.
- **History:** attempts, failure reasons with counts, and the chosen alternative with who chose it and why.
- **Annotations:** up to 3 short notes, flags (late, stuck, rebuild), and the evidence line.

Only code readings count as evidence: the inventory, the supervisor's milestone record, F3, the screen reader, and verified landmarks. Spotter guesses never complete a node.

**How the tree is built for a run.**
1. "Beat the game" is the root, over the 9 phases in order.
2. Each phase holds its milestones in ladder order.
3. Five milestones become OR choices between routes: first cobblestone, iron, lava, which structure first, and pearls.
4. Item milestones expand into goal-graph steps, recomputed from the inventory each decision. A step that is another milestone's target is not duplicated.

**What code does every decision.**
- **Death:** only nodes proved by the inventory reopen. A death-recovery step goes first for 5 minutes. Route choices and failure counts survive.
- **Deadlines:** when the supervisor fires a deadline or fallback, the tree switches the matching route. It keeps no deadlines of its own.
- **Evidence and lost tools:** every open node is checked. A held tool that goes missing for 3 reads reopens its node.
- **Auto-unblock:** a blocked node returns to pending when its blocker is done, after 120 s, or when the situation changes.
- **Active step:** chosen the same way NEXT chooses it today, so the two agree.
- **Charging results:** each action result is charged to the step it served.
- **Late:** a node is late 60 s past its target.
- **Stuck:**
  - A node is stuck after 3 failures with the same reason, or when its attempt limit runs out with no new evidence. That calls the stronger model (Opus) once.
  - If the model still hasn't acted after 2 more decisions, code splits the node, switches route, or blocks it and moves on.
  - This caps a repeat streak at about 5; last night one failing step ran about 20 times.

**The model's edit ops.** They go in an optional `tree` field of the answer, at most 3 per answer:
```json
{"op":"choose","node":"lava_found","alt":"cave_lava","why":"..."}
{"op":"abandon","node":"iron_ore.cave_walls","why":">=10 chars"}
{"op":"split","node":"stone_pickaxe","template":"place_table_craft","why":"..."}
{"op":"order","parent":"overworld_kit","first":["flint","stone_axe"],"why":"..."}
{"op":"note","node":"iron_ingots","text":"<=120 chars"}
{"op":"expand","node":"portal"}
```
- **Validation:**
  - `choose` only on a route choice.
  - `abandon` only on an alternative that still has a live sibling, and only after 2 or more attempts or an Opus call.
  - `split` only from templates the YAML allows for that milestone.
  - `order` only among siblings whose preconditions are done.
  - A note containing coordinates is rejected, because locations belong in the code-kept landmarks.
  - A bad op is reported in the next TREE block; it never rejects the answer or blocks the actions.
- **Rate limits:** one structural op per node per 60 s of game time, and 6 per 5 game minutes overall.
- **Never allowed:** setting a status, editing evidence rules, preconditions, budgets or deadlines, creating a node without a template, or touching safety rules.

**The TREE block in the packet** stays at or under 300 tokens. It shows:
- the path from the root to the active step, with pace and failure counts
- siblings with their status
- the how-to for the active step
- a stuck prompt listing the allowed templates
- the next 2–3 steps and the blocked steps with reasons
- the safety rules that apply now and the action success/failure counts
- the results of last time's ops

Lines are trimmed in a fixed order, but the path, how-to, stuck prompt and first rule are always kept. The full subtree appears only after an `expand`. The worked example in the doc estimates at 289 tokens.

**What is saved.** Each attempt gets a `tree.json` (written when something changes) and a readable `tree.md` (at each phase change and the end). Every status change and op also goes into `commander.jsonl`, which is what replay rebuilds from. The tree reads no oracle data and never stores the game's command line.

**Commander and Direct.** Both use one hook that wraps the existing progression hook. Direct reads ops per decision; the Commander reads them per program, and its step's `serves` field may name a tree node. With the flag on, about 250 tokens describing the ops are added to the cached prompt; that prefix stays stable for the attempt. The supervisor, gates, reflexes and coded scheduler are unchanged, and the tree never issues an action.

**How it will be judged.**
1. **Offline replay:** three arms (no context, NEXT, TREE) on the same 20 saved decision points, plus a call-by-call replay of last night's long repeat streaks. To go live, TREE must not score below NEXT, at least 80% of its ops must be valid, and the longest same-failure streak must be 5 or fewer.
2. **Live A/B:** NEXT vs TREE as the only difference: S1, then S1b, then FULL_to_nether, at least 3 attempts per arm, alternated. Adopt TREE if it reaches the stone pickaxe, iron and portal sooner with shorter repeat streaks. Deaths, cost per game minute and invalid answers must not rise, and fewer than 20% of ops may be rejected.

**Left open on purpose (in the debt entry):**
- The Commander's route plan (`strategy`) still sits beside the tree's route choice, so two places can hold a route.
- Direct's free notes stay, so findings can still drift into them.
- Structure routes such as villages and shipwrecks have no milestones, so the tree can't offer them.
- The new screen check may never read done because the screen reader isn't calibrated, so those steps will go stuck and code moves on.

Files are in `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/docs/`:
- OBJECTIVE_TREE.md
- DECISIONS.md (new entry "2026-10-07 10:45 [tree]")
- DEBT.md (new entry "2026-10-07 10:45 [tree]")

---

The objective tree is built behind `commander.objective_tree`, which stays off by default. With the flag off, the prompts, the three answer schemas and the packets are byte-identical to before the build: I hashed them before and after and all seven hashes match. Tests pass (620 passed, 2 skipped). It has not been run live or through the offline model replay yet. Nothing is committed and no game input was sent.

## Files
Root: `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/`

New:
- `rsg/knowledge/objective_tree.py`: the tree itself. It builds from progression.yaml, phases.yaml and goal-graph steps, updates from evidence every decision, validates the model's ops, renders the TREE block, and writes JSON and markdown.
- `rsg/commander/tree_hook.py`: one hook for both policies. It wraps the existing progression hook, replaces NEXT with TREE in the same packet slot, charges results to nodes, handles deaths, deadlines and phase changes, and writes `tree.json`, `tree.md` and log rows in `commander.jsonl`.
- `rsg/commander/tree_ops.py`: the shape check for ops, the `tree` schema field and the TREE OPS prompt section.
- `tests/knowledge/test_objective_tree.py` (25 tests) and `tests/commander/test_objective_tree_hook.py` (9 tests).

Edited:
- **Data:** `rsg/knowledge/progression.py` gains the optional keys and a lint for them. `rsg/knowledge/data/progression.yaml` gains routes on the 5 milestones, splits, `aim` patterns, one budget and 6 procedures. NEXT ignores all of these.
- **Wiring:** `rsg/commander/{config,packet,prompts,dsl,direct_actions,planner,direct,direct_replay}.py` are wired behind the flag. `direct_replay.py` now has a TREE arm for the offline A/B.
- **Docs:** `docs/OBJECTIVE_TREE.md` has a new section 11 covering what was built, the changes against the design, the checks and the example. `docs/DECISIONS.md` and `docs/DEBT.md` each have a "2026-10-07 11:25 [tree]" entry.

## Tests
- **Pure module:** instantiation, evidence matching the ladder's done set over 400 fuzzed situations, sticky and implied completion, death reopening, held-tool loss, deadline route switches and locks, stuck and code steering, every op validation rule and the rate limits, rejected ops showing on the next block, and rendering size.
- **Hook and sim, both policies:** flag on, TREE sits right after MEMORY, the system prompt carries TREE OPS, the schema has the `tree` field, ops are applied and rejections reported, and the evidence files are written. Flag off, the system prompt and schema equal the base constants and there is no TREE block.
- **Size:** 20,000 fuzzed trees in a scratch run all fit in 300 estimated tokens (max exactly 300), and the path line was always kept.
- **One flaky run:** `tests/integration/test_sim_campaign.py` failed 3 tests once in a combined run while the other workflow was editing skills. It passed 8 of 8 when run alone. Logged in DEBT.

## Example: the best run's TREE block at decision #76
This was replayed offline from `FULL_to_nether/20261007-063525-direct`, up to call 76 (decision #72, the progeval point F76). It uses only the saved requests, `agent_view.jsonl` and `commander.jsonl`, never oracle data.

From decision 55 on it is counterfactual: the live model never saw the tree. Code split the stone pickaxe at #58. Its place-table step completed from the table landmark and its open-table step from the screen reading at #64, and the craft step went stuck at #70.
```
TREE (code-kept from inventory / F3 / ledger evidence; steer it with tree ops; only code marks done)
path: run > overworld_kit 5/19 (IGT 13:42, budget 8-14m) > stone_pickaxe [by 3:30, behind 10:12; LATE; 24 tries in all, screen_not_open x4] > .s.craft [active; 9 tries, screen_unreadable x3; STUCK]
  how: One craft_item for the milestone's item at the open table, then close the screen. [stone pickaxe]
  STUCK stone_pickaxe.s.craft (screen_unreadable x3): steer it: split stone_pickaxe.s.craft manual_grid; order overworld_kit furnace first. Unsteered, code steers it after 1 more decision
skill record: craft_item 2/9 ok (last fail motor.screen_unreadable); do not retry it unchanged: its usual alternative craft fails too; change the setup, not the call
skill record: craft 0/4 ok (last fail motor.screen_unreadable); do not retry it unchanged: its usual alternative craft_item fails too; change the setup, not the call
```
That block is 264 estimated tokens. The longest same-reason failure streak on any node was 2.

Two things in this example to know:
- **Trimming:** the design's fixed trim order drops `next`, `blocked` and the sibling list before the two long skill-record lines. If the replay shows the model missing ready siblings, swap that order.
- **Frequent stuck flags:** with the default budget of 4 tries without new evidence, nodes were flagged stuck often. In the counterfactual replay that was 6 times in 72 decisions and 13 in 143. Part of the cause is that Direct actions don't say which node they serve: the model was still gathering logs while the tree's active step was the first cobblestone, so cobblestone went stuck at decision 8. Watch this in the A/B before tuning.

## Changes against the design (all in OBJECTIVE_TREE.md section 11)
- **Position binding:** procedure steps record their starting position when they become active, not at split time.
- **New keys:** I added `descended_at_least` and a per-milestone `aim` list. A generic target list let the "aim" step complete on a birch log while the milestone was cobblestone.
- **Late threshold:** the late threshold defaults to 60 s; the design said 180 in one place and 60 in another.
- **Attempt budget:** a successful batch of aiming or walking primitives does not use up the attempt budget.
- **`serves` off the active path:** a Commander step whose `serves` names a node off the active path is charged to that node, not the active step.
- **`abandon`:** on a split step it drops the whole split; on a goal-graph step it is rejected.
- **Code steering order:** an untried procedure first, then drop a failing split, then switch route, then block.
- **Deadline locks:** a route the supervisor switched away from stays locked for the rest of the attempt.
- **Screen evidence:** low-confidence screen readings count (the night run read `crafting_table` 519 times that way); stale ones do not.
- **Prompt size:** the TREE OPS section is 298 estimated tokens, about 250 real.

## Next
The offline three-arm replay gate (OFF, NEXT, TREE) in OBJECTIVE_TREE.md section 10, then the live single-flag A/B.

The replay script and its output are in the scratchpad:
- `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/tree76/replay76.py`
- `.../scratchpad/tree76/tree_call076.txt`
- `.../scratchpad/tree76/attempt/tree.json`
- `.../scratchpad/tree76/attempt/tree.md`

---

The tuned tree passes the replay gate, but it only ties the NEXT block at single decisions. It is not better advice yet. The first round failed the gate, so I made five fixes behind the flag and re-ran the tree arm. The flag stays off, with no commit and no game input.

## Results
28 decision points (the 20 old ones plus 8 harder ones, H1–H8, built from saved night calls). Three arms, two samples each, Sonnet for routine calls and Opus for escalation. A blind Opus grader scored the answers against a rubric written before any answer existed. The off and NEXT columns are the same answers in both rounds; only the tree arm was asked again.

| | off | NEXT | tree, first round | tree, tuned |
|---|---|---|---|---|
| Right next milestone, all 28 points | 49/56 | 56/56 | 56/56 | 55/56 |
| Sensible tactic, 20 old points | 40/80 (50%) | 65/80 (81%) | 53/80 (66%) | 66/80 (82%) |
| Sensible tactic, 8 hard points | 17/32 (53%) | 22/32 (69%) | 23/32 (72%) | 22/32 (69%) |
| Repeats a failing action | 16/56 | 6/56 | 6/56 | 8/56 |
| Wanders off | 8/56 | 3/56 | 3/56 | 0/56 |
| Tree edits accepted by code | – | – | 15/24 (62%) | 26/26 (100%) |
| Tree edits graded sensible | – | – | 28/40 (70%) | 34/40 (85%), none scored 0 |
| Mean input tokens per call | 11,904 | 11,339 | 12,781 | 12,194 |

- **Gate:** the tree is not below NEXT (82% vs 81%, and 69% vs 69% on the hard points). Edit validity is 100%. The longest run of same-reason failures on one node, replayed over all 23 night attempts without any model calls, is 4 (the limit is 5).
- **Ties, not gains:** with two samples per arm, a one-point difference is noise. The big tree wins (B41: 4/4 vs 1/4, H6: 4/4 vs 0/4) came with the same advice lines in both arms.
- **What the tree adds:** structure across decisions, not better single answers. Examples are tries per node, capped repeats and the model's own edits: switching back to the surface pool at H1, splitting into the hand-filled crafting grid at F76, and splitting into place-table-then-craft at H4. Only the live A/B can test that.
- **Tokens:** the tree costs about 855 more input tokens per call than NEXT, from the edit-op prompt section plus a longer block (mean 266 vs 215 estimated tokens, max 300).
- **Live will differ:** another workflow's 11:40 entry ("[slots]") stops one unreadable slot from blocking crafting. That was behind the night's craft loops, so the craft points (F65–F138, H4, H5, H8) will look different live.

## Fixes behind the flag
1. **How-to lines under a split:** the block showed only the procedure's generic line ("look_at the block in the frame...") and dropped "stone is right under you, dig here". At F22 and F27 the model went looking for exposed stone and scored 0/8. Now the situation's tactic comes first, then the step; both points went to 4/4.
2. **Per-route splits:** the code split the surface-lava route into a hand staircase next to a visible pool in 4 of 6 portal runs. A new optional, linted `splits` key on routes in `progression.yaml` now allows the staircase only on the cave-lava route. The model's split edit follows the same list.
3. **Long notes are cut, not rejected:** cut at 120 characters and accepted. Long notes were 6 of the 9 rejections.
4. **Relative node ids** like `.s.open_table` now resolve under the active milestone, as the block prints them.
5. **Reordering unblocks:** at F94 the model asked for the stone pickaxe back and was refused because the code had blocked it. Ordering a ready sibling now unblocks it.

The edit-op prompt wording matches these changes and is 299 estimated tokens. With the flag off, all seven prompt, schema and packet hashes match the earlier build.

I also fixed a replay-harness bug (not package code): a landmark that became verified later stayed unverified in the replay. That kept "lava found" open next to a recorded pool for the tree arm only.

Tests: 3 new tree tests and 1 updated note test. The commander and knowledge suites pass (323 passed, 1 skipped).

## Left open (in DEBT)
- **Cave lava next to a visible pool:** code steering still switches to cave lava after about 5 lava-guard failures, because an unrecorded pool doesn't count. At H1 both tree samples switched back to the surface pool. Code and model could ping-pong over this.
- **No step for recording a pool:** none of the split templates records a pool from where the agent stands. That was the real problem at the portal points.
- **Stuck counts are inflated:** 58 stuck episodes and 45 code steers over 23 attempts. The night model never saw the tree, so code worked through every procedure itself.
- **Invalid answers:** tree 46/56, NEXT 50/56, off 52/56. The extra failures are ordinary action-argument errors, not tree fields.
- **Cost:** the replay shows the tree arm at $2.59 vs $1.70 for NEXT. Most of that is re-caching the new system prompt on every call; live it is cached once per attempt.

Next is the live single-flag A/B (NEXT vs tree on S1, S1b, then FULL, at least 3 runs per arm, alternated).

Files are in `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/`:
- **Code:** `rsg/knowledge/objective_tree.py`, `rsg/knowledge/progression.py`, `rsg/knowledge/data/progression.yaml`, `rsg/commander/tree_ops.py`
- **Tests:** `tests/knowledge/test_objective_tree.py`
- **Docs:** `docs/OBJECTIVE_TREE.md` (new section 12, with the full table), and "2026-10-07 11:55 [tree]" entries in `docs/DECISIONS.md` and `docs/DEBT.md`

Harness, answers and grades are in `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/treeeval/`:
- build_tree.py
- run3.py
- judge3.py
- table3.py
- seq_replay.py
- rubric.json
- results_v2.jsonl
- grades_v2.jsonl
- ops_v2.jsonl
- packets.json

---

**Verdict: the tree passes review after 5 fixes, but it should not be on by default.** `commander.objective_tree` stays off until a live A/B of TREE vs NEXT vs off, first on S1 and then on FULL, with at least 3 runs per arm. Nothing is committed and no game input was sent. I did not re-run the three-arm offline replay or the 23-attempt sequence replay (the one that gave a longest same-reason run of 4).

**What held up:**
- **One data source:** nodes come only from `progression.yaml`, `phases.yaml` and goal-graph steps; there is no second ladder. The only hard-coded milestone id is `dragon_killed`, which closes the root.
- **Completion from evidence only:** no edit op can set a node to done. A step the model names in `serves` gets charged with results but is never completed.
- **Flag off is unchanged:** prompts, schemas and the NEXT block name are the base ones, and the flag-off tests pass.
- **No oracle data:** the hook and the replay arm read only the view, F3, memory and the saved rows.
- **Size:** the TREE block is capped at 300 estimated tokens and the path line is never cut. An `expand` adds up to 600 tokens once.

**Defects confirmed with a scripted probe (no model calls) and fixed behind the flag:**
1. **A no-op `order` reset the stuck counters.** Re-ordering the milestone that was already active cleared the stuck flag, so code never stepped in: 36 same-reason failures, 0 code steers. That order is now rejected, and an order only counts as steering when it changes what comes first or unblocks something.
2. **Code switched routes back and forth forever.** It went surface lava, cave lava, surface lava and so on, with a run of 30 same-reason failures and no block. Each node now counts how often it got stuck (`stuck_n`), reset when new evidence arrives. After 2 stuck episodes with no new evidence, code won't switch back to that route; the milestone gets blocked instead. Now it blocks after at most 4 switches.
3. **The model's `choose` could do the same flip-flop.** It was accepted 8 of 10 times, with a 17-failure run. `choose` now rejects a route that was stuck twice with no new evidence since. A supervisor deadline still overrides this.
4. **One death was counted twice.** `igt_s` returns 0.0 when the clock is unknown, which broke the 10-second dedupe. `on_death` now treats IGT ≤ 0 as unknown and also checks whether it already handled this death.
5. **A deadline switch left its milestone blocked.** `on_fallback` now unblocks the milestone and the new route, and clears the route's failure and stuck counts.

The changes are in `rsg/knowledge/objective_tree.py` (new `STUCK_EPISODES = 2`, `Node.stuck_n` and `_exhausted()`) and `rsg/commander/tree_hook.py` (`on_death`).

**Tests:** I added 4 regression tests, one per fix (both route flip-flops share one). The tree, knowledge and progression suites give 209 passed, 1 skipped; the commander suite gives 142 passed.

**Left on purpose, logged in DEBT:**
- The model's `order` can still unblock a node that code blocked, once per 60 s of game time. I kept it because that move (asking for the stone pickaxe back) was graded good in the replay.
- A blocked milestone with nothing else ready stays the active one until the 120 s retry.
- The same-reason streak stat counts across retries, so it can pass 5 over a long attempt.
- Procedure steps (open table, open furnace) can complete from a low-confidence screen read.
- The Opus escalation fires once per node per attempt, not once per stuck episode as the docstring says.
- `expand` has no rate limit beyond one per answer.
- `apply_rows` replays code's own route choices as model ops.

**Logs written:** a "2026-10-07 12:10 [tree]" entry in `docs/DECISIONS.md` and `docs/DEBT.md`, and a "[12:10] [tree]" note in `requests.md` with the A/B request: S1 then FULL, Direct policy, TREE vs NEXT vs off, n ≥ 3 per arm, arms alternated, with day1-p0 driving.

Files are in `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/`:
- rsg/knowledge/objective_tree.py
- rsg/commander/tree_hook.py
- tests/knowledge/test_objective_tree.py
- tests/commander/test_objective_tree_hook.py
- docs/DECISIONS.md
- docs/DEBT.md

Requests note: /private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/live/requests.md