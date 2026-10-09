# Early-game study: offline evaluation (2026-10-08 [study-early])

Branch `study/early-game` at `6e8801c` (the R1-R6 and F1 build, the Review A fixes, and one gate fix below).
Simulator and offline tests only. No game input, oracle, mod port or model call was used.
Design: [STUDY_EARLY_GAME.md](STUDY_EARLY_GAME.md) section 14.

The harness scripts, raw rows and logs are in `../live/checks/study_early/eval/`:

| File | What it holds |
| --- | --- |
| `ab_skill.py` | Skill-level A/B |
| `ab_stack.py`, `run_stack.sh` | Stack-level A/B |
| `analyze.py`, `summary_stack.py` | The tables in this document |
| `skill_rows.jsonl`, `stack_rows.jsonl` | One row per trial |
| `runs/<stack>-<control>-<arm>-<seed>/commander.jsonl` | Each stack run's decision log |
| `f1_runs.log` | The F1 fixture runs |
| `gate/` | The regression gate |

## Verdict summary

| Item | Flag | Verdict | One-line reason |
| --- | --- | --- | --- |
| R1 coded receipts | `coded_results` | **needs work** | Renders on every exit and never crashed, but some numbers the model reads are wrong. craft_kit and the stone staircase report "broke 0 target; routes 0" after gaining 6-8 items. A craft that made the item reads `[TIMEOUT] failed`. The sim cannot measure what a model does with receipts. |
| R2 resumable skills | `resumable_skills` | **needs work (do not put in the live A/B yet)** | Its only real exercise is advisory control's 20 s time slices, and there it costs time. Direct v2 @ advisory with everything on is +31.5 s (median, paired) to the stone pickaxe, slower on 8 of 9 seeds. Resumed stone slices walk back up to targets recorded before the staircase descent, and 7 of 23 resumed stone slices broke nothing. |
| R3 progress stop | `progress_stop` | **adopt for the live A/B** | Direct v2 @ guarded goes from 6/10 to 9/10 S1 successes with R3 alone, and no run hits the 900 s cap (3 did with flags off). It is never slower on the stone pickaxe on a paired seed. It has no effect in advisory control, because `advisory.slice_s` (20 s) still cuts the gather. |
| R4 collect loop | `collect_loop` | **adopt for the live A/B** | Leaf-blocked tree fixture: 19/20 passed vs 1/20. Fresh spawn: first log −8.4 s mean (19-42 s faster on 5-6 of 17 seeds, at most 4.5 s slower on 4). No change in success rate. |
| R5 pending drops | `pending_drops` | **adopt for the live A/B, bundled with R4; value unmeasured** | No harm seen. Its failure branches (`DROP_UNCONFIRMED`, `DROP_ABANDONED`) never fired in any run. The sim's drops are entities with scatter and a pickup delay, not vanilla physics, and its HUD is not pixels. Only live can judge it. |
| R6 layered stuck | `layered_stuck` | **adopt for the live A/B as report-only** | No false reports in 36 runs with all flags on at seeds that have trees. It fired only on the treeless seed, beside the old detectors. It never acts, and its value (fewer wasted decisions) needs a model. DEBT 19:18 still stands: a fifth detector beside the four it should replace. |
| F1 incident fixtures | `incident_capture` | **keep (tooling)** | The gate found one flags-off regression in the director, now fixed (`6e8801c`). The fixtures' verdicts below behave as designed. |

**Recommended live arm:** R3 + R4 + R5, with R6 report-only. Add R1 after the two wrong-number cases are fixed. Leave R2 off until a resumed attempt re-scans after it has moved, or advisory's slice is raised for count skills. Do not run all flags on as one bundle in advisory control. In the sim it is slower there than all flags off.

## 1. What was run

* **Arms.**
  * `off` is every study flag off.
  * `on` is R1-R6 on: `coded_results`, `resumable_skills`, `progress_stop`, `collect_loop`, `pending_drops` and `layered_stuck`. The skill-level runs also install the extras the Commander wiring would: the receipt sink, the progress settings and the request store.
  * `r3` is `progress_stop` alone, an ablation run only for Direct v2 @ guarded.
  * `incident_capture` stays off; it is director tooling.
