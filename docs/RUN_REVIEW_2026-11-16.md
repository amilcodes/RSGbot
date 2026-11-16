# i2 run review, 2026-11-16

The user (11-16): "watch the run as a time lapse and think critically about everything for valid improvements ...
embarrassing how our best run was like a month ago now".

Watched as contact sheets of the recordings. Each sheet is one frame every 15-60 s of video, made by
live/overnight/contact_sheets.sh on EC2; copies are in live/recordings/review_i2_*. The decisions and the oracle were
read alongside. Two attempts:
- 20261115-191213: the resume after the outage, 5 h.
- 20261110-002612: the 2-rod kit lost, 20 h live.

The per-attempt ledger is live/overnight/run_ledger.py.

## Where the run stands

The ledger (i2 FULL_rsg_village since 10-23) shows two periods:

| Period | What happened |
|---|---|
| 10-23 to 10-29 | Fresh world to kit, Nether, and 2 rods with almost no deaths. Mostly GPT-6.1-Sol, Opus at the end. |
| 10-29 to 11-15 | No rod or pearl added. 15 deaths in the 11-08 attempt and 6 in 11-10. |

**Live pace.** Both periods advance about 8-15 game minutes per hour the model is answering.

**Outages.** A 16-hour stretch in 11-10 shows a frozen frame with the decision count climbing. That was the Mac-sleep
bridge outage: 3486 log lines of failed asks. It is not the pilot's play.

## What a person watching would call out, and what was done

1. **No food for 5 hours** (11-15). The pilot saw pigs, cows, sheep and chickens about 50 times and never ate. On Easy,
   health stopped at 8. It then died to a zombie at dawn, and the items despawned before it got back.
   - Cause, in the harness: `fight` gave up on every animal.
     - The tracker's box spread onto the grass and measured a chicken ~10 blocks off at 0.5-0.9.
     - The loop believed the chicken was in reach. F3 named no entity, so it held the swing, then backed off.
     - Each check where F3 named nothing counted as a held-back swing, and it handed back after 8 of them (14-16 ticks).
   - Fixed in **04a23c7**. With F3 naming nothing, a box nearer than CLOSE walks in on the aim unless a hit came within
     20 ticks, and held swings count only while the walk in gets nowhere. Sim tests reproduce the live failure.
   - Most deaths since 11-08 were zombies, spiders and skeletons at low health with no food: the same root.
   - **Follow-ups, live on Sol, 11-16.**
     - 8e13b8c: a walk in that stalls jumps the next look. A cow on a one-block ledge had ended the fight with "cannot
       close in".
     - 526338a: with the pilot's box, the tracker starts on what matches the box. RSG_FIGHT_DEBUG frames showed a sheep
       box failing the 5% size floor, and the fight tracked the oak trunk beside it.
     - i2 then killed a sheep, cooked the mutton and ate it: its first food since 11-15.
