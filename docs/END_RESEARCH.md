# End one-cycle: research log

The user (2026-11-08): "enter full research loop". Each idea goes round the same loop: mechanics and speedrun
practice, our own runs' numbers, a hypothesis, a sim or bench test, a live check, and an entry here. Live failures and
their fixes stay in END_HARNESS.md; this file holds the questions that decide the design.

Operator rules: benches run on EC2 only, on a world spoiled for runs (it is never resumed as a run); oracle data never
reaches the pilot.

## Q1. Why no kill yet: the perch budget

**Evidence**
- Best single perches: END-15 93 HP; END-52 80 (197 -> 168 -> 119), with a third bed eaten.
- The end crystals heal the dragon between perches. END-52 was back at 197 by its next bombed perch, so a partial
  bomb is undone. The kill has to come in one perch, about 200 HP.
- 1.16.1: damage taken while SITTING adds to sittingDamageReceived, and over 50 the dragon takes off. Damage taken
  while LANDING or in TAKEOFF counts in full and not toward the 50 (END_HARNESS.md, plan v2).
- Our bomb is on a sitting dragon from W/S, 5 east of the pillar. Budget: about 41 (W, stays), 60 (S, lifts off),
  then about 40 as it rises. About 140 at best, 190 with every bed perfect.

**Speedrun practice** ([SRMC guide](https://speedrunmc.netlify.app/guide/end_fight); speedrun.com and r/MinecraftSpeedrun
threads)
- One obsidian on the portal structure's highest bedrock; stand in the portal centre, behind a bedrock pillar for cover.
- Wait until the dragon "snaps to the portal", then place-and-pop beds on that obsidian, timed to the head. 4-7 beds.
- Some sources say the blasts' knockback keeps her from completing the perch.

**H1.** Beds on the pillar top (on one obsidian) hit the landing and early-sitting head over a wider window than S. If
each blast's knockback holds the dragon in LANDING, the damage is uncapped and 4-7 beds kill in one perch.

**E0 (offline, done 2026-11-08):** live/end/landing_spots.py on the 3 recorded natural landings
(bench/natural-1027.jsonl). Each spot is scored as the damage to the head per landing tick (power-5 explosion, full
exposure: an upper bound).

| spot | landing ticks >= 25 | >= 40 | best landing hit | best early sitting |
|---|---|---|---|---|
| S (6, Y0+3, 0), ours | 6-7 | 3-4 (the last ones) | 49-54 | 34-61 |
| W (6, Y0+2, 2), ours | 4 | 0 | 36-39 | 41-46 |
| P6n (obsidian on the pillar top, pillow N) | 20-26 | 2-5 | 50-55 (~14 ticks before the sit) | 15-18 |
| P6e (pillow E) | 14-21 | 2-3 | 54-60 | 22-23 |

- The pillar top gives a window of about a second at 25-40 a bed. S gives 3-4 ticks.
- A strike timed to +/-10 ticks is in reach of a lockstep pilot; +/-2 is not.
- Natural landings carry no knockback, though. Whether a blast pushes the dragon back into another approach is what E1
  measures.

**E1 (bench, written, to run when the End loop next pauses):** live/end/pillar_bed_bench.py.
- Setup: obsidian on the pillar top; the player in the pit with resistance V.
- Per forced landing: power-5 blasts at the spot from the snap, every 10 ticks, 7 times; plus one bed set at the
  snap to see whether the head breaks it.
- Logged: damage per blast, phase changes (does it take off at 50 sitting? does knockback hold it in landing?), the
  head's path.
- Runs: P6n, P6e and S (the control); then offsets before the snap (the approach) if the data says so.
- Player exposure for the stance behind the pillar: layout_check.py, offline.

**E1b (offline, done 2026-11-08):** live/end/pillar_cover.py (fountain model and exposure rays from
bed_cover_search.py).
- **Player damage.** With the pillow on the far side of the pillar from the player, the pillar and the obsidian take
  every exposure ray: 1 HP (Easy) per bed from the pit and ring cells on the near side. This matches the guide's
  "stand behind a pillar". Facing the pillar from our east stance places the pillow west.
- **Placement.** No stance in or around the pit can click the obsidian's top face: it is at Y0+6, the pit eye at
  Y0+2.6 and the ring eye at Y0+3.6. A first version of the check forgot that a top face must be clicked from above.
  So either the guide's "highest bedrock" means something else, or the runner stands higher.
- E1 sets blocks with commands, so it measures the dragon's side either way. If the pillar-top region wins, placement is
  the next question; a bed floating beside the pillar's top block (clicked on its side face) is the placeable
  alternative to test.

**E1 result (bench, 2026-11-08 01:19, P6n from the snap; bench/pillar-P6n-0119.jsonl, END-53's spoiled world, 3
forced landings):**
- The bed set at the snap was broken all 3 times: the sitting body covers the pillar top.
- At the snap the head was 6.0-6.6 from the spot, on the far side from the player (west, with the player east). Each
  blast did 16-20.
- After 3-4 blasts (more than 50 sitting) it took off, and left the region within 6-7 ticks (holding_pattern, the head
  18+ away); the later blasts did nothing.
- Totals 40, 36, 51. Not the speedrun picture: the pillar top after the sit is useless (eaten, far, short). E0 already
  put the strong window during the LANDING (about 14 ticks before the sit), which is E1.2.

**E1.2 result (bench, 2026-11-08 01:20, P6n, landing strikes; bench/pillar-P6n-land-0120.jsonl):** the first blast
on the first landing tick with the head within 4.5, then every 10 ticks, 7 blasts.
- **Held in landing.** In all 3 landings the dragon never sat: 70 ticks in the LANDING phase through 7 blasts. Its
  damage stayed uncapped (no 50 rule), and the bed set at the start stayed (not eaten). The speedrun claim holds: the
  blasts' knockback keeps her from completing the perch.
- **Strong first pair:** 39+31, 24+23, 43+31.
- **The catch:** each blast also pushed it farther out. The head went from about 3 to about 9.5, and the fixed 10-tick
  blasts decayed to 3-5. Totals 85, 80, 109.
- So the next bed must go off when the head comes back close, not on a clock. Runners "place, pop" as she
  re-approaches.

**E1.3 result (bench, 2026-11-08 01:21, P6n, landing strikes following the head; bench/pillar-P6n-adapt-0121.jsonl):
A ONE-LANDING KILL.**
- Blasts at ticks 0, 10, 45, 83, 93, 103, 138 did 31, 28, 28, 36, 38, 33, 18: 200 -> dying at tick 138.
- The dragon stayed in LANDING throughout (about 7 s), pushed out by each blast and coming back within 4.5 each time.
- 7 beds: the guide's 4-7.
- One sample; replications (--no-kill, 4 landings on bench world BENCH-E13-1) are running.

**E1.3 replicated (bench world BENCH-E13-1, 01:24, --no-kill, 4 landings; bench/pillar-P6n-adapt-0124.jsonl): 4 of 4.**
- Head-following blasts at P6n held the dragon in LANDING for 270-350 ticks each time.
- 12 blasts of 25-53 (mean about 36) took 419-448 in all. The first 5 took 170, 180, 188, 188; the first 6 took 207,
  213, 225, 222. With E1.3, 5 of 5 landings: about 6 beds kill in about 5-6.5 s.
- It sat only once the 12 blasts were spent.
- **The rhythm repeats.** Blast ticks 0, 10, 45, 83, 93, 103, 138 in E1.3 and in landings 1 and 3; the other two were
  close (0, 36, 46, 82, 93 and 0, 10, 73, 84, 119). After a push the dragon's way back is nearly deterministic, so after
  a well-timed first blast a fixed schedule may do without seeing the head (E1.5).

**E1.4 (bench, 01:26, B4ne, the placeable spot beside the pillar's top block, head-following, 3 landings;
bench/pillar-B4ne-adapt-0126.jsonl):** the first blasts took 192 after 5 (227 after 6), 217 after 7, and 188 after 6
(235 after 7), each 16-51. About 6-7 beds kill, close to P6n, from a spot placed with no helper block. Held in landing
throughout.

**E1.5 (bench, 01:26, P6n, a FIXED schedule 0, 10, 45, 83, 93, 103, 138 after the first blast, 3 landings;
bench/pillar-P6n-sched-0126.jsonl):** 7 blasts took 228, 196 and 197: a kill, or within a few HP of one, so an 8th bed
finishes it. **After a well-timed first blast the rest can go on a clock: perception is needed only for the first
strike.**

**Design now (to build):** a landing_bomb action.
1. Before the perch: the stance and any cover blocks (Q3b).
2. At the first strike (Q4): place-and-pop a bed at B4ne (clicked on the pillar's top block's north face, facing east).
3. Then on the schedule 10, 45, 83, 93, 103, 138, ~175: 8 beds in the hotbar.

**What it takes live (the next questions):**
- **Q3, placement and cover.** P6n needs a bed on top of an obsidian on the pillar top. Its top face is not clickable
  from the pit (E1b), and a spot shielded by the pillar is hidden from the clicking eye. To find: a placeable spot near
  the pillar top whose head-following blasts are still strong, and a stance with cover from it (a placed shield, as the
  S layout has). Candidates: a bed beside the pillar's top block (E0: B4ne about as strong as P6), the player standing
  higher, or a pre-placed bed clicked from below (its head half overhangs; the bottom face is visible from the pit).
  - **First search (live/end/landing_place_search.py, offline).** The cells landing heads pass nearest (Y0+6-7, 1-2
    north of the pillar, on 3 recorded landings) float 2-3 blocks from any support: none can be placed with one helper
    block. Placeable ones exist lower. For example B4ne, a bed beside the pillar's top block with its pillow at
    (1, Y0+4, -1), is placed from the ground north-west by clicking the top block's north face while facing east, with no
    helper block. But the player takes 10-12 (Easy) a bed, unshielded: 7 beds would kill. Next: a shield search (as
    bed_cover_search did for S), and the bench's head-following strike at B4ne to compare with P6n.
  - **Cover search (live/end/b4_cover_search.py, offline): 16 covered setups, all with 2 obsidian.** For B4ne's
    explosion cell (1, Y0+4, -1), the cleanest:
    - stance: pit cell 1,2 (feet Y0+1), standing;
    - bed: on the pillar's top block's east face, facing north (click reach about 2.8, over the wall);
    - shield: obsidian at (1, Y0+1, 1) and (1, Y0+2, 1), a 2-high wall in the pit cell north of the stance;
    - player: about 2 a bed (Easy).
    Equivalents: pit stance -1.5,-0.5 with a wall at -1,-1; pit stance -0.5,-0.5 crouched with a wall at 0,-1 (bed on
    the north face, facing east). wing_zone.py found the pit floor never in a wing box during landings.
  - **E2 (bench, 01:29, B4ne from pit cell 1,2 behind the wall, player exposed, 2 landings;
    bench/pillar-B4ne-E2-0129.jsonl).**
    - Cover confirmed: 2-3 a blast to the player (20 -> 17-18), regained with food.
    - The dragon took only 144 and 166 in 8 blasts. Many blasts did 3-7, the body-part rule (damage/4 + 1), so the
      head did not take them.
    - The approach followed the player: with the player south, the dragon came in from the south and its head passed
      about 3 above the spot. In E1.4 (player east) it came from the west, the head sweeping over the pillar top to the
      spot.
    - **The spot must be chosen with the stance** (1.16 DragonLandingApproachPhase picks the path's last node from the
      nearest player's direction).
  - **E2b (bench, 01:31, B4nw from pit cell 2,-1 behind a wall at (1, Y0+1..2, -1), exposed, 3 landings;
    bench/pillar-B4nw-E2b-0131.jsonl).**
    - One landing died in 5 blasts (40+32+49+31+48); the other two took only 125 and 148 in 8.
    - The approach direction varied with the player fixed: one from the west, two from the east.
    - Cover held: 2-3 a blast.
  - **So far:**

    | spot | landings killed (<= 8 head-following blasts) | placeable from the pit? |
    |---|---|---|
    | pillar top on obsidian (P6n) | 5 of 5, from any direction | no |
    | B4ne | 3 of 3 from the west, 0 of 2 from the south | yes |
    | B4nw | 1 of 3 | yes |

    The head always passes over the pillar's top, so P6n works from every direction. The diagonal spots beside it
    depend on the direction.
  - **E3 (bench, 01:33, the existing S layout: column, shield, pit stance 2.5,0.5, player exposed, landing strikes
    following the head; bench/pillar-S-E3-0133.jsonl).**
    - Two strong landing blasts (39+28, 46+31). Then the head did not come back near S, which is 6 east of the pillar,
      off its way back. It sat at tick 78-83; the sitting and takeoff blasts added about 40 each. Totals 143 and 159.
    - Third landing: the head never came within reach in the landing; 89.
    - Cover excellent: 1 a blast.
    - Landing-timed S roughly doubles the old perch (80-93) but does not kill. The pull-back after each blast always
      heads for the pillar's top.
  - **Caveat.** E1.4, E2, E2b and E3 ran with a leftover obsidian on the pillar's top (from the P6n runs), which
    raised the landing target by one. I then also mis-cleared the bench world (assumed Y0 62, it is 63) and restored
    the pillar before E4.
  - **E4 result (bench, 01:36-02:00, the clean pillar, pit stance 2.5,0.5, 8 spots x 3 landings, head-following, up
    to 8 blasts; bench/sweep-*.jsonl): 24 of 24 landings killed, each in 5-7 blasts** (236-317 over 8):

    | spot | blasts to kill (3 landings) |
    |---|---|
    | B4ee | 7, 6, 5 |
    | B4ne | 7, 6, 7 |
    | B4nn | 7, 6, 7 |
    | B4nw | 7, 7, 7 |
    | B4se | 6, 6, 7 |
    | B4ss | 6, 5, 7 |
    | B4sw | 7, 7, 7 |
    | B4ww | 6, 6, 6 |

    - The direction-dependence of E2 and E2b was most likely the leftover obsidian on the pillar's top: it raised the
      landing target by one, and the head passed about 1 higher over these spots.
    - On a natural pillar, a bed beside the top block (placeable from the pit) is as good as the speedrun spot.
  - **E2c result (bench, 01:40, the clean pillar, player exposed, 3 landings each; bench/cover-0140-*.jsonl): 6 of 6
    killed.**

    | design | blasts to kill | player min HP |
    |---|---|---|
    | (a) pit 1.5,2.5, wall at (1, Y0+1..2, 1); bed on the top block's east face facing north (B4en) | 6, 6, 7 | 17 |
    | (b) pit 2.5,-0.5, wall at (1, Y0+1..2, -1); bed on the top block's north face facing west (B4nw) | 7, 7, 6 | 16 |

    Player HP is from 20, with food.
  - **Validated on the bench: spot, cover, and the head-following kill.** Open: the first strike's timing (Q4) and real
    place-and-pop (aim, place, re-aim, use) at that rhythm.
  - **The first strike could be the pilot's call, by sight.** The harness runs in pure lockstep: the world is frozen
    while the pilot decides. A watch action stepping a few ticks at a time near the end of the landing can show it
    the frame, and it strikes when the dragon is over the pillar's top; the rest goes on the clock (E1.5).
  - **E6 result (bench, 01:45, design (a), the fixed P6n schedule after the first strike, 3 landings at each trigger;
    bench/e6-*.jsonl): 4 of 9 killed.**

    | first strike at the head within | landings killed | totals |
    |---|---|---|
    | 6 | 1 of 3 | 68, 202, 199 |
    | 4.5 | 1 of 3 | 105, 249, 198 |
    | 3 | 2 of 3 | 244, 238, 187 |

    The head-following strike at the same design killed 6 of 6. **At the placeable spots a fixed schedule is not
    robust.**
  - **Return rhythms (live/end/rhythm.py).**
    - Design (a): 0, 10, 45-46, 83, 94-97, 129-130, 166-167 in all 3 cover landings.
    - The same cell from the east stance: either 0, 10, 44, ... or 0, 34-38, ...: two regimes, set by where the first
      blast leaves the head.
    - A clock cannot tell which regime it is in. **Each blast needs to see roughly whether the head is back near the
      pillar's top.**
    - In pure lockstep the pilot can make that call itself, stepping 3-5 ticks a look (the world frozen while it
      decides). The question is whether it is visible.
  - **E5 result (bench, 01:44, 2 natural landings, 571 frames from design (a)'s stance and look; bench/frames-e5-0144;
    live/end/strike_cue.py).**
    - By eye: far (about 20 out) the view up the pillar is empty and dark. Within about 8 the wings are overhead and the
      LANDING's magenta breath particles (at the head every tick) fill the view; 8 and 3 look much alike.
    - The magenta mask (boss bar and hotbar masked out):

      | head-to-spot distance | mean magenta px | largest blob |
      |---|---|---|
      | 0-3 | 1181 | 382 |
      | 3-4.5 | 966 | 285 |
      | 4.5-6 | 1047 | 246 |
      | 6-8 | 1214 | 256 |
      | 8-12 | 789 | 119 |
      | > 12 | 53 | 7 |

    - The cue says "the dragon is within about 8" cleanly. Its best single threshold catches every frame inside 4.5,
      but only 0.20 of its firings are inside 4.5.
  - **E7 result (bench, 01:51, design (a), every blast on the frame cue alone, 3 landings; bench/e7-0151.jsonl): 0 of
    3.**
    - Blasts went off with the head 6-12 out, 5-20 each: totals 86 and 74.
    - In one landing the cue fired with the head 33 out (other magenta in view): 0.
    - live/end/cue_delay.py: after the cue first fires, the head's closest approach comes 0-22 ticks later, and is
      often only 6-8. **Simple pixel cues cannot time single blasts.**
  - **E8 result (bench, 01:58, design (a), started on the coarse cue, then every 12, 18 or 24 ticks, 12 beds, 3 landings
    each; bench/e8-0158-g*.jsonl): 0 of 9**, at most 103. Several did nothing after the cue misfired far out.
  - **Where perception stands.** Head-timed landing blasts kill reliably (30 of 30). Fixed schedules (E6, E8) and
    pixel cues (E7) do not. Each blast has to land within a few ticks of the head's return within about 4.5.
  - **E9 (running): a learned head detector.**
    - Data (E9a): pillar_bed_bench --frames, 640x360 a tick from design (a)'s stance and look, labelled with the oracle
      head's distance to the spot, through 10 head-following landings (the real knockback dynamics).
    - Model (live/end/train_head_detector.py): a small CNN on 160x90 colour, P(head within 4.5 now) plus the distance.
      Validated on held-out landings.
    - Then E9b: the bench fires on the model alone; then landing_bomb or a watch action fires on it live.
  - **E9a (bench, 02:15, design (a), 10 head-following landings; bench/ds-0215/, 6249 frames, 369 MB):** 10 of 10
    killed in 6-7 again (the oracle-timed strike: 40 of 40 so far).
  - **E9 first model (head_det.pt; landings 0-7 to train, 8-9 to validate; 4980 train frames, 256 near):**
    - Best validation F1 0.43 at p >= 0.6 (precision 0.34, recall 0.59).
    - Its firings landed with the head at a median 4.9: 34% within 4.5, 76% within 6. The pixel cue's were mostly 6-12
      out.
  - **E9b result (bench, 02:3x, design (a), the detector alone, 10 blasts, 4 landings; bench/e9b-*.jsonl): 0 of 4, but
    144 and 174 in two.**
    - The other two lost the first strike to firings with the head 32-35 out, on the approach (false positives far out).
    - Better than the pixel cue (74-86), not yet reliable.
  - **E9c result (bench, 02:50, gated by the magenta cue >= 150 px, 12 blasts, 4 landings; bench/e9c-0250.jsonl): 1 of
    4.**
    - The kill was clean: blasts with the head at 2.2-5.2, killed in 6.
    - In the other three the gate removed the far false positives, but the detector fired once only. In two that firing
      came after the sit (no landing hold), and it never fired on the returns.
    - Now recall is the problem. **The model needs more data and motion.**
  - **E10 (running):**
    - Data: 20 more head-following landings (bench/ds2-*), the approach frames included as negatives.
    - Models: single-frame vs two-frame (the frame plus its difference from the previous tick's), trained on both sets,
      validated on held-out landings.
    - Then the gated in-the-loop test again.
  - **E10 data:** bench/ds2-0301, 10 more head-following landings (the bench hit a tick-step timeout after 10 of 20, EC2
    loaded), 5739 frames. The oracle-timed strike killed 10 of 10 again: **50 of 50 so far**.
  - **E10 models (both data sets, 9715 train frames with 500 near; val = the last 2 landings of each set, 2273 frames
    with 103 near):**

    | model | val F1 | precision | recall | firings with the head within 4.5 / 6 |
    |---|---|---|---|---|
    | single frame | 0.49 | 0.45 | 0.52 | 45% / 85% |
    | two frames (+ the difference from the previous tick's) | 0.52 | 0.43 | 0.66 | 43% / 80% |

    Both put the firings' median head distance at 4.6 (E9: 4.9). The two-frame model's recall is the better (recall
    failed E9c). E10b (running): the two-frame model gated by the magenta cue, 12 blasts, 4 landings.
  - **Bench gotcha (03:4x).** BENCH-E13-1's dragon died in the ds2 dataset run: --no-kill topped up only after a blast,
    and one blast can do 55. The exit portal then opened under the pit stance, and the next tp dropped the player
    through it (the end credits, read as "paused by a menu"). Now it tops up before any blast under 60. E10b runs on a
    fresh BENCH-E13-2.
  - **The live plan, once a detector is good enough: landing_strike ticks=N.**
    - The pilot calls it when a landing is heard or seen (the LANDING flaps every 16-26 ticks, the dragon coming down
      onto the fountain).
    - The skill steps the world a tick at a time in lockstep, runs the detector on each captured frame (CPU, about
      10-20 ms), and fires place-pick-pop whenever it says near, 10+ ticks apart, until the dragon's bar is empty or N
      runs out.
    - The pilot keeps setup, the start and safety; the tick-precise timing is code.
  - **E10b result (bench BENCH-E13-2, 03:5x, the two-frame detector gated, 12 blasts, 4 landings): 0 of 4; 121, 7,
    162, 156.** It fires too rarely (5-7 in 320 ticks against the oracle's 8 in about 200), some at 6-10 out. Three
    quarters of a kill on a good landing; not there yet. E11: 20 more landings of data (ds3) and a retrain.
  - **E11 data and model.**
    - ds3-0405: 20 landings, 12543 frames; the oracle-timed strike killed 20 of 20 (**70 of 70 in all**).
    - v3 (two-frame, all three sets: 20992 train frames with 1066 near; 3539 val with 140 near): val F1 0.55
      (precision 0.51, recall 0.59; epoch 8 reached 0.58).
    - Firings at a median 4.5 from the spot: 51% within 4.5, 84% within 6.
    - The in-loop test waits for instance 1 (END-54 runs live).
    - v4 (two-frame at 192x108, cosine schedule, 22 epochs, same data; ~/rsg/live/end/head_det_v4.pt):
      - Val F1 0.58 (precision 0.52, recall 0.66).
      - Firings at a median 4.5 from the spot: 52% within 4.5, 88% within 6.
      - Train loss fell to 0.13 while val F1 stayed flat from epoch 8: it overfits.
      - A small gain over v3. Neither has been tried in the loop, so v3 stays the default; v4 is selectable with
        RSG_LANDING_DETECTOR.
      - More data, or a target that changes smoothly with distance (regress the head's distance), is likelier to help
        than a bigger input. Live, the stance is reached too late anyway (END-58, Q2): timing comes first.
    - **The magenta gate was what blocked the in-loop detector (offline replay, 2026-11-08 ~08:40;
      live/end/strike_policy_eval.py, bench/policy_val_v3.jsonl).**
      - Setup: v3 run tick by tick, exactly as live, over the 6 held-out landings. That is 3539 frames with 46 oracle
        blasts, 40 of them follow-ups.
      - With the gate (150 px), P was 0 at almost every blast moment: 2 of 46 caught at P >= 0.8.
      - At blast moments the largest magenta blob is a median 20 px at 640x360 (quartiles 11 and 31). After a blast the
        smoke hides the breath, so the gate shut the detector exactly when the follow-ups were due.
      - Live frames are 1280x720 (about 4x the area): still mostly under 150. This explains E9c, E10b (0 of 4) and
        END-58's single firing.
      - Gate off, P >= 0.8, firing 10+ ticks apart: catches 91% of blast moments (100% of follow-ups).
        - The strike sequences fire 54 times, about 9 a landing against the oracle's 8: 31 within 4.5, 47 within 6,
          3 beyond 8.
        - The approach sequences (the head far) fire once in all.
      - Caveat: the replay follows the oracle's path, and the detector's own blasts would change it. E12 tests it in
        the loop.
    - **E12 result (bench, END-58's world, ~09:00, v3 ungated at P >= 0.8, 12 beds, 4 landings; bench/e12-*.jsonl):
      2 of 4, each killed in 6 blasts.** Totals 97, 146, 276, 291 (E10b gated: 0 of 4; 121, 7, 162, 156).
      - Landing 1: a far misfire at the start (the head 31 out), then the dragon sat and took off.
      - Landing 2: 9 blasts with the dragon held in the landing, but several 10-11 out.
      - Adopted (c250f8d): landing_head has no gate by default; a gate, when set, counts 640x360 pixels.
      - The bench player kept 20 health throughout (the wall). Live, END-58's strike cost 2 (20 -> 18): six blasts could
        cost about 12, still above landing_strike's stop at 8 only just.
    - **E12b (4 more landings, same settings): 1 of 4** (231 in 7; then 29, 0, 0). **E12 and E12b: 3 of 8.**
      - A bench artifact: with a detector, the bench fired its first blast at the snap whatever P said. In 4 of the 8
        landings that blast went off 16-33 out (wasted), and the snap could come with the dragon far off.
      - Landing 3 never came within 18 of the spot, and landing 1 never closer than 4.2: no detector failure there.
      - A real miss (E12b landing 2): from tick 100 to 138 the head was 3-10 from the spot and P stayed about 0 every
        frame.
      - The bench now has --det-all (every blast on the detector, as live), and it resets the two-frame model at each
        landing. E12c runs with them and saves the frames the detector saw (bench/ds4-*), to look at the misses and to
        train on in-loop paths.
    - **E12c (--det-all, --landing 40, 4 landings, frames saved to bench/ds4-*): 2 of 4 reach 200 damage.** Totals 212
      (9 blasts) and 318 (11), plus 12 and 0.
      - Landing 2 sat almost at once (one blast at 7.8).
      - Landing 4: the only firing went off with the head 33 out, P 0.63-0.87 for 4 frames in a row, before the
        tracking began. E12b landing 3 shows the same thing at 32.5.
      - Not a reset artifact: on recorded landings the first frame after a reset gives P about 0 when far, and only
        0.2% of far frames reach 0.8.
      - Seen in the frame (ds4-0841 p3_strike_00000): purple particles beside the pillar's top, with the subtitles
        "Enderman hurts", "Enderman vwoops" and "Dragon roars". They are **enderman teleport particles**, close to the
        LANDING's breath in colour and place: the bench's blasts at the spot hurt endermen there, and they teleport.
        Endermen are common round the fountain live too.
      - ds4's frames carry these cases labelled far: training data. E12d collects 4 more landings (ds5); then v5
        trains on everything.
    - **E12d (as E12c; frames to bench/ds5-0852): 2 of 4** (304 in 7 blasts, 284 in 9; then 0 and 40). **E12-E12d:
      7 of 16 bench landings reach 200 damage.**
    - **v5** (ds, ds2, ds3, ds4, ds5; two-frame, 160x90, cosine, 14 epochs; ~/rsg/live/end/head_det_v5.pt): its own
      val F1 0.50 at 0.9, on a harder held-out set that includes in-loop landings.
      - Replayed against v3 on the same 16 held-out landings (bench/policy_val5_v3/v5.jsonl), firing 10+ ticks apart:
        - The old strike landings: v5 is a little better (at 0.9, 35 of 53 within 4.5 against 32 of 49).
        - The in-loop landings (ds4, ds5): v5 fires more and further out (at 0.9, 8 of 34 beyond 8, against 4 of 23).
          Those paths were made by v3's own blasts, a bias toward v3.
      - Not better: **v3 stays the default.** Next: more in-loop landings (by v3 and by v5) before another model.
    - **E12e (v5 at 0.9 in the loop, --det-all, frames to bench/ds6-*): 2 of 4** (255 and 305, each in 8 blasts).
      Landing 2 fired twice far out (14.6 and 34.9) for 0; landing 4 never came near. About v3's rate (7 of 16).
    - **E12f (v3 as E12c; frames to bench/ds7-*): 1 of 4** (359; then 45, 134, 68). **v3 in the loop, ungated: 8 of 20
      bench landings reach 200 damage** (E10b gated: 0 of 4). In-loop frame sets: ds4-ds7, 16 landings.
    - **E12, E12b and E12c together: 5 of 12 bench landings reach 200 damage** (gated E10b: 0 of 4). Each wasted far
      firing costs a bed; the live kit has 7.
- **Live integration (f0415cf, synced to EC2): segments END_landing and END_landing_continue.**
  - The one-cycle's ground rules, with landing_setup, run_in x=1 z=2 (the usual lane, then round the wall) and
    landing_bomb in place of the perch bomb.
  - The pilot times each strike by sight in lockstep: wait_ticks 4 looking at the pillar's top, landing_bomb when the
    head is over it.
  - live/end/end_run.sh takes the segment from live/end/SEGMENT.
  - Live attempts test what the bench cannot: real place-pick-pop, the stance, the wall, the run-in at a landing. The
    detector, once good, goes into a landing_strike skill.
- **Live, the night of 11-08 (the user: "keep stuff moving forward overnight").**
  - **END-54 (first END_landing).** landing_setup worked first time (the wall at 1,61-62,1).
    - 6+ perches in an hour with no strike: wait_perch spoke only once it sat, with the pilot 23 out.
    - Fix (e98b944): wait_perch reports LANDING on two wingbeat intervals of 12-28 ticks (landing 16-26, flight 30-55,
      sitting 10), 10-15 s before it sits.
    - After a restart its arm failed: "east face not in view (aimed at obsidian 1,62,1)". From the cell's middle the
      rays clear the wall's top by ~0.1; 0.25 nearer the wall blocks them all. Fix (11f2bf9): landing_bomb first steps
      to the back of the cell and aims high on the face.
    - Then it died to a retrace n=16 that walked 43 blocks and fell (to look into).
  - **Armed beds (4101b96).** A bed waits beside the pillar's top and each landing_bomb clicks it at once (about a tick;
    placing first cost 4-6 while the head moves a block a tick), then re-arms.
  - **landing_strike (a9c2e19).** The v3 detector (rsg.perception.landing_head, model on EC2) watches tick by tick from
    the training view and fires the armed bed on each detection, re-arming.
  - **Deployments.** END-55 died climbing out of a buried platform (fireballs) before reaching the fountain. END-56 was
    restarted in place onto a9c2e19: the first live detector-timed strike.
  - **END-54's death, read from the oracle.** After the arm failure, retrace n=16 walked 43 blocks north to (-2, 67, -41)
    while the dragon took off. At igt 15851 the player was airborne at y 69 with 18.5 HP; 22 ticks later it was on the
    ground at y 61 and dead (cause fall). The takeoff's wing knockback flung it there. The pilot's next decision
    ("I'm alive, health 19") was read from frames taken before the death.
  - **END-56: LANDING heard live, then pearl_in.** wait_perch reported the LANDING (flaps every 15-25 ticks), and the
    pilot threw pearl_in. The landing dragon was already low over the pit; the pearl landed the player against it
    (health 20 -> 10) and the fling put it on a tower top at y 111-117, where it died. Fix (6cac228): END_landing's goal
    says run_in x=1 z=2 at a landing, never pearl_in. END-57 started 2 min before that reached EC2 and was stopped;
    END-58 runs on it.
- **Pick block (the user's design, 2026-11-08, 449a5b1).**
  - body.pick_block: the pick-item key; 1.16 survival pickSlot in the sim.
  - landing_bomb's one-slot loop: place a bed, pick-block it (the next bed from the main inventory into the emptied
    hand), click it.
  - Every bed in the kit is then in reach mid-strike, without named slots or the inventory screen.
- **Q4, timing.** The first blast needs the head within about 4.5 of the spot during the landing, and each next one its
  return. The bench reads the oracle. The live skill needs perception: lockstep frames of the head near the pillar top,
  or the landing's timing from the approach. E1.3's dwell (about 10-40 ticks between returns) loosens it compared with
  the old 3-4 tick strike.
  - **By ear (live/end/landing_cues.py, offline, 3 recorded landings).** The wingbeat predicted from the body's motion
    (1.16.1 flapTime: 0.2 / (horizontal speed x 10 + 1) x 2^(vertical speed) a tick, 0.1 sitting) gives a flap every
    16-26 ticks through the LANDING, against 30-55 in flight and 10 sitting: the landing is audible.
    - But LANDING lasts 276-312 ticks, and the head is within 4.5 of P6n only from 42 to 5 ticks before the sit (B4ne:
      about the last 15).
    - So the onset by ear cannot time the strike (+-20 ticks). The first strike needs a cue near the pillar's top:
      vision from the stance (the silhouette over the pillar, the magenta eyes), E5 with frames and the oracle head as
      labels.
- **Q5, the player in a landing.** Wings and breath during the landing at the stance (wing_zone.py: the pit floor was
  never in a wing box while landing).

**Decision rule:** adopt pillar-top beds if E1 shows at least 150 in one perch from 7 blasts at a 10-tick rhythm, or
the dragon held in landing by the blasts. Otherwise keep W/S and work on the takeoff beds.

## Q2. Getting into the stance in time

**Evidence**
- END-52 perch 2: the perch was heard at 28 out, beyond the 20-block roar, and the charge knocked the run-in 7 blocks
  off the lane into a dip (4c0e808: climb out).
- The watch spot (25-30 east) is outside the 20 blocks within which the perched dragon stays.
- **Open.** Measure per attempt how long it takes from the PERCHED report to the stance, and how often a charge comes
  first.
- **END-58 (2026-11-08, the first LANDING heard and acted on at once).**
  - wait_perch reported the LANDING, and the pilot called run_in x=1 z=2 straight away (no pearl, per 6cac228).
  - run_in moved 24 blocks in 12.6 s of game time, then wedged at 2.3,1.7. Its last leg went diagonally from (2,1) to
    (1,2) and caught on the wall's corner at (2,2).
  - It took three more decisions (about 10 s of game time) to reach the stance: up onto the rim, then down.
  - landing_strike started with the dragon already sitting: 0 strikes in 400 ticks, highest P(head near) 0.22.
  - **From the LANDING report to the stance: about 22 s of game time, against a LANDING of about 15 s.** Even without
    the wedge, 12.6 s for run_in leaves almost nothing.
  - Fixes (4950469): run_in centres on the rim cell (2,2) and steps straight west into (1,2); goto_cell taps again after
    landing off-centre.
  - **The first live detector-timed strike (END-58, ACT #89, about an hour in).** The pilot waited in the stance itself
    after the first landing.
    - At the next LANDING, landing_strike fired once at P 0.95. The bed exploded: dragon 197 -> 181, player 20 -> 18.
    - No other firing in the 400 ticks; the crystals (10 alive) healed it back to 197 by the end.
    - One strike per landing is undone by the crystals. The bench's kills were 6-7 blasts within one landing, so the
      follow-up firings are the gap (as in E10b: too rare). With the dragon held in the landing by the first blast,
      the returns are 10-40 ticks apart (E1.3).
    - Beds, 7 in the kit: 1 exploded on the dragon, 4 were placed into the head and gone the next tick (three in one
      arm call during a sit), 2 were armed and lost later. No beds were left after the strike that hit. Fix (6792608):
      one eaten bed stops the arm and keeps the rest.
  - **END-59 (on 5ad119e, the ungated detector, the rim path).**
    - LANDING at igt 2817 with the player 30 out; run_in went round by the rim cleanly.
    - The player was in the cell about 60 ticks before the sit at 3177. One strike at P 0.90: 197 -> 173, player
      20 -> 18. Then it sat.
    - In the cell through the sits: 18-19 health.
  - **DECISION (2026-11-08 ~10:50 UTC): wait for the landing IN the strike's cell, not at the watch spot 25-30 east.**
    END_landing's goal now says so (b376aff). Evidence:
    - From the watch spot the way in took 12-22 s of a ~15 s landing (END-58 twice, END-59).
    - END-58 waited in the cell about an hour through several sits at 18-20 health; END-59 waited there too.
    - The bench's 20 in-loop landings had the player in the cell throughout.
    - The bed is no longer pre-armed: a waiting bed is broken by the head at each sit. landing_strike arms one at its
      start.
    - Measure from END-60 on: strikes per landing, health at each, deaths in the cell (fireballs), beds per landing.
      Revert if the cell proves deadly.
  - **END-59 died in the restart onto this decision, a harness bug, not the strategy.**
    - Under the old goal it had left the cell for the watch spot. It was stopped there at 15.5 health while the dragon
      strafed.
    - The continue attempt's start unfroze the leftover freeze about 4 s before lockstep froze the world again. ~90
      ticks ran unsteered, a fireball's cloud landed on it (15 -> 4), and it died at its first action.
    - Fix: an in-place restart onto lockstep keeps the freeze until lockstep holds its own.
  - **END-60 (the first attempt waiting in the cell): died to a fireball's cloud in the pit.**
    - A strafe shot at the player in the cell. The pilot dodged 6 south.
    - Following the goal's "come straight back", it went back into the cell, where the cloud lay: 14 -> 9 -> 4 -> 0.
    - A dragon fireball's cloud lasts 600 ticks (30 s) and grows from radius 3 to 7. The pit is where the shots aimed
      at the cell land.
    - Fix (46fce06): stay 8-12 out while the cloud lasts, re-enter only when breath_check shows the pit clear, and let
      a landing pass rather than go into a cloud.
    - The cell's cost so far: a strafe can deny it for up to 30 s. END-58 survived it for an hour; END-60 died on the
      first. Keep measuring.
  - **END-61 (waiting in the cell): 3 strikes in one landing, the most yet.**
    - In the cell when the LANDING began (igt 1724); it sat at 2139, 415 ticks later.
    - Strikes at 2014 (200 -> 162), 2062 (-10) and 2152 (-19, just after the sit). Healed back to 170.
    - Player 16-18 throughout.
    - The first strike came 290 ticks into the landing, and the strikes were 48-90 apart against the bench's 10-40.
    - Fire + re-arm: in lockstep a turn costs no tick, so live it is about 5-6 ticks (the sim's 3-tick turns make it
      ~22 there). The gap was counted after the re-arm; now it counts from the blast (the next commit).
    - **The likelier cause: the live view differs from the training frames.** Live, the armed bed sits beside the
      pillar's top in the detector's view. The bench blasts are summoned explosions with no bed there, so no training
      frame has one. Next: the bench to place a real bed at the spot (as live) and collect frames, then retrain.
    - **E13 (bench, END-61's world, --bed-in-view: a real bed at the spot, re-placed 4 ticks after each blast; v3 at
      0.8, --det-all; frames to bench/ds8-*): 2 of 4** (355 in 7, 362 in 6; then 169 and 62). Blasts mostly 2.8-5 from
      the head.
      - **The bed in view is not the gap.** The rate matches E12c-f.
      - Live frames are stepped with await_frame too, so freshness is unlikely the cause either.
    - **Instrumented instead (operator only).**
      - oracle.jsonl now keeps the dragon's pos and head_pos.
      - landing_strike writes each tick's P to RSG_LANDING_TRACE (end_loop.sh: live/end/landing_trace.jsonl).
      - Joining the two measures the live detector against the head's distance, as the bench does. With one live
        landing on the ungated detector so far (END-61), the gap may be chance.
  - **END-62 (waiting in the cell, with the cloud rule).**
    - Two LANDINGs heard (igt ~1930 and ~2420 wall-s). The pilot let the first pass: a fireball's cloud lay in the pit
      after a strafe at the cell.
    - At the second it was 20 out healing (12 HP after cloud hits). No strike yet.
    - **The cell's cost:** strafes aim at the player, so their clouds land in the pit and deny it for up to 30 s,
      sometimes over a landing.
    - A roof is out: it blocks the view up to the pillar's top.
    - The alternative to test is a watch spot 8-10 east on the ground: its fireballs land away from the pit, and the
      way in is straight west along z 2.5 in ~2 s.
    - Tally per attempt before changing anything: landings heard, landings struck, strikes, damage, deaths.
  - **11-08 22:00 to 11-09 16:00: 18 hours of nothing.**
    - The Mac slept, and the EC2 harness reaches Claude through it. Each End attempt's `claude auth status` timed out,
      so seven attempts ran their 3-hour wall budget with no pilot.
    - Since 11-09 17:50 a 6-hour `caffeinate` keeps the Mac awake (the app's keep-awake switch is off).
  - **END-62 to END-79 by the per-tick trace (live/end/live_trace_eval.py; 5907 strike ticks in 7 worlds, joined
    with the oracle's head_pos).**
    - **Timing:** only 15% of strike ticks fell in a LANDING. The rest: sitting 32%, holding pattern 25%, strafe 16%,
      landing approach 11%. The pilot calls landing_strike on LANDING reports and after sits.
    - **The head came within 4.5 of the spot in only 49 ticks**: the short window before each sit.
    - **At those 49 ticks the median P was 0.00, and 4% reached 0.8.** On the bench P at blast moments was > 0.9.
    - **Likely cause: the carved pumpkin.** The live End kit wears one (spec.py armor.head), and its overlay darkens
      every live frame; no bench frame had it.
    - **Next:** E14, the bench with --pumpkin (v3 ungated, --det-all, --bed-in-view; frames to ds9-*). Then pumpkin
      frames for v6, and live on v6.
    - **wait_perch's LANDING report, checked against the oracle's phase over the next ~15 s (53 reports since
      END-62):**
      - landing 12, landing approach 6.
      - Holding pattern 23 and strafe 6: false (55%).
      - Sitting 6: late.
      - The two-intervals-in-12-28 rule is loose. A false LANDING costs a 400-tick watch, not beds (when the detector
        does not misfire), so the detector comes first; the rule's precision is next.
    - E14 on END-79's world was void: END-79 ended dead, the death screen stayed up (health 0 throughout), and no
      oracle op respawns. Benches need a live player: fresh world BENCH-E14-1.
    - **E14 (BENCH-E14-1, --pumpkin, --bed-in-view, v3 at 0.8, --det-all): 1 of 4** (296 in 8; then 110, 64, 101).
      P was 0.95 with the head 3.0 out, and the frames show the pumpkin's dark edges. **The pumpkin is not the gap.**
    - Ruled out with the trace and the frames:
      - The clock: the trace's igt steps 0-3 per loop. Lockstep's pass_ticks is exact; ctx.clock's igt is coarse.
      - Repeated frames: equal P in a row only at P = 0.0000.
      - Colour order: both are BGR mod frames.
      - The join is aligned: the strikes' damage shows in the oracle within 1-4 ticks.
      - All 49 near ticks were in a LANDING, median P 0.00.
    - **Lighting.** The live frame at a near tick reads F3 "Client Light: 10 (0 sky, 10 block)"; every bench frame
      reads 0.
      - Vanilla's fountain has 4 wall torches on the pillar, one below its top. Live they stand until the first blast.
      - The bench's blasts destroyed them long ago, so no training frame is torch-lit.
      - **E15 = E14 + --torches** (put back at each landing's start; frames to ds10-*).
      - If P falls, the detector needs torch-lit data, or the live setup removes the torches first.
    - **E15 (E14 + --torches; frames to ds10-*): no landing reached 200 within 6-8 blasts** (99, 136, 132; one 204 in 12).
      - P at near LANDING ticks: median 0.38, 29% >= 0.8, against E14's 0.87 and 54%. **The torches lower P: part of
        the gap.**
      - P at the first near tick of each landing stayed high (0.98, 0.93, 0.44, 0.98), while live is ~0.
      - So something else differs too. Next: live holds the next bed in hand (pick block), a big item in the lower right
        of every live frame and of no bench frame. E16 = E15 + --bed-in-hand (frames to ds11-*).
    - **E16 (E15 + --bed-in-hand): no landing reached 200 within 6-8 blasts** (114, 0, 48, 114). Near-LANDING P median
      0.24, 13% >= 0.8.
    - **Each live condition lowers P** (median at near LANDING ticks):

      | conditions | median P |
      |---|---|
      | E14: pumpkin | 0.87 |
      | E15: + torches | 0.38 |
      | E16: + bed in hand | 0.24 |
      | live: all of them | 0.00 |

    - **The detector was trained on frames unlike live ones.** v6 needs data under the live conditions.
      - Data runs D1+: --pumpkin --torches --bed-in-view --bed-in-hand, oracle head-timed blasts (--landing 4.5
        --adaptive 4.5) for the real knockback cycles; frames to ds12-*.
      - Then train v6, replay it on held-out live-condition landings, run it in the loop on the bench, then live.
    - **D1 (8 landings, all live conditions, oracle head-timed; frames to ds12-2200): 8 of 8 killed in 6-7 blasts**
      (387-417). The strike holds under live conditions when timed well: the detector is the missing piece.
    - v6 trains on ds-ds12 (ds9-2113, the void dead-player run, is set aside in bench/void). D2 (8 more live-condition
      landings, ds13-*) runs at the same time as a test set for v6 against v3.
    - **D2 (8 landings, live conditions, oracle head-timed; ds13-2221): 8 of 8 killed in 6-7.**
    - **v6** (two-frame, 160x90, cosine, 14 epochs; ds-ds12, 40788 frames). Its own val F1 is 0.46, on a val that now
      includes the harder live-condition landings.
    - **Replayed on D2 (unseen, live conditions; bench/policy_ds13_v3/v6.jsonl):**

      | model | catches blast moments at P >= 0.8 | far frames (> 6) firing |
      |---|---|---|
      | v3 | 49% (first blasts often ~0.01) | 72 |
      | v6 | **97%** | 47 |

    - **E17 (bench, v6 at 0.8 in the loop, all live conditions, --det-all): 2 of 4 killed in 6** (248, 347; then 196
      and 64). E16 (v3, the same conditions): 0 of 4 (114, 0, 48, 114).
    - **ADOPTED (2026-11-09 ~23:20 UTC): v6 is landing_head's default** (~/rsg/live/end/head_det_v6.pt; v3 stays on
      disk and selectable with RSG_LANDING_DETECTOR).
      - Live from END-80 on. Measure with live_trace_eval.py: P at near LANDING ticks, strikes per landing.
      - Open: the LANDING report's precision (55% false), and P on a sitting dragon.
  - **v6 live, 11-10 (END-80 to END-90, ~7 h of play before the bridge went down at ~06:45 UTC).**
    - Several landings drew 5-7 strikes. The best took the dragon to 72 (END-80: 74). No kill: each big landing ended
      on "no bed left" (7 in the kit), with the late strikes 6-8 out doing 6-8 each.
    - **Three deaths were launches.** The dragon's wings (sitting, takeoff) threw the player 55-65 up (y 60 -> 120+).
      - pearl_down waited only 24 ticks for the ground to come within F3's 20 blocks and refused "(the void?)".
      - The pilot's next wait + pearl_down came too late.
      - Fix (4de0485): pearl_down falls on a tick at a time, up to 7 s, and throws at once. A pearl thrown in the air
        inherits the fall speed and lands first.
      - The sim did not model that inheritance (1.16.1 ThrownEntity); now it does.
  - **END-97 (11-11): died walking into a sitting dragon's flame.**
    - The landing began at igt 14494 with the pilot ~18 out. On the way in a wing hit knocked it back (20 -> 18).
    - The dragon sat at 14770. A wait_perch ticks=40 straddled the sit and reported nothing.
    - It roared at 14799 (sitting_attacking). The pilot read "low over the pillar, roaring" as a landing and walked
      in; the flame came at 14844 and killed it.
    - Two weaknesses: wait_perch missed the sit, and the pilot does not take a roar as "it sits: keep away".
    - **With the three wing launches (all near the cell while it sat or took off) and END-60's cloud, the cell beside
      the pillar is too close to a sitting dragon.** Evidence for rethinking the wait (8-10 out), alongside the
      pearl_down fix (4de0485) and the breath_check queue stop (69d1e22).
  - **Next question (to test, not yet adopted):** where to wait for a landing. The watch spot is 25-30 east, a lane
    that bends north. Options are a nearer spot on a straight line to (2,2), or the stance itself, which is where the
    bench player stood in its 70 kills. Risks to measure for the stance: strafing fireballs and breath while the dragon
    circles, and whether the player's position changes how often it lands.
  - **The attempts of 11-11 00:29-04:30 UTC: no deaths.** Each ended on "no bed left" after 4-7 strikes; the dragon's
    minimum was 119-170.
  - **Live strikes on the oracle's clock (11-11; live/end/bed_blasts.py, live_align.py).**
    - The strike trace's igt is the coarse clock. It drifts up to ~15 (up to ~47 by the end of a long call) ahead of
      the oracle within a call, so joining the trace to the oracle by igt misplaces the head.
    - The anchors: a bed leaving the inventory is the arm. The blast comes later and costs the player ~2 health in the
      cell, so the oracle's player-health drops are the blasts on its own clock. Every trace row is one tick, and the
      re-arm after a fire takes 10-38 ticks that no row counts.
    - Damage against the head's distance from the strike spot at the blast (7 attempts, ~50 blasts):

      | head from the spot | damage per blast |
      |---|---|
      | <= 4.5 | 26-47 |
      | 5-5.5 | 4-29 |
      | 6.5-9 | 4-16 |

    - **The crystals heal the dragon ~1 per 10 ticks during the landing** (10 alive: e.g. 79 -> 85 in 50 ticks), and
      back to 200 between landings. A kill needs ~200 + ~25 from 7 beds in one landing: ~32 a blast, which only
      head-close blasts give. Live landings did 108-152 with 7 blasts; the best (END-80) 152.
    - **At the live fires, the head was 3.2-10.4 from the spot (median ~6.5)**, about evenly coming in and going out.
      Delaying or advancing the trigger would not help.
    - **v6's live P barely separates near from far:**

      | head from the spot | live P median | live share >= 0.8 | bench (D2) median |
      |---|---|---|---|
      | <= 4.5 | 0.10 | 0.07 | 0.95 |
      | 4.5-6.5 | 0.05 | 0.07 | 0.00 |
      | 6.5-10 | 0.04 | 0.03 | 0.00 |

      - The live fires are P spikes over 0.8 at whatever distance.
      - Not the red hurt flash: live rows almost never fall within 12 ticks of a blast (the re-arm), and the bench's P
        is 0.95 near without a recent blast too.
      - Not duplicate frames (2%), and not brightness or contrast (gray mean 34 live vs 36 bench).
      - The saved live frames reproduce the logged P (mean |diff| 0.025), so they are a faithful dataset.
    - **v7 (training 11-11 ~04:45 UTC):** v6's bench data (ds-0215 to ds12-2200) plus the anchored live ticks
      (live/end/live_labels.py -> live_ds: 4216 ticks, 134 within 4.5, 14 strike calls), oversampled 3x. Val: the
      three newest attempts' calls (1011-1013), held out whole. ds13 (D2) stays out as the bench test.
      - **Result: NOT adopted.** On the held-out live calls, val F1 was 0.11-0.13 (epochs 12-14). Its firings landed
        with the head a median 14.6 out (7% within 4.5). 33 near ticks in the hold-out are too few to train or judge
        on; the live set needs to grow (the 'lt' field, 2d2d3a9, makes new live ticks exact).
    - **Zero motion read as 'near' (FIXED, 51248a8).** The first frame after a reset (call start, each re-arm) has no
      previous frame, so the two-frame input's difference is zero.
      - P >= 0.8 on 16% of those frames (13% with the head > 6.5 out), against 0.3% of the other far frames. A repeated
        frame (no new render) does the same.
      - 16 of the 48 live fires came from them: head median 7.4 out, 11 beyond 6.5, 1 within 4.5. About a bed per
        landing.
      - Now landing_head gives 0 (no reading) for a two-frame model without motion; the next frame pairs with it.
  - **11-11 to 11-14 (~70 piloted attempts; the Mac's bridges were down from 11-12 to 11-15 and the loop churned
    ~360 pilotless worlds): no kill.**
    - The best got the dragon to 64 (then a fall), 84 and 91; a typical landing ends at 120-170 with all 7 beds.
    - Deaths rose: mostly the dragon, some falls.
    - 11-15: on its own, the pilot pillared up to a caged crystal (y 82) and broke the bars. Under fire on an open
      bridge it died in the breath.
  - **The landing on the oracle's clock (11-15; live/end/approach_dir.py, head_places.py, live_rhythm.py,
    bench_blasts.py).**
    - **The head passes the strike spot briefly.** In ~80% of landings it comes within 4.5 (closest ~3.5), but for 1-2
      oracle rows (2-4 ticks).
      - The player's bearing when the approach starts does not change this. Vanilla picks the approach from the
        player's direction, but live first-sit heads land all round the fountain.
      - In the 78 live strike calls since 11-11, the head was within 4.5 for a median 10 ticks (3 passes). Firing at
        each such tick (re-arm 15) would give a median 2 close blasts (max 7) on the paths the live fires made.
    - **While it sits, the head is in one place:** (2, Y0+4.4, 6), facing the player in the cell (37% of 39762
      sitting rows in one 2-block cell), above and behind the player.
    - **The bench's lock.** D1/D2 (oracle-timed, live conditions): from the first blast within 4.5, the dragon stays
      LANDING for 300+ ticks. Its head comes back every 36-38 ticks, often with a second chance 10-12 ticks after a
      blast. The knockback holds the landing, which is why 6-7 blasts fit.
    - **Live has the same lock.** After a live hit of 15+ in the landing, it was still LANDING 40 ticks later in 71
      of 74. After close hits (25+), the head was back within 4.5 at +5-9 in 9 of 31, else mostly at +21-35.
      - CORRECTION (live/end/landing_lengths.py): an unhit landing lasts ~189 ticks anyway (10-90%: 150-298, 151
        landings), so "still landing at +40" is no lock by itself.
      - Hits do lengthen it: damage 1-30 gives a median 306, 30-80 gives 426, 80+ gives 519. Weak hits (3-15) are
        followed by head passes too (133 of 134 still landing at +40).
      - The window is long (190-500 ticks) with repeated passes. What is missing is catching them.
    - **Live strike calls ended:** ticks passed 66, FIREBALL 33, no bed left 24, health < 8 only 2. The player's own
      blasts (2 health each) are not the limit.
  - **The re-arm, exact (the 'lt' field): 15 ticks a fire, 22-39 for a quarter** (retries).
    - It is turns to check the bed and the face (a read tick each after a frozen turn), the bar's waits, and the
      look back. The bench's re-arm is 4, so the +10 second chance never came live.
    - **FAST RE-ARM (a6e50a6, RSG_FAST_REARM, on by default).** From LAND_LOOK the crosshair's ray meets the waiting
      bed and, with it gone, the pillar top's east face where the next goes (LAND_BED). So fire, place and pick block
      take a tick each, with no turns (~4 a fire live; the sim's 7 against its slow 15).
    - Anything it cannot finish goes to landing_bomb's arm.
    - The strike's own blasts no longer count toward the call's damage tally (hurt(): RESPONSE_LOSS_LIMIT).
    - Measure: lt gaps across fires, close blasts per landing, kills.
  - **Why the live head is hard to see:** at the projected head position at near ticks the frames mostly show the
    dark End sky. The dragon is black; its eyes are 1-2 px at 320x180 and less at the detector's 160x90.
    - A purple-blob eye finder found no match at the projected head (median 80 px off).
    - The client draws the dragon a few ticks behind the server (the head moves ~1 a tick in the landing), so oracle
      labels are offset in the frames too.
  - **v8 (training 11-15):** v6's bench data plus live_ds2, 23014 anchored live ticks, 543 within 4.5 (78 calls), 2x.
    - Val: the 11 newest calls (11-14 13:00 on, 43 near ticks), held out whole.
    - Val F1 0.24-0.28 at epochs 4-12 (v7: 0.11-0.13).
    - **ADOPTED (1209fe5, 11-15 ~22:30 UTC): v8 is landing_head's default** (RSG_LANDING_DETECTOR selects v6). On the
      held-out live calls (live/end/eval_live_holdout.py, live rule: no reading without motion):

      | | v6 | v8 |
      |---|---|---|
      | P >= 0.8 at head <= 4.5 | 2% | 42% |
      | P >= 0.8 at head 4.5-6.5 | 0.3% | 4.7% |
      | P >= 0.8 at head > 10 | 0.9% | 0.1% |
      | replayed fires (0.8, re-arm 20) | 11: head median 9.2, 1 within 4.5, 7 beyond 6.5 | 19: median 6.0, 3 within 4.5, 6 beyond 6.5 |

      - The thresholds were picked on these same calls, so this is mildly optimistic.
      - Live from i1's next attempt, together with the fast re-arm. Measure strikes per landing, the head's distance at
        the fires (live_align.py), damage per landing and kills.

  - **The bed's height (11-15; the user: "dont speedrunners put it on the top of bedrock pillar").** On 137 unhit live
    landings (live/end/spot_windows.py), the head's time within 4.5 of a blast centre:

    | centre (relative to the pillar's top block T) | landings it comes within 4.5 | ticks within 4.5 (median) | longest run |
    |---|---|---|---|
    | B4en (1.5, T+0.5, -0.5), today's | 71% | 4 | 4 |
    | B5en (1.5, T+1.5, -0.5) | 77% | 8 | 6 |
    | P5n (0.5, T+1.5, -0.5) | 79% | 7 | 6 |
    | P6n (0.5, T+2.5, -0.5), the speedrun spot | 84% | 10 | 8 |
    | P7n (0.5, T+3.5, -0.5) | 82% | 12 | 10 |

    - **But the dragon lands on the fountain column's top block** (the heightmap at 0,0). A block on the pillar's top
      raises its target, and the head's path, by one: the table's natural paths overstate any spot that needs one.
      - The bench run that logged the whole approach with an obsidian on the pillar (pillar-P6n-0119, 3 landings) had
        the head within 4.5 of P6n for 9, 9 and 15 ticks, as close as 1.1-2.4.
    - **From the shielded pit only side and bottom faces can be clicked, never top faces.**
      - B5en (against an obsidian set on the pillar top) is clickable from the strike cell, standing or crouched,
        reach 3.4-3.9.
      - It costs 3 a blast instead of 2 behind the wall (live/end/higher_bed_check.py). A 3-high wall blocks the click.
    - **With perfect timing the spots are equal** (E4: B4 spots 24 of 24 in 5-7, P6n 5 of 5). The higher spots only
      widen the window for imperfect timing.
    - Next: a placement search for a bed held higher beside the column (not on it), built once from a raised stance
      with kit obsidian (the dragon breaks cobblestone in its path), then the bench with v8 in the loop.
  - **end_route (5ae89e2; the user 2026-11-15: "it deadass has to essentially traverse straight from where it
    spawns").** The 11-12 attempt took 38 actions and ~12 minutes from the platform to the ring, including a fireball at
    7 health, a heal wait and a tunnel into a hole.
    - Now one action: south off the tower's z 0 line to z 12, then west along it to (22, 12), sprinting. It bridges
      gaps and drops at its height (cobblestone) and digs stairs up through rises, and hands back on a hit, a shot or
      breath.
    - Sim tests: straight, and across a 4-wide chasm. The End goals tell the pilot to use it.

  - **First live landing with v8 + the fast re-arm + end_route (20261115-215654).**
    - end_route took 2 actions to (22.8, 62, 12.5), 25 out: 63 blocks with 20 cobblestone bridged and a 12-block
      climb, then 16. The ring was reached at 231 s wall (11-12: 744 s and 38 actions), and the cell set up at 320 s.
    - The strike: 7 beds in 172 ticks, but only 33 damage (197 -> 164).
      - The head was 6.7-10.7 from the spot at 6 of the 7 blasts (live/end/bed_blasts.py).
      - P against the true distance tick by tick: with the head at the view's centre 5-7 out, P ~0; P 0.82-0.98 as
        the head swept out of view at 8-10 (once with the head off screen).
      - The fire frames show wing bones, explosion smoke and the bed blasts' fire. Masking the fire's orange changes
        nothing (live/end/fire_mask_test.py): v8 reacts to the body and wings close in view, not the head's place.
      - The bench never showed fire: its blasts were creepers.
    - **The ticker undercounts across fires.** The per-fire offset (oracle igt - lt) went 226, 228, 228, 231, 237, 249.
      Detector rows are exact (the game's clock 0.97-1.08 a lockstep tick), but each fire and re-arm lets the game
      run ~5 more ticks, growing through the landing. The fast re-arm is ~11 game ticks, not 6.
      - live_align.py now takes a per-stretch offset from the fire that ends it.
      - Each strike note now gives the re-arm by both clocks, to find the step.
  - **Second live strike with the fast re-arm (20261115-220657): two failures, both fixed.**
    - wait_perch said "no perch"; the pilot saw the dragon pass low over the pillar and called landing_strike in its
      HOLDING PATTERN. v8 fired three beds with the head 13-30 away (P 0.92-1.00), and the dragon took nothing.
      - **Fix (2a743aa):** landing_strike fires only within STRIKE_EAR_TICKS (600) of wait_perch's LANDING / PERCHED,
        or of a hit; otherwise direct.no_landing.
    - Each blast's knockback moved the player 0.2-0.4 west, out of the wall's cover. The fast re-arm had no step back,
      so its own blasts cost 2, then 4, then 6: 20 -> 2 health in three.
      - **Fix (1753b71):** the fast path fires only from the covered spot (FAST_COVER_TOL 0.12); off it, landing_bomb
        steps back first.
  - **v9 (training 11-15 ~22:20 UTC):** the frame's centre only (--crop 0.5: the middle quarter, twice the resolution
    where 74% of the near ticks are), bench + live_ds3 (27288 ticks, 664 near, 92 calls, 2x).
    - Val: the 17 calls from 11-14 13:00 on (83 near ticks), which neither v8 nor v9 trained on.
    - landing_head reads the crop from the checkpoint (69a6e45).

## Study 2026-11-15: how runners one-cycle (the user: "go spend some time studying mechanics and tech, this doesnt seem well optimized")

Sources:
- the Minecraft Wiki, Ender Dragon (minecraft.wiki/w/Ender_Dragon);
- the 1.16.1 RSG guide (github.com/Metacor/Minecraft-Speedrun-Guide, End section and tips);
- the SRMC guide (speedrunmc.netlify.app/guide/end_fight);
- "How to One Cycle the Ender Dragon in 100 Seconds" (youtube.com/watch?v=u9UVwwWxN_k: its description, and frames
  at its chapters);
- SPIGOT-6252 (the one-cycle mechanism); the modrinth Dragon Movement Fix notes (MC-272431).

**What runners do, and what we do instead:**

| | runners (1.16) | our END_landing (11-15) |
|---|---|---|
| where they wait | **far: "standing back at z70" (N or S of the portal)**, still able to see a perch | in the strike cell, 3 from the pillar |
| why | the holding pattern strafes (fireballs) only players within 64 of the fountain, likelier the closer they are; each path end lands with 1 in (3 + crystals) otherwise | ~50% strafe a path end at 3 out: fireballs (33 of 125 strike calls ended on one), clouds in the pit, fewer perches |
| perch direction | chosen: "the Dragon will Perch from the opposite side of you"; "run away N/S or E/W" (N/S: easier timing, no slow movement) | not controlled (always from the cell's side) |
| seeing the perch / the head | **entity hitboxes (F3+B)**: green boxes for head, neck, body, wings, tail; "hitboxes will also make it more obvious when the Dragon's head snaps to the center before Perching" | a CNN on a dark frame (the black head on the black sky, 1-2 px eyes), F3 text over it |
| the bed | placed and popped on the pillar's top (an obsidian at the top bedrock), each bed "timed so the head hitbox is inside the explosion"; the practice map shows ~54 damage at 0.8 from the head | armed beside the pillar's top block, fired on a detector; live median ~6.5 from the spot |
| beds | 4-7 (4-6 at a good one-cycle, ~50 each) | 7, at ~15-20 each |
| the way in | when it begins to perch, ender pearl or run to the exit portal | already there |
| backup | melee the head hitbox with the axe: up to 50 (~6 stone-axe hits) before it flies off | none |
| End arrival | "if you spawn above ground, Ender Pearl directly to the Exit Portal; if underground, mine up" | end_route (since 5ae89e2) |

**Mechanics confirmed** (wiki, guides):
- 1 in (3 + crystals alive) a path end to land, approaching "from the side opposite the player if possible". It lands
  on the highest block at (0, 0).
- Sitting: off after more than 50 damage. Perched: immune to arrows. Healing: 1 every 10 ticks from a crystal in
  range.
- Its wings deal 5 and its head 10 and throw the player, except within 1/2 s of the dragon taking damage.
- The one-cycle's lock: each bed blast makes the dragon "try again" at perching and it stays in the air (SPIGOT-6252).
  MC-272431, a vertical-movement typo since 1.14, gives the slow glide down to perch, and an explosion lifts the
  dragon ~10x for a tick. That is the bench's ~37-tick return rhythm.

**What follows** (each a flagged track, A/B against today's):
1. **Wait 64-70 blocks out, N or S, on the ground.** No strafes there, perches as often as the crystals allow, and the
   perch comes from the opposite side, N/S. Watch with wait_perch; go in when it starts to land (pearl_in or run).
   - To measure: perches an hour, fireballs, deaths, and the time from LANDING to the cell against the landing's
     length.
2. **Entity hitboxes (F3+B) on in the End.** The head becomes a green box: find it in the frame (its screen position
   and size give its 3D place, so its distance to the bed), instead of a CNN guessing from a dark frame.
   - First: frames with hitboxes on (the bench and live), then a box finder checked against the oracle's head.
3. **The bed at the pillar's top**, where the runners' head comes within ~1 (the head always passes over the
   pillar's top).
   - What can be placed from the pit is the open question. Search it, then the bench.
4. **Melee the sitting head as a finisher** when the beds leave it under ~50.

### Track 2 in progress (2026-11-16): hitboxes

**The bench.** live/end/hitbox_frames_bench.py works on a spoiled End world. It:
- presses F3+B through the mod's input lease and turns it off again at the end (the flag lives in the client);
- respawns a dead player through the death screen's button;
- holds sneak through the lease for crouched perches;
- sets head-following power-5 blasts at B4en, with the bed set again 4 ticks later;
- has `--pumpkin` and `--torches` to match live.

**Hitboxes render in our frames.** The chat says "[Debug]: Hitboxes: shown". Every dragon part draws as a green box,
plus the white main box and the red eye line (bench/hitbox-1116-0034).

**The client draws the dragon's parts from its own movement, not the server's.**
- The head box projected from the oracle's head (live/end/hitbox_view.py, hitbox_lag.py) holds green in 10% of frames
  at lag 0 and ~33% at lag 3-6 ticks.
- So the head box's screen place does not give the server head's place by geometry. A detector trained on hitbox
  frames, with the oracle's (server) distance as the label, learns that offset.

**Dataset 1.** bench/hitboxds-1116-0047: 16 landings, 6776 frames, 462 with the head within 4.5 of B4en, 64 blasts,
every other perch crouched. No pumpkin.

**v10h.** The two-frame model at 320x180 on the centre half of the frame (train_v10h.sh). Held-out landings 13-15:
- F1 0.65 after one epoch, 0.66-0.68 after 4-7 (precision ~0.53, recall ~0.85-0.9);
- v8 on live hold-out: F1 0.29;
- v6 on bench: ~0.5.

**Dataset 2.** bench/hitboxds-pk-*: the same with the pumpkin and torches. Every live End frame carries the pumpkin
overlay, and dataset 1 has none.

**Live switch.** RSG_END_HITBOXES=1 (4efb6e1) presses F3+B before the strike, checks the chat line (pressing again on
"hidden"), and only then strikes with RSG_LANDING_DETECTOR_HITBOX.

## Metrics to keep per attempt

Perches heard; perches bombed; HP per bomb; beds placed, exploded and eaten; time from PERCHED to the stance; deaths and
their causes. Read from decisions.md and the oracle on EC2.