* **Seeds.** `fresh_spawn` seeds 0-19 at skill level and 0-9 at stack level, the same for every arm.
  * Seeds 9, 11 and 12 have no tree the gather can reach, in either arm.
  * Success counts include them; the timing tables are over the tree seeds.
* **Skill level** (`ab_skill.py`).
  * **S1:** `overworld.craft_kit {stone_pickaxe 1, stone_axe 1, gather}`, the S1 segment's skill.
  * **Chop smoke:** `overworld.gather {oak_log 1}` with a 2400-tick budget, the objective and budget of `smoke.chop_tree`.
  * Both run on SimBody with `inventory_mode="observed"`.
* **Stack level** (`ab_stack.py`).
  * The full upper stack runs through `run_sim_commander` with real skills (no sim drivers), for:
    * the Commander, with programs;
    * Direct v2, with one session.
  * Each runs in **guarded** and **advisory** control.
  * The model is replaced by the same scripted S1 policy in both arms:
    1. logs, enough for the next craft;
    2. craft the wooden pickaxe;
    3. cobblestone to 6;
    4. craft the stone pickaxe and axe.
  * The policy re-asks whatever is still owed. After a gather is cut, it asks again with `budget_s=120`, as the prompts teach.
  * It reads the inventory from sim truth, a perfect INVENTORY read. It does not read receipts or advisories.
  * Budgets are the ones the prompts teach:
    * Commander: gather `budget_s` 60, craft 120.
    * Direct v2: the parser default, which is 20 s with the flags off and the op maximum of 300 s with R3.
  * A run ends when both stone tools are held, or at 900 s IGT (the S1 budget of 600 s plus slack).
* **Times** are game time from the world's tick counter (judge-only), measured to the first log, crafting table, wooden pickaxe and stone pickaxe.
* **F1 fixtures.** The four seed fixtures ran 20 times per arm through `python -m rsg.live.incident run-sim`, arms `eval_off` and `eval_r1r5`. The verdicts are F1's own.
* A first stack pass with a policy that never re-gathered wood once a table was held was discarded. Its rows are in `eval/superseded/` and are not used.

## 2. Skill level (fresh_spawn, n = 20 seeds per arm)

The milestone columns give the median first time in seconds, with the number of runs that reached it in brackets.

| Task | Arm | Success (truth) | Claimed success | False claims | Crashes | First log | First crafting table | First wooden pickaxe | First stone pickaxe |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| chop | off | 17/20 | 17 | 0 | 0 | 12.8 (17/20) | – | – | – |
| chop | on | 17/20 | 17 | 0 | 0 | 13.0 (17/20) | – | – | – |
| S1 | off | 17/20 | 17 | 0 | 0 | 12.8 (17/20) | 21.5 (17/20) | 22.2 (17/20) | 60.5 (17/20) |
| S1 | on | 17/20 | 17 | 0 | 0 | 13.2 (17/20) | 25.2 (17/20) | 26.5 (17/20) | 62.8 (17/20) |

Paired by seed (on − off, seconds, over the 17 seeds where both arms reached the milestone):

| Task | Milestone | Mean | Median | Range | On faster / slower (by more than 1 s) |
| --- | --- | --- | --- | --- | --- |
| chop | first log | −8.4 | 0.0 | −42.2 to +4.5 | 6 / 4 |
| S1 | first log | −8.4 | 0.0 | −42.2 to +4.2 | 5 / 4 |
| S1 | first crafting table | −12.6 | +0.2 | −146.5 to +12.5 | 7 / 5 |
| S1 | first stone pickaxe | −12.9 | +1.0 | −151.0 to +14.2 | 7 / 7 |

How the gather loops ended (every `gather_item` call, wrapped for measurement only):

| Task | Arm | How the loops ended | Mean loop IGT (s) |
| --- | --- | --- | --- |
| chop | off | oak_log COUNT_MET ×17; SHORT ×3 | 26.9 |
| chop | on | oak_log COUNT_MET ×17; NO_TARGET_IN_VIEW ×3 | 18.4 |
| S1 | off | oak_log COUNT_MET ×17, SHORT ×3; cobblestone COUNT_MET ×17, `overworld.no_tool` ×3 | 31.5 |
| S1 | on | oak_log COUNT_MET ×17, NO_TARGET_IN_VIEW ×3; cobblestone COUNT_MET ×17, `overworld.no_tool` ×3 | 26.1 |

