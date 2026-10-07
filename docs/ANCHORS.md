# Spawn anchors

Fixed, audited start positions for the fresh-spawn segments. Code: `rsg/live/anchors.py`; data:
`rsg/live/data/anchor_sets.json`; tests: `tests/live/test_anchors.py`. Decision: DECISIONS 2026-10-07 17:25 [anchors].

## Why

On 2026-10-07 at 16:48 the user watched both games and saw starts that made no sense.

* **Instance 2 started on a lava pool.** Its bring-up smokes ran at `spawn.structureless` v0. That variant is world spawn, and `portal.lava_pool_cast` v0 generated a 5x4 lava pool there. The player stood at the pool's edge, with lava directly below the feet block.
* **Instance 1 started on a snowy peak.** Its A/B ran every attempt at v1, a bare snowy peak at y 120 with no tree within 25 blocks. The walker refuses drops over 2 blocks, so it could not get down.

There were two causes.

* **The structureless variants are not curated.** They are seeded random dry spots within 2000 blocks of world spawn, and the only checks are "not on a fluid" and "no village, shipwreck or ruined portal within 160 blocks".
* **The worlds are shared.** Both instances run copies of one world, and every terrain-changing scenario builds in it near world spawn: lava pools, obsidian portals, a death bed, night shelters. Every S1 attempt also leaves chopped trees and crafting tables behind.

The scenario records list 169 runs on instance 1, including 9 to 31 S1 attempts per structureless variant.

## Audit of the old starts (2026-10-07, both worlds)

The two worlds are identical here: instance 2 was copied from instance 1 at 16:30. The audit ran offline on both from the saved region files (`anchors audit --offline --legacy`) and online on instance 2 (`live/checks/anchors/legacy_audit_*.json`).

* **Contaminated** means a leftover or placed block within 64 blocks.
* **Unfit** means the spot breaks the clean-start rules (no fluid within 12, surface below y 85, at least 3 trees within 25, ground within 5 blocks over 8).

| Start | Position | Biome | Verdict |
|---|---|---|---|
| world spawn = structureless v0 | -80 69 -16 | forest | **contaminated**: stands at the edge of the generated lava pool (44 lava blocks, lava under the feet block), a 3-high cobblestone pillar 10 blocks away. The portal-scenario obsidian and portal blocks have already been cleared by the S2 residue rule |
| v1 | -664 121 729 | mountains | unfit: bare snowy peak, surface y 119, no tree within 25, ground varies 10-23 blocks within 8 |
| v2 | -181 72 80 | birch_forest | **contaminated**: 4 crafting tables left by attempts, 11-14 blocks away |
| v3 | -936 64 24 | savanna | water 4 blocks away; 2 wall torches at y 44-46 (a mineshaft, natural) |
| v4 | -1985 69 79 | tall_birch_forest | **contaminated**: 2 crafting tables, 19 and 44 blocks away |
| v5 | -385 63 -263 | plains | unfit: water 1 block away |
| v6 | -322 70 -826 | mountains | unfit: ground varies 11 blocks within 8 |
| v7 | -681 78 -532 | mountains | unfit: water 10 blocks away |