2. **The 2-rod kit lost in the lava sea** (11-11).
   - A tunnel had just opened the floor beside the player. `retrace n=3` jumped toward the next trail point, up its own
     stairs, into the opening (a jump beats the crouch's edge clamp) and fell 20 blocks.
   - Falling, the pilot sprint-jumped at a netherrack strip below. The look straight down found nothing and refused the
     move: DROP UNDER YOU after 0 ticks.
   - Fixed in **8057e98**:
     - A retrace step that jumps or walks standing takes the look-ahead first.
     - A move made in the air is air control and runs (feet between standing heights, or lower a tick later).
   - Sim tests reproduce the fall to y 40.
   - The third link, moves refused "LAVA AHEAD" while already sunk in lava, was fixed after that death (1e3016f).
3. **12 HP to magma at the Nether arrival portal** (11-15).
   - Stepping off the portal and back in on magma took 19 to 8 with no food to heal.
   - Open: an assistance line when the feet are on magma ("crouch: it stops magma's damage").
4. **Stuck in a flooded pit** (11-16, after the restart). Respawned by its portal in a cave full of flowing water, the
   player sat in a 1x1 pit. Every standing move north and every retrace stopped DROP AHEAD at the uneven floor under the
   water, and the tunnel found no floor under a floating player: 130 actions without leaving.
   - Fixed in **ee4f904**: a move or retrace made in water swims on with no drop look-ahead. Water breaks a fall, and a
     water column down a hole fills its foot. "In water" is the HUD's underwater overlay, or F3's fluid line naming
     water in the player's own cells.
5. **Long waits with screens open.** A furnace screen was open for minutes at the start of 11-15, and a crafting screen
   for ~10 minutes of video in 11-10. Open: check that these are smelting waits and not stuck screens.
6. **The Nether as a mole.**
   - In 11-10 most of the video is the inside of 1x2 netherrack tunnels: "approach the fortress from under", steered by
     pie charts. In 75 game minutes there were no rods or pearls, and the spawner estimate sat "under lava".
   - The guidance has been in the goal text since 10-23 (8d33a90), the same text the 10-29 rods came under. So the text
     alone does not explain the stall.
   - Open, the user's call: a faster Nether policy (open-air travel along ledges, bastion bartering for pearls).
7. **The pilot model.** The low-death period was mostly Sol; the stall is all Opus. This is confounded (phase, starting
   state), and an A/B on one checkpoint was never run. The user's call.

## Next
- Watch the fight fix live: animal fights should end with food in hand.
- If they still fail, turn on RSG_FIGHT_DEBUG frames on i2.
- The magma assistance line.
- A recording review after each long stretch, not only when asked.

## Overnight on Sol 6.1 medium (11-16, 05:54 UTC onward)
- **Progress.**
  - Attempt 20261116-055432 had zero deaths in 5.6 live hours (32 IGT minutes, 695 actions).
  - It ate, smelted, lit and entered the y13 portal, and reached the Nether at 09:40 UTC.
  - Its checkpoint is kept as checkpoints/RSGZ-9-r19-nether-keep.
  - In the Nether it moved slowly: ~140 blocks in 1.8 h, tunnels and one-block steps through a crimson forest, and no
    structure confirmed. Item 6 (the mole) is still the open question.
- **Overworld advice in the Nether.**
  - The phase stays overworld_kit while the kit gate is unmet, so its deadlines keep running in the Nether.
  - The dusk gate fired in the Nether four seconds into each pie_scan. The chart hides F3, the dimension reading goes
    stale under the floor, and "exposed on surface" took unknown as true.
  - Fixed in **0741c68**: a stale non-Overworld reading is not exposed.
  - Open: the food and iron deadlines of overworld_kit also reach the pilot in the Nether. Each chapter summary says
    to ignore them.
- **Structure marks on every Nether frame.**
  - The pilot's SURROUNDINGS had structure.fortress, biome.warped_forest and biome.basalt_deltas on 100% of frames at
    the 0.85 cap. Without detector weights these come from colour masses with the jar's k-means palettes. Shaded
    netherrack is a nether-brick shade, and shadows are basalt and blackstone.
  - The pilot wrote "all false positives" in every summary.
  - Fixed in **283eac5**: no jar palettes for those materials. Warped keeps its saturated-teal default, and a machine
    calibration can still supply them.
  - Measured on 120 frames of the run: 120/120 marked before, 0/120 after.
- **Lava alarms on shroomlight (open).**
  - Twenty lava_in_view pauses in the crimson forest; the frames show a shroomlight at the crosshair, with F3
    Targeted Fluid empty.
  - The whole region fails the lava signature. Its saturated orange texels then pass as a "strict sub-region" in the
    fallback meant for lava against a duller wall, because the rest of the block is its pale-cream texels.
  - Repro frames: EC2 live/bench/lava_fp (f163, f171, f210 false; f70, f77 clean).
  - Not changed overnight. A cream-surroundings rule would also reject a real lava pool on sand, and lava misses are
    the costly side. Needs a texel-interleaving test with lava-on-sand / lava-beside-glowstone cases first.
