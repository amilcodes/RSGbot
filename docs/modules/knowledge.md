# M01 knowledge: implementation notes

Owner paths: `rsg/knowledge/`, `data/facts/`, `data/cards/`, `data/lessons/`, `tests/knowledge/`.
Tests: `.venv/bin/pytest tests/knowledge -q` (129 passed, 1 `untested_integration` skipped unless
`RSG__PATHS__CLIENT_JAR_PATH` is set; it passes against the Loom-cached 1.16.1 jar).

## Public API (what other modules use)

| Name | Where | Used by |
|---|---|---|
| `load_fact_base(settings) -> FactBase` | `rsg.knowledge.facts` | everyone (runner wires one instance) |
| `fact_snippet(facts, id)`, `lint_knowledge(settings)`, `python -m rsg.knowledge lint\|show` | `rsg.knowledge.facts` | strategist, CI |
| `GoalGraph(facts)`, `.plan(targets, have) -> Plan`, `.missing_for_exit_gate(phase_spec, inventory, worn=, following_eyes=)`, `.plan_for_exit_gate(...)`, `.tag_members("tag:beds")`, `.describe_item(...)`, `.prerequisites(...)` | `rsg.knowledge.goal_graph` | supervisor (exit gates), `overworld.craft_kit`, strategist |
| `missing_for_exit_gate(phase_spec, inventory_snapshot, *, graph=None, ...)`, `exit_gate_check(...) -> ExitGateCheck(missing, food_points, food_points_min, items_satisfied, conditions_pending, satisfied, food_ok)`, `plan(...)` | module-level forms | supervisor |
| `PLAN_TOOL` + `call_plan_tool(graph, args, *, inventory=None)`; result carries `inventory_source` (`ledger` / `have_argument` / `unknown_planned_as_empty`) | `rsg.knowledge.goal_graph` | strategist tools (next to the M02 calculators) |
| `FoodTable.from_facts(facts)`, `.classify(item)` (`safe`/`reserved`/`risky`), `.choose_to_eat(..., allow_risky=, allow_reserved=)`, `food_points(inventory, table)`, `food_budget_gap`, `should_eat(hunger, health, facts)` | `rsg.knowledge.foods` | supervisor (gate, INV-E), `survival.eat`, `reflex.retreat_and_eat` (`allow_reserved=True`) |
| `load_cards(dir, facts=) -> CardDeck`; `.card(phase)`, `.render(phase)`, `.allowed_skills(phase)`, `.routes(phase)`, `.route_skills(route_id)`, `.unknown_skills(registry_names)` | `rsg.knowledge.cards` | option generator (M11), supervisor route mapping (M16), strategist |
| `KnowledgeRetriever(cards, facts, lesson_store).retrieve(phase, dimension=, skill=, run_index=, fact_ids=) -> Retrieval`; `Retrieval.sections()` gives `{PHASE_CARD, LESSONS}` text | `rsg.knowledge.retrieval` | strategist `ContextAssembler` (M18) |
| `KnowledgeBase.load(settings, ruleset=)` | `rsg.knowledge` | runner |
| `python -m rsg.knowledge.importers jar\|mcmeta\|minecraft_data [--accept-mismatches] [--trust-version]`; `run(..., accept_mismatches=False)` raises `ImportMismatch` (nothing written); exit codes 0 written, 2 not configured, 3 core-fact mismatch, 4 wrong version | offline only | reviewer |
| `ReviewSession(root, ruleset, repo_root=)`, `.confirm(id, evidence_ref, *, run_index, run_id=None, single_loss=None)` (episode mandatory), `.promote(id, target, scripted_test_ref=)`, `confirming_episodes(lesson)`, `check_scripted_test(ref)`; `python -m rsg.knowledge.promote list\|report\|show\|confirm --run-index N\|promote\|expire\|close-run\|expire-stale` | offline only | `rsg lessons ...` (runner spawns a REVIEWER process and calls `rsg.knowledge.promote.main`) |

`missing_for_exit_gate` returns the unsatisfied gate items with `min` set to the **remaining
shortfall**. An unknown inventory (`None` or a snapshot with `known=False`) returns every item at its
full requirement. A `worn` requirement counts only items listed in `worn=` (`None` = unknown =
missing).

`exit_gate_check` never passes a gate on missing evidence: `items_satisfied` covers the item and
food parts (`None` when the inventory is unknown); `conditions_pending` lists the gate's predicate
conditions, which only the supervisor evaluates; `satisfied` is `False` when an item or the food
budget is short, `None` when the inventory is unknown **or** any condition is pending, and `True`
only for a condition-free gate whose items and food are verified (today: overworld_kit, pearls,
fortress). The field name `satisfied` was kept for API stability; its meaning narrowed.

