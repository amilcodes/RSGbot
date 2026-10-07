The suite is not fully green yet. It went from 38 deterministic failures to 7, and 3 more tests are flaky. The final full run gave **5470 passed, 10 failed**, 97 skipped, 13 xfailed and 2 xpassed, over all 30 test directories. Nothing was committed and the game was sent nothing.

**Before (baseline this morning, every directory, nothing skipped):** 38 failures in these groups:
- 21 portal simulation tests (the 07:45 review counted 19)
- 5 tests that check fact values
- 3 dependency-rule tests: the core one, the practice one, and a training one nobody had run
- 3 End scenario tests
- 6 Nether tests (5 scenarios, plus a gold-boots test)
- 1 survival threat test with delayed perception

**After:** 10 failures.
- **7 deterministic scenario tests still fail**, and all 7 also fail on the 10-06 20:51 snapshot:
  - End: `test_end_crystals[3]`, `test_end_crystals[8]`, `test_perched_dragon[3]`
  - Nether: `test_booth_barter_site[2]`, `test_spawner_bunker_site[1]`, `test_spawner_bunker_site[5]`, `test_warped_forest_hunt_is_safe[1]`
- **3 flaky tests:** the three `tests/integration/test_sim_campaign.py` tests share one 10-seed campaign, so they pass or fail together. Measured today: 2 failed runs out of 6. Both failures were while other heavy tests ran at the same time; 3 runs on their own all passed.
- Each remaining failure has its traced cause and a way out in `docs/DEBT.md` (entry "10:35 [suite]").

**Fixes:**
1. **Portal tests (21).** The 10-06 evening movement changes are not the cause: the 20:51 snapshot fails the same way and the 10-04 commit passes. The real cause is in the portal skill. It stepped off its 2-block scaffold pillar with a 0.4-block arrival tolerance. The old walking code overshot the target, so the player dropped anyway. The new walking code (10-06 afternoon) stops on the target, which left the player standing on the pillar's edge, one level too high for every later dig.
   - I added one shared tolerance, `column_fit_tol` in `rsg/motor/geometry.py` (0.15 blocks: the whole player stays inside the target column). The step-off also now checks the player actually dropped.
   - The End pillar descent into its water column had the same bug and uses the same fix.
   - New test: `tests/skills_overworld/test_portal_step_off.py`.
2. **Fact files from 10-06.** I decided they are validated facts and kept them in `data/validation_results/`, which is where the design puts them; the reasoning is logged in `docs/DECISIONS.md` (entry "10:05 [suite]").
   - They came through the normal validation path, from runs on a verified 1.16.1 world. The validation lint reports 0 problems.
   - Every live run overnight already used them, so moving them out would have changed live behaviour.
   - The V02 shield result that looked suspicious is consistent with how 1.16.1 handles bed and crystal explosions.
   - Five tests had assumed the folder would stay empty. They now check the rule that matters: every row is clean, pinned to 1.16.1, and backed by a real run record. The validation docs and the folder's README are updated to match.
3. **Dependency-rule violations.**
   - The camera model moved to `rsg/calculators/camera.py`; the perception module re-exports it, so no caller changed.
   - The search benchmark moved to `rsg/commander/search_bench.py`.
   - The practice side of the hazard-detector collector moved to `rsg/practice/hazard_collect.py`. Its run command is now `python -m rsg.practice.hazard_collect run`, and the queued detector marker is updated.
   - A third violation the full run found: the live harness (`rsg/live/arena.py`, `rsg/live/bench.py`) created the tick-freeze permission token itself. Only training mode is allowed to do that, so they now get it through a new `grant_tick_control` helper. Behaviour is unchanged.
4. **Anything else.**
   - **Movement bug.** With delayed perception, each snapshot's timestamp is a few ticks old. The walk compared it with the live clock, so it never waited and the paused simulation never advanced: 3000 loop cycles in 3 ticks. The walk now waits on the live clock. The magma cube test went from 0/10 to 10/10, and a new test in `tests/motor/test_move.py` covers it.
   - **Simulator bug.** Crafting replaced the inventory list that an open crafting-table screen was reading, so the screen showed the old inventory and the craft fell back to the wrong recipe. The list is now updated in place, which fixes the gold-boots test; new test in `tests/body_sim/test_inventory_crafting.py`.
   - **Fact drift.** The iron-axe cooldown changed in the core facts on 10-06 (1.11 s). The Nether table now matches it, and the test expects 23 ticks.