* The failures are the three treeless seeds in both arms: `partial overworld.no_source` (chop) and `failed overworld.kit_incomplete` (S1). Both arms give up after the same 41.3-41.5 s of IGT.
* Receipt codes the model would see:

  | Task | Codes |
  | --- | --- |
  | chop | COUNT_MET ×17, NO_TARGET_IN_VIEW ×3 |
  | S1 | OK ×17, KIT_INCOMPLETE ×3 |

* **R1 wrong numbers.** All 17 S1 receipts read `gained oak_log 3, cobblestone 6-8; broke 0 target; routes 0; drops 0 confirmed`. The kit's inner gathers do not reach its receipt, except for the gain.

## 3. Stack level: the Commander and Direct v2, guarded and advisory (seeds 0-9)

* Success is the S1 exit (both stone tools held) by sim truth.
* The 900 s cap marks runs that never got there.
* "Re-issues" are consecutive asks of the same gather item, counted on the 9 tree seeds.
* "Resumed" counts R2 `resumed` request events.
* The receipt codes are those of `overworld.gather` on the tree seeds. They are logged whenever any study flag is on and shown to the model only with R1.

| Stack @ control | Arm | S1 success | Hit the 900 s cap | Median s to stone pickaxe | Wooden → stone phase (median s) | Gather re-issues | Of which resumed (R2) | Gather receipt codes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Commander @ guarded | off | 9/10 | 0 | 93.0 | 61.5 | 1 | n/a | – |
| Commander @ guarded | on | 9/10 | 0 | 100.2 | 62.2 | 0 | 0 | COUNT_MET 18 |
| Commander @ advisory | off | 9/10 | 0 | 93.0 | 61.5 | 1 | n/a | – |
| Commander @ advisory | on | 9/10 | 0 | 100.2 | 62.2 | 2 | 2 | COUNT_MET 18, GUARD_TRIPPED 1, TIMEOUT 1 |
| Direct v2 @ guarded | off | **6/10** | **3** | 90.0 (6 runs) | 67.6 | 18 | n/a | – |
| Direct v2 @ guarded | r3 | 9/10 | 0 | 92.5 | 61.5 | 0 | n/a | COUNT_MET 18 |
| Direct v2 @ guarded | on | 9/10 | 0 | 94.7 | 62.2 | 0 | 0 | COUNT_MET 18 |
| Direct v2 @ advisory | off | 9/10 | 0 | 106.7 | 66.2 | 22 | n/a | – |
| Direct v2 @ advisory | on | 9/10 | 0 | **123.5** | **97.0** | 27 | 27 | TIMEOUT 27 (time slices), COUNT_MET 14, GUARD_TRIPPED 4 |

Stuck episodes by reason, over all 10 seeds:

| Stack @ control | Arm | Old detectors | R6 reports |
| --- | --- | --- | --- |
| Commander @ guarded | off | coded "no objective progress" 2, `no_progress_global` 1 | – |
| Commander @ guarded | on | `no_progress_global` 2, coded 2 | REPEATED_FAILURE 1, NO_MILESTONE 1 (seed 9) |
| Commander @ advisory | off | none | – |
| Commander @ advisory | on | none | REPEATED_FAILURE 1, NO_MILESTONE 1 (seed 9) |
| Direct v2 @ guarded | off | coded 2, `no_progress_global` 1 | – |
| Direct v2 @ guarded | r3 | `no_progress_global` 2, coded 2 | none |
| Direct v2 @ guarded | on | `no_progress_global` 3, coded 2 | REPEATED_FAILURE 1, NO_MILESTONE 1 (seed 9) |
| Direct v2 @ advisory | off | `loop_detected` 40 | – |
| Direct v2 @ advisory | on | `loop_detected` 39 | NO_EFFECT_DECISIONS 1, ANCHOR_STALL 1, REPEATED_FAILURE 1 (seed 9) |

Every stuck episode, old or R6, is on the treeless seed 9. The three capped Direct v2 @ guarded off runs raised none: the fallback's cobblestone mining counted as progress for every detector, even though the stone pickaxe never came.

Paired by seed (on − off, seconds, tree seeds where both arms reached the milestone):

