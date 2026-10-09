# Early-game study: what landed and what to run live (2026-10-08)

**Short version.** Six changes to how the agent gathers, and one tool that turns live failures into repeatable tests,
are now in `main`. Every change is behind its own flag, and all flags are off, so `main` behaves exactly as before
until you switch something on. In the simulator, three of the changes help (R3, R4, R5), one is safe to run as a
report-only extra (R6), and two needed more work (R1, R2).

*Update 2026-10-09:* the early-fixes track fixed R1. R2 no longer costs time, but it still gains nothing. Three bugs
that happened with every flag off are fixed too. The next live A/B should compare "all off" with
"R1 + R3 + R4 + R5 + R6" in guarded control (see "Next live A/B").

Why this track: our early game is the bottleneck. Our best stone pickaxe live came at 915 s of game time; the Mine AI
MCP project gets there in about 155 s. Their working habits are in [MINE_AI_MCP.md](MINE_AI_MCP.md). This track copied
the ones that fit our design.

## What was built

| Item | Flag (`--commander-config`) | What it does |
|---|---|---|
| R1 coded receipts | `coded_results` | Every skill exit returns one result the model reads: status, a `[CODE]`, measured numbers, a suggested fix, and what is still owed |
| R2 resumable skills | `resumable_skills` | A skill that is cut off or handed back resumes its request next time instead of starting over |
| R3 progress stop | `progress_stop` | Gathering stops on progress (count met, 5 fruitless routes, a break budget) instead of a 20 s wall clock; the only clock left is a 600 s game-time cap |
| R4 collect loop | `collect_loop` | One loop digs any wanted block from any spot within reach, and treats leaves as ordinary blocks; no tree-specific code |
| R5 pending drops | `pending_drops` | A dropped item is followed until the inventory count confirms the pickup |
| R6 layered stuck | `layered_stuck` | Stuck detection in layers that ends in a named reason; it only reports, it never acts |
| F1 incident fixtures | `incident_capture` (director) | Turns a saved live failure into a simulator test with a verdict: passed, failed, unexercised, unclaimed or false claim |

Details: design in [../STUDY_EARLY_GAME.md](../STUDY_EARLY_GAME.md), evaluation in
[../STUDY_EARLY_GAME_EVAL.md](../STUDY_EARLY_GAME_EVAL.md), fixtures in [../INCIDENTS.md](../INCIDENTS.md).

## What the simulator showed

No game, oracle or model was used. A scripted policy stood in for the model.

* **R4 fixes the leaf-blocked tree from 2026-10-07.** On that fixture it passed 19 of 20 runs; with the flags off it
  passed 1 of 20. On fresh spawns the first log came 8.4 s sooner on average (19-42 s sooner on about a third of the
  seeds, at most 4.5 s later on a few).
* **R3 stops Direct v2 from getting stuck on cobblestone.** In Direct v2 under guarded control, S1 (wood to stone tools)
  succeeded 9 of 10 times with R3 versus 6 of 10 without it, and no run hit the 900 s cap (3 did without it). It was
  never slower on the same seed.
* **R5 did no harm, but the sim cannot judge it.** Its failure paths never fired: the sim has no real drop physics and
  does not read the hotbar from pixels.
* **R6 raised no false reports.** It fired only on the treeless seed, next to the existing detectors.
* **R1 shows some wrong numbers.** After a kit craft or the stone staircase it reports "broke 0" despite a gain, and a
  craft that made its item can read `[TIMEOUT] failed`.
* **R2 costs time in advisory control.** Advisory hands a gather back every 20 s; the resumed attempt walks back to
  targets it saw before it went down the staircase. With all flags on, Direct v2 under advisory reached the stone
  pickaxe 31.5 s later (median), and was slower on 8 of 9 seeds.
* **Regression gate:** 6092 tests passed and none failed on the branch. In `main`, after the merge, the test folders
  the branch touched passed again (see `live/notes.md`, "[study-early] landed").
* **A caveat:** the sim's early game is much easier than live (60-100 s to the stone pickaxe versus 915 s live). These
  runs check that the mechanics work; they do not show the live speed-up.

