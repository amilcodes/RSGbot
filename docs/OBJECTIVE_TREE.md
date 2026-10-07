# Objective tree: code owns the tree, the model steers it

Status: built 2026-10-07 (section 11 lists what changed against this design); not yet run live. Flag
`commander.objective_tree` (OFF by default). With the flag on, the TREE block replaces
the NEXT block in the shared packet. With it off, the packet, the stable prompt prefix and the wire schemas stay
byte-identical to today. Decision record: DECISIONS 2026-10-07 10:45 [tree].

**Why.** The model gets the most from well-structured I/O: a tree it can read in one glance, with ids it can act on.
Code keeps the parts that drift when the model keeps them. In the coordinator's comparison, a goal graph walked by
code reached diamonds in about 66% of runs. A graph kept by the model, from the same sources, reached them in 0%.
Last night two plans kept by the model drifted. The table's location lived only in notes, and one failing step was
repeated about 20 times. So:

- **Code** keeps the structure, every status, completion (from evidence only), dependency order, failure counts,
  deadlines and reopening.
- **The model** steers through a few checked edit ops: choose a branch, abandon one with a reason, split a stuck node
  using a known template, reorder ready siblings, and attach notes.

**One data source.** Node templates come from `rsg/knowledge/data/progression.yaml`, plus the goal graph for item
steps and `rsg/core/data/phases.yaml` for phases, deadlines and fallbacks. There is no parallel ladder. The YAML only
gains optional keys that the NEXT renderer ignores (section 7).

## 1. Node schema (`rsg/knowledge/objective_tree.py`, pure)

| field | meaning |
|---|---|
| `id` | Stable dotted id, `[a-z0-9_.]{1,60}`. Examples: `stone_pickaxe`, `lava_found.cave_lava` (route), `iron_ingots.g.smelt_iron_ingot` (goal-graph step), `stone_pickaxe.s.place_table` (split step). |
| `kind` | `AND` (all children, in dependency order), `OR` (one chosen child), or `LEAF`. |
| `template` | Where the node came from: `phase:<id>`, `milestone:<id>`, `route:<milestone>/<route>`, `procedure:<name>/<step>`, or `goal_graph:<kind>:<item>`. |
| `status` | `pending`, `active`, `done`, `blocked` or `abandoned`. Only code writes it. |
| `done_when` | Evidence predicate: a list of `When` alternatives, taken from the template. A LEAF without one is rejected at load or split time. |
| `requires` | Precondition node ids (the YAML `requires`, the goal-graph tools and inputs) plus `implies`. |
| `budget` | `{target_s, late_s=180, attempts=4}`. `target_s` is the cumulative IGT target from the YAML. A phase node uses `budget_minutes` from phases.yaml. |
| `attempts`, `failures` | Action results charged to this node: `ok`, `failed`, and `{reason_class: count}` with the last reason. Kept for the whole attempt. |
| `chosen` | For an OR node: the chosen child id, plus `by` (`code`, `model` or `deadline:<id>`), the `why`, and the IGT time. |
| `evidence` | When done: one line such as `inv cobblestone 22>=3 @312s #41`. When blocked: the blocker and the reason. |
| `notes` | Up to 3 notes, newest kept, 120 chars each. Quoted as planner data. |
| `flags` | Set by code: `late`, `stuck`, `rebuild`. |
| `children` | Ordered list of child nodes. |

Evidence comes from code readings only: the inventory ledger (`have`, `weighted`, `lacks`), the supervisor milestone
ledger, F3 (`dim`, Y, targeted block), the screen reader, and **verified** landmarks (F3-observed or CoordinateBook).
Unverified spotter estimates never complete a node; NEXT keeps its current looser landmark rule. Done is sticky in
the same way the NEXT hook treats it: ore that goes into a furnace still counts. `held` tools reopen after
`HELD_MISSES` reads without them.

## 2. Instantiation (per attempt, from the segment start)

The tree is built in four levels:

1. `run` ("beat the game") is an AND node over the 9 phases of phases.yaml, in their `order`. A segment's root is the
   segment goal. Phases before the segment's start phase are `done` (evidence: `segment start`).