| Stack @ control (arm) | First log | First wooden pickaxe | First stone pickaxe |
| --- | --- | --- | --- |
| Commander @ guarded | mean −6.2, median 0.0 | mean −7.0, median 0.0 | mean −13.3, median −1.2 (5 faster, 2 slower; range −78.5 to +8.0) |
| Commander @ advisory | mean −6.2, median 0.0 | mean −6.9, median 0.0 | mean +0.1, median +0.2 (4 faster, 3 slower; range −51.7 to +64.2) |
| Direct v2 @ guarded | mean −3.4, median 0.0 | mean +0.6, median +0.5 | mean −9.7, median −1.1 (n = 6: off reached it on only 6 seeds) |
| Direct v2 @ guarded (r3 vs off) | mean +2.8, median 0.0 | mean +7.1, median 0.0 (3 slower, up to 35.5) | mean −8.8, median −0.9 (2 faster, 0 slower, n = 6) |
| Direct v2 @ advisory | mean −3.8, median −0.8 | mean +1.4, median +0.5 | **mean +25.8, median +31.5 (1 faster, 8 slower)** |

### Why Direct v2 @ guarded fails without R3 (3 runs capped, seeds 0, 3 and 5)

1. The 20 s gather default cuts the cobblestone gather.
2. The policy re-asks with `budget_s=120`, and the repeat-failure rule refuses it: "failed 2x ... and nothing relevant changed". A larger budget does not count as a change.
3. The coded fallback takes over. It mines 80-85 cobblestone, wears out the wooden pickaxe and loses it.
4. The run ends at the cap without a stone pickaxe.

With R3 the gather budget is the op's maximum (300 s), the first ask finishes, and none of this happens. The fallback's behaviour is the same code in both arms, so this is a finding for main (section 6).

### Why Direct v2 @ advisory is slower with everything on

Advisory control hands every count skill back after `advisory.slice_s` (20 s) whatever its budget, so R3's budget does not apply there. R2 then resumes the request on the next ask.

On the stone phase the resumed attempt probes and walks to the targets kept from attempt 1. Those targets were recorded at the surface before the staircase went 5 b down. For example, seed 4 attempt 2 "moved 2.4b (dy +2.0) ... broke 0 target", where the flags-off restart mined the stone at its feet in 4.5 s. Resumed stone slices that broke nothing: 7 of 23. This is the study's open question ("does resumption pay?") answered for 20 s slices: **not as built**.

Commander @ advisory shows the same effect on seed 0: 215 s with all flags on vs 151 s with them off.

### Restarts vs resumes

* With R2 off, every re-issue is a restart. With R2 on (the R2 log over the tree seeds):

  | Stack @ control | Resumed | Handed back | Closed |
  | --- | --- | --- | --- |
  | Direct v2 @ advisory | 27 | 31 | 14 |
  | Commander @ advisory | 2 | 2 | 18 |
  | guarded (both stacks) | 0 | – | – |

  The request log recorded no `restarted` event.
* In guarded control the 60 s Commander budget and R3's 300 s Direct v2 budget leave nothing to resume.

### Gather failures by reason (tree seeds, the gather action's own result)

| Stack @ control | Arm | Results |
| --- | --- | --- |
| Direct v2 @ guarded | off | `FAILED core.timeout` 14, `CANCELLED` (supervisor interrupt) 4, `DROPPED` 1, `UNVERIFIED core.ok` 9 (inventory not yet re-read) |
| Direct v2 @ guarded | r3 / on | `UNVERIFIED core.ok` 9 only |
| Direct v2 @ advisory | off | `FAILED core.timeout` 15, `YIELDED` 9 (6 time slices, 3 advisories), `UNVERIFIED` 7 |
| Direct v2 @ advisory | on | `YIELDED` 31 (27 time slices, 4 advisories), `UNVERIFIED` 7 |

* The Commander gathers fail only through `verify:has_item`: 2 in guarded, 9-12 in advisory.

### Never exercised in any run

* R3: FRUITLESS_ROUTES, BREAK_BUDGET and IGT_CAP.
* R4: NO_STANCE_IN_REACH.
* R5: DROP_UNCONFIRMED and DROP_ABANDONED.
* R6 L2: NO_NEARER.

## 4. F1 seed fixtures (n = 20 per arm; verdicts by F1)