Every fix has a test that fails without it and passes with it.

**Things to know:**
- The test "hang" is not a hang. `tests/skills_nether` takes 26 to 50 minutes because ten expected-failure bunker tests take 4 to 5 minutes each, so a 30-minute timeout reads as a hang.
- Other tracks edited `rsg/live/{director,video,__main__}.py`, `DECISIONS.md` and `DEBT.md` while I worked. I didn't touch their changes.
- The overlay decision means these values are in use: fire resistance blocks blaze fireballs, the portal room is never within 2 of the stronghold target (was 5), and the safe golem pillar height is 3.

Run logs are in `.../scratchpad/suite/` (`before/`, `final/`, `final_lane1.txt`, `final_lane2.txt`, `campaign_repeats.txt`). Bisect copies are `scratchpad/bisect` (code before my fixes), `scratchpad/bisect_prev` (10-06 20:51) and `scratchpad/bisect_head` (10-04 commit).

Files changed (paths relative to `rsg-agent/`):
- `rsg/motor/geometry.py`, `rsg/motor/primitives/move.py`
- `rsg/skills/portal/skills.py`, `rsg/skills/endgame/crystals.py`
- `rsg/bodies/sim/inventory.py`
- `rsg/calculators/camera.py` (new), `rsg/calculators/eye_subpixel.py`, `rsg/calculators/precise_eye.py`, `rsg/perception/detector/camera.py`
- `rsg/commander/search_bench.py` (moved from `rsg/worldmodel/`), `rsg/worldmodel/search_policy.py`
- `rsg/practice/hazard_collect.py` (new), `rsg/practice/training.py`, `rsg/training/hazard_collect.py`
- `rsg/live/arena.py`, `rsg/live/bench.py`
- `rsg/skills/nether/data/nether_facts.yaml`
- `docs/DECISIONS.md` (entry "10:05 [suite]"), `docs/DEBT.md` (entry "10:35 [suite]"), `docs/modules/validation.md`, `data/validation_results/README.md`
- Tests: `tests/skills_overworld/test_portal_step_off.py` (new), `tests/practice/test_hazard_collect_backend.py` (new), `tests/motor/test_move.py`, `tests/body_sim/test_inventory_crafting.py`, `tests/knowledge/test_facts.py`, `tests/knowledge/test_retrieval.py`, `tests/skills_endgame/test_facts_config.py`, `tests/skills_nether/test_facts_config.py`, `tests/validation/test_results_overlays.py`, `tests/worldmodel/test_search_policy.py`, `tests/live/test_bench.py`

---

P0-1 is fixed. One unreadable inventory or hotbar slot no longer blocks crafting or smelting, and the worn-pickaxe failure from F2 now reads correctly on F2's own frames. Nothing was committed and no game input was sent.

**Why F2's pickaxe read as unknown.** It was about two uses from breaking. At that point the game draws the durability bar as a black strip with no coloured part left, and the reader ignored a black-only strip, so the icon match failed. On F2's saved half-size frames the old reader got 0/7 after IGT 725 s and the fixed one gets 7/7.

**Crafting fix (`rsg/motor/primitives/gui.py`)**
- An unreadable slot is re-read a few times. If it still can't be read, it is set aside, named in the result (e.g. `hotbar[7]`) and not counted.
- The craft goes ahead only when the readable slots certainly hold the recipe's inputs. Otherwise it fails `motor.screen_unreadable` and names the slot and the missing input.
- The result is counted only over slots readable both before and after, so an item already in the set-aside slot can never count as newly made.
- Smelting and taking from the furnace follow the same rule.
- Not changed: chest transfers and the full inventory read still fail on any unreadable slot (now naming it). Both are filed in `docs/DEBT.md`.