2. Each phase is an AND node over its progression.yaml milestones, in ladder order. `requires` edges cross phases;
   the tree holds them as preconditions, not as nesting.
3. A milestone with `routes` becomes an OR node over those routes. The default route is chosen by code (`by: code`).
   Every other milestone is an AND node, or a LEAF when it has no expansion.
4. Item milestones (those whose `done` has `have` or `weighted`) expand lazily once active. Their children are the
   AND sequence of `GoalGraph.plan(missing targets, inventory)` steps, regenerated every decision from the
   inventory:
   - Steps keep stable ids keyed by `(kind, item)`. A step that disappears is `done` (evidence: inventory).
   - A step whose item is another milestone's target is not added. That milestone becomes a precondition instead,
     so nothing is duplicated.
   - A one-step plan does not expand.
   - The expansion surfaces work the ladder does not name, such as smelting fuel and stick counts.

Routes in v1 are only the alternatives that exist as phases.yaml fallbacks or playbook branches:

| milestone | routes |
|---|---|
| `cobblestone_3` | `dig_here` \| `exposed_stone` |
| `iron_ore` | `cave_walls` \| `strip_mine` (deadline `ow.iron_deadline`, fallback `ow.staircase_y40_50`) |
| `lava_found` | `surface_lava` \| `cave_lava` (deadline `portal.surface_lava`, fallback `portal.cave_lava_y10`) |
| `structure_bearing` | `bastion_first` \| `fortress_first` |
| `pearls_12` | `barter` \| `warped_forest` \| `overworld_endermen` (deadlines `pearls.*`) |

## 3. Code update, every decision (`ObjectiveTree.tick(sit, events)`)

This runs before the packet is built, in this order:

1. **Events.** The tree reads events from the bus.
   - `Death`: nodes whose evidence is the inventory reopen. Ledger, landmark and dimension evidence stays.
   - The active leaf gets the failure `death:<cause>`.
   - A transient `death_recovery` leaf (fallback `core.death_recovery`) is put first for 300 s of IGT, or until the
     inventory comes back.
   - Route choices and failure counts survive a death: the attempt keeps what it learned.
   - `DeadlineExpired` and `FallbackTriggered` switch the OR node whose route names that fallback
     (`by: deadline:<id>`). The supervisor still forces the fallback skill. The tree only records the switch and
     follows it, so there is no second deadline system.
   - `PhaseChanged` marks the phase node `done`.
2. **Evidence.** `done_when` is evaluated on every node that is not terminal. The `implies` closure is applied.
   `held` misses are counted. A held tool that is lost or broken reopens its node with the flag `rebuild`.
3. **Auto-unblock.** A `blocked` node returns to `pending` when its blocker is done, when 120 s of IGT have passed,
   or when the state fingerprint changes (`memory.fingerprint`).
4. **Active selection.** The active milestone is `Ladder.upcoming()[0]`, so the phase floor and `rebuild_root`
   behave exactly as NEXT does. The model's `order` preference among ready siblings comes before that. Within the
   milestone, the active leaf is the first pending child of the chosen route or expansion whose `requires` are done.
5. **Attribution.** Every action result is charged to the leaf it served:
   - Direct: `note_actions`.
   - Commander: `_record_step`, using the step's `serves` node when it is valid and on the active path, otherwise
     the active leaf.
   - Neutral results (`interrupted`, `CANCELLED` and the like) are not charged, as in `note_skill`.
6. **Pace and stuck.**
   - `late` is set at IGT > `target_s` + 60. It shows the milestone's `behind` lines.
   - `stuck` is set when the same reason class reaches 3 failures, or attempts reach the budget, with no evidence
     change. A stuck node triggers Opus once per episode, through Direct's `why` and the Commander's escalation
     policy.
   - If the model has not steered a stuck node after 2 decisions, code steers it: it applies the first allowed
     procedure, or the next route whose tactics hold, else it marks the node blocked (`stuck: <reason> xN`) and moves
     to the next ready sibling.
   - This caps repeats at about 5. Last night the same failing step ran about 20 times.

## 4. Model edit ops (structured output)