`plan_for_exit_gate` commits held units to the gate item they count toward before planning: they
are not consumed as ingredients or counted toward another target, but stay usable as tools (60 held
cobblestone for the 64 gate plans 4 more; 10/14 pearls plans 4). A `worn` item held but not worn
plans nothing (equipping is an action).

`call_plan_tool` plans from an explicit `have` argument (a hypothetical, reported as
`have_argument`), else from the verified `inventory=` the strategist module passes (`ledger`), else
from an empty inventory reported as `unknown_planned_as_empty`. The tool schema says so.

## Data provenance

| File | Contents | How it was produced |
|---|---|---|
| `data/facts/recipes.yaml` (97), `tags.yaml` (54), `loot_summary.yaml` (24) | Route recipe closure (derived counts, grid/station, recipe-book unlock trigger), all item tags (resolved), closed-form loot summaries | `python -m rsg.knowledge.importers jar --source <jar>` run once against the locally cached **vanilla 1.16.1 data pack** (Fabric Loom's merged 1.16.1 jar in `~/.gradle`, `version.json` id 1.16.1; its sha256 is in each file's `generated_by`). Cross-checks against core facts were clean (pearls per barter, blaze/enderman drop chances, kit iron = 8). Re-run with the user's own client jar or an mcmeta checkout to regenerate; output is sorted and stable. Only derived numbers are stored (docs/LICENSING.md). |
| `data/facts/foods.yaml` (17) | `food.item.*` hunger + saturation | **Seed** transcribed from `research_notes/.../survival_mechanics_and_safety_rules.md` section 3 (cites the Food page), status `cited`; only items whose hunger and saturation are both cited. `importers.minecraft_data` regenerates the same ids from minecraft-data and reports every value that differs from the seed. |
| `data/facts/food_effects.yaml` (7) | Harmful effects: rotten flesh, raw chicken (cited); spider eye, poisonous potato, pufferfish, suspicious stew, chorus fruit (`never_eat`) | Rotten flesh and raw chicken from the research notes (cited). The other five are not in the notes; Food-page values, status `untested` with the wiki URL. They exist because minecraft-data lists every food. |
| `data/facts/food_safety.yaml` (2) | `food.safe_items` (14 reviewed safe foods), `food.reserved_items` (golden apple, enchanted golden apple) | Curated from the research notes (Food page; golden apple as an emergency heal, survival notes section 2). Foods fail closed: anything not listed safe is risky. |
| `data/facts/player.yaml` (2) | `player.max_health` = 20, `player.max_hunger` = 20 | Research notes (Damage / Food pages), cited. Replace the two former HUD literals in `foods.py`. |
| `data/facts/acquisition.yaml` (25) | `acquire.*` gather rules (tool prerequisites, yields, chance facts) and `fuel.*` | Research notes with the page each cites; details the notes do not state are `untested` with a note (coal-ore tool tier, wool per sheep, feathers, nether gold ore yield, gold-block tool). `fuel.wood_items_smelted` is untested with conservative value 1. |
| `items.yaml`, `blocks.yaml`, `entities.yaml` | minecraft-data items / blocks / entity sizes | **Not shipped**: written by `importers.minecraft_data` once `paths.mc_data_dir` is set (no checkout is available offline). Nothing in this module requires them. |

## Design decisions and deviations

* **Cards carry routes and fact ids in a wrapper.** `PhaseCard` is `extra="forbid"` with no route
  field, so each `data/cards/<phase>.yaml` is a `CardFile` (`card:` = the core PhaseCard, plus
  `routes:`, `fact_ids:`, `sources:`). The rendered module (card + ROUTES + SKILLS) is what the
  strategist reads and is itself held to `PHASE_CARD_MAX_TOKENS` (largest: overworld_kit, ~735).
* **Card skill names** are taken only from docs/MODULES.md M12-M15. The structureless route maps to
  `overworld.craft_kit` + `overworld.staircase_down`; M13 may add finer gathering skills to the card.
  `CardDeck.unknown_skills(registry.names())` lets the runner fail fast on any name no module
  registers. Extra route ids (`overworld.structure_start`, `portal.surface_lava`, `nether.search`,
  `fortress.bunker`, `exit.triangulate`, `exit.follow_eye`, `stronghold.search`,
  `stronghold.portal_room`, `end.walk_in`, `dragon.crystals`, `dragon.perched`) give the option
  generator a phase default; the six required route ids all map to allowed skills.
