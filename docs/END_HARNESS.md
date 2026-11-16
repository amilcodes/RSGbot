# The End harness (one-cycle with beds)

Started 2026-10-30 on instance 1, at the user's request: a strong End harness. It should do a one-cycle with beds kept from the village, never look at an enderman, avoid the dragon's breath, watch for the perch, and place two obsidian at the fountain before backing off to wait.

Coordinates are relative to the fountain's pillar column (x 0, z 0). Y0 is the pit floor's block y; the ground's top block is at Y0+1 and feet on the ground are at Y0+2.

## What is built

| Piece | Where | What it does |
|---|---|---|
| `END_one_cycle` | `rsg/live/spec.py` | A fresh vanilla world (`live/end/end_run.sh`) and the natural obsidian platform. All crystals stand. The kit is the dragon kit with 7 beds and 4 obsidian. |
| `END_one_cycle_continue` | `rsg/live/spec.py` | Resumes an End world in place (`restart_run.sh`, KEEP_GAME). |
| End look band | `direct_skill.end_pitch` | No look, scan or move rest stays within 20 degrees of level, where endermen's eyes are. |
| `bed_setup` | `DirectPrims._bed_setup` | From the ground cell (4, 2): a two-high obsidian column on the ground at (5, 1), then a shield obsidian on the ground at (4, 0). It mines a cell first if it holds another block, and checks every target on F3. |
| `bed_bomb n` | `DirectPrims._bed_bomb` | From the pit cell (2, 0), up to n beds 10 ticks apart, each facing east. Bed W goes on the ground (foot (5, 2)); the next ones float one block up beside the column (foot (5, 0), clicked on the column top's north face). It reads the boss bar per bed and stops if the first bed missed. It punches out fire in the aim and tries unreadable hotbar slots (the HUD has no bed icon). |
| `wait_perch ticks` | `DirectPrims._wait_perch` | Runs the world in 10-tick steps. It returns on the growl, a fireball shot, or a hit. Every End `wait_ticks` runs this way. |
| `breath_check` | `DirectPrims._breath_check` | One frame each looking N, E, S and W at pitch 50 and one straight down: names the ways with the breath's magenta on the ground and the clear ones. `wait_perch` runs it on a hit or a fireball. |
| `run_in` | `DirectPrims._run_in` | From the east watch spot (or the north) into the pit, crouched, in one action. It sprints `END_LANE`: north of the bed craters, over the bedrock ring at x 1 z -3, then the bowl, then the pit (2, 0). |
| `goto_cell x z` | `DirectPrims._goto_cell` | Walks onto a cell's centre (to within 0.18) and drops into the pit. |
| End escapes | `END_ESCAPE_DROP` | A move made while being hurt in the End may step down up to 6 blocks. |
| Sim beds float | `rsg/bodies/sim/actions.py` | 1.16.1 `BedBlock` has no `canPlaceAt`: only the pillow cell must be replaceable. |

Tools (operator only; oracle data never reaches the pilot):
- `live/end/perch_bench.py` measures the perch.
- `live/end/takeoff_bench.py` logs the approach, landing and scan tick by tick, then optionally hits the head with a zero-fuse TNT (~51, over the 50 cap) and logs the takeoff. Use `--land` to force a landing.
- `live/end/bed_head_search.py`, `w_search.py` and `layout_check.py` cover the layout search on the head spread, the first-bed search, and a per-layout check. They use vanilla 1.16.1 explosion maths: `getExposure`, the damage formula, and Easy scaling for the player.
- The yarn-mapped 1.16.1 sources are on EC2 in `~/rsg/live/end/src/`, extracted from the loom sources jar.

## Vanilla 1.16.1 facts (source-read, bench-confirmed)

**The 50 cap.** `EnderDragonEntity.damagePart` keeps a counter of the HP the dragon lost while sitting. When it passes 50 (25% of max), the counter resets and the dragon goes to TAKEOFF. Damage in other phases (landing, takeoff) is not counted. The counter is never reset otherwise, so an earlier perch's damage carries over.

**The hurt cooldown.** A hit within 10 ticks of the last full hit deals only what it exceeds the last one by.

**The perch.**
- The head part (1x1x1) sits 6.5 out from the body along its facing, with its bottom 1.0 below the body: Y0+3.8 to Y0+4.5.
- The landing ends within 1 block of the pillar block's centre (0.5, Y0+5, 0.5).

**The landing approach.**
- `LandingApproachPhase` paths in from the node nearest a point 40 blocks *opposite* the player (any player within 128 of the portal). The dragon lands flying toward the player, head on the player's side.
- With the player in the pit at (2.5, 0.5), all three natural landings put the head at about (6.4-6.9, ~0). That is right over the S spot.
- In its last 4 landing ticks the head sweeps the same arc, about 1 block higher than its perched height.

**The scan.**
- `SittingScanningPhase` turns toward the player only while the facing is more than 10 degrees off. It aims from the *head* to the player, but stops by the *body's* bearing.
- With the player in the pit, between the body and the head, a first scan can spin the head away: 2 of 3 bench perches ended with the head south-west.
- The next scan converges to within 10 degrees.
- If no player is within 20 blocks during the first 25 scan ticks, a player who shows up later gets an immediate roar with no turning.

**The cycle.** Each cycle runs: scan (25 ticks), roar (40 ticks, the growl sound), then breath (200 ticks; the cloud spawns at tick 10). After four breaths the dragon takes off.

**The wings and head.**
- While perched, the wings push any player in their box (wing part ±6, from 2 below to 4 above the body) at 4/distance blocks a tick, with no damage.
- The pit stance sits just under that box.
- The head damages anyone within 1 block of it: 10 (6 on Easy).

**The takeoff (bench, 3 perches).**
- On the takeoff's first tick the head jumps 1.1 up: sitting holds it 1 below the body, and takeoff drops that.
- For ticks 2-8 it is about 1.2 up and within about 2 blocks of where it sat.
- At tick 10 it is 1.8 up and about 2.5 over.
- At ticks 15-20 it is 4-15 blocks away.

**Explosion knockback.** Explosion knockback on the main dragon entity adds to its stored velocity, mostly upward. That velocity applies only once it takes off.

## Why a one-cycle is hard, and the burst

A perch gives at most three big hits:
1. a first bed kept to 50 or less (no takeoff);
2. one strong bed, which triggers the takeoff;
3. one bed 10 ticks into the takeoff.

That is about 50 + 70 + 45 ≈ 165 at best, short of 200, and between perches the crystals heal 2 HP/s. The layout check (`layout_check.py`, `w_search.py`) gives the per-bed numbers below. The player takes 1 HP per bed in the pit stance (2, 0).

| Bed | Spot | Head damage |
|---|---|---|
| W, first | Foot (5, Y0+2, 2), pillow east. | Mean 43 (25-57); over 50 in 17%. |
| S, second | Floating: foot (5, Y0+3, 0), pillow east. | Mean 54 (40-67) perched. |
| S, third | Same spot, 10 ticks into the takeoff. | About 38. |

Expected: about 135 per perch. **A true one-cycle needs the landing hit:**
- The S spot hits the landing head for about 55-59 in its last 3-4 landing ticks, and the cap does not count it.
- Landing hit 59 + W 43 + S 54 + S 38 ≈ 194, or 200+ with a good roll.
- That needs a strike on a moving head within about 2 ticks of the landing. The head trails purple breath particles during LANDING only, so per-tick frame perception of them is the next big piece.

## The live runs

- **END-6:** with the old flush spot and stance (2, 1), the burst took the dragon 197 → 160, then 162 → 123 → 119. The head was about 10 degrees off the bearing.
- **END-7** died at 382 s: its stairs came up 4 blocks from the fountain during a perch. The goal now says to surface 20-30 blocks out and look at the fountain before walking in.

- **END-8**, a fresh world on the W+S layout:
  - **Terrain:** the ground east of the ring was one block lower than north and south. The pilot filled the column's and the shield's supports by hand; bed_setup now reads Y0 off the ring and fills missing supports itself, including the ground under bed W. That worked live.
  - **False perch:** wait_perch came back "PERCHED" 38 blocks out on a flying dragon's growl. Vanilla growls every 10-20 s in flight; the perched roar replays the growl every tick for 40 ticks, so a perch now needs the growl fresh at three polls.
  - **Fireballs:** several clouds caught the pilot at its 20-25 block watch spot.
  - **Shelter:** it built a roofed cell 15 blocks out and missed a perch from inside it. The dragon could not see it and left after 5 s.
  - **Goal now:** watch 35-40 out; never roof in.
- **Fireball clouds (source, `DragonFireballEntity.onCollision`):** the cloud forms where the fireball burst, but if a living entity is within 4 blocks of the burst, the cloud is moved onto that entity's feet. It is Instant Damage II applied at half strength (6 a second), radius 3 growing to 7 over 30 s, and its box is half a block high. So a dodge must take the player 4+ blocks from the burst, and one block up (pillar n=1) leaves any cloud. The goal now has the pilot wait on a 2-high pillar at the watch spot, and run_in steps off it (sim).
- **Swoops (source):** `HoldingPatternPhase` swoops at the closest player within 64 of the portal with chance about 1/(⌊dist²/512⌋+2) per lap, plus 1/(crystals+2). `StrafePlayerPhase` shoots only when it can see the player and ends only with a shot.

- **END-8's end, and the biggest finding:** the dragon never sees a player it once failed to see.
  - `EnderDragonEntity.tickMovement` never calls `super`, so `MobEntity.tickNewAi`, the only place that clears the visibility cache, never runs for the dragon.
  - The sitting scan's player checks go through that cache (`TargetPredicate`: `getVisibilityCache().canSee`).
  - So the first answer per player, from any perch with the player within 150 blocks (the tick-100 check) or within 20, is kept for as long as that dragon entity is loaded.
  - END-8's first perch came while the pilot tunnelled underground at x 72. Three perches later, with the pilot in the open and within 20, it still never roared and left at tick 100 each time.
  - The pilot then waited in the pit, a fireball cloud filled it, and it died.
  - Rule now: from a buried platform go straight up to the surface, never tunnel, and keep off the z 0 line beyond the tower at (42, 0). A world reload (a new entity) would also clear the cache.
- **Layout gap:** the column and shield sit on the straight east-axis line into the pit, so `goto_cell x=2 z=0` from the east got blocked; the pilot went round by z -1.

- **END-10:** the pilot approached on the surface and stayed visible, and the dragon **roared at it**. That is the first seen perch since END-6, and it fits the cache finding. The pilot reached the pit with the head over the spots, but `bed_bomb` found no beds.
  - The HUD had no bed template, so it read the beds as unknown or end stone.
  - The goal had numbered hotbar slots 0-based (beds "1, 3, 4, 7"), while the pilot counts 1-9 (beds 2, 4, 5, 8).
  - It improvised and died in the breath.
  - Fixed: `bed_bomb slots=`; goal slots now 1-9; the bed icon is now captured on EC2 (`live/end/capture_bed_icon.py --area`), and a fresh HUD context reads all four beds.

- **END-11 (wingbeat detection, bed icon):** the first live burst of the new layout.
  - **Perch 1:**
    - The pilot ran into the pit during the landing. It bombed once too early, while the dragon was still landing (bed W: 197 to 195, not counted).
    - At the roar it fired S then S: **197 to 164 to 128** (33 and 36), about half a heart to the pilot per bed.
    - That was 72 sitting damage, so the dragon took off; bed 3 was stopped by fire in the S foot cell (ground under it in that world).
    - The head was about 4 blocks south of the spots, about 28 degrees off at the first roar.
  - Then the crystals healed it back to 200 before the next perch.
  - **Perch 2:** the pilot came in after it sat and never reached the pit; the wing push, breath, fire and blast craters cost it 20 to 8 health.
  - **Fixes:** the foot-cell fire is punched out; the goal says be in the pit before it sits and bomb only after the roar.

- **END-11's death: the wings fling the player (source).**
  - `EnderDragonEntity.launchLivingEntities` adds 4/distance horizontally (plus 0.2 up) per tick, per wing, to every living entity in a wing box, whenever the dragon is not hurt (`hurtTime == 0`).
  - Each wing box is the wing part (4 x 2, 4.5 to the side, 2 above the body) expanded (4, 2, 4) and lowered 2. That reaches about 6 blocks along the body and 10 to the sides, from body - 2 up to body + 4.
  - On a player this only adds to the server-side velocity: the client moves the player, and the server never damps that velocity. Any damage then schedules a velocity sync, and the whole stored push is released at once.
  - END-10's oracle showed (13, 15, 5) stored on the pilot in the pit. END-11's pilot, near the ring during a perch, was thrown to y 122 and died of the fall.
  - The pit is inside the box whenever the body sits below Y0+4.8 standing, or Y0+4.5 crouched. Bench bodies sat at Y0+3.95 to Y0+4.81.
  - Goal now: crouch in the pit while waiting; stand only for the burst (each bed hurts the dragon, which pauses the push); never stand on the ground beside the pillar while it sits.
  - **Design need:** a stance whose whole box stays below body - 2 (feet at or below Y0) and can still place and click the beds. A 2-deep hole outside the ring is the candidate.

- **END-13** (a fresh world, the wingbeat detector live):
  - **The wingbeat worked:** two perches were found from 20+ out ("Dragon flaps" replayed at three polls), and the burst took the dragon 196 → 161.
  - **Then the pilot went deaf.** From about 207 s, every wait_perch heard no dragon sound at all, for up to 300 ticks a call. One of those calls ran while the dragon sat 6 blocks away. The pilot backed off from a perch at the rim, and later stood in two clouds.
  - **Cause: the subtitle reader.** The game showed "Dragon flaps" as the bottom line all along (saved frames).
    - The reader took the box's left edge from the row above the bottom entry alone.
    - With the scene dark beside that row (the held axe, the night sky), the box seemed to run 150 columns past its edge, and a bright speck there read "' Dragon flaps >". Unreadable entries are dropped.
    - "Dragon flaps" is almost always the bottom line, because it is re-sounded without moving. So the one sound wait_perch needs was the one lost.
  - **Fix (42b6bca, be1d4c8).** The edge now comes from both text-free rows of every entry (above and below its text), found before any entry is decoded. A higher entry narrows the edge only when it reads whole inside the narrower box, because a dark patch above a one-entry box passed for an entry and cut it to "yer hurts".
  - **The run-in failed on the craters.** Two bursts left the end stone east of the ring 2-3 blocks under it (bedrock never craters), and fire burns for good on the bedrock ring. The old way in (x=5 z=-2) ended at the rim with "DROP AHEAD", and END-11 had lost a perch the same way. The fix is `run_in` by the north lane (sim test: the old way fails on a cratered east, run_in reaches the pit from the east and from the north).
  - **Checked on 30 live END-13 frames:** every real entry reads (before the fix, "Dragon flaps" was lost in all three frames that showed it). `live/end/subtitle_probe.py` is the operator tool.

- **END-14** (a fresh world on run_in, the fixed reader and breath_check):
  - **breath_check worked live:** the pilot used it before moves and after hits, and it named the clouded and the clear ways.
  - **Terrain:** the ground east of the ring was two blocks under it. bed_setup failed twice and the pilot finished the column by hand. bed_setup now stands up on cobblestone to the ring's height and fills up to 3 deep (sim test on this terrain).
  - **The step into the pit:** on the ring beside it, goto_cell and run_in stopped with a false DROP AHEAD (the look-ahead saw the pillar's side past the step). The pilot got in with stairs dy=-1. goto_cell's last 1.5 blocks now go by taps.
  - **Up is the fastest way out of a cloud.** The cloud's effect box is half a block high at the ground it lies on, so a player one block up is out of it. END-14's pilot found this itself: it pillared 2 at 2 and at 4 health and regenerated while the cloud around it faded. It is now the first answer in breath_check, wait_perch's HURT note and the goal. Looking down from a pillar still sees the purple, so the verdict says to stay when a block or more above it.
  - **END-14's death (tick 10963).** At the north watch spot the dragon kept strafing it, and the shots burst at its feet on its pillar. The cloud waits 20 ticks before it hurts. wait_perch now comes back on a fresh "Explosion" nearby (1.16.1 gives the burst the shared generic subtitle), so pillar n=1 can beat it. The last pillar n=2 slid off the top with the hit's knockback and the block went nowhere. pillar now waits out a knockback crouched and steps back onto its cell first.
  - **Escapes:** a sprint out of a cloud at 20 health was a calm move and stopped at a drop (20 -> 14). The next, at 14, was stopped by the response-loss limit after 1.3 blocks (14 -> 8). Purple under you now makes the next move an escape, and an End escape runs on while the cloud hurts.

- **END-15** (a fresh world on 6aba429): **the best burst yet, 200 -> 152 -> 104 (96 in one perch)**, with two S beds from the stance and 2 HP lost.
  - The chain worked live: a roar at the first perch (the visibility cache set to visible), bed_setup first try, PERCHED by the wingbeat, run_in over the north ring into the bowl, then the burst at the roar.
  - **Snags:**
    - run_in could not step off the pilot's 4-high watch pillar. It is now an End escape and steps 2.0 past a step down.
    - bed_bomb's first aim at S landed on the shield's edge twice. It now re-aims.
    - The first W bed went off while the dragon was still landing (4 damage).
    - Fire on the S foot cell stopped bed 3.

- **Next stance: a hole (search with the bodies corrected).**
  - The bench bodies sat as low as about Y0+3.95. With that, the search excludes the standing pit (wings or head) in 14 cases.
  - The best diggable stance is a hole two deep at (4, 0), feet at Y0, with one obsidian at (5, Y0+2, -1). The bed's foot is (5, Y0+2, 0) and its pillow (6, Y0+2, 0), clicked on that obsidian's south face from inside the hole.
  - That gives mean 53 to the head and a minimum of 45 over the whole spread (the most consistent option yet), 1 HP to the player.
  - The whole body stays below the wing boxes, the head's reach and the breath cloud's box.
  - To build: obsidian for the hole's east wall (5, Y0..Y0+1, 0), since each blast is 2 blocks away and would crater end stone (3 obsidian in all). Then a sim test of three blasts with block damage before live.
  - **But measure first.** Live oracle bodies at the perch:
    - END-11 perch 1: Y0+4.82 (the pit just clear of the wing box);
    - END-10: Y0+3.16. The wing box then reaches down to Y0+1.16, below even a 2-deep hole.
    - END-10's body is more than 1 block under where the landing should stop, so this fountain model is incomplete too.
  - Next bench (on i1, between attempts): many natural perches, logging each body's height and the server-side velocity of a player standing at candidate stances (pit standing and crouched, a 2-deep and a 3-deep hole). The stance comes from that data.

## The one-cycle plan v2 (2026-11-06, from the bench landings)

The user's method: get to land (mine out or bridge), place the obsidian at the fountain first, watch for the perch while
dodging the breath, pearl in when it perches, then a timed bed script. A worn pumpkin removes enderman look avoidance.

**The budget.** Only damage taken while SITTING counts toward the 50 that sends the dragon off its perch
(`damagePart`). Damage during LANDING and TAKEOFF counts in full but not toward that 50. With the hurt cooldown at
10 ticks, one perch can take:
- landing strikes, then sitting beds up to just past 50, then takeoff beds.

**What the bench landings show** (live/end/landing_window.py on bench/natural-1027.jsonl; 3 natural landings, the
stance at 2.5 1.5, Y0 62):

| | landing ticks -4 to -1, head over the S spot | sitting, head stays east (perch 2) | sitting, head spins away (perches 0, 1) |
|---|---|---|---|
| bed at S (6.5, Y0+3.5, 0.5) | 44-54 | ~60 | 34 at tick 0, then under 15 |
| bed at W (6.5, Y0+2.5, 2.5) | 30-39 | ~41 | 44 at tick 0, then under 25 |

- In every landing the head sweeps around the pillar (west, north, then east) and crosses the S spot on its last
  3-4 ticks, Y0+5 to 6 high. A bed already placed at S and clicked then takes about 50, uncounted.
- Then: W (~41, under 50, it stays), S (~60, it lifts off), one more as it rises (~40) gives about 190. One more bed
  reaches 200 (the kit holds 7).
- **The open part is the strike's timing:** a 3-4 tick window. LandingPhase.clientTick puts 8 dragon-breath particles
  at the head every tick of LANDING, none once it sits. `landing_frames_bench.py` (per-tick frames from the stance,
  labelled with the oracle head) tests a purple-near-S detector for a 1-tick-step strike prim.
- **The head spin:** in 2 of 3 landings the head swung away within 3 ticks of sitting, with the player between body and
  head (stance 2.5 1.5). Try the stance (2.5, 0.5) and a stance west of the body; the bench tells which keeps it east.
- **Pearl in:** `pearl_in` throws a steep lob (~4.5 s) into the pit. Throw it at the landing glide, or at PERCHED when
  within 20 blocks (the dragon stays while a player is within 20).

### Landing-strike detector: first data (2026-11-07)

- `live/end/landing_frames_bench.py` now forces natural landing approaches (`--land`, DragonPhase 2) and steps in lockstep
  (`lockstep: True`, `await_frame` on 1-tick steps).
- **The first run's frames are useless.** It stepped server-only, so the client rendered a frozen world: no dragon in any
  frame.
- **frames-0533 has 3 landings with real frames**, labelled with the oracle head and the S damage per tick.
- **Purple doesn't track the head.** Breath purple in screen windows stays at 1-2% through a landing (the puffs linger),
  whatever the head does (live/end/strike_analysis.py).
- **The landing pattern varies.** frames-0533 perch 0 had the strong S window mid-landing (33-42) and after sitting
  (40-56), not on its last ticks.
- **The wings shove the stance.** During the landing they pushed the bench player out of the stance, from 2.5 0.5 to
  2.1 1.6.
- **Simple head-region features fail** (live/end/head_features.py, frames-0533, 1912 frames, 21 strike ticks):
  - strike ticks have about 5x the bright magenta (the eyes) and 2x the edges of the rest;
  - but the best threshold rule catches only 1 of 21, with 27 false alarms.
- **Next for the detector:** a learned head detector on crops (label: S damage >= 35), with many more bench landings,
  at the stance and pitch the strike would use.
- **Until then:** the perch burst at the roar (END-15: 93) plus pearl_in stays the live plan.


### END-19 and END-20: clouds, pillars, pearls (2026-11-07)

- **Both died the same way.**
  - A breath cloud lay under the pilot, `pillar n=1` came back `pillar_missed` after a 1.4-1.5 block slide, and the next
    breath ticks killed it (END-19 by the fountain, 10 -> 5 -> 0; END-20 26 out, 8 -> 2 -> 0). END-17 died the same way
    with stepping taps.
  - Cause (source): a breath tick's damage names the dragon as the attacker, so each tick knocks the player away from it
    (0.4 sideways and a hop). The pillar's settle, support look and jump take about the cloud's 20-tick re-hit delay, so
    the next tick lands mid-jump and carries the player off the block.
  - Fix 2120a33: every cloud note (FIREBALL BURST, HURT, breath_check) and the goal say sprint 6+ blocks out, toward a
    clear side or away from the dragon; never pillar in a cloud. In the pit, breath_check says move to a clear pit cell.
- **DROP AHEAD over flat end stone (END-19's escape, END-20's run_in).**
  - The probe trace (`live/logs/probe_trace-i1.jsonl`, written by next_run) shows the feet moved between the look-ahead's
    reads: END-19 a knockback hop (y 61.0 -> 61.275, 0.2 sideways), END-20 airborne after a knockback. Each hit is judged
    from the position read with it, so a top face read from a moved position looked like a side face.
  - Fix 4231256: a look-ahead that found a drop while the feet moved more than 0.05 across its reads lands and looks
    again (up to 2 times). Fix b729bc7 + 33a78c0: End escapes and run_in within 24 blocks of the pillar (feet at most 8
    above the pit floor) skip the gap look-ahead; there is no void there.
- **END-21 and END-22: the same death, further out.**
  - END-21 (31 out): the escape sprint jumped a one-block step; the next look-ahead read both looks from the top of the
    jump (y 61.753, the world frozen, so the feet did not move between them) and judged flat end stone a drop. Fix
    6e46364: reads taken between whole-block heights also count as unsteady (land, look again).
  - END-22 (25 out, an escape decided while hurt): the look-ahead met a one-deep dip's far wall (a side face) and stopped
    the escape in the cloud, 14 -> 8 -> 3 -> dead. Fix ec53fd7: the escape zone is now 48 (inside the obsidian towers),
    since the watch spots at 25-30 out are where the clouds land.
  - END-23 was restarted in place onto ec53fd7 on the platform (with RSG_END_LOOK_BAND=0 exported: a restart from a plain
    shell loses the loop's environment, and END-21's restart ran with the look band on).
- **END-23: the wide zone's own failure.** Its first cloud escape worked (out at 5 HP, a 4-block step down), but then a
  130-tick sprint east from 36 out ran with no look-ahead (the zone was judged once, at the start), past the towers and
  off the island's east edge: y 58 -> 30, dead. Fix 48e82f3: the zone is judged from the feet each segment, and only for
  an escape's first 30 ticks; the goal says the island's edge can come before 64 out.
- **END-24: a third look-ahead misread, from interpolation.** Steady, whole-block reads, yet F3's targeted block lay
  0.1-0.3 ahead of the XYZ: frozen mid-sprint in lockstep, the client draws the camera between the last two ticks'
  positions. Fix 29911e9: a drop result waits for the feet to come to rest (`settle`) and looks again if they were still
  moving. END-24 was restarted onto it at 08:31.
- **Healing out of reach (END-24, END-26).** END-24 died watching while hurt; goal a69d5a5: under 12, heal past 64 out
  (it targets only players within 64 of the fountain that it can see) or in a closed shelter. END-26's first shelter
  heal worked (5 -> 15), its second box had an open top ("roof uncertain"): shot into, the cloud filled the box, dead.
  Fix 5013ab2: the roof is checked by looking straight up and reported NOT BUILT when open; the goal says stay in a
  shelter only with the roof built, and prefers going out past 64.
- **Correction: no 64-block safe zone (END-27).** END-27 was shot by the arrival platform, 95 out. The holding pattern
  picks its strafe target with getNearestPlayer(conditions, podium) and no attacker, which applies no range and no
  line-of-sight test; distance only makes a strafe rarer (d0 = dist^2/512 in nextInt(|d0|+2)), and the shot needs the
  dragon within 64 of the player and seeing it. The goal (43be084) now says heal unseen, in a shelter with its roof built.
- **END-28: the roofed shelter heal works; a blind escape stalled at a step.** "roof built (checked overhead)", healed 5
  -> 20 unseen. Back at the fountain a cloud, two good escapes, then a 15-tick sprint met a one-block step and did not
  move (no look-ahead, so nothing jumped it): 10 -> 4 -> dead. Fix 7d5b0bf: a blind escape holds jump.
- **The pilot never saw the plan's tail or the restart notes (found 09:30).** The End goal had grown to 12.3k, over the
  12000 goal-line cut by itself, so step 4's bed burst and step 5 were cut since a69d5a5; and restart_run.sh passed the
  carry note's path as given (relative), the run starts in rsg-agent/, so every End restart that night ran with no note
  at all. Fixes 13ea352 (GOAL_CHARS 20000, the End goal trimmed to 11.1k, a test that a restarted goal keeps its plan and
  an 8k note) and restart_run.sh (absolute path; a missing note is refused). i2's restore used an absolute path, but its
  13.9k goal lost the note's last ~2000 chars at the old cut.
- **END-29: the first perch burst of the loop.** run_in reached the pit (31 blocks, crouched) as the dragon came down; the
  pilot saw the landing itself (wait_perch did not report PERCHED), and bed_bomb n=3 took it 197 -> 152 -> 112 (the third
  bed as it lifted; the crystals then healed it). slots=2,4,5,8 was refused by the parser ("bad word"): fixed 250495a (a
  slot-list argument). It died later: back into the pit while a cloud lingered (16 -> 9), out, then ate at another
  cloud's edge (9 -> 3 -> dead): 8ac26cf refuses a long End use with purple straight below.
- **END-30: killed by my restart.** Stopped mid-`bridge n=8`, crouched and backing at its bridge's void edge;
  restart_run.sh saw it on a block and went ahead, the stopped harness left back held with the crouch gone, and when the
  new run's start-up let the world tick it walked off into the void. restart_run.sh now refuses while sneaking and calls
  input.release_all after the stop. In-place restarts are only for clearly idle moments (standing, no action running).
- **END-31 to END-33.** END-31 died against an obsidian tower that blocked its way out of a cloud (goal fa4d65a: watch
  8+ blocks from any tower). END-32 survived its whole hour (clouds, a void fall saved by pearl_down) but saw no perch.
  END-33: goto_cell's no-look-ahead taps walked it off its bridge's end into the void (fix bd70788: the taps first look
  at the target cell's floor).
- **END-34 (57 min): hid too slowly.** At 9 HP, out of a cloud, it dug stairs dy=-3 to heal unseen: 7 s in the open, hit
  9 -> 5 -> dead. Goal b215a13: cover fast with shelter window=false (~3 s), never stairs down to hide. (A two-deep hole
  with a lid is not possible: mine_target refuses the block underfoot, and the lid cell has no face to place against.)
- **END-35, END-36.** END-35 was wing-flung to y 87 and held a water bucket (use ticks=90) instead of pearl_down: dead
  (3062c15: the IN THE AIR note says why the bucket misses). END-36's closed shelter placed 7 of 8 walls, the call's wait
  ran on in the open box, a burst came through the gap and the cloud filled it (1ca0e85: a closed shelter that is not
  closed fails as direct.shelter_open and the rest of the call does not run).
- **END-37: breath_check was not free.** Hit by a burst, it called breath_check first (its text said no game time):
  15 -> 9 during it, dead on the way out. Measured across the night: 5-31 ticks per breath_check (median ~13), because
  under lockstep every read after a camera turn passes a tick (the crosshair follows a turn on the next tick). The
  frames need no crosshair and a capture already waits for the turn to render: d0ab36e turns and captures with one read.
  That was not enough (END-38: a breath_check alone still took 10 ticks): outside a frozen read the world runs in real
  time during a call, and the turns and captures take ~0.5 s. bd4518e runs the views with the world frozen: measured
  live on END-40, a breath_check took 0.1 s IGT (~2 ticks).
- **Healing at low health (END-38, END-39).** Both died in closed shelters (roof checked, walls whole): a burst near the
  box puts its cloud on you inside, and a one-block box is a trap (breath_check misses purple in the dark box). Tally:
  shelters 4 deaths (END-26, 36, 38, 39), 2 heals; standing still hurt near the fountain 4 deaths (END-20, 21, 22, 24).
  Goal f59970f: under 12, heal far and moving (50-70 out in short looking moves, dodge each shot, eat as you go);
  a shelter only at 4 health or less right after a shot. END-39 also showed the pearl_down clutch working (thrown from
  y 76, landed at 1 HP).
- **END-40 to END-43.** END-40 healed far once, then a hit on the second retreat. END-41: a wing fling to y 92 at 2 HP
  against a tower (the third fling death of the loop). END-42 lasted 47 min and ate all 20 beef, then could not heal
  (fd9ed93: 64 more beef in the kit, container.20). END-43: "look_at; move" out of a cloud, a breath tick during the turn
  stopped the call as "still losing health" before the move: 193d50f lets a turn or hotbar pick lead into the next
  action in a call decided while hurt.
- **Perches were never heard, and a missed perch ends in a charge (END-44, END-45).** END-44 lived out its budget (82
  min, full health) through 9 sits (~100 ticks each) and wait_perch reported none: each call restarted its wingbeat run,
  and 20-60 tick waits cannot reach PERCH_POLLS=3 (3d7baf5: the run carries over back-to-back calls). END-45 showed what
  follows a perch the player is not within 20 of: SittingScanning ends after 100 ticks in CHARGING_PLAYER at the nearest
  player within 150, not a takeoff; the charge flung it 53 blocks onto a tower (the END-35, END-41 flings likely the
  same). e1604ff: the goal and the PERCHED note say in within 20 at once, or sprint sideways about 4 s after it sits.
- **Why perches were never heard (END-46 frame probe).** The per-poll wingbeat trace (2187ad5) showed the flap absent
  at every poll through 5 sits, while the pilot (reading the image) kept seeing "Dragon flaps". The live subtitle reader
  on END-46's frame read "Dragon roars", "Dragon flaps", "Footsteps", "Player hurts" exactly, but returned the reading
  low_confidence: it caps the whole reading below the floor when any other entry in the box is unreadable (absence
  unproven), and Snapshot.subtitles drops a capped reading. So wait_perch (and shot_heard) saw no subtitles whenever one
  entry was faded or damaged, which in the End is most of the time. 47ecf51: heard_lines takes the present lines from
  the reading itself (they are exact: sure for spotting a sound).
- **With perches heard (END-46 continuation, 47ecf51).** 23 PERCHED reports over 8 sits: 11 in sitting_scanning, 6 in
  sitting_flaming, 3 in the landing (useful early), 3 false (flight, a charge). One run_in reached the pit and bed_bomb
  took the dragon 197 -> 149 -> 134 (the second burst of the loop), but only two beds were in the hotbar. Next blockers:
  (1) restock the hotbar's beds from the inventory between perches; (2) run_in's leg toward (1, -5) made no progress
  twice from about (2, 61, -8) with no look-ahead stop: a body-height block on that leg (fire, an enderman?) to find.
- **END-48: the shield blocks the bomb's own aim.** bed_setup: column 5,65,1 and 5,66,1, shield 4,65,0, stance pit cell
  2,64,0 (feet 64). bed_bomb at a perch: "the S spot is not in view (aimed at minecraft:obsidian (4, 65, 0))" three times.
  From the stance eye (65.27 crouched, 65.62 standing) the line to S (6.5, Y0+3.5, 0.5) crosses x 4 at about 65.7-66.0,
  inside the shield block (65-66). END-29 and the 18:27 continuation bombed fine, so the layout's heights against Y0
  need a sim check across fountain heights (the shield one lower, or the aim standing / from the pit's other cell).
  Found: every aim is solved for the standing eye, and the pilot waits crouched (as the goal says); from the crouched
  eye the S ray clears the shield top by 0.01 and lands on it. e9667c3: bed_bomb lets go of the crouch first (sim
  reproduces the miss from a crouch without it).
- **END-49: the layout one block above the pit (corrected: a hand-placed shield).** bed_setup had failed (no ground
  under the shield cell at 4,62,0 and its cobblestone fill did not go in); the pilot then placed cobblestone and the
  obsidian by hand, one block too high (4,64,0). Goal: if bed_setup fails, fix what it names and rerun it, never build
  by hand. Still to do in the sim: bed_setup's fill of a missing ground block under the shield. Original notes: With e9667c3, bed_bomb still missed: "S spot is not in view
  (aimed at obsidian (4, 64, 0))". The stance (pit cell, feet 62) gives Y0 61, so the shield should be at 63, but
  bed_setup put it on the ground there, at 64: the ground east of the ring is a block higher on this fountain. With the
  whole layout a block high, the line from the stance eye to S passes through the shield even standing. Fix to design
  and sim-check: bed_setup sinks the shield and column to the pit's heights (dig the end stone at Y0+2 first), or
  bed_bomb aims from bed_setup's own Y0 and a stance that sees over the shield.
  run_in also stalled again on its leg to (1, -5) (now from 0.3, 66.3, -5.3): the third such stall.
- **END-50: a heard perch, run in from the north into the flame.** PERCHED was reported at the sit with the pilot
  21.6 north of the pillar (off the east line). Its run_in reached 7 north of the pillar as the dragon roared at it
  (sitting_attacking, head turned north) and then breathed (sitting_flaming) onto the north lane: 20 -> 15 -> 10 -> 4 ->
  dead. The design needs the head east (over the column): it sits facing the player it saw, so only a run-in from the
  east watch spot works. 7dd17ef: run in only from the east; at a perch caught off the east line, dodge and get back.
- **END-51: an uneven fountain (next work block).** bed_setup met holes (the column's bottom 5,62,1 not in view, "no
  ground for bed W: the ground at 5,61,2 is missing and cobblestone could not go there"); run_in ended a step short of
  the stance twice ("not settled in the cell 2,0 (now at 2.13 61.0 1.22)", then DROP AHEAD); at the perch bed_bomb found
  "no bed left in the hotbar" (the four hotbar beds gone or moved before the first bomb). To do, in the sim with uneven
  ground round the ring: bed_setup's hole filling (cobblestone from wherever it is), run_in's last step into the stance,
  and the hotbar beds (bed_bomb names the bed count it sees, and a restock action before the perch).
- **END-51 continued: the dragon's head ate 7 beds, and why W was gone (fixed).** At two perches (sitting_flaming,
  the head east over the column, as designed) bed_bomb reported "no bed left in the hotbar" twice. The oracle shows the
  beds going 7 -> 3 -> 0, one every 4-8 ticks, the dragon at 200 and the player at 20: no bed exploded. Each was placed
  on S ("Block placed", then "Block broken") and removed the next tick. A perched dragon breaks every non-immune block
  its head, neck and body boxes touch (1.16.1 EnderDragon.checkWalls); sitting, the head hangs 6.5 out and 1 below its
  back, and this dragon sat low enough for the head or neck to reach S's layer (Y0+3). bed_bomb read each eaten bed as
  a slot that held none and went on to the next.
  W was not used because bed_setup had itself put an obsidian on W's foot (5,62,2): the pilot had turned sneak on two
  decisions before, and bed_setup ran crouched (oracle: sneak true through it) with every aim solved for the standing
  eye. The second obsidian met the column bottom's south side 0.35 lower and went into the cell south of it (bed_setup
  then failed "the column's bottom at 5,62,1 was not in view"). The rerun read W's ground as missing (the obsidian
  covered its top) and settled for S. The kit's iron pickaxe cannot mine obsidian (motor.unbreakable; the pilot's 200
  ticks of attack did nothing).
  Fixes: bed_bomb stops at the first eaten bed (the slot emptied, nothing at the foot) and keeps the rest, saying why
  and what W needs; _end_stance stands up for both bed actions (sneak mode or a pinned key); bed_setup mines a block in
  W's cell, or names an obsidian there. The sim's perched dragon now breaks blocks in its head box (dragon.py
  _break_blocks), and three sim tests replay END-51 (each fails on the old code with the live message).
  Still open: a dragon that sits this low eats any bed on S, so the first bed should be W whenever W is clear, and the
  pilot cannot see the dragon's height. A low perch is now one bed lost, not all of them.
- **END-52 (5e8c78d): 80 HP in one perch, then a bed it could not see.** Perch 1: bed 1 (W) 197 -> 168, bed 2
  (S) -> 119, bed 3 eaten on S and the rest kept (the 5e8c78d stop working live). The crystals healed it back to 197
  before the next perch it was bombed at: a partial bomb is undone, the one-cycle must take all 200 in one perch.
  Perch 2: heard from 28 out (beyond the 20-block roar), the charge knocked the run-in 7 blocks off the lane into a
  two-deep dip (20 -> 11); 4d1876b: run_in pillars one block out of a dip (sim replay fails on the old code).
  Perch 3: S 197 -> 147, then a bed eaten; the next bomb placed a bed on S that stayed, but its check aimed 0.3 up the
  bed's west face, and from the stance cell's east edge (x 2.8) that ray grazes the shield's top: "no bed left in
  the hotbar" with the bed standing. The pilot clicked it by hand, retraced and was caught by the dragon (18 -> 1),
  dead. Fix: the check aims 0.42 up first (then 0.5, 0.3); the sim replays the stance's east edge.
- **The pearl into the pit hits a perched dragon (END-20).**
  - Thrown as the dragon spread its wings low over the column (91 ticks of flight), the pilot ended 24 blocks east.
  - Geometry: sitting, the body box (5 wide, from ~4 above the pit floor) covers the whole pit, so a steep pearl into the
    pit then passes through it; a pearl that hits an entity teleports the thrower there, beside the wings.
  - Goal (33a78c0): throw it early, while the dragon is still well out; never once it is low over the column or sitting.
- **Wing shove by stance** (`live/end/wing_zone.py`, 9 bench perches, vanilla wing boxes): a player standing on the pit
  floor was never inside a wing box (landing, sitting, takeoff); the ground cells around the ring were inside on 87% of
  sitting ticks and 3-5% of landing ticks. END-10's live dragon sat 1.7 blocks lower and did reach the pit, so crouch
  there; never jump or pillar in the pit during a perch.

## Next

1. A live attempt with the W+S layout and the east-axis watch spot.
2. Landing-strike perception: purple particles at the head, per tick in lockstep, from the pit, aimed at the S bed placed beforehand. A bed below the head's box survives the landing, because the dragon destroys only blocks inside its head, neck and body boxes.
