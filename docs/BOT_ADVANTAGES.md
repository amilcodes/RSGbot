# Bot advantages within 1.16.1 RSG Any% Glitchless

These are the techniques where a bot can do better than a human while staying inside the rules. Each one is ranked by how much it is expected to help the run. The Advantages track owns this document. All the code it describes is behind flags that are OFF by default. A flag is turned on only after an A/B test on the stage scoreboard.

**Legality.** The ruleset is MCSR v7 (2026-02-15). The study is in the Advantages-track journal, workflow `wf_1faf59fd-4c3`.

**Bot runs can never be submitted to speedrun.com.** A bot is a macro (A.10.4), it reads the screen (A.10.6), and our triangulation code is not a whitelisted tool (A.11.8). "Within the spirit of the rules" therefore means three things:
- the agent uses only what a human may see or press;
- it uses only glitches on the D.1.1 list;
- it has no knowledge of the seed or the world files.

Each item below is marked:
- **RULESET**: allowed in our declared AI ruleset runs;
- **PRACTICE-ONLY**: needs the practice mod or privileged state, so it is used for validation only.

## Ranking

| # | Advantage | Legality | Expected gain | Status | Flag |
|---|---|---|---|---|---|
| 1 | Pin the stronghold chunk with two throws 30 blocks apart. Uses an exact yaw from mouse counts, plus F3 text and a sub-pixel eye sprite at FOV 30. | RULESET (F3 run) | Large. Saves the 300-block baseline walk and the third throw (minutes of IGT and 1-2 eyes). MAP chunk correct in 100% of simulated runs from 1000 blocks, against 82% with the current method. | Built, unit-tested on synthetic frames and simulated throws, live validation pending | `EndgameConfig.precise_eye` (needs `mouse_sensitivity: 0.058765005`) |
| 1b | F3+C anchor for the yaw ledger: one clipboard read in place of 3-4 F3 reads | RULESET only with `calculator_mode: f3c_clipboard` declared | Small: about 3 F3 reads saved per throw | Built (tap only, clipboard saved and restored) | `EndgameConfig.precise_f3c` |
| 2 | Pie-ray scan: the render pie chart's `blockentities` share turns on and off at the edges of the view frustum. Bisecting both edges at two stations finds the 16x16 chunk section of a spawner or chest. | RULESET (F3 run) | Medium. Fortress spawner or buried treasure position without walking to it. | Pure geometry and the async scan built and tested. Not wired into a search skill. | none yet (callers opt in) |
| 3 | Bow aim for End crystals: spike-height snap, a pitch chosen for the arrow spread, and P(hit) per station | RULESET | Medium. Fewer arrows and stations. P(hit) gets large gains from the height snap and pillar match (table below). | Built and tested | `EndgameConfig.ballistics_v2` |
| 4 | Lattice sensitivity 0.058765005: every count turns exactly 1/64 degree | RULESET (an options value set before launch, never during a run) | Enables item 1. Also gives exact count turns for every aim. | Documented. The client profile change belongs to core config (owner). | profile `mouse_sensitivity` |
| 5 | F5 third person to see under lava and over walls | RULESET (D.1.1.g lists it as allowed) | Small to medium | Not built. The rules allow it, but `RULESET_DENIED_CHORDS` blocks it, and perception has never seen F5 views. | none |
| 6 | F3+B hitboxes: crisp edges for crystals and the dragon | RULESET (F3 run) | Small | Not built | none |
| 7 | Tall window resize for sub-pixel eye reads | RULESET (resize macros, A.10.4) | Small once item 1 works: per-throw sigma is already 0.005 degree | Not built. macOS window limits and capture geometry are unknown. | none |
| 8 | Boat eye (yaw snapped to the boat's 1/256-turn grid) | RULESET | None beyond item 1 | Not built. Item 1 gives the same exact yaw without crafting a boat. | none |
| - | Oracle eye target, stronghold layout, state body | PRACTICE-ONLY | n/a | Used only to grade validation (`exit.eye_triangulation` anchor `eye_target`) | n/a |

## 1. Precise stronghold location

**Mechanism.** Read from the 1.16.1 client: `Mouse.updateMouse`, `Entity.changeLookDirection`, `DebugHud`, `Keyboard`, `FlyingItemEntityRenderer`, `EyeOfEnderEntity`.

* **Exact yaw.** `rsg/calculators/yaw_ledger.py`.
  - One mouse count turns `0.15 * 8 * (s * 0.6f + 0.2f)^3` degrees. At `s = 0.058765005` that is 1/64 degree plus 7e-11. Every float32 sum of grid values lands back on the 1/64 grid while |yaw| < 2^17, so a random walk of 200,000 batched turns stays exact to 1e-7.
  - The F3 line prints `%.1f` HALF_UP of the wrapped float. The ledger keeps the set of grid indices consistent with all counts sent and all F3 texts read, and plans the next small probe turn (at most 16 counts) that splits that set.
  - A cold start becomes exact in 3 or 4 F3 reads: 3 reads in 19% and 4 reads in 81% of 1000 random starts, against a float32/Java-format model of the client. The unit test asserts at most 6 reads over 240 starts.
  - A cursor re-lock (any screen) widens the set by plus or minus one count, and the next probe restores it.
  - The dev machine's calibrated gain, 6.6666666651 counts per degree at sensitivity 0.5 (residual 4.5e-6 degree), already shows 1 injected count = 1 game unit.
* **Sub-pixel eye.** `rsg/calculators/eye_subpixel.py`.
  - The eye is a billboard parallel to the image plane: 1/32 block per texel, 2/16 block above the entity, not mirrored.
  - Every texel-column boundary of the sprite is fitted, by least squares on unique boundaries, to `u = qu + (c - 8) s`. That gives the quad centre to about 0.07 px, and the entity position follows from the template.
  - **Finding:** the visible ender-eye sprite (columns 2-14, centroid 8.5) sits half a texel right of the entity. Centring the crosshair on the blob, as the current F3-aligned path does, is biased by +0.075 to +0.22 degree depending on eye distance. This is systematic across throws. The sign depends on the not-mirrored derivation, which is validation step V-A3.
* **Error budget.** `rsg/calculators/precise_eye.py`. These terms add in quadrature:
  - registration;
  - viewport centre (0.25 px);
  - FOV scale (0.1% times the eye's offset from the crosshair; the routine first centres the eye with exact counts);
  - the client's 1/4096-block position grid;
  - the ledger;
  - F3 pitch rounding;
  - a floor.

  On synthetic frames the reported sigma is honest: the z-score RMS is 1.05 to 1.12, and 1.12 with the real jar template.
* **Integration.**
  - `rsg/skills/endgame/precise_eye.py` anchors before the throw and measures after it. It reads 3 full-resolution frames, uses the colour book's `eye_sprite` mask, and takes the median bearing.
  - Hooks in `eyes.measure_throw` replace the yaw only when the precise measurement succeeds. The F3 alignment still runs, as a cross-check that is logged in `run.data["precise_eye"]`.
  - `triangulate.make_solver` lowers the solver floor for precise throws only.
  - `run_triangulation` uses a 30-block sidestep when every aligned throw is precise.

### Expected stronghold error

Monte Carlo through the real `BayesianSolver`: 200 random first-ring layouts per row, and a fresh capture calibration (FOV and viewport-centre errors) per run.
- `current` is the F3-aligned path: the half-texel bias, an alignment residual N(0, 0.03), the F3 tenths, and the solver at sigma 0.3.
- `precise` renders the sprite, registers it (with a 30% chance of a particle occluder) and uses the exact yaw.
- `precise_slip` also mis-anchors the ledger by plus or minus one count in 5% of throws.
- `exit_1000` is the practice scenario `exit.eye_triangulation`: 1000 blocks from a stronghold.

| scenario | method | throws | per-throw RMS err (deg) | P(MAP chunk = truth) | P(truth in top 3) | median err (blocks) | p90 | p99 | P(MAP prob >= 0.9) | P(confident and wrong) |
|---|---|---|---|---|---|---|---|---|---|---|
| exit_1000 | current | 1 | 0.1342 | 0.010 | 0.050 | 481 | 809 | 900 | 0.00 | 0.000 |
| exit_1000 | current | 2 (300-block sidestep) | 0.1395 | 0.825 | 1.000 | 0 | 16 | 23 | 0.00 | 0.000 |
| exit_1000 | current | 2 (30-block sidestep) | 0.1379 | 0.060 | 0.340 | 51 | 117 | 196 | 0.00 | 0.000 |
| exit_1000 | precise | 1 | 0.0046 | 0.575 | 0.920 | 0 | 689 | 1040 | 0.09 | 0.005 |
| exit_1000 | precise | 2 (10-block sidestep) | 0.0056 | 0.995 | 1.000 | 0 | 0 | 0 | 0.96 | 0.000 |
| exit_1000 | precise | 2 (30-block sidestep) | 0.0055 | **1.000** | 1.000 | **0** | **0** | **0** | 1.00 | 0.000 |
| exit_1000 | precise_slip | 2 (30-block sidestep) | 0.0063 | 0.990 | 0.995 | 0 | 0 | 0 | 0.98 | 0.005 |
| nether_exit (150-400 out) | current | 1 | 0.1394 | 0.135 | 0.355 | 227 | 1236 | 1570 | 0.00 | 0.000 |
| nether_exit | current | 2 (300-block sidestep) | 0.1342 | 0.995 | 0.995 | 0 | 0 | 0 | 0.99 | 0.000 |
| nether_exit | precise | 1 | 0.0052 | 0.695 | 0.920 | 0 | 1153 | 1862 | 0.28 | 0.000 |
| nether_exit | precise | 2 (20-block sidestep) | 0.0054 | 1.000 | 1.000 | 0 | 0 | 0 | 1.00 | 0.000 |
| spawn (< 150 from origin) | current | 2 (300-block sidestep) | 0.1340 | 0.125 | 0.525 | 23 | 2544 | 3336 | 0.00 | 0.000 |
| spawn | precise | 1 | 0.0052 | 0.550 | 0.910 | 0 | 592 | 1097 | 0.00 | 0.000 |
| spawn | precise | 2 (30-block sidestep) | 0.0052 | 0.990 | 0.990 | 0 | 0 | 3 | 0.96 | 0.000 |

Reproduce with `rsg.calculators.precise_eye.simulate_campaign` (script: scratchpad `botadv/mc_full.py 200`).

How to read the table:
- One precise throw is not enough. At 0.005 degree, about 1-3 wrong chunk targets still lie on the ray inside the ring band.
- Two precise throws a short sidestep apart give the exact chunk, with posterior confidence that matches the truth: the confident-and-wrong rate is 0.5% even with ledger slips.
- These are synthetic numbers. The live A/B decides.

## 2. Pie-ray scan

`rsg/calculators/pie_ray.py` (pure) and `rsg/skills/endgame/pie_ray.py` (async).

The render profiler's `root > gameRenderer > level > blockentities` slice draws the block entities of every chunk section whose 16x16x16 box intersects the frustum. With a level camera, the visible yaw interval of a section is exactly `[left edge - hfov/2, right edge + hfov/2]`.

The scan works in four steps:
1. A coarse sweep with the motor's `sweep`, which keeps the enderman guard and move-pause-check stepping.
2. An Otsu threshold. A sweep with no clear two-level signal is reported as "no signal".
3. A bisection of every on/off edge to 0.1 degree.
4. Over two stations, `locate_section` scores every section column by its worst edge mismatch.

This differs from the existing `nether.search` pie-ray, which uses the tick path and the cardinal step across a chunk border:
- it uses the render path;
- it gives a section, not only a direction;
- it does not change render distance or chunk borders.

Caveats before wiring:
- cave culling can hide sections inside solid terrain;
- other block entities in view (chests, beds, signs) add intervals that need pairing;
- the on/off threshold needs live calibration.

## 3. Bow aim for End crystals

`rsg/calculators/ballistics.py`. The arrow model follows the 1.16.1 code:
- spawn at eye height minus 0.1;
- table sine;
- `N(0, 0.0075)` per component of the unit direction, which is about 0.43 degree of spread;
- each tick: swept test, then move, then times 0.99, then minus 0.05;
- the crystal box is grown by 0.3, so it is 2.6 wide.

`best_aim` picks the P(hit)-maximising pitch using common random numbers. `snap_crystal_y` snaps the elevation estimate to the spike heights 76 + 3i.

The `ballistics_v2` hook in `crystals.solve_shot` uses these, plus the pillar-centre match. It records `p_hit` in `run.data["shot_v2"]` and falls back to the old solver when out of range.

**P(hit) per full-draw shot from a still shooter.** Rows are horizontal distance; columns are the crystal centre's rise above the shooter's feet; "out" means out of bow range.

| setup | 20 | 35 | 50 | 65 | 80 | 95 |
|---|---|---|---|---|---|---|
| A: exact look, height snapped, range sd 1, rise 15 / 35 | 1.00 / 0.96 | 1.00 / 0.99 | 1.00 / 0.98 | 0.98 / 0.92 | 0.92 / 0.83 | 0.83 / out |
| B: F3 look_to plus or minus 0.2, snapped, range sd 1 | 1.00 / 0.97 | 1.00 / 0.99 | 1.00 / 0.98 | 0.97 / 0.90 | 0.91 / 0.81 | 0.81 / out |
| C: F3 plus or minus 0.2, unsnapped (height sd 0.7), range sd 3 (current inputs) | 0.73 / 0.53 | 0.88 / 0.69 | 0.91 / 0.82 | 0.86 / 0.79 | 0.74 / 0.63 | 0.60 / out |

Full table: scratchpad `botadv/ball_table.txt`.

What the table shows:
- Most of the gain comes from the height snap and the pillar match, from C to B: up to +0.44.
- The exact look adds about 1-2 points.
- A crystal 45 blocks above the feet is out of range beyond about 75 blocks. Stations should be planned from `best_aim(...) is None`.

## Validation plan (live; the practice mod gives the truth)

The validation plan is in scratchpad `live/markers/advantages_ready`. The scenarios are `exit.eye_triangulation` (S5a) and `end.crystals_intact` (S6c).
