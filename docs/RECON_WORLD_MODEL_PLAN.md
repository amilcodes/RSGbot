# Plan: a learned 3D reconstruction ("dense F3") for the agent — PARKED

**Status:** parked on 2026-10-19 by the user ("put it to the side for now"). Nothing is built. This file holds the idea,
why it fits, what it cannot do, the design, the gates and the open decisions, so it can be picked up later as is.

## The idea (the user's, 2026-10-19)

Train a model that turns in-game screenshots into a 3D representation of the blocks around the player, with the
practice mod's true block state as training labels (effectively unlimited data). Feed that representation to the agent.
State-API agents (Mineflayer runs) read the game's own world data, which our legal runs cannot. A reconstruction would
rebuild the same *kind* of input from pixels alone.

## Why Minecraft makes this tractable

- **The world is a grid.** Blocks are axis-aligned unit cubes from a few hundred types. Reconstruction collapses to
  "which block face does this pixel show": a discrete label, and snapping to the grid absorbs small depth errors.
- **The camera pose is already known exactly.** F3 gives the feet to 3 decimals and the facing; the vertical FOV is
  measured at run start (`_verify_fov`). No SLAM and no learned 3D lifting are needed. A 2D per-pixel prediction (depth,
  face, class) plus the known pose back-projects each pixel to an exact block coordinate.
  - Caveat, found 2026-10-19: F3's *targeted block* uses the rotation of the last tick (`rayTrace(20, tickDelta 0)`).
    The pose for back-projection must come from the same tick as the frame.
- **Labels are free and exact.** The mod can:
  - teleport (`spreadplayers`), and set time, weather and dimension;
  - return the true blocks in a box (`state.blocks`);
  - export each frame's camera matrices and entity boxes (`labels.snapshot`).

  Per-pixel labels come from casting each pixel's ray through the true blocks: a Python DDA over `state.blocks`, as in
  the 2026-10-19 DROP AHEAD analysis, or a mod-side ray grid.
- **It stays legal.** The oracle is used only offline, as labels. At run time the model sees only the frame, like the
  learned hazard detector planned on 10-06 (`rsg/training/detector_train.py`).

## What it can and cannot give

| Can | Cannot |
|---|---|
| What a human sees, with perfect memory: terrain, drops, walls, water, lava in view | X-ray: iron inside stone, or the lava pocket behind the wall a staircase breaks into (the 10-19 death) |
| Exposed ores on cave walls and the surface; gravel, sand and trees at range | Anything never in view. Unseen cells stay **unknown**, never air |
| Mobs with 3D positions (an entity head), replacing pixel tracking | Chunk-wide search (`findBlocks`) like Mineflayer |

So the target is a **"legal Mineflayer"**:
- the same kinds of calls (nearest *seen* block of a type, mobs with positions, a pathfinder);
- built over seen blocks only;
- with unknown space treated as risky.

## Design

1. **Per-frame model.** Inputs are the game frame (F3 overlay on, as in runs; held items and hotbar included). Heads, at
   1/4 resolution:
   - depth (log);
   - the face hit (6 directions);
   - a grouped block class (~30 groups: air/sky, grass, dirt, stone family, each ore, sand, gravel, water, lava, log,
     leaves, planks/structures, nether blocks, ...);
   - entity mask and class (zombie, skeleton, spider, creeper, enderman, piglin, ...).

   Start from a pretrained small depth model (Depth Anything V2 Small, ~25M parameters) or a ConvNeXt-T U-Net.
2. **Back-projection.** Pixel → ray from the F3 pose and the FOV → depth → hit point → half a block into the block along
   the predicted face → floor → voxel.
3. **Fusion.** Voxel map with log-odds occupancy and class votes per cell; free space carved along each pixel's ray; a
   cell's confidence decays when the agent's own actions change it (mining, placing).
4. **Consumers**, plugged in one at a time, each with an A/B:
   - (a) The look-ahead checks the path against the map: no camera turns, no stale-read failure mode.
   - (b) Lava memory and a retrace path.
   - (c) Search memory: "explored here, saw no iron".
   - (d) Fights: mob positions in 3D; a physical-consistency check is natural there.
   - (e) Derived facts for the model ("drop 4 blocks at 2.5 ahead", "nearest seen iron ore 14 blocks at bearing 60,
     y 52"). Never raw voxels: models read those badly.
   - (f) A pathfinding skill over known cells.
5. **Where it lives.**
   - Extend `rsg/worldmodel/spatial.py` (today a 2D 4×4-block grid with a breadcrumb trail) with a 3D layer.
   - Reuse `scripts/collect_mob_frames.py` and `rsg/perception/mobnet.py`, which are paused.
   - The ruleset already refuses privileged readings at run time (`WorldModel.update`).

## Data

- **Collection.** Random spots across biomes, caves, ravines, villages and the Nether. Random times and weather. The
  player immune to damage, mobs present. Frames from the mod's frame socket.
- **Labels and pose.** For each frame: labels from `state.blocks` in a ~32-block box around the camera, and the pose
  from the oracle at the frame's tick.
- **Scale.** 20-50k frames to start; more is cheap.
- **Machine time.** Collection needs the game running for hours: schedule it while the user is away from the PC.

## Gates (each must pass before the next stage)

1. **Map vs. truth, on held-out worlds:**
   - walkable vs. drop correct for ≥ 98% of cells within 6 blocks;
   - lava recall ≥ 99% within 10 blocks;
   - exposed ores recognised within ~16 blocks.
2. **Run time:** ≤ 100 ms per frame on the Mac's GPU, with memory no worse than today's SAM 2 (replace it with the
   entity head).
3. **Live A/B per consumer:**
   - the look-ahead: false-stop rate and falls;
   - then lava and retrace, search, fights.

## Effort and compute

| Stage | Work |
|---|---|
| Data, labels and evaluation | ~1 day of work, plus one collection night |
| Training | Hours on a GPU. The Mac's GPU can train overnight *only with the game closed*: it ran out of memory with the game open on 10-06. Brown compute would be faster |
| Fusion and consumers | ~1-2 days, then live A/Bs |

## Risks

- **Domain gaps:** night, rain, Nether fog, the F3 text covering part of the frame, held items.
- **Hard surfaces:** partial and transparent blocks (slabs, leaves, glass, water surfaces).
- **The map going stale:** moving entities, and blocks the agent changes.
- **The Mac's memory during play:** swap was at 16/17 GB on 10-19.

## Open decisions (the user's)

1. Go / no-go, and when.
2. Compute: Brown cluster or GPU access, or overnight training on the Mac with the game closed.
