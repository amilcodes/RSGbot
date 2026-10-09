# Early-game study: what landed and what to run live (2026-10-08)

**Short version.** Six changes to how the agent gathers, and one tool that turns live failures into repeatable tests,
are now in `main`. Every change is behind its own flag, and all flags are off, so `main` behaves exactly as before
until you switch something on. In the simulator, three of the changes help (R3, R4, R5), one is safe to run as a
report-only extra (R6), and two need more work (R1, R2). The next live A/B should compare "all off" with
"R3 + R4 + R5 + R6" in guarded control.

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

## Next live A/B

Use guarded control (the default), the same `--arbiter` in both arms, and the same seeds.

| Arm | `--commander-config` |
|---|---|
| A (control) | `{}` (all study flags off) |
| B (study) | `{"progress_stop": true, "collect_loop": true, "pending_drops": true, "layered_stuck": true}` |

* Turn on `incident_capture` in **both** arms. It only records judge-side evidence at the first failure, never
  reaches the model, and gives the fixtures their real terrain.
* If there is time for a third arm in Direct v2, run R3 alone (`{"progress_stop": true}`). That is the arm with the
  clearest sim gain.
* Leave R1 off until its wrong numbers are fixed. Leave R2 off.
* Do not run an all-flags bundle in advisory control. In the sim it was slower there than all flags off. R3 also does
  nothing in advisory until the 20 s advisory slice is changed for gathering.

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

These happened with the flags off as well:

* A kit craft often reports `FAILED core.timeout` after it has made the item (42 of 56 such timeouts).
* The repeat-failure rule refuses a retry that only raises `budget_s`, so a cut gather cannot be re-asked with the
  larger budget the prompt recommends.
* The coded fallback can mine 80+ cobblestone and wear out the only pickaxe.

## Rollback

Set the flags off. With every flag off, the recorded outputs match the pre-study code exactly; tests pin this.