With the flag on, both wire schemas gain `"tree": [op, ...] | null`. Up to 3 ops are allowed per answer: per
decision for Direct, per program for Commander. Ops are applied before the actions run.

```json
{"op": "choose",  "node": "lava_found", "alt": "cave_lava", "why": "<=120 chars"}
{"op": "abandon", "node": "iron_ore.cave_walls", "why": ">=10, <=120 chars"}
{"op": "split",   "node": "stone_pickaxe", "template": "place_table_craft", "why": "<=120 chars"}
{"op": "order",   "parent": "overworld_kit", "first": ["flint", "stone_axe"], "why": "<=120 chars"}
{"op": "note",    "node": "iron_ingots", "text": "<=120 chars"}
{"op": "expand",  "node": "portal"}
```

**Validation.** Each op is checked on its own. A rejected op never rejects the answer, never starts a repair round,
and never blocks the actions. Its reason shows on the next TREE block.

- `choose`: the node is an OR node, and `alt` is one of its children that is not abandoned. A route switched away by
  a deadline cannot be chosen again for that deadline's lifetime.
- `abandon`: allowed only on a route, a split step or a goal-graph step that has a live sibling alternative. Never on
  the last live alternative, a required AND child, a milestone, a phase or `run`. It needs the node to have 2 or more
  charged attempts, or an Opus call.
- `split`: the template must be listed in the milestone's `splits` (YAML). It binds `{y0}` and `{x0,z0}` at split
  time. The node gets at most 6 children, and splits go at most 2 levels below a milestone. Each step carries its
  template's `done_when`.
- `order`: `first` is a subset of `parent`'s **ready** pending children (all `requires` done). It is a preference and
  never overrides a dependency.
- `note`: text only. A coordinate triple is rejected with "landmarks are recorded by code from F3". Locations live in
  MEMORY landmarks, not in notes.
- `expand`: the next packet shows that node's full subtree, up to 600 tokens, once.

**Rate limits.** Structural ops (`choose`, `abandon`, `split`, `order`) are limited to 1 per node per 60 s of IGT,
and 6 per 5 IGT minutes overall. `note` is limited to 1 per node per answer. `expand` is limited to 1 per answer.

**Never.** The model never sets a status, never marks a node done or undone, never edits `done_when`, `requires`,
budgets, targets or deadlines, never creates a node without a template, never touches safety rules or gates, and
never reorders against a dependency. The edit ops are the only way it can change the tree.

## 5. Packet rendering (TREE block, at most 300 tokens by `estimate_tokens`, in NEXT's slot after MEMORY)

```
TREE (code-kept: status from inventory / F3 / ledger evidence; steer it with tree ops, never marks done)
path: run > overworld_kit 4/19 (IGT 6:12, budget 8-14m) > stone_pickaxe [by 3:30, behind 2:42] >
  .g.craft_stone_pickaxe [active; 3 tries, screen_unreadable x3; STUCK]
  done: cobblestone_3 (inv cobblestone 22>=3); wooden_pickaxe (inv)
  siblings: stone_axe pending (needs stone_pickaxe) | flint pending, ready | cobblestone_16 pending
  how: craft and craft_item both keep failing and the table is held: place it on open floor within reach ...
  stuck: split place_table_craft | manual_grid, or order flint first; notes: "grid showed planks only"
next: iron_ore (by 8:00; cave_walls | strip_mine, deadline 8:00 -> strip_mine); furnace (by 8:10)
blocked: none
rule now: Dusk soon (bed usable from tick 12542, monsters from 13188): finish near shelter ...
skill record: craft 0/3 ok (last fail screen_unreadable); do not retry it unchanged: ...
ops: split stone_pickaxe rejected: template not in splits
```

The block holds:

- The active path from the root to the leaf, with status, pace and the failure summary.
- The siblings with their status.
- The how-to of the active leaf: the milestone's situation-chosen tactic, the template step's `do` line, or
  `PlanStep.describe()`.
- The stuck prompt with the allowed templates.
- The next 2 to 3 leaves.
- Blocked nodes with their reasons.
- The rules that apply now and the skill record, both from the Ladder.
- The results of last decision's ops.

