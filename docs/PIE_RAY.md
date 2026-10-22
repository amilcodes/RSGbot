# Pie-ray (`pie_scan`): state and measurements

Last updated 2026-10-22 (11:30 UTC). These measurements come from the cloud machine (EC2, CPU renderer, 1280x720, GUI scale 2, about 15 fps, render distance 8).

## What it does

1. **Presence: is a spawner or chest within render distance?**
   - Reads the profiler page tick > level > entities > blockEntities. This page lists the block entities ticking in the loaded chunks.
   - The world must tick while the chart is read. Under lockstep a frozen frame has no client tick: "tick" falls to entry [11] at the root, out of reach of the digit keys (1-9). The scan therefore lets the world run (`LockstepTicker.running()`), for at most 60 s of game time (`PIE_FREE_MAX_TICKS`), and stops if the player is hurt.
   - Cost on the cloud machine: about 9 s of game time at render distance 8. A boost to 16 adds about 25 s: eight F3+F steps of 1 s each to watch the frame rate, then 12 s for the server to load the new chunks, all with the world running (live scans: 33-35 s boosted, 9 s not).
   - The client reopens the chart on the page it was left on, so the scan leaves it at its root (with the world frozen) and the next scan does not climb back up in game time.
2. **Bearing:** only when presence lists a spawner or a chest.
   - Reads the page gameRenderer > level > entities. Its "blockentities" line is block entities' share of entity drawing.
   - Spawners and chests are drawn only while they are in the view frustum, so that share rises toward them.
   - The world is frozen again for this part, and each reading averages wall time only (`SWEEP_SETTLE_S`, 5 s). It costs no game time.
   - Steps:
     1. A coarse sweep of 8 directions.
     2. A direction counts as "drawn" above the midpoint of the lowest and highest share, and only when they contrast clearly (`be_threshold`).
     3. Both edges of the drawn window are bisected to about 3 degrees (`refine_edges`).
   - The bearing is the middle of the window.
   - No bearing is claimed when the window is far from the field of view's width (80-200 degrees).
3. **Position:** a second scan 30-40 blocks sideways crosses the two bearings (`cross_bearings`).
4. **Automatic scan:** on every arrival in the Nether, after the first decision.
5. **Render-distance boost (F3+F, then back):** only when the client's frame rate is known and is 30 or more. That means never on the cloud machine: there, a boost to 16 stalled rendering until attempts ended. `next_run.sh` resets `renderDistance` to 8 on Linux before every launch.

## Measurements (bench, instance 2, world PieBench-1 = seed 8158939672450197332)

Truth comes from the save's block entities (`chest` / `mob_spawner` in the DIM-1 region files), listed offline.

**Presence: correct in every scan** (chest and mob_spawner listed; a bastion and a fortress within 128 blocks).

### Box A (40.5, 72, 0.5)

The in-range block entities lie at yaw -19 to -35.

| Estimator | Readings | Error |
|---|---|---|
| Window middle (2.5 s averages) | -15.5, -40.5, -15.5, -17 | 10-14 degrees |
| Window edges alone | right edge +11 | up to 38 degrees |

Whole chunk sections are culled, so both edges run 5-30 degrees wide of the true ones. The middle cancels most of that, so the window middle is the estimator.

### Box B (7.5, 72, 23.5)

The in-range block entities lie at yaw -40 to -67.

| Averaging | Readings | Refused |
|---|---|---|
| 2.5 s | -61, -51 | 2 of 4 |
| 5 s | -48, -30 | 2 of 4 |

### Crossing A and B

- With the true bearings: within 3-5 blocks of the cluster's centre.
- With the measured bearings: 26-43 blocks off at about 92 blocks' range, with one outlier at 125.

## Open problems

- **Render distance.** Live, a scan at render distance 16 (left on by a crashed scan, fixed in 0563805) listed a chest that the scans at 8 never saw. The boost needs 30+ fps; tunnels often run at 29. It costs ~25 s of game time per scan.

- **The share is relative to entity drawing.** Facing a direction with few mobs inflates it with no block entity in view: SW read 15-20 where there is none. Untested fix: use the share of the whole frame (`pct_of_total`) or subtract the mobs' share.
- **Noise.** One direction varied 9-28% across scans at 2.5 s averaging.
- **Enclosed spots.** Readings come from inside an obsidian box and from tunnels; section culling may hide more there than in open caverns.

## Tools

- `scripts/bench_action_mix.py --instance 2 --mix pie1|pie3|pie --segment FULL_rsg_lives|S3_nether_find [--variant N]`.
- `scripts/pie_probe.py --instance N` (dev probe, `--freeze`).
- `live/monitor` (monitor pane).
- `scripts/block_entities.py <world dir> <x> <z> <radius>`: lists the chests and spawners in the Nether region files (offline truth, nbtlib).