**Icon recognition fixes (`slots.py`, `counts.py`, `icons.py` in `rsg/perception/hud/`)**
- **Worn tools:** the black-only bar is now masked out, but only for items that can take damage.
- **Single dark items in the hotbar:** one coal, nether brick or dark oak log used to read as an empty slot at 0.86 confidence. A full match now decides. Over dark scenes they stay below the world model's 0.6 confidence floor, so they are treated as unknown, never empty.
- **Feather, string and prismarine at count 1:** they used to read unknown because white icon pixels looked like a damaged count digit. They now pass when the matched icon accounts for exactly those pixels.
- **Vocabulary:** 94 early-game items added: stones, flowers, seeds, foods, mob drops, ore drops, buckets, wool, chest loot and barter items. 222 of 225 items now get a template from the jar; bed, chest and shield can't, because the game draws them as 3D entity models.

**Icon test bench (`rsg/perception/hud/icon_bench.py`)**

Run it with `python -m rsg.perception.hud.icon_bench --frames <live dir>`. The 30 labelled real frames are listed in `data/perception/icon_bench_labels.json`; the frames themselves are not in the repo. A read is "wrong" when it names the wrong item or count, and "empty" when an item reads as an empty slot.

| | Correct | Wrong | Empty | Remaining failures |
|---|---|---|---|---|
| Real game frames | 236/251 | 0 | 0 | bed 0/8 and chest 0/4 (no template); 3 empty hotbar slots over dark scenes left below the confidence floor on purpose |
| Synthetic renders from the jar | 17,483/18,144 (96.4%) | 0 | 0 | all of them read as unknown, none as a wrong item |

- **Per item, real frames:** 22 items read 100%. The wooden pickaxe is 20/20, up from 12/20 before the fix.
- **Per item, synthetic:** every tool reads 100% at every durability.
- **Before the hotbar fixes, synthetic:** 114 items read as empty; coal was 71%, string 67%, feather 83%.
- **Synthetic leftovers (all unknown, never wrong):**
  - dark items in the hotbar over dark scenes;
  - black wool in the hotbar (21%), which can't be told apart from a dark world;
  - 7 block items under a leftover hover highlight at GUI scale 2.

**Tests**
- `tests/motor/test_unreadable_slots.py`: 6 crafting and smelting tests, using a new simulator option `unreadable_items`.
- `tests/perception_hud_gui/test_icon_coverage.py`: 15 offline tests, plus 2 opt-in bench tests that need the jar and `RSG_ICON_BENCH_FRAMES`.
- Each new test fails when its fix is removed.
- Full suite on 29 of 30 test directories, with the jar: 5,487 passed and 3 failed: `test_end_crystals[3]`, `test_end_crystals[8]` and `test_perched_dragon[3]`, all already listed as failing in DEBT.md at 10:35.
- `tests/skills_nether`: the 111 non-scenario tests and the gold, barter and boots scenarios pass, except `test_booth_barter_site[2]`, also already listed. I didn't run the rest of the nether scenario sweep, which takes 26–50 minutes.

**Docs:** `docs/DECISIONS.md` has a new "11:40 [slots]" entry. In `docs/DEBT.md` I marked P0-1 fixed and added an "11:40 [slots]" entry for what's left: bed, chest and shield templates, chest transfers, partial inventory reads, the small real-frame set, and an extra ~30 ms per HUD read on noisy synthetic scenes (no change on the other test scenes).

Files changed:
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/rsg/motor/primitives/gui.py
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/rsg/perception/hud/slots.py
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/rsg/perception/hud/counts.py
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/rsg/perception/hud/icons.py
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/rsg/perception/hud/icon_bench.py (new)
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/data/perception/icon_bench_labels.json (new)
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/rsg/bodies/sim/world.py
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/rsg/bodies/sim/perception.py
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/tests/motor/test_unreadable_slots.py (new)
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/tests/perception_hud_gui/test_icon_coverage.py (new)
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/docs/DECISIONS.md
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/docs/DEBT.md

Bench outputs: /private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/iconbench/bench4.txt and bench4.json