Lines are trimmed in a fixed order until the block fits: notes, then `next`, then siblings, then the skill record,
then the second rule. The path, `how`, `stuck` and the first rule are always kept. The full subtree appears only
after an `expand`. The phase card is trimmed to the active milestone, as it is with NEXT.

## 6. Persistence and evidence

- `<attempt>/tree.json`: the full node dump plus the SHA-256 of progression.yaml, phases.yaml and the goal-graph
  facts. It is written atomically, at most once per decision, and only when something changed.
- `<attempt>/tree.md`: an indented outline (status, evidence, attempts and reasons, the chosen route and who chose
  it, notes). It is written at each phase change and at the end of the attempt.
- `commander.jsonl` rows:
  - `{"kind":"tree_status","node","from","to","evidence","by","decision","igt_s"}`
  - `{"kind":"tree_op","op",...,"accepted","reason"}`

  These rows are the audit trail, and replay rebuilds the tree from them plus `agent_view.jsonl`.
- The tree reads only the agent's WorldView, F3, spotter spots and CommanderMemory. It never reads oracle data, and
  it never stores the game's command line.

## 7. Data additions (progression.yaml, invisible to NEXT, linted)

- `routes` on a milestone: `[{id, title, tactics: [indices into the milestone's tactics], fallback: <phases.yaml
  fallback id>|null, deadline: <deadline id>|null, default: bool}]`. Tactics are referenced by index, so the text
  has one copy.
- `splits` on a milestone: the names of procedures it allows.
- `procedures` at the top level: `{name: [{id, do, done: When}]}`. The first set is `hand_staircase`,
  `place_table_craft`, `manual_grid`, `strip_mine`, `aim_and_mine` and `smelt_by_hand`, and they reuse the existing
  alt-line wording.
- `budget` on a milestone: optional `{attempts, late_s}`.
- New `When` keys: `screen [kinds]`, `holding [items]`, and `moved_at_least n` (from the bound split position).
- Lint checks:
  - Every route, procedure and step resolves.
  - Every step has `done`.
  - Fallback and deadline ids exist in phases.yaml.
  - No step's `done` is satisfiable only by the model's text.

## 8. Commander and Direct

Both policies use one hook, `rsg/commander/tree_hook.py`. It wraps `ProgressionHook`, so it reuses the situation,
the auto-landmarks and the card trimming. In tree mode `PacketContext.next_text` returns the TREE block instead of
NEXT.

- **Direct:** the hook runs every decision. Ops come from `DirectAnswer.tree`, and results are charged through
  `note_actions`. The free `notes` scratchpad stays, but node notes are where per-objective findings go.
- **Commander:** the hook runs every program. Ops come from `Program.tree`. The `serves` field widens to tree node
  ids under the flag. The strategy slot stays unchanged in v1; merging the two is in DEBT.
- **Coded scheduler, supervisor, gates and reflexes:** unchanged. The tree is bookkeeping plus advice, and it never
  issues an action.

The prompt prefix: with the flag on, a TREE OPS section (about 250 tokens: the op shapes and the "never" list) is
appended to `CONTRACT` and `DIRECT_CONTRACT`. That prefix is stable for the whole attempt.

`objective_tree` on implies that the hook runs whatever `progression_context` is set to. Both A/B arms set
`progression_context` on, so the flag under test is the only difference.

## 9. Build and tests (targeted, with timeouts)

**Pure module tests:**

- Instantiate from the shipped YAML: 37 milestones, 5 OR nodes, every leaf has evidence.
- Evidence, sticky and `implies` give the same done set as `Ladder.done_set` (a property test over fuzzed
  situations).
- A death reopens only the inventory-evidenced nodes.
- A held tool reopens after 3 missed reads.
- `DeadlineExpired` switches the route.
- Stuck appears after 3 failures with the same reason, and code steers after 2 more decisions.
- Op validation: every rule in section 4, plus the rate limits.
- The block fits 300 tokens across 20k fuzzed trees, and the path line is always kept.

**Hook tests:** both policies on the SimBody with the flag on and off. Flag off: the packet text, `prefix_hash` and
both wire schemas are byte-identical to the current output.