Terrain-changing scenario sites (`anchors.terrain_sites()`, from the mod's `Place.variantOrigin`):

* `portal.lava_pool_cast` and `portal.cave_lava_cast` (spacing 400);
* `nether.arrival` and `nether.structure_search`, which build an overworld portal (spacing 320);
* `recovery.death`, which places a bed (spacing 200);
* `survival.night_shelter` (spacing 240) and `survival.creeper_ambush` (spacing 200).

Variant n of each sits n x spacing blocks out on bearing n x 137.5 degrees. All of them lie within about 2900 blocks of world spawn, and variant 0 of every one is world spawn itself.

## The sets

Each anchor's position is the feet block: the player stands on y - 1. The yaw uses a golden-angle spread, so starts face different ways. Selection: `anchors locate` (`/locatebiome`) found typical biomes in an untouched region, `anchors scan` audited a grid of spots around each one, and `anchors verify` re-audited every anchor and grabbed a frame. The frames are in `live/checks/anchors/s1_clean_<i>_<id>/`, with a contact sheet at `live/checks/anchors/s1_clean_contact_sheet.png`.

### `s1_clean` (default for S1_wood_to_stone, S1b_iron_kit, smoke.chop_tree)

* **Region:** x -2900..-450, z -3900..-2050. It is 1363 to 2561 blocks from every terrain-changing scenario site and over 2000 blocks from every old structureless variant.
* **Spacing:** anchors are at least 250 blocks apart.
* **Split:** dev 0-7, held out 8-9.
* **Every anchor audited clean** on instance 2 at 17:16: no leftover or placed block within 64, no fluid within 12, surface below y 85.

| # | id | Position (feet) | Yaw | Biome | Terrain | Trees within 25 (nearest) | Ground spread within 8 |
|---|---|---|---|---|---|---|---|
| 0 | forest_edge_plains | -1912 64 -3028 | -180.0 | plains | plains meeting an oak forest | 25 (8.1 b) | 1 |
| 1 | oak_forest | -1612 70 -3536 | -42.5 | forest | oak / birch forest floor | 77 (5.0 b) | 2 |
| 2 | birch_forest | -2316 64 -2096 | 95.0 | birch_forest | flat birch forest | 45 (3.0 b) | 0 |
| 3 | plains_trees_east | -1200 66 -2768 | -127.5 | plains | open plains, scattered oaks | 35 (14.3 b) | 2 |
| 4 | wooded_hills_gentle | -1564 71 -2556 | 10.0 | wooded_hills | a gentle shelf in wooded hills | 50 (3.2 b) | 1 |
| 5 | birch_forest_edge | -500 64 -3864 | 147.5 | sunflower_plains | sunflower plains at a birch forest edge | 45 (8.9 b) | 1 |
| 6 | sunflower_plains_edge | -1076 64 -3392 | -75.0 | sunflower_plains | sunflower plains beside an oak forest | 23 (9.2 b) | 1 |
| 7 | wooded_hills_birch | -2832 69 -2616 | 62.6 | wooded_hills | rolling wooded hills (birch / oak) | 60 (4.0 b) | 4 |
| 8 | plains_trees_south (held out) | -1568 64 -3212 | -159.9 | plains | flat plains at a forest edge | 56 (14.6 b) | 1 |
| 9 | wooded_hills_forest (held out) | -2768 68 -3068 | -22.4 | wooded_hills | wooded hills at a forest border | 50 (2.0 b) | 4 |

### `s1_stress` (only when asked for: `--anchor-set s1_stress` on `rsg.live run` / `rsg segment run` / `rsg segment ab`)

| # | id | Position (feet) | Biome | Terrain |
|---|---|---|---|---|
| 0 | snowy_peak | -664 121 729 | mountains | the old structureless v1 (earlier S1 attempts walked here) |
| 1 | desert | -1120 69 -2016 | desert | dunes by a river, no tree within 25 |
| 2 | jungle | -7968 63 -9344 | jungle | jungle floor, water 4 blocks away |
| 3 | swamp | -2304 65 -2632 | swamp | a dry patch, water 1 block away |
| 4 | ocean_shore | 3750 63 2700 | savanna | cold-ocean shore, water 3 blocks away; a natural chest 28 blocks away |

Every stress anchor is at least 500 blocks from every clean one.

## How an attempt uses them

A `ScenarioSetup` with `anchor_set` set treats `variant` as the anchor index. `PracticeArena.setup` then runs these steps:

1. **Scenario start.** `scenario.start` runs on the set's `staging_variant`, which is structureless v2. This step handles the player reset, kit, time, weather and scoring, all unchanged. v2 sits in the always-loaded spawn chunks, so the start is fast. The player stands there for less than a second.
2. **Teleport.** The player is teleported to the anchor, and the arena waits until the chunks within 64 blocks are loaded.
3. **Site restore.** The arena diffs the anchor's site box against this instance's golden snapshot (`<live>/anchors/i<N>/<set>/<id>.json.gz`; the box is radius 32, y -8..+24) and sends `/setblock` for every changed block. That undoes the previous attempt's chopped trees, crafting tables and dug stone. The restore is skipped if more than 6000 blocks differ (a golden from another world). Dropped items and XP orbs within 64 blocks are then killed.
4. **First use.** When no golden exists yet and the site audits clean, the golden is taken. A contaminated site gets no golden, and the setup evidence says why.
5. **Audit.** The site is audited, and the result goes to `setup.json["anchor"]["audit"]` and the operator log. The player is teleported to the anchor once more, then the post-commands run.

`--anchor-set NAME` overrides the segment's set on `python -m rsg.live run`, `rsg segment run` and `rsg segment ab`. `--anchor-set none` goes back to the raw scenario variants; with `segment ab`, name them with `--variants`. Every result row records `scenario.anchor_set` and `scenario.anchor`, and every A/B record records `anchor_set`.

A live end-to-end check ran on instance 2 at 17:28: S1 setup at `s1_clean[2]` took 2.5 s, from scenario start to the restored and audited anchor. The player ended at -2315.5 64 -2095.5 with 20 HP and an empty inventory. The A/B runner (`rsg segment ab`) and the Commander segment plan take the set's dev split as the variant pool. Variant numbers in S1 / S1b rows from 2026-10-07 17:25 on are anchor indices, not structureless variants.

## Instances

* **Both instances read the same anchor file.** Their worlds share seed and version: level.dat seed hashes match, and both are 1.16.1.
* **Instance 1 has not generated the region yet.** It never visited the clean-anchor region; none of those chunks is saved. They will generate from the same seed at instance 1's first visit, untouched by any scenario.
* **Shared chunks match.** The one anchor chunk area both instances have generated (the snowy peak) matches block for block: 3468 / 3468 compared.
* **Each instance keeps its own goldens.** Instance 2's were taken at 17:18, all 10 clean; a second pass changed 0 blocks at 9 anchors and 2 at one. A break-and-place test at anchor 0 restored both blocks, including the log's axis.
* **Instance 1 takes its goldens on its first S1 attempt at each anchor.** Or run `python -m rsg.live.anchors prepare --instance 1 --mutate` while instance 1 is free. Then `python -m rsg.live.anchors goldens` compares the two instances' goldens (it exits 1 when more than 16 blocks differ).

## Tools

```
python -m rsg.live.anchors list
python -m rsg.live.anchors audit --instance N [--offline] [--legacy] [--set S] [--out F]
python -m rsg.live.anchors locate [X Z] --biomes forest,plains --instance 2 --mutate
python -m rsg.live.anchors survey X Z --instance 2 --mutate
python -m rsg.live.anchors scan X Z --instance 2 --mutate [--span 36 --step 12]
python -m rsg.live.anchors verify --instance 2 --mutate [--set S] --frames ../live/checks/anchors
python -m rsg.live.anchors prepare --instance N --mutate [--set S]
python -m rsg.live.anchors goldens [--set S]
```

`--offline` reads the saved region files (`rsg/live/world_files.py`) and does no game I/O; use it on an instance that must stay idle. A survey never leaves the player over water or in the air. On 2026-10-07 at 17:07, before that fix, a survey put the player on open water and it drowned.

## Keeping tests apart

* **Terrain-changing scenarios stay near world spawn** (their mod procedures fix the sites). The clean anchors are 1363 or more blocks from every site they can use (tested).
* **The FULL runs now start at structureless v4** (tall birch forest, -1985 69 79, 2000+ blocks from every clean anchor), not on the v0 lava pool. FULL runs build portals and cast lava, so they never use the clean anchors.
* **The mod has no scenario-site reset.** Its validation experiments undo themselves, but scenarios do not. The Python side has two cleanups: the S2 residue rule (`ScenarioSetup.residue_*`: portal, fire and obsidian around the pool) and the anchor golden restore above. A fully fresh world needs the game closed and the world copied back from a backup (DEBT [anchors]).
