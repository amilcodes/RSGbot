# Baritone (cabaletta/baritone) deep dive, as of 2026-10-06, for use inside or alongside rsg-agent

Scope note: this file extends `research_notes/Minecraft RSG AI agent design/scripted_bots_and_harness_tooling.md` section 1, which already covers ActionCosts tick values, the main pathing timeouts, FEATURES.md, InputOverrideHandler and the basic LookBehavior and legitMine facts. Those are not repeated here except where new source reading changes or sharpens them. Claim classes used in section 5: **(a)** beat Minecraft on a random seed by any means; **(b)** beat it under speedrun.com / MCSR Random Seed Glitchless rules; **(c)** beat it from pixels with keyboard and mouse.

Important caveat for every source-code citation: the `master` branch of Baritone is the **1.12.2** codebase (it uses 1.12 names such as `rotationYaw`, `EntityItem`, `LIT_FURNACE`, `STANDING_SIGN`); per-version branches (`1.16.5`, `1.21.4`, `26.3`, ...) carry the ports. Where I read the `1.16.5` branch specifically, the link says so.

## 1. Architecture from the source: search, movements, world knowledge, processes, goals, execution, legit settings, and what it reads that a human cannot see

### Takeaway
Baritone is a single-agent A* over block positions with 22 movement primitives whose costs are game ticks; it reads block states of every loaded chunk (plus a lossy disk/RAM cache of previously loaded chunks) and the client entity list, and acts by writing the player's rotation fields and forcing key-binding states inside the client. Its "legit" settings narrow only ore finding (raytrace reachability, not rendered visibility); pathing itself always uses full loaded-chunk block data, including blocks behind walls and underground.