## 10. Replay, then live A/B

1. **Offline replay** with the `progeval` harness. It covers the same 20 saved points as 10:10, with three arms:
   OFF, NEXT and TREE. It adds a **sequence replay** of the runs with long repeat streaks (the craft loop of about 20
   repeats, and the S2 `build_portal` loop), call by call, with the tree state replayed from logs.
   - Scores: right milestone, right tactic, repeats a failing action, wanders, op validity, and whether an emitted op
     was useful. A blind grader scores them against a rubric written first.
   - Gate before going live: TREE does not score below NEXT on the 20 points, op validity is 80% or higher, and the
     longest same-failure streak in the sequence replay is 5 or fewer.
2. **Live single-flag A/B.** The arms are NEXT (`progression_context`) and TREE (`objective_tree`), on the same
   policy. Run S1, then S1b, then FULL_to_nether, with n of 3 or more per arm, arms alternated. `day1-p0` is the
   driver.
   - **Adopt if:** the TREE arm reaches the stone pickaxe, the iron and the portal sooner (`python -m
     rsg.live.timeline`), and its longest same-reason failure streak is shorter.
   - **And:** deaths, cost per IGT minute and the invalid-answer rate do not rise, and the op rejection rate stays
     below 20%.
   - **Watch:** the cache-read tokens of the new prefix.

## 11. As built (2026-10-07)

**Files.**
- `rsg/knowledge/objective_tree.py` (pure): `ObjectiveTree` (instantiation, `tick`, `charge`, `apply_ops`, `render`,
  `render_subtree`, `to_json`, `to_md`, `apply_rows`), `TreeOp`, `GraphStep`, `milestone_items`, `milestone_target`.
- `rsg/knowledge/progression.py`: the optional keys (`Route`, `ProcStep`, `MilestoneBudget`, `Milestone.routes / splits
  / budget / aim`, `ProgressionFile.procedures`, `When.screen / holding / moved_at_least / descended_at_least`,
  `Situation.screen / holding`) and `lint_tree_data`. No ladder milestone, tactic or rule uses the new `When` keys, so
  NEXT is unchanged (packet hash checked before and after the build).
- `rsg/knowledge/data/progression.yaml`: routes on the 5 milestones of section 2, `splits` on 11 milestones, `aim`
  patterns on 4, a `budget` on the stone pickaxe, and the 6 procedures.
- `rsg/commander/tree_hook.py` (`TreeHook`, wraps `ProgressionHook`), `rsg/commander/tree_ops.py` (op shapes, wire
  schema, `TREE_OPS_PROMPT`), and flag-gated wiring in `config.py`, `packet.py` (`PacketContext.next_name`),
  `prompts.py` (`with_tree_ops`), `dsl.py` (`Program.tree`, `parse_program(tree=)`, `program_wire_schema(tree=)`),
  `direct_actions.py` (`DirectAnswer.tree`, `parse_direct(tree=)`, `direct_wire_schema(tree=)`), `planner.py`,
  `direct.py` and `direct_replay.py` (the TREE arm of the offline A/B).
- Tests: `tests/knowledge/test_objective_tree.py`, `tests/commander/test_objective_tree_hook.py`.

**Changes against the design above.**
1. `late_s` defaults to 60 s (section 3; section 1 said 180).
2. The position-relative keys bind when a procedure step first becomes **active**, not at split time, so
   `moved_at_least` measures that step's own movement. Added `descended_at_least` (blocks below the bound feet Y) and
   a milestone `aim` list: a procedure step's `target: ["{aim}"]` means the splitting milestone's patterns (logs
   `*_log`, first cobblestone `minecraft:stone`, iron `minecraft:iron_ore`, flint `minecraft:gravel`). The first replay
   showed why: a generic target list let "aim" complete on a birch log while the milestone was cobblestone.
3. The attempt budget counts failures and skill results. An OK batch of Direct primitives (aiming, short walks)
   counts as a success but does not spend the budget.
4. `serves` naming a node on the active path charges the active leaf. Naming an open node **off** the path charges
   that node's own leaf, so work on a ready sibling is not charged to the active (maybe stuck) step.