## Next live A/B (updated 2026-10-09 after the early-fixes track)

**What changed since the first version of this report.** The early-fixes track fixed R1's wrong numbers and R2's
lost time. It also fixed the three problems listed below, which happened with every flag off. The details are in
[../STUDY_EARLY_GAME_EVAL.md](../STUDY_EARLY_GAME_EVAL.md) section 8, and the work is on branch `study/early-fixes`:

* **Crafts no longer time out.** In the sim, 0 of 144 Direct v2 crafts end `[TIMEOUT] failed`; before it was 56 of 88.
* **R1 reports the right numbers.** No receipt reads "broke 0" beside a gain. A kit receipt now lists what it crafted
  and the staircase it dug.
* **R2 is neutral.** In advisory control it went from +12 s median to +0.5 s, which is within noise. It still gains
  nothing.
* **Direct v2 with every flag off now succeeds 9/10 instead of 6/10.** It no longer hits the 900 s cap. The only failure
  left is the seed with no trees.

Use guarded control (the default), the same `--arbiter` in both arms, and the same seeds.

| Arm | `--commander-config` |
|---|---|
| A (control) | `{}` (all study flags off; it still includes the flags-off fixes) |
| B (study) | `{"coded_results": true, "progress_stop": true, "collect_loop": true, "pending_drops": true, "layered_stuck": true}` |

* Turn on `incident_capture` in **both** arms. It only records judge-side evidence at the first failure, never
  reaches the model, and gives the fixtures their real terrain.
* B is the `early` variant plus R1. The sim can't show whether the model uses receipts well, so only live can judge R1.
  If you want R1 measured on its own, run `early` against `early` + R1 instead.
* In Direct v2 @ guarded, R3 + R4 + R5 + R6 beat all off by a median of 4.8 s (mean 23.2 s; 5 seeds faster, 2 slower).
  R3 alone beat all off by a median of 1.2 s. Success was 9/10 in both arms.
* Leave R2 off. It no longer costs time, but it gains nothing.
* **Do not run R4 (`collect_loop`) in advisory control yet.** That includes the overnight `pure` arm. In the sim,
  Direct v2 @ advisory with R1 + R3-R6 reaches the stone pickaxe 30 s later than all flags off (median, all 9 seeds).
  The cause is a bug in R4's collect loop: in 20 s slices it swaps to a block the eye can't see and climbs to reach it
  (DEBT 2026-10-08 23:20 [early-fixes]). In guarded control the same flags are faster than off.
* The pickaxe wear floor (FIX-3) does nothing live yet. The screen reader drops the durability bar, so live play has
  no reading of how worn the pickaxe is (DEBT 2026-10-08 21:49 [early-fixes]).

## What needs a live capture

* **Terrain for all four fixtures** (leaf-blocked tree, snowy-peak descent, crouch no-op, rose-bush lava false alarm).
  Their terrain is a synthetic stand-in today. Running with `incident_capture` on fills this in.
* **R5's real value:** real drops that roll or bounce, and pickups counted from the hotbar pixels.
* **R1 and R6's value:** whether the model actually decides better when it reads receipts and named stuck reasons.
* **The rose-bush false alarm:** the sim draws no flowers, so only live frames (or a replay of the saved frames) can
  test it.
* **Failures with no saved evidence yet:** a gather cut 1 s before its first log, a drop resting on a lower log, and
  the slow acacia and stone harvests.

## Problems found that are not study items

These happened with the flags off as well. All three are fixed on `study/early-fixes` (FIX-1, FIX-2, FIX-3; flags-off fixes logged in DECISIONS 2026-10-08 [early-fixes]):

* A kit craft often reports `FAILED core.timeout` after it has made the item (42 of 56 such timeouts).
* The repeat-failure rule refuses a retry that only raises `budget_s`, so a cut gather cannot be re-asked with the
  larger budget the prompt recommends.
* The coded fallback can mine 80+ cobblestone and wear out the only pickaxe.

## Rollback

Set the flags off. With every flag off, the recorded outputs match the pre-study code exactly; tests pin this.