### Cited Findings
**Search algorithm (AStarPathFinder)**
- Open set is a `BinaryHeapOpenSet`; nodes live in a `Long2ObjectOpenHashMap` keyed by `BetterBlockPos.longHash(x, y, z)`; each `Moves` value is applied via `moves.apply(calcContext, ...)` into a `MutableMoveResult`, and results with cost >= `ActionCosts.COST_INF` are rejected; a neighbour is only updated if `neighbor.cost - tentativeCost > minimumImprovement` — [AStarPathFinder.java](https://github.com/cabaletta/baritone/blob/master/src/main/java/baritone/pathing/calc/AStarPathFinder.java)
- Partial paths: a `COEFFICIENTS` array keeps several "best node so far" candidates ranked by `estimatedCostToGoal + cost / COEFFICIENTS[i]`; on timeout the best partial path is returned via `bestSoFar()` — [AStarPathFinder.java](https://github.com/cabaletta/baritone/blob/master/src/main/java/baritone/pathing/calc/AStarPathFinder.java)
- Timeouts are checked every 64 nodes (`timeCheckInterval = 1 << 6`); the loop breaks when the failure timeout passes, or when the primary timeout passes and a path has been found ("!failing") — [AStarPathFinder.java](https://github.com/cabaletta/baritone/blob/master/src/main/java/baritone/pathing/calc/AStarPathFinder.java)
- Chunk border: a move into a different chunk that is not loaded (`!calcContext.isLoaded(newX, newZ)`) is skipped and counted in `numEmptyChunk` (only for non-dynamic moves); search continues while `numEmptyChunk < pathingMaxChunkBorderFetch` — [AStarPathFinder.java](https://github.com/cabaletta/baritone/blob/master/src/main/java/baritone/pathing/calc/AStarPathFinder.java)
- A "favoring" multiplier (`favoring.calculate(hashCode)`) biases costs toward the previous path so segments splice; the finder logs movements considered, open-set size, node-map size, and "nodes per second" at the end — [AStarPathFinder.java](https://github.com/cabaletta/baritone/blob/master/src/main/java/baritone/pathing/calc/AStarPathFinder.java)
- Since 2026-09-16 (PR #5124, merged by leijurv), nodes are stored in 16x8x16 cells ("a PathNode[2048] per cell, indexed by the low coordinate bits") with only cells hashed, because "The flat position → node map was the hottest thing in the profile" — [PR #5124](https://github.com/cabaletta/baritone/pull/5124)

**Movement primitives (Moves enum)**
- 22 constants: `DOWNWARD` (MovementDownward), `PILLAR` (MovementPillar), `TRAVERSE_{N,S,E,W}` (MovementTraverse), `ASCEND_{N,S,E,W}` (MovementAscend), `DESCEND_{E,W,N,S}` (MovementDescend or MovementFall, chosen dynamically), `DIAGONAL_{NE,NW,SE,SW}` (MovementDiagonal), `PARKOUR_{N,S,E,W}` (MovementParkour). The 10 downward/pillar/traverse/ascend moves have fixed destinations; the 12 descend/diagonal/parkour moves are `dynamicXZ`/`dynamicY` (destination computed at expansion time, e.g. how far a fall lands or how long a parkour jump is). Design comment: "An enum of all possible movements attached to all possible directions they could be taken in" — [Moves.java](https://github.com/cabaletta/baritone/blob/master/src/main/java/baritone/pathing/movement/Moves.java)

**Settings that shape the cost model and execution (defaults from master; about 175 settings in total)** — all from [Settings.java](https://github.com/cabaletta/baritone/blob/master/src/api/java/baritone/api/Settings.java) (comment text paraphrased by the fetch tool, values exact as reported):
- Capability toggles: `allowBreak` true, `allowPlace` true, `allowSprint` true, `allowParkour` false (comment: very unreliable, falls off when cornering), `allowParkourPlace` false, `allowParkourAscend` true, `allowDiagonalDescend` false ("safer than allowParkour yet still slightly unsafe"), `allowDiagonalAscend` false, `allowDownward` true, `allowWaterBucketFall` true, `allowVines` false, `allowWalkOnBottomSlab` true, `allowInventory` false (moving items from inventory to hotbar is off by default), `ticksBetweenInventoryMoves` 1, `autoTool` true, `useSwordToMine` true, `considerPotionEffects` true, `sprintAscends` true, `sprintInWater` true, `overshootTraverse` true, `walkWhileBreaking` true, `enterPortal` true.
- Assumptions for hacked clients: `assumeWalkOnWater`, `assumeWalkOnLava`, `assumeStep`, `assumeSafeWalk`, `assumeExternalAutoTool` all false.
- Block policy: `acceptableThrowawayItems` = dirt, cobblestone, netherrack, stone; `blocksToAvoidBreaking` = crafting table, furnace, lit furnace, chest, trapped chest, signs; `blocksToAvoid` and `blocksToDisallowBreaking` empty; `avoidUpdatingFallingBlocks` true; `maxFallHeightNoWater` 3; `maxFallHeightBucket` 20.
- Mob handling is only avoidance, off by default: `avoidance` false (noticeable performance impact), `mobAvoidanceRadius` 8, `mobAvoidanceCoefficient` 1.5, `mobSpawnerAvoidanceRadius` 16.
- Planning/execution: `primaryTimeoutMS` 500, `failureTimeoutMS` 2000, `planAheadPrimaryTimeoutMS` 4000, `planAheadFailureTimeoutMS` 5000, `planningTickLookahead` 150 (start planning the next segment when remaining movement cost < 150 ticks), `pathCutoffFactor` 0.9 with `pathCutoffMinimumLength` 30 (drop the last 10% of long paths, which were planned near the edge of knowledge), `maxPathHistoryLength` 300, `movementTimeoutTicks` 100 (cancel a movement that overruns its estimate by 100 ticks), `cancelOnGoalInvalidation` true, `simplifyUnloadedYCoord` true, `distanceTrim` true, `blacklistClosestOnFailure` true, `slowPath` false (debug).
- Reach and look: `blockReachDistance` 4.5, `freeLook` true, `antiCheatCompatibility` true, `smoothLook` false, `smoothLookTicks` 5, `randomLooking` 0.01 degrees/tick, `rightClickSpeed` 4 ticks.
- Mining knowledge: `legitMine` false, `legitMineIncludeDiagonals` false ("disabled due to weird behavior"), `legitMineYLevel` 11, `mineScanDroppedItems` true, `mineGoalUpdateInterval` 5 ticks, `maxCachedWorldScanCount` 10, `minYLevelWhileMining` 0.
- Caching: `chunkCaching` true ("download all chunks in simplified format for long-distance pathing"), `pruneRegionsFromRAM` true (regions > 1024 blocks away dropped from RAM on save), `cachedChunksExpirySeconds` -1, `repackOnAnyBlockChange` true, `renderCachedChunks` false.
- Explore/follow/build: `exploreForBlocks` true, `exploreChunkSetMinimumSize` 10, `exploreMaintainY` 64, `followRadius` 3, `followOffsetDistance` 0, `buildInLayers` false, `buildIgnoreExisting` false, `breakCorrectBlockPenaltyMultiplier` 10, `okIfWater` false.
- Control surface: `prefix` "#", `chatControl` true, `chatControlAnyway` false, `censorCoordinates` false, `disconnectOnArrival` false, `desktopNotifications` false.
- Elytra (master): `elytraSimulationTicks` 20, `elytraPitchRange` 25, `elytraFireworkSpeed` 1.2, `elytraMinimumAvoidance` 0.2, `elytraNetherSeed` 146008555100680 (2b2t), `elytraPredictTerrain` true, `elytraAutoSwap` true, `elytraMinimumDurability` 5, `elytraMinFireworksBeforeLanding` 5, `elytraAllowEmergencyLand` true, `elytraAllowLandOnNetherFortress` false, `elytraTermsAccepted` false.

**Processes and goals**
- `master` has 10 processes: BackfillProcess, BuilderProcess, CustomGoalProcess, ElytraProcess (plus an `elytra/` package), ExploreProcess, FarmProcess, FollowProcess, GetToBlockProcess, InventoryPauserProcess, MineProcess — [process directory, master](https://github.com/cabaletta/baritone/tree/master/src/main/java/baritone/process)
- The `1.16.5` branch has the same set **minus ElytraProcess** (9 processes, no `elytra/` package) — [process directory, 1.16.5](https://github.com/cabaletta/baritone/tree/1.16.5/src/main/java/baritone/process)
- Elytra uses "nether-pathfinder", originally C++ via JNI with an octree terrain representation; PR #5117 (opened 2026-09-12, merged 2026-09-23, on the `1.21.4` branch) replaced it with a Java port that reproduces "An FNV-1a hash of each of 625 generated chunks and the hit and hit position of 4000 rays ... to the bit", at 0.56-0.67 µs/ray versus 0.75 µs/ray native, and removed `NullElytraProcess` because "every system is supported now" — [PR #5117](https://github.com/cabaletta/baritone/pull/5117)
- User-facing commands documented: `goto`, `goal` + `path`, `thisway`, `come`, `mine`, `click`, `find` (search the cache for block locations), `surface`/`top`, `wp` (waypoints, including "death"), `explore x z`, `axis`, `build`, `farm`, `tunnel`, `follow`, `invert`, `cancel`/`stop`/`forcecancel`, `eta`, `repack`/`reloadall`/`saveall`, `render`, `gc`, plus settings by name (e.g. `primaryTimeoutMS 250`), `reset`, `modified` — [USAGE.md](https://github.com/cabaletta/baritone/blob/master/USAGE.md)

**What MineProcess knows and how legitMine changes it**
- Without legitMine, target ores come from the cache (`getCachedWorld().getLocationsOf(...)`) and from `WorldScanner.scanChunkRadius(...)` over loaded chunks (fetch reports a 32-block radius), i.e. through walls — [MineProcess.java](https://github.com/cabaletta/baritone/blob/master/src/main/java/baritone/process/MineProcess.java)
- With legitMine the rescan returns early (`if (Baritone.settings().legitMine.value) { return; }`), and `addNearby()` keeps only blocks within about 10 blocks that pass `RotationUtils.reachable(ctx, pos, fakedBlockReachDistance)`, a raytrace reachability test; when nothing is known it sets a `branchPoint` and a `GoalRunAway` at `legitMineYLevel`, i.e. strip-mining exploration — [MineProcess.java](https://github.com/cabaletta/baritone/blob/master/src/main/java/baritone/process/MineProcess.java); USAGE says legitMine "will explore randomly around y=11 until it finds them" — [USAGE.md](https://github.com/cabaletta/baritone/blob/master/USAGE.md)
- Dropped items are found by iterating `ctx.world().loadedEntityList` for matching `EntityItem`s (when `mineScanDroppedItems` is true), with an `anticipatedDrops` map; the process stops once the main-inventory count of the target reaches `desiredQuantity`; on path failure the closest ore is blacklisted — [MineProcess.java](https://github.com/cabaletta/baritone/blob/master/src/main/java/baritone/process/MineProcess.java)

**How it moves the camera (1.16.5 branch)**
- In the PRE phase of the player tick, LookBehavior writes `player.rotationYaw` / `rotationPitch`; in the POST phase it restores the previous rotation; outgoing `CPlayerPacket`s are intercepted to track `serverRotation` — [LookBehavior.java, 1.16.5](https://github.com/cabaletta/baritone/blob/1.16.5/src/main/java/baritone/behavior/LookBehavior.java)
- A `Target.Mode` resolves to CLIENT (visible client rotation, when `freeLook` is false), SERVER (applied "silently" when `antiCheatCompatibility` is on and a block interaction is requested) or NONE (plain pathing without anticheat); an `AbstractAimProcessor` adds random yaw/pitch offsets and calls `calculateMouseMove()` before clamping — [LookBehavior.java, 1.16.5](https://github.com/cabaletta/baritone/blob/1.16.5/src/main/java/baritone/behavior/LookBehavior.java)
- Movement and clicks are forced key states on the client's own input object (`setInputForceState`), not OS events — [InputOverrideHandler.java](https://github.com/cabaletta/baritone/blob/master/src/main/java/baritone/utils/InputOverrideHandler.java) (from the earlier notes)

### Inferences
- With defaults (`freeLook` true, `antiCheatCompatibility` true), the rotation used for movement and interaction exists only during the tick update and is reverted before rendering, so the first-person frames do not show where the bot is actually facing. Video recorded from a default Baritone run is therefore mislabeled as a demonstration of "look then act". `freeLook false` is required for frame/action consistency.
- What Baritone reads that a human cannot: (1) block states of all loaded chunks including enclosed caves, ores, lava pockets and structures behind terrain; (2) a persistent 2-bit cache of every chunk it has ever loaded; (3) the full client entity list (dropped items behind walls, mob positions for avoidance, follow targets); (4) exact float positions and inventory objects; (5) for elytra, terrain predicted from the world seed. legitMine reduces only (1) for ore targets, and only to "raytrace-reachable", which ignores lighting: an ore in a pitch-black cave passes the test. This lighting point is my reading of the raytrace check, not something the source comments state.
- `allowInventory` false and no item/crafting logic: Baritone never decides what to craft or carry. Anything in RSG beyond moving, digging, placing and looking (crafting, smelting, bartering, eye throws, combat, bed explosions) must come from another layer (AltoClef supplies these with its own code).
- The movement set has no swimming-as-locomotion primitive (water is a cost on traverses), no boat, no sprint-jump bhop on open ground and no trapdoor/ladder-crawling tricks, so speedrun movement tech is outside its model.

### Gaps
- I did not read `CalculationContext`, `BlockStateInterface`, `CachedRegion` or `PathExecutor` directly in this pass; the "cache used for unloaded chunks during search" behaviour is from FEATURES.md and the setting comments, not from line-level reading.
- The exact radius and value of `fakedBlockReachDistance` in legitMine was reported by the fetch summary as "~20 blocks"; I did not verify the literal constant.
- What `calculateMouseMove()` does (for example quantizing to mouse-sensitivity steps) is not described in the fetched text.

## 2. Performance, failure and stuck behaviour, Nether, mobs, parkour, water

### Takeaway
Path search runs at roughly 100k to 200k nodes per second on a modern CPU, so a 500 ms primary budget expands on the order of 50k-100k nodes per segment; that is fast enough that computation is not the bottleneck. The failure surface is environmental: lava (especially newly loaded flowing lava and diagonal corner moves), fall-through when mining the block underfoot, ghasts and any hostile mob, since Baritone has no combat and avoidance is off by default.

### Cited Findings
- Benchmark in PR #5124 (merged 2026-09-16): median nodes per second "running the real `AStarPathFinder` against a synthetic 1024x1024 world put into actual `LevelChunkSection`s, 3 second budget": surface goto 129k to 152k; surface goto with favoring 129k to 163k; underground goto 130k to 185k; mine-style composite with 64 goals 127k to 210k; descend to y=-40 133k to 185k; about 8% run-to-run variance; hardware not stated — [PR #5124](https://github.com/cabaletta/baritone/pull/5124)
- Older logged figures of about 87,863 to 103,005 nodes per second appear in the "Gotta go fast" PR thread — [PR #180](https://github.com/cabaletta/baritone/pull/180) (via search summary only; not verified on the page)
- README claim: "over 30x faster than MineBot at calculating paths"; FAQ answer to "How is it so fast?": "Magic. (Hours of leijurv enduring excruciating pain)" — [Baritone README](https://github.com/cabaletta/baritone)
- Stuck handling is timeout-based: a movement is cancelled if it runs 100 ticks over its cost estimate (`movementTimeoutTicks`); on path failure the closest target is blacklisted (`blacklistClosestOnFailure`) — [Settings.java](https://github.com/cabaletta/baritone/blob/master/src/api/java/baritone/api/Settings.java)
- Nether failure reports on the official tracker: "Baritone falls into lava in Open Nether" — [#256](https://github.com/cabaletta/baritone/issues/256); "falling to death in nether when 'diagonal hugging'" (diagonal moves around corners fail on laggy servers) — [#1290](https://github.com/cabaletta/baritone/issues/1290); "Avoid flowing lava killing players" (newly loaded chunks with lava flowing from the ceiling are walked into) — [#1560](https://github.com/cabaletta/baritone/issues/1560); "Fell in lava while baritone was going to x, z in the nether" — [#2605](https://github.com/cabaletta/baritone/issues/2605); "Baritone runs to a position, and digs the block from under its feet, falling, sometimes into lava, and dying" — [#3995](https://github.com/cabaletta/baritone/issues/3995); "Block the lava" — [#2352](https://github.com/cabaletta/baritone/issues/2352) (titles and summaries via search; individual threads not read except #1131)
- Combat: issue #1131 asks for a "Defence Setting" (auto-eat, mob and player evasion, ghast fireball deflection, shield use) because Baritone "cannot defend itself in hostile environments, making it unsuitable for Nether exploration"; it is open and I saw no maintainer response — [#1131](https://github.com/cabaletta/baritone/issues/1131)
- Parkour is off by default and labelled unreliable; diagonal descend is off as "slightly unsafe"; diagonal ascend off; vines off because they "can trap indefinitely" — [Settings.java](https://github.com/cabaletta/baritone/blob/master/src/api/java/baritone/api/Settings.java)
- Water: walking in water costs 9.091 ticks/block versus 4.633 walking (from ActionCosts in the earlier notes); `sprintInWater` true; water-bucket clutch for falls up to 20 blocks — [Settings.java](https://github.com/cabaletta/baritone/blob/master/src/api/java/baritone/api/Settings.java). The AltoClef fork's issue tracker reports Baritone-level stuck states in flowing water and under ceilings in water (see earlier notes, [MiranCZ/altoclef issues](https://github.com/MiranCZ/altoclef/issues))

### Inferences
- 500 ms x 130k-200k nodes/s is about 65k-100k nodes per primary segment (computed, not measured). For a pixel agent that must pause-step, Baritone-style search is cheap enough to run every step on a locally reconstructed map.
- Nether danger for Baritone is mostly information it does not have despite reading chunks: lava that appears after the plan (flow updates, newly loaded chunks) and mobs that move. A pixel agent will have strictly less information, so the same failure classes will be worse unless the planner keeps wide lava margins and re-plans on every new frame.
- Because Baritone has no combat, using it as the locomotion layer in RSG requires a separate reactive safety layer that can pre-empt it (AltoClef's "mob defense chain" plays this role).

### Gaps
- No published per-segment latency distribution, death rate, or completion rate for long Nether `#goto` runs; the issue titles show failure modes but not frequencies.
- Hardware for the PR #5124 benchmark is not stated.

## 3. API and integration: BaritoneAPI, commands, settings, events, external drivers, licence

### Takeaway
Baritone is designed to be embedded: other client mods call `BaritoneAPI` in-process (goals, processes, settings) or send `#` chat commands. Every external driver I found (AltoClef, PlayerEngine, ChatClef, Axon, mcbaratone, Python bridges) runs a Java Fabric mod inside the client and exposes a socket or LLM tool layer outward; there is no official out-of-process API. Licence is LGPL-3.0 (README badge adds an "anime exception"), which permits use as a library but requires modified Baritone source to stay LGPL.

### Cited Findings
- API example from the README: `BaritoneAPI.getSettings().allowSprint.value = true; BaritoneAPI.getSettings().primaryTimeoutMS.value = 2000L; BaritoneAPI.getProvider().getPrimaryBaritone().getCustomGoalProcess().setGoalAndPath(new GoalXZ(10000, 20000));` — [Baritone README](https://github.com/cabaletta/baritone)
- Chat control: default prefix `#`; `chatControl` and `prefixControl` can be disabled; "Impact disables direct chat control ... so if you run Impact once, `chatControl` will be off from then on, even in other clients" — [USAGE.md](https://github.com/cabaletta/baritone/blob/master/USAGE.md)
- Jar variants: "API" (non-API packages obfuscated, for use with other mods), "Standalone" (everything obfuscated), "Unoptimized" (nothing obfuscated) — [SETUP.md](https://github.com/cabaletta/baritone/blob/master/SETUP.md)
- Clients listed as integrating Baritone: Impact ("the pathfinding system used in Impact since 4.4"), Lambda, ForgeHax, Aristois, rootNET, Future, RusherHack — [Baritone README](https://github.com/cabaletta/baritone)
- Licence: README badge reads "LGPL-3.0 with anime exception"; FAQ: "Can I use Baritone as a library in my custom utility client?" "That's what it's for, sure! (As long as usage complies with the LGPL 3.0 License)" — [Baritone README](https://github.com/cabaletta/baritone). The `LICENSE` file itself is the unmodified LGPL-3.0 text with no extra clause — [LICENSE](https://github.com/cabaletta/baritone/blob/master/LICENSE). An aggregator says the exception's terms are in a separate `LICENSE-Part-2.jpg` in the repo — [hysenlabs](https://hysenlabs.com/en/projects/cabaletta-baritone) (not verified)
- Automatone (Ladysnake): "A serverside Minecraft pathfinder bot, based on Baritone" for non-player entities via Cardinal Components; "as of now it is completely unable to control real players"; LGPL-3.0 with anime exception — [Ladysnake/Automatone](https://github.com/Ladysnake/Automatone)
- PlayerEngine (Fabric 1.20.1) gives any LivingEntity player-like abilities by combining Automatone (navigation) and AltoClef (tasks); its original "brain" is the Player2 cloud API — [PlayerEngine on Modrinth](https://modrinth.com/mod/playerengine), [adevivo/ai-companion](https://github.com/adevivo/ai-companion) (via search summary)
- LLM drivers built on Baritone:
  - Axon: Gemini plans and emits function calls such as `baritone_mine` for `oak_log`; context sent each turn includes "your exact position, health, hunger, current biome, time of day, a complete list of your inventory"; uses Meteor Client for tools, armour and mob defence; Minecraft 1.21.4, Fabric Loader 0.16.13; GPL-3.0; 28 stars — [jeremy46231/axon](https://github.com/jeremy46231/axon)
  - ChatClef: "builds on top of Player2, AltoClef and Baritone"; voice via Player2 App (STT, TTS, LLM); AGPL-3.0; 19 stars — [elefant-ai/chatclef](https://github.com/elefant-ai/chatclef)
  - ai-companion (Fabric 1.20.1, any OpenAI-compatible LLM, bundles a forked PlayerEngine), Player2NPC, MineMind (Forge 1.20.1, modpack quest-book planner), ai-baritone-commander (Ollama), stanstan-sta/tool (Fabric bridge agent) — [ai-companion](https://github.com/adevivo/ai-companion), [Player2NPC](https://github.com/Goodbird-git/Player2NPC), [minemind](https://github.com/deviant46n2/minemind), [stanstan-sta/tool](https://github.com/stanstan-sta/tool) (descriptions via search summaries)
- Python bridge: mcbaratone has a Python controller talking TCP, WebSocket, HTTP or MCP to a Java 25 Fabric bridge for Minecraft 26.2 that drives Baritone; it uses postcondition checks rather than command-success claims; no LLM in the loop; the "spawn-to-endgame mission is not yet proven"; MIT; 0 stars; last verified 2026-09-12 — [jhwodchuck/mcbaratone](https://github.com/jhwodchuck/mcbaratone)

### Inferences
- LGPL in practice (not legal advice): calling the unmodified Baritone API jar from our own code is fine under any licence for our code; if we patch Baritone (for example to back-port it to 1.16.1 or to add a perception-limited world view) and distribute the result, the patched Baritone must be released under LGPL-3.0 with source. Re-implementing the cost model and move set in Python from the published constants avoids the question entirely. The "anime exception" should be read before any distribution.
- For rsg-agent the natural integration point is not the chat command layer but the algorithm: Baritone's movement set and tick costs applied to a voxel map built from our own perception, with our own keyboard/mouse executor. Using the real Baritone mod at run time would put a state-reading, rotation-writing mod in the client, which breaks claims (b) and (c).
- If a "Baritone assist" ablation is wanted, the mcbaratone/Axon pattern (Fabric bridge mod + socket + LLM tool calls) is the proven shape; it gives a privileged upper bound to compare the pixel agent against.

### Gaps
- I did not find documentation of Baritone's event bus (`IGameEventListener`, `AbstractGameEventListener`) beyond what other projects use; not needed for the decision but would be needed for a bridge.
- Meteor Client's own Baritone integration is not listed in the README; I saw it only via Axon's description.
- Content of `LICENSE-Part-2.jpg` (the "anime exception") not read.

## 4. Versions and builds, and whether a 1.16.1 build exists

### Takeaway
There has never been an official Baritone release for Minecraft 1.16.1. The 1.16 line starts at v1.6.1 for 1.16.2 (2020-09-07), then v1.6.2 for 1.16.4 and v1.6.3 for 1.16.5 (first 1.16 release with Fabric). The maintained 1.16 branch is `1.16.5` (Java 8, MCP mappings, Fabric via a build flag), so a 1.16.1 build means a back-port.

### Cited Findings
- SETUP.md mapping: "v1.2.* is for 1.12.2, v1.3.* is for 1.13.2, v1.4.* is for 1.14.4, v1.5.* is for 1.15.2, v1.6.* is for 1.16.5, v1.7.* is for 1.17.1, v1.8.* is for 1.18.1"; JDK 8 for 1.12.2-1.16.5 — [SETUP.md](https://github.com/cabaletta/baritone/blob/master/SETUP.md). This is contradicted in detail by the release notes below: early v1.6.x releases were for 1.16.2 and 1.16.4.
- Tags in the v1.5-v1.7 range: v1.5.0-v1.5.3, v1.6.1-v1.6.5 (no v1.6.0), v1.7.1-v1.7.3 — [tags](https://github.com/cabaletta/baritone/tags)
- v1.6.1, published 2020-09-07: "For Minecraft 1.16.2 only. Forge IS supported." Assets: api, api-forge, standalone, standalone-forge, unoptimized, unoptimized-forge jars — [v1.6.1](https://github.com/cabaletta/baritone/releases/tag/v1.6.1)
- v1.6.2, published 2020-12-16: "For Minecraft 1.16.4 only. Forge IS supported." — [v1.6.2](https://github.com/cabaletta/baritone/releases/tag/v1.6.2)
- v1.6.3, published 2021-02-06: "For Minecraft 1.16.5 only. Forge IS supported. Fabric IS supported. Sodium IS supported." — [v1.6.3](https://github.com/cabaletta/baritone/releases/tag/v1.6.3)
- Branches today: 1.13.2, 1.14.4, 1.15.2, 1.16.5, 1.17.1, 1.18.2, 1.19.2, 1.19.3, 1.19.4, 1.20.1, 1.20.2, 1.20.4, 1.20.5, 1.21, 1.21.1, 1.21.3, 1.21.4, 1.21.5, 1.21.8, 1.21.10, 1.21.11, 26.1, 26.2, 26.3, plus master (1.12.2) and feature branches (benchmark, bot-system, builder-2, elytra work queue, inventoryImprovements, swim, sounds, ...). No 1.16.1-1.16.4 branch — [branches](https://github.com/cabaletta/baritone/branches/all)
- Latest releases: v1.20.0 for "Minecraft 26.3" (2026-09-23); v1.12.0 for 1.21.2/1.21.3, v1.11.3 for 1.21/1.21.1, v1.10.8 for 1.20.5/1.20.6 (all 2026-09-01) — [releases](https://github.com/cabaletta/baritone/releases)
- 1.16.5 branch build: `minecraft "com.mojang:minecraft:1.16.5"`, MCP mappings `[channel: 'snapshot', version: '20201028-1.16.3']`, Forge by default and `fabric-loom` when `-Pbaritone.fabric_build` is set, Fabric loader 0.9.1+build.205, Mixin 0.8.3, ProGuard 6.0.3, Java 1.8 — [build.gradle, 1.16.5](https://github.com/cabaletta/baritone/blob/1.16.5/build.gradle)
- Third-party: "Fabritone" (CDAGaming, GitLab) had a `fabric/1.16.3` branch and was described as 1.16.2-compatible in 2020 tutorials; I saw no 1.16.1 branch in its visible branch list — [Fabritone fabric/1.16.3](https://gitlab.com/CDAGaming/fabritone/-/tree/fabric/1.16.3), [Minecraft Forum tutorial](https://www.minecraftforum.net/forums/show-your-creation/videos/tutorials/3032437-how-to-get-baritone-auto-miner-in-1-16-2-download), [Fabritone branches](https://gitlab.com/CDAGaming/fabritone/-/branches)
- The 1.16.5 branch has no ElytraProcess — [process directory, 1.16.5](https://github.com/cabaletta/baritone/tree/1.16.5/src/main/java/baritone/process)

### Inferences
- Back-port effort estimate (my judgement, untested): start from v1.6.1 (1.16.2) rather than 1.16.5, since it is the closest code; swap to 1.16.1 mappings and fix the mixin targets that changed between 1.16.1 and 1.16.2. Mixin-heavy mods usually need a handful of target fixes across minor versions; expect days, not weeks, for a working jar, but the movement physics constants (ActionCosts) are unchanged across 1.16.x so the planner logic itself ports as-is.
- If only the planner is wanted (recommended), the version question disappears: block physics and movement speeds are the same in 1.16.1, and a re-implementation over our own map does not load into the client at all.
- Fabric support for 1.16 officially starts at 1.16.5; the 1.16.2 and 1.16.4 releases list Forge only (plus vanilla-launcher jars).

### Gaps
- I did not read the v1.6.4 and v1.6.5 release notes (presumably 1.16.5 bug-fix releases).
- No test of whether the 1.16.2 or 1.16.5 jars load on 1.16.1.
- I did not identify which specific mixin targets differ between 1.16.1 and 1.16.2.

## 5. Has Baritone (or a client built on it) completed the game, and under which claim class?

### Takeaway
Baritone by itself has never been claimed to beat the game; it has no item, crafting, combat or progression logic. Baritone-based AltoClef beat a random-seed world with zero human input in May 2021 and forks have reached about 1:03-1:09, which satisfies (a) only. No Baritone-based system satisfies (b) (it is an unlisted, state-reading client mod, and no run appears on official boards or in the speedrunning literature) or (c) (all perception is game memory and all actions are internal calls). I found no source showing any system, Baritone-based or otherwise, satisfying (b) or (c).

### Cited Findings
- Search for Baritone dragon kills returns AltoClef: "a special version of Baritone ... modified by TacoTechnica to include task-based actions" beat the game in "just over 3 hours" in 2021 — [search summary over sdxlturbo/altoclef pages](https://sdxlturbo.ai/blog-i-taught-an-ai-to-speedrun-minecraft-it-made-history-53223) (aggregator); primary: "Became the first bot to beat Minecraft fully autonomously on May 24, 2021" — [gaucho-matrero/altoclef](https://github.com/gaucho-matrero/altoclef); run video and "Bot%" rules (zero human input after one fixed command, random seed, ends at credits) — [TacoTechnica video](https://www.youtube.com/watch?v=baAa6s8tahA) (informal)
- Fastest fork runs, 1:09:14 and a mentioned 1h 3m, on 1.19.2 — [xercer video](https://www.youtube.com/watch?v=7kAmOTcxDnk) (informal; from the earlier notes)
- ChatClef's README claims it can "Beat the game solo" (Player2 + AltoClef + Baritone); no run evidence given — [elefant-ai/chatclef](https://github.com/elefant-ai/chatclef)
- A Baritone-based "Speedrun-Bot" for 1.21.11 ("SRBaritone", "Not full AltoClef — focused path + gather bot") has 0 stars and reports no completion — [barnesjayren0-sudo/Speedrun-Bot](https://github.com/barnesjayren0-sudo/Speedrun-Bot)
- mcbaratone (Python + Baritone bridge, 26.2) says its spawn-to-endgame mission "is not yet proven" — [jhwodchuck/mcbaratone](https://github.com/jhwodchuck/mcbaratone)
- The Wikipedia article on Minecraft speedrunning does not mention bots, AI, AltoClef or Baritone; it gives 6:39 by Skycrab (2026-07-27) as the 1.16-1.19 RSG record — [Wikipedia](https://en.wikipedia.org/wiki/Minecraft_speedrunning)
- Rules that exclude Baritone-style runs from (b): only Fabric mods in the legal-mods repository are allowed (Baritone and AltoClef are not on it), and macros are banned — [legal-mods repository](https://github.com/Minecraft-Java-Edition-Speedrunning/legal-mods), [MCSR rules](https://www.minecraftspeedrunning.com/public-resources/rules) (from the earlier notes)
- Non-Baritone comparators (for completeness, from the earlier notes): the Claude Opus 5 + Mineflayer MCP run killed the dragon on a fresh 1.21.4 world in 3h57m (Mineflayer, structured state) — [HF dataset card](https://huggingface.co/datasets/aibengineering/beat-the-game-minecraft); the 8:43 Astra/JEV run used a fixed seed, Peaceful, supplied coordinates and a pre-lit portal — [rmalde/minecraft-agent](https://github.com/rmalde/minecraft-agent) (informal)

| System | Uses Baritone? | (a) random seed, any means | (b) MCSR RSG rules | (c) pixels + keyboard/mouse |
|---|---|---|---|---|
| Baritone alone | yes | No claim found (no progression logic) | No | No |
| AltoClef (2021, original) | yes | Yes, ~3.5 h, 9th streamed attempt (informal) | No: unlisted mod, through-wall block scans, entity lists | No: KeyBinding/clickSlot/rotation writes |
| AltoClef forks (Marvion/MiranCZ) | yes (bundled fork) | Yes, ~1:03-1:09 on 1.19.2 (informal) | No | No |
| ChatClef / PlayerEngine family | yes (Baritone or Automatone) | Claimed in README, no evidence seen | No | No |
| Opus 5 + Mineflayer MCP (2026-09-15) | no | Yes (fresh world, 3h57m) | No | No |
| Astra/JEV 8:43 | no | No (fixed seed, Peaceful, supplied coordinates) | No | No |

### Inferences
- The answer to "are we sure these systems haven't beaten RSG before?" depends on the definition: they have beaten random seeds (a), roughly ten times slower than the human record; none has beaten RSG under the rules (b), and none from pixels (c). The rsg-agent goal (c, ideally also run under (b)-like constraints) remains unclaimed as far as these sources show.
- A strict reading of (b) would also fail any agent with an external process injecting OS input, since the rules ban macros and assume a human player; a "(b)-like" claim for an AI would need its own category definition, as the AltoClef author did with "Bot%".

### Gaps
- No primary speedrun.com page or leaderboard for a "Bot%" category was found; searches returned only the YouTube runs.
- The 1h 3m fork run and ChatClef's "beat the game solo" are unverified beyond video titles/README text.

## 6. Known use with learning systems: Baritone as an imitation-learning teacher, path labels, or an LLM's tool

### Takeaway
LLM-on-top-of-Baritone is common in 2025-2026 hobby projects (Axon, ChatClef, PlayerEngine companions, MineMind, ai-baritone-commander, mcbaratone), always as an in-client Fabric mod exposing Baritone commands as tools with privileged state in the prompt. I found no paper or repository that records Baritone trajectories as imitation-learning demonstrations, uses its paths as labels for a learned policy, or distills it into a pixel policy.

### Cited Findings
- LLM + Baritone projects and their state inputs: see section 3 (Axon sends exact position, health, hunger, biome, time and full inventory to Gemini, and calls Baritone functions) — [jeremy46231/axon](https://github.com/jeremy46231/axon); ChatClef (Player2 LLM + AltoClef + Baritone) — [elefant-ai/chatclef](https://github.com/elefant-ai/chatclef); PlayerEngine (Automatone + AltoClef, Player2 cloud brain) — [PlayerEngine](https://modrinth.com/mod/playerengine)
- A targeted search for Baritone with "behavior cloning", "imitation learning" or "expert demonstrations" returned only generic Minecraft imitation-learning papers (MineRL, BASALT, "Playing Minecraft with Behavioural Cloning") and nothing involving Baritone — [search results incl. arXiv 2005.03374](https://arxiv.org/pdf/2005.03374), [arXiv 2007.02701](https://arxiv.org/pdf/2007.02701)
- The closest learned-pathfinding analogues are outside Minecraft (PRIMAL, MAPF-GPT trained on 1 billion expert observation-action pairs from planners) — [MAPF-GPT](https://arxiv.org/pdf/2409.00134), [PRIMAL](https://arxiv.org/abs/1809.03531)
- A TypeScript port reusing Baritone's tick costs exists for Mineflayer (baritone-ts) — [WiegerWolf/baritone-ts](https://github.com/WiegerWolf/baritone-ts) (from the earlier notes)
- The earlier notes found the scripted-bot-as-teacher recording pipeline exists for Mineflayer (Solaris, 12.64M frames) but not for Baritone — [SolarisEngine](https://solaris-wm.github.io/solaris-engine/system_overview.html)

### Inferences
- Concrete ways rsg-agent could use Baritone without compromising its run-time claim:
  1. **Planner port**: reimplement the 22 moves and tick costs over the agent's own perceived voxel map, with conservative lava/fall margins; executor turns the move list into keyboard/mouse.
  2. **Offline oracle**: in evaluation worlds, run real Baritone (privileged) to compute the optimal travel time between the same points; report the pixel agent's travel-time ratio.
  3. **Teacher data**: record Baritone with `freeLook false`, `smoothLook true`, `antiCheatCompatibility` considered, on 1.16.5 or a 1.16.1 back-port, logging forced key states and per-tick yaw/pitch deltas as action labels; restrict it (legitMine-style) where possible, and note that its pathing still uses unseen blocks.
  4. **Privileged ablation**: an "assist" mode where the LLM strategist calls Baritone via a bridge, reported separately as a structured-state upper bound, not as the main result.
- The LLM-plus-Baritone pattern is effective for casual goals but every example relies on exact position, inventory and through-wall block knowledge, which is the information the pixel agent will not have.

### Gaps
- No primary evidence of Baritone recordings used for training anywhere; this appears to be open ground, as the earlier notes also concluded.
- None of the LLM-plus-Baritone projects report success rates or completion of the full game.