5. `abandon` on a goal-graph step is rejected (the recipe needs it). `abandon` on a split step drops the whole split:
   the parent is a leaf again and the procedure counts as tried.
6. Code steering, in order: an untried procedure on the stuck node (skipping procedures already in use along its
   chain); when stuck inside a split, drop that split and try the next procedure on the split node; the next live
   route (one whose tactics hold now first); else block the node, and block the milestone too when nothing live is
   left beside it. The model gets 2 full decisions after the stuck mark; code steers on the third.
7. A route switched away by a deadline stays locked for the rest of the attempt (v1).
8. A stuck node asks for Opus once per stuck episode: the Commander adds the `repeat_failure` escalation flag, Direct
   adds the reason to its Opus triggers.
9. The death-recovery leaf is done when at least half of the pre-death item count is back, abandoned after 5:00.
   The bus `Death` event and the death screen within 10 s IGT are one death.
10. Phase nodes are done from the supervisor's phase (this covers a segment start and `PhaseChanged`).
11. Op results and code-steering lines show once, on the next TREE block. `ObjectiveTree.apply_rows` replays accepted
    ops and deadline switches from `commander.jsonl`; evidence statuses come back from the views.
12. Tries of dropped children (abandoned splits, rebuilt expansions) are kept on the parent (`carried`).
13. The TREE OPS prompt section is 298 estimated tokens (the conservative 3.5 chars per token; about 250 real).
14. Screen evidence accepts a `low_confidence` screen type (the uncalibrated layout caps the status), not a stale one.

**Checks.**
- Flag off: the commander and direct system prompts, the three wire schemas, the packet with no hook and the packet
  with NEXT hash the same before and after the build (`4aaec0f76ef6002e`, `10bebce9242c620a`; schemas
  `5779a82ec1a09c90` / `5247445befc16d87` / `92b3bfe34bd2d904`; packets `e62ea384b11e2447` / `c32e75ffcc40cc25`).
- The TREE block stayed at or under 300 estimated tokens across 20,000 fuzzed trees (max 300), and the path line was
  kept in every one.
- The tree's done set equals `Ladder.done_set` over 400 fuzzed situations (unit test).