* **Card lint is stricter than the spec:** `deadline_ids` must *equal* the phase's deadlines, every
  skill-kind fallback must be allowed, every route-switch / ROUTE_MINUTES route must be mapped, and
  sword / pearl-travel / cycle skills are refused by name.
* **Planner policy** (names, not numbers): inventory-satisfiable recipes first; then
  `PREFER_GATHER` primary rules (wool from sheep, coal from ore, gold nuggets from nether gold ore);
  then `DEFAULT_RECIPE_PREFERENCES` (ingots by smelting, gold from nuggets). Variant gather rules
  (`acquire.<item>.<variant>`, e.g. cooked meat from a burning animal) are used only for items
  with no recipe, so cooked food plans as kill raw + smelt. Tag ingredients mix members and default
  to oak / cobblestone / coal. Tools and stations are held, not consumed. Furnace fuel uses held
  coal, then held planks, then held logs (`#minecraft:logs_that_burn`), else gathers coal; fuel is
  never produced by smelting or from an item on the production stack, so charcoal is never fuelled
  by charcoal. Rates come from the `fuel.*` facts (wood at its conservative value while untested).
  `Plan.leftovers` counts surplus *produced* units still unused (held stock is used first). Plans
  are deterministic and topologically ordered.
* **Expected source counts** (`PlanStep.sources_expected`) come from yield ranges and chance facts
  (flint 10 gravel per flint, rods 2 kills per rod, ~9 nether gold ore for boots). Barter and loot
  are left `None`: ingot targets belong to `rsg.calculators.barter`.
* **Food safety fails closed.** A food counts toward the budget and is eaten routinely only when it
  is in `food.safe_items` and has no `food.effect.*`. Everything else is risky: harmful effects and
  foods the minecraft-data import adds that no reviewer classified (the importer lists them as a
  warning). Risky foods are excluded from `food_points` unless `include_risky=True` and are eaten
  only with `allow_risky` and nothing safe held; `never_eat` effects (chorus fruit) are refused even
  then. Reserved foods (golden apples) are never counted and are chosen only with
  `allow_reserved=True`, where they are chosen first (emergency heal, edible at full hunger).
* **Default settings** everywhere (`load_fact_base()`, `cards_dir()`, `GoalGraph.default()`,
  `FoodTable.default()`, `KnowledgeBase.load()`, `lint_knowledge()`) use `Settings.load()`
  (rsg.yaml, `RSG_CONFIG`, `RSG__` env), so the defaults include the configured validation
  overlays and agree with the supervisor's FactBase.
* **Fact snippets in the context** go under `ContextSection.PHASE_CARD` (after the card), since the
  core context order has no FACTS section; lessons go under `LESSONS`. Retrieval never exceeds
  `MAX_MODULES_LOADED` = 3 modules and defaults to half the strategist budget (2,500 tokens).
* **Lesson review hardening** beyond the core model:
  * every confirmation names its episode (`run_index`, mandatory in the API and the CLI). It must
    differ from the lesson's creating episode (the single loss itself) and from every episode that
    already confirmed it. The episode is recorded as an `episode:<run_index>:<evidence>` evidence ref,
    since the core Lesson has no episode list. A `runs/<run_id>/` path in the evidence (or `--run-id`)
    must not name the creating run or an already-confirming run, so interleaving cannot reuse an
    episode;
  * promotion needs two *distinct* recorded episodes (`confirming_episodes`), or a scripted test
    that exists: `tests/<path>.py[::node]`, the file under the repo root and every node defined in it
    (a static check; CI shows whether it passes). A `tests/` target is checked the same way;
  * a `risk.<field>` target must be a RiskPolicy field, and the lesson must be a `risk_setting`
    lesson for that same field;
  * a lesson matching a rejected claim can be neither confirmed nor promoted (and is dropped from
    retrieval); `close-run` expires a finished run's unconfirmed candidates; `expire-stale` lapses
    single-loss lessons that were not renewed. Confirmations recorded before episode tagging are
    not counted toward promotion (fail closed).
* **Importers are all-or-nothing.** All output files are staged and linted in memory, cross-checked
  against core facts, then committed together (temp files first, then renames). A core-fact mismatch
  (pearls per barter, drop chances, kit iron, enderman / wither-skeleton height, cobblestone blast
  resistance) raises `ImportMismatch` with nothing written unless `accept_mismatches=True`
  (`--accept-mismatches`); seed-vs-import food differences are warnings. mcmeta fails closed on a
  checkout without `version.json` unless `--trust-version`, and a trusted checkout must still match
  the 1.16.1 fingerprint (barter table total weight = `barter.total_weight`, no `piglin_brute` table).