| Fixture | Flags off (`eval_off`) | R1-R5 on (`eval_r1r5`) | Note |
| --- | --- | --- | --- |
| leaf_blocked_tree_loop | passed 1, failed 18, unexercised 1 (completions TIMEOUT 18) | **passed 19**, failed 1 (median 44.4 s IGT for the passed runs) | R4 is the fix. Terrain is a synthetic stand-in. |
| snowy_peak_descent_falls | failed 20 (DROP_AHEAD) | failed 20 (DROP_AHEAD) | A walk hazard; R1-R5 do not address it. |
| crouch_noop_loop | false_claim 20 | false_claim 20 | A move that did not move still claims OK. R1 does not change the skill's Outcome; the decision loop needs a Direct replay. |
| rose_bush_lava_false_alarm | unexercised 20 | unexercised 20 | A pixel false alarm; the sim renders no flowers, so it is unexercised by design. |

## 5. Regression gate (`scripts/gate_lanes.py --lanes 1`)

The gate ran with the jar set, `skills_nether` in its own lane plus one lane for the rest, so two pytest processes at most, then `run_alone`.

* **First run:** 6090 passed, **1 failed**, 11 skipped, 12 xfailed, 1 xpassed, 9 deselected.
  * The failure: `tests/live/test_fov_verify.py::test_a_locked_screen_ends_the_attempt_as_game_unavailable`, `AttributeError: 'SegmentDirector' object has no attribute 'incident'`.
  * Cause: F1's capture hook (`ac611c3`) made `_watch` read `self.incident`, which only `__init__` sets. The watch tests build the director with `__new__`.
* **Fix `6e8801c`:** the class default is now a disabled `IncidentCapture`, so the flags-off path does no capture work.
  * Regression test: `tests/live/test_study_f1_capture.py::test_a_director_built_without_init_has_a_disabled_capture_hook`. Both it and the fov test fail on the parent commit.
* **Re-run after the fix:**
  * `tests/live`: 280 passed.
  * The other test files that import the director (`commander/test_direct.py`, `test_live_director.py`, `test_direct2.py`, `runner/test_manifest.py`, `body_pixel/test_mod_frames.py`): 110 passed.
* **Gate result:** **6092 passed, 0 failed.** That is the main baseline of 5909 plus 183 new study tests. Skipped (11), xfailed (12), xpassed (1) and deselected (9) are all unchanged from the wave B gate.
* Logs: `../live/checks/study_early/eval/gate/`.

## 6. Findings for main (identical in both arms, not study items)

* **craft_kit ends `FAILED core.timeout` after making the item.**
  * 56 of 88 Direct v2 craft actions, across all arms, ended `FAILED core.timeout`; in 42 of those 56 the effects show the asked item +1.
  * Example: `inventory ... stone_axe +1, stone_pickaxe +1; 41.9s IGT` over an 800-tick budget.
  * The model is told it failed and, with R1, to "re-issue with a larger budget_s".
* **The repeat-failure rule ("avoid") refuses a re-issue that only raises `budget_s`.** A cut gather therefore cannot be retried with the budget the prompt tells the model to use.
* **The coded fallback mines 80+ cobblestone and wears out the only pickaxe.** This happened in the capped Direct v2 @ guarded off runs.
* **The sim's early game is far easier than live.** The sim reaches the stone pickaxe in 60-100 s IGT; live took 915 s. These A/Bs judge mechanics, not the live bottleneck.

## 7. What the sim cannot tell us

* **What a model does with receipts, advisories or stuck reports.** The scripted policy ignores them, so R1's and R6's value cannot be measured here.
* **Real drop physics and pixel counting.** The sim's drops have scatter, a pickup delay and gravity, but no vanilla bounce, roll or water flow, and its HUD counts are not read from pixels. R5's failure paths never fired.
* **Tick-freeze and think-pause cost.** The sim pauses with zero model latency, so the design's "per-attempt re-scan time under tick freeze" cannot be measured. Only the slice-level cost above is measured (20 s slices with no breaks).
* **Live terrain.** The fixtures' terrain is still synthetic (DEBT 17:35). The `fresh_spawn` worlds have far fewer leaf-hidden trunks and hillsides than the live v1 / v2 spawns.
* **Non-determinism.** Repeat runs of the same seed and arm can differ by a few seconds, and in one case by about 60 s (Direct v2 @ guarded off, seed 0, before the policy fix). Report medians and paired means together, as above.
