# The End harness (one-cycle with beds)

Started 2026-10-30 on instance 1, at the user's request: a strong End harness. It should do a one-cycle with beds kept from the village, never look at an enderman, avoid the dragon's breath, watch for the perch, and place two obsidian at the fountain before backing off to wait.

## What is built

| Piece | Where | What it does |
|---|---|---|
| `END_one_cycle` | `rsg/live/spec.py` | A fresh vanilla world (`live/end/end_run.sh`) and the natural obsidian platform at (100, 49, 0). All crystals stand. The kit is the dragon kit with 7 beds and 4 obsidian. |
| `END_one_cycle_continue` | `rsg/live/spec.py` | Resumes an End world in place on the same frozen game (`restart_run.sh`, KEEP_GAME). There is no setup; the carry note gives the state. |
| End look band | `direct_skill.end_pitch` | No look, scan or move rest stays within 20 degrees of level. That is where endermen's eyes are. |
| `bed_setup` | `DirectPrims._bed_setup` | Built from the ground cell 4 east, 3 south of the pillar. It digs out the two ground blocks under the bed spot (5 and 6 east, 3 south) and puts obsidian in their place, then places one obsidian shield on the ground at 5 east, 2 south. Every target is checked on F3. |
| `bed_bomb n` | `DirectPrims._bed_bomb` | From the pit cell 2 east, 1 south: places a bed on the obsidian spot facing east and clicks it. Beds are fired 10 ticks apart (the dragon's hurt cooldown). It reads the boss bar per bed and stops if the first bed misses. It punches out the fire each blast leaves, and tries unreadable hotbar slots, because the HUD has no bed icon. |
| `wait_perch ticks` | `DirectPrims._wait_perch` | Runs the world in 10-tick steps. It returns on the growl (the perched dragon roars at a player within 20 blocks), a fireball shot, or a hit. Every `wait_ticks` in the End runs this way. |
| `goto_cell x z` | `DirectPrims._goto_cell` | Moves onto a cell's centre, within 0.18, from up to 16 blocks away. It drops into the pit. |
| End escapes | `END_ESCAPE_DROP` | A move made while being hurt in the End may step down up to 6 blocks onto visible ground. |
| Ring gate off | `motor` `allow_outside_ring` | The pilot's tunnel and stairs may cut outside the pillar ring. The sim-era gate refused every sideways cut around an obsidian pillar. |

Tools:
- `live/end/perch_bench.py` measures perches with the operator oracle.
- `live/end/bed_cover_search.py` searches cover layouts with vanilla 1.16.1 explosion maths: `getExposure` rays, the damage formula, and Easy scaling for the player.

## Measured (oracle, operator only)

**The fountain.** It is the same in every world, with only Y varying.
- The pit floor is at Y0, a 5x5 with the corners cut.
- The bedrock ring is at Y0+1, level with the ground; the ground surface is at Y0+2.
- The pillar is at (0, Y0+1..Y0+4, 0), and the perch target is Y0+5.

**The perch.**
- The body sits about at the pillar top: (-0.2, Y0+4.8, 0) on the bench, (0, Y0+5.5, 1.1) live.
- The head is 6.5-6.7 blocks out, with its bottom at Y0+3.8 to Y0+4.5.
- The dragon can land facing away from the player. It turns toward the nearest player only in 25-tick scanning windows, and stops turning within 10 degrees of the player's bearing.
- Between scans it roars for 40 ticks, then breathes for 200 ticks.
- It stays while it can see a player within 20 blocks, for up to four breaths. If it sees no one, it leaves after 5 s.

**Breath and fireballs.**
- The breath cloud during a perch has radius 5, centred 2.5 blocks beyond the head.
- A fireball cloud grows from radius 3 to 7 over 30 s and does about 6 per second.
- The perched dragon needs line of sight to a player. A covered hole stops the clouds, but then the dragon flies off.

## The live result (END-6)

The dragon perched with the pilot in the pit stance.
- bed_bomb took it 197 -> 160.
- The pilot punched out the fire on the spot, then took it 162 -> 123, then 119.
- The dragon then took off.
- Each bed cost the player 1 HP.

The head was 2.5 blocks north of and 3 blocks above the pillow, so a bed did about 37 against the 55 the bench geometry predicted.

## Why this is not yet a one-cycle

1. **Vanilla sends a perched dragon away after more than 50 sitting damage** (`EnderDragonEntity.damagePart`: 25% of max health), and between perches the crystals heal it back to full. The kill must therefore come in one burst, while the head is still low during the takeoff. At about 37 per bed, one perch yields about 100.
2. **The beds explode about 3 blocks under the head.** A bed whose pillow is at head height, about 2 above the ground, would do about 65-70 per bed by the same maths, so 3 beds kill.

That is very likely what the speedrunners' "two obsidian" is for: a 2-high obsidian column under the bed, where the head comes down.

## Next design step

Extend `bed_cover_search.py` with:
- stances on a one-block step, so the eye is above the column's top;
- a bed on a 2-high column, with the pillow allowed to float (beds need no support);
- the head model from both perches above: bottom at Y0+3.8 to 4.5, 6.5-6.7 out, the bearing from the body within 10 degrees, and the body z within -0.2 to +1.1;
- the across-the-line click: the eye sees the foot, while the shield hides the pillow from the body.

Require at least 60 to the head and at most 2 to the player, outside the breath cloud. Then build it into bed_setup and bed_bomb, and test it in the sim fountain fixture (`tests/commander/test_lean_control.py::_end_fountain`).

Also worth doing: a bed icon template for the HUD, so beds read as beds.