* **Card content after review:** pearls keeps 3+ barter string for the dragon bow and states the
  piglin rule exactly (opening a chest angers piglins that see it; breaking a chest or gold block
  angers all within 16 blocks even unseen); exit_locate plans and crafts a bow + 32 arrows (or 32
  snowballs) via `knowledge_plan` / `overworld.craft_kit` before the dig; nether_search makes the
  Shift+F3 pie chart the primary fortress finder (the tie-breaker qualifier stays on the stronghold
  card only) and avoids basalt deltas; fortress holds the raised shield when no potion is active.
  The pearls card was tightened to stay within the strategist's pessimistic token-counter test
  (`tests/strategist/test_context.py::test_exact_token_counter_tightens_the_budget`), which has
  little headroom; lengthening the pearls card will break that test.

## Untested until enabled

* `importers.jar` against the **user's own** client jar (tested on synthetic jars and once on the
  Loom-cached 1.16.1 jar; `test_real_jar_import_cross_checks_clean` runs when
  `RSG__PATHS__CLIENT_JAR_PATH` is set).
* `importers.mcmeta` against a real misode mcmeta `1.16.1-data` checkout (synthetic checkout only).
* `importers.minecraft_data` against a real PrismarineJS checkout (synthetic checkout only; the field
  names `foodPoints`, `saturation`, `stackSize`, `hardness`, `resistance`, `harvestTools`, `width`,
  `height` and `dataPaths.json` follow the minecraft-data schema but were not run against it here).
* Card skill names resolve only once M12-M15 register their skills.

## Core change requests

1. **`LessonStore.reject(lesson_id, reason)`** (rsg/core/knowledge.py). `LessonStatus.REJECTED`
   exists but the store has no way to set it, so the reviewer can only `expire` a wrong lesson.
   Proposed:
   ```python
   def reject(self, lesson_id: str, reason: str) -> Lesson:
       self._need(Channel.LESSON_PROMOTE)
       l = self.get(lesson_id)
       new = Lesson.model_validate({**l.model_dump(), "status": LessonStatus.REJECTED,
                                    "reviewed_by": "offline_reviewer",
                                    "evidence_refs": (*l.evidence_refs, f"rejected: {reason}")})
       self._save(new)
       return new
   ```
2. **`LessonStore.confirm` keeps the previous `last_renewed_run_index` when `run_index` is None**
   (today it overwrites it with None, which silently disables the single-loss expiry):
   `"last_renewed_run_index": run_index if run_index is not None else l.last_renewed_run_index`.
   (`ReviewSession.confirm` now always passes a run index, so this only matters for other callers.)
3. **`LessonStore.promote` should clear `expires_at_run_end`** when promoting a candidate with a
   scripted test (`"expires_at_run_end": False`), for consistency with `confirm`.
4. **`JarAssetSource.data_pack_names(prefix)`** (rsg/core/assets.py): a public listing of jar members
   under `data/minecraft/<prefix>`, so importers need not open the zip a second time
   (`importers.jar` currently validates through JarAssetSource and then reads with its own ZipFile).
5. **A ranged-kit item in an exit gate** (rsg/core/data/phases.yaml). The safe report's dragon
   stage needs a bow and at least 32 arrows, or at least 32 snowballs, and calls it the least
   specified dependency; no phase gate requires it, so a run can reach the End without a ranged
   option. The cards now plan it (pearls keeps string; exit_locate crafts bow + arrows), but the
   gate is what enforces it. Proposed, on the `exit_locate` (or `stronghold`) exit gate:
   ```yaml
   items:
     - {item: "minecraft:bow", min: 1}
     - {item: "minecraft:arrow", min: 32, any_of: ["minecraft:snowball"]}
   ```
   (with the bow line waived when 32 snowballs are held, which needs either an `ExitGateItem`
   `unless_any_of` field or two alternative item groups; `missing_for_exit_gate` resolves `any_of`
   already).
6. **Optional: an episode list on `Lesson`** (`confirming_run_indices: tuple[int, ...]`) so the
   reviewer need not encode episodes as `episode:<n>:` evidence refs.
7. Optional: a `ContextSection.FACTS` between `PHASE_CARD` and `LESSONS` would let the strategist keep
   fact snippets separate from the card; until then `Retrieval.sections()` appends them to the card.