**Example: the best overnight run at decision #76.** Replayed offline from FULL_to_nether/20261007-063525-direct
(Direct, the night's first stone pickaxe) call by call up to call 76 (decision #72, the progeval point F76): request
blocks, `agent_view.jsonl` (with the screen type) and the `commander.jsonl` results, never oracle data. It is
counterfactual from decision 55 on: the live model never saw the tree, so it kept failing while code steered (split
`place_table_craft` at #58; its `place_table` step done from the table landmark, `open_table` done from the screen
reading at #64; `craft` stuck at #70).

```
TREE (code-kept from inventory / F3 / ledger evidence; steer it with tree ops; only code marks done)
path: run > overworld_kit 5/19 (IGT 13:42, budget 8-14m) > stone_pickaxe [by 3:30, behind 10:12; LATE; 24 tries in all, screen_not_open x4] > .s.craft [active; 9 tries, screen_unreadable x3; STUCK]
  how: One craft_item for the milestone's item at the open table, then close the screen. [stone pickaxe]
  STUCK stone_pickaxe.s.craft (screen_unreadable x3): steer it: split stone_pickaxe.s.craft manual_grid; order overworld_kit furnace first. Unsteered, code steers it after 1 more decision
skill record: craft_item 2/9 ok (last fail motor.screen_unreadable); do not retry it unchanged: its usual alternative craft fails too; change the setup, not the call
skill record: craft 0/4 ok (last fail motor.screen_unreadable); do not retry it unchanged: its usual alternative craft_item fails too; change the setup, not the call
```

## 12. Offline three-arm replay and tuning (2026-10-07 11:55)

**Setup.** 28 saved decision points: the 20 from DECISIONS 10:10 plus 8 harder ones that need a branch choice or
giving up on a branch (H1 to H8: an unrecorded surface pool behind the lava guard, a recorded pool with failing
`find_lava`, 18 s left at the pool, two Commander craft loops, water ahead at Y 79, the iron deadline at Y 78, and the
19-minute craft loop). Arms: OFF (the saved request as sent), NEXT (`progression_context`) and TREE (`objective_tree`:
TREE block, TREE OPS section, `tree` field). Each arm was asked twice with the live role and model (Sonnet routine,
Opus escalation). A blind Opus grader scored each point's 6 answers against a rubric written before any answer, with
the tree field hidden and the words NEXT / TREE and node ids redacted. A second, non-blind Opus pass graded the ops.
Tree state is replayed call by call from the attempt's logs (results charged, deadline events from `events.jsonl`,
screen readings), so from the first stuck flag on, the tree is counterfactual: the live model never saw it.
Harness: `scratchpad/treeeval/` (build_tree.py, run3.py, judge3.py, table3.py, seq_replay.py, rubric.json).

**Replay fix (harness only).** progeval imported each MEMORY landmark id once, so a pool verified later (S2 `L2`)
stayed unverified. NEXT reads every landmark, so it did not care. The tree reads only verified ones and kept
`lava_found` open beside a recorded pool. The harness now promotes a landmark in place, as `sync_coords` does live.

**Tuning (from the first TREE round's failures).**
1. *How lines under a split.* A procedure step showed only its own generic line ("look_at the block in the frame...").
   That dropped the milestone's situational tactic ("stone is under you, dig here"; the failing-skill alternatives).
   At F22 and F27 the model went looking for exposed stone: 0/8. Now the route's tactic, else the milestone's, comes
   first (up to 2 lines), then the step. `how` gets 3 lines before trimming.
2. *Route-scoped splits.* `Route.splits` (optional, linted against the milestone's splits) narrows the procedures under
   a route. `lava_found.surface_lava` has none and `cave_lava` has `hand_staircase`. Before this, code split the surface
   route into a hand staircase beside a pool in view in 4 of the 6 S2 runs. The model's `split` op obeys the same list.
3. *Notes are cut, not rejected.* A note over 120 chars is cut at a word boundary and accepted ("cut to 120 chars").
   6 of the 9 rejected ops in the first round were long notes.
4. *Relative ids.* `.s.open_table` resolves under the active milestone, as the block prints it (2 rejections).
5. *`order` unblocks.* Ordering a ready sibling that code blocked returns it to pending. At F94 the model asked for
   the stone pickaxe back and was refused, because code had blocked it and moved on to the furnace.
6. TREE OPS wording: ids as printed, notes cut at 120, and order unblocks. It stays under 300 estimated tokens (299).

**Result (2 samples per arm and point, 168 + 56 calls, 0 errors after a harness fix for the per-attempt call cap):**

| | OFF | NEXT | TREE before | TREE tuned |
|---|---|---|---|---|
| right milestone, 20 points | 35/40 | 40/40 | 40/40 | 40/40 |
| tactic, 20 points | 40/80 (50%) | 65/80 (81%) | 53/80 (66%) | 66/80 (82%) |
| tactic, 8 hard points | 17/32 (53%) | 22/32 (69%) | 23/32 (72%) | 22/32 (69%) |
| repeats a failing action, 28 points | 16/56 | 6/56 | 6/56 | 8/56 |
| wanders, 28 points | 8/56 | 3/56 | 3/56 | 0/56 |
| op validity | | | 15/24 (62%) | 26/26 (100%) |
| ops judged sensible | | | 28/40 (70%) | 34/40 (85%), no 0 |
| mean input tokens per call | 11904 | 11339 | 12781 | 12194 |

OFF and NEXT come from the same answers in both rounds. Only TREE was asked again, and every point was graded again
blind.

Gate (section 10):
- TREE does not score below NEXT: 82% against 81% on the 20 points, and 69% against 69% on the hard ones. This passes,
  but it is a tie, not a gain.
- Op validity: 100%.
- Longest same-reason streak on one node, across all 23 night attempts (counterfactual sequence replay): 4. Live it was
  also 4, measured by reason class; the craft loops alternated reasons.

The tree is not better advice than NEXT at a single decision point. Its claimed advantages are structure across
decisions: tries per node, route choice, capped repeats and code steering. A single-point replay cannot show those.
The live A/B can.
