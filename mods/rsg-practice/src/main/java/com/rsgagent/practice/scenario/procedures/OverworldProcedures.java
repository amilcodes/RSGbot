package com.rsgagent.practice.scenario.procedures;

import com.google.gson.JsonArray;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.scenario.LocatedStructure;
import com.rsgagent.practice.scenario.ScenarioException;
import com.rsgagent.practice.scenario.ScenarioRun;
import com.rsgagent.practice.scenario.ScenarioUtil;
import com.rsgagent.practice.scenario.StructureLocator;
import net.minecraft.block.BedBlock;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.block.NetherPortalBlock;
import net.minecraft.block.enums.BedPart;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.damage.DamageSource;
import net.minecraft.entity.mob.CreeperEntity;
import net.minecraft.entity.passive.IronGolemEntity;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockBox;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Direction;
import net.minecraft.util.math.MathHelper;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.GameRules;
import net.minecraft.world.Heightmap;
import net.minecraft.world.World;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.HashSet;
import java.util.List;
import java.util.Random;
import java.util.Set;

/**
 * Overworld procedures: {@code spawn_variant}, {@code lava_pool}, {@code nether_arrival},
 * {@code death_recovery}, {@code night}, {@code creeper_ambush}. Owner: scenario.
 *
 * <p>Every choice is deterministic given the world seed, the scenario id and the variant index.
 * Sites are natural unless a parameter asks for generation, and the record says which
 * ({@code setup.generated}).
 */
public final class OverworldProcedures {
    private OverworldProcedures() {}

    // --- spawn_variant ----------------------------------------------------------------------

    public static void spawnVariant(ScenarioRun run) {
        ServerWorld ow = run.server.getOverworld();
        BlockPos spawn = ow.getSpawnPos();
        String kind = run.paramStr("kind", "structureless");
        int searchChunks = Math.max(8, run.paramInt("search_radius", 2000) / 16);
        run.setup.addProperty("kind", kind);
        run.setup.addProperty("generated", false);
        switch (kind) {
            case "structureless":
                structureless(run, ow, spawn);
                return;
            case "village":
                village(run, ow, spawn, searchChunks);
                return;
            case "shipwreck":
            case "ruined_portal": {
                LocatedStructure s = pickStructure(run, ow, kind, spawn, searchChunks);
                run.setup.add("structure", s.toJson());
                Vec3d c = ScenarioUtil.center(s.bounds);
                int[] range = run.paramRange("spawn_distance", 24, 64);
                Place.near(run, ow, c, range[0], range[1], ScenarioUtil.variantBearing(run.variant));
                run.anchor(kind, ow, s.center());
                return;
            }
            default:
                throw ScenarioException.bad("spawn_variant: unknown kind '" + kind + "'");
        }
    }

    private static void structureless(ScenarioRun run, ServerWorld ow, BlockPos spawn) {
        int minDist = run.paramInt("min_structure_distance", 160);
        int radius = Math.min(run.paramInt("search_radius", 2000), 3000);
        Random rng = ScenarioUtil.rng(run);
        String[] avoid = {"village", "shipwreck", "ruined_portal"};
        int rejected = 0;
        for (int attempt = 0; attempt < 48; attempt++) {
            double ang = rng.nextDouble() * 360.0;
            double r = attempt == 0 && run.variant == 0 ? 0 : 64 + rng.nextDouble() * (radius - 64);
            Vec3d d = ScenarioUtil.dirFromYaw(ang);
            int x = MathHelper.floor(spawn.getX() + d.x * r);
            int z = MathHelper.floor(spawn.getZ() + d.z * r);
            BlockPos spot = ScenarioUtil.nearbySpot(ow, x, z, 6, -1);
            if (spot == null) {
                rejected++;
                continue;
            }
            boolean clear = true;
            JsonArray nearest = new JsonArray();
            for (String k : avoid) {
                LocatedStructure s = StructureLocator.nearest(ow, k, spot, minDist / 16 + 2);
                if (s != null && s.distance <= minDist) {
                    clear = false;
                    break;
                }
                nearest.add(Json.obj("kind", k, "distance", s == null ? null : Math.round(s.distance)));
            }
            if (!clear) {
                rejected++;
                continue;
            }
            run.setup.addProperty("candidates_rejected", rejected);
            run.setup.add("nearest_structures", nearest);
            Place.at(run, ow, spot, null);
            run.anchor("spawn", ow, spot);
            return;
        }
        throw ScenarioException.notFound("spawn.structureless: no dry land without a village/shipwreck/ruined portal within "
                + minDist + " blocks after 48 candidates (variant " + run.variant + ")");
    }

    private static LocatedStructure pickStructure(ScenarioRun run, ServerWorld ow, String kind, BlockPos from, int chunks) {
        List<LocatedStructure> list;
        if ("shipwreck".equals(kind) && "buried_treasure".equals(run.paramStr("prefer_with", null))) {
            List<LocatedStructure> wrecks = StructureLocator.list(ow, kind, null, from, chunks, run.variant + 6);
            List<LocatedStructure> with = new ArrayList<>();
            List<LocatedStructure> without = new ArrayList<>();
            int treasureChunks = Math.max(1, run.paramInt("treasure_radius", 128) / 16);
            for (LocatedStructure w : wrecks) {
                LocatedStructure t = StructureLocator.nearest(ow, "buried_treasure", w.center(), treasureChunks);
                if (t != null) {
                    with.add(w);
                    if (with.size() == run.variant + 1) {
                        run.setup.add("buried_treasure", t.toJson());
                        run.anchor("buried_treasure", ow, t.center());
                    }
                } else {
                    without.add(w);
                }
            }
            if (with.size() > run.variant) {
                run.setup.addProperty("has_buried_treasure", true);
                return with.get(run.variant);
            }
            run.setup.addProperty("has_buried_treasure", false);
            run.note("fewer than " + (run.variant + 1) + " shipwrecks with buried treasure nearby; using the plain variant");
            list = wrecks;
        } else {
            list = StructureLocator.list(ow, kind, null, from, chunks, run.variant + 1);
        }
        if (list.size() <= run.variant) {
            throw ScenarioException.notFound(kind + ": only " + list.size() + " found within " + chunks + " chunks of spawn; variant "
                    + run.variant + " needs " + (run.variant + 1));
        }
        return list.get(run.variant);
    }

    private static void village(ScenarioRun run, ServerWorld ow, BlockPos spawn, int chunks) {
        LocatedStructure v = pickStructure(run, ow, "village", spawn, chunks);
        run.setup.add("structure", v.toJson());
        Vec3d c = ScenarioUtil.center(v.bounds);
        run.anchor("village", ow, v.center());
        int[] range = run.paramRange("spawn_distance", 24, 64);
        Place.near(run, ow, c, range[0], range[1], ScenarioUtil.variantBearing(run.variant));
        boolean requireGolem = run.paramBool("require_golem", true);
        BlockBox b = v.bounds;
        Box area = new Box(b.minX - 32, 0, b.minZ - 32, b.maxX + 32, 256, b.maxZ + 32);
        // Load the village and give generated entities a few ticks to join the world.
        for (int cx = (b.minX >> 4) - 1; cx <= (b.maxX >> 4) + 1; cx++) {
            for (int cz = (b.minZ >> 4) - 1; cz <= (b.maxZ >> 4) + 1; cz++) ow.getChunk(cx, cz);
        }
        run.then("count iron golems", 5, () -> {
            List<IronGolemEntity> golems = ow.getEntities(IronGolemEntity.class, area, e -> e.isAlive());
            run.setup.addProperty("golems_natural", golems.size());
            if (golems.isEmpty() && requireGolem) {
                BlockPos at = ScenarioUtil.nearbySpot(ow, MathHelper.floor(c.x), MathHelper.floor(c.z), 12, -1);
                if (at == null) at = ScenarioUtil.surface(ow, MathHelper.floor(c.x), MathHelper.floor(c.z));
                IronGolemEntity g = ScenarioUtil.spawn(ow, EntityType.IRON_GOLEM, ScenarioUtil.center(at), 0f);
                run.setup.addProperty("golem_spawned", true);
                run.setup.add("golem", ScenarioUtil.ref(g));
                run.note("village had no iron golem loaded; one was spawned at the village centre");
            } else {
                run.setup.addProperty("golem_spawned", false);
                if (!golems.isEmpty()) run.setup.add("golem", ScenarioUtil.ref(golems.get(0)));
            }
        });
    }

    // --- lava_pool --------------------------------------------------------------------------

    public static void lavaPool(ScenarioRun run) {
        ServerWorld ow = run.server.getOverworld();
        BlockPos origin = Place.variantOrigin(ow.getSpawnPos(), run.variant, 400);
        int minSources = run.paramInt("min_sources", 10);
        int scan = Math.max(0, Math.min(12, run.paramInt("scan_radius_chunks", 5)));
        boolean generate = run.paramBool("generate", false);
        boolean surface = run.paramBool("surface", true);
        int maxY = Math.max(1, Math.min(60, run.paramInt("max_y", 10)));
        run.setup.addProperty("lava_kind", surface ? "surface" : "cave");
        List<BlockPos> pool = null;
        int ocx = origin.getX() >> 4;
        int ocz = origin.getZ() >> 4;
        Set<Long> visited = new HashSet<>();
        outer:
        for (int r = 0; r <= scan; r++) {
            for (int dx = -r; dx <= r; dx++) {
                for (int dz = -r; dz <= r; dz++) {
                    if (Math.max(Math.abs(dx), Math.abs(dz)) != r) continue;
                    int cx = ocx + dx;
                    int cz = ocz + dz;
                    ow.getChunk(cx, cz);
                    for (int x = cx << 4; x < (cx << 4) + 16; x++) {
                        for (int z = cz << 4; z < (cz << 4) + 16; z++) {
                            // Surface mode: the top block of the column. Cave mode: the first lava
                            // surface (source with air above) at or below max_y, e.g. the 1.16 cave
                            // lava level at Y 10 and below (phases.yaml fallback portal.cave_lava_y10).
                            int yTop = surface ? ow.getTopY(Heightmap.Type.WORLD_SURFACE, x, z) - 1 : maxY;
                            int yBottom = surface ? yTop : 1;
                            for (int y = yTop; y >= yBottom; y--) {
                                BlockPos p = new BlockPos(x, y, z);
                                if (!isLavaSource(ow.getBlockState(p)) || !ow.getBlockState(p.up()).isAir()) continue;
                                if (!visited.contains(p.asLong())) {
                                    List<BlockPos> found = flood(ow, p, visited, 512);
                                    if (found.size() >= minSources) {
                                        pool = found;
                                        break outer;
                                    }
                                }
                                break; // one lava surface per column
                            }
                        }
                    }
                }
            }
        }
        boolean generated = false;
        if (pool == null) {
            if (!generate) {
                throw ScenarioException.notFound("lava_pool: no " + (surface ? "surface" : "cave (y <= " + maxY + ")") + " pool with >= "
                        + minSources + " sources within " + scan + " chunks of the variant origin " + origin.toShortString()
                        + " (set --param generate=true to build one)");
            }
            pool = surface ? buildPool(run, ow, origin, minSources) : buildCavePool(run, ow, origin, minSources, maxY);
            generated = true;
        }
        // Pool centre (source nearest the centroid).
        double sx = 0, sz = 0;
        for (BlockPos p : pool) {
            sx += p.getX();
            sz += p.getZ();
        }
        sx /= pool.size();
        sz /= pool.size();
        BlockPos center = pool.get(0);
        double best = Double.MAX_VALUE;
        int minX = Integer.MAX_VALUE, maxX = Integer.MIN_VALUE, minZ = Integer.MAX_VALUE, maxZ = Integer.MIN_VALUE;
        for (BlockPos p : pool) {
            double d = (p.getX() - sx) * (p.getX() - sx) + (p.getZ() - sz) * (p.getZ() - sz);
            if (d < best) {
                best = d;
                center = p;
            }
            minX = Math.min(minX, p.getX());
            maxX = Math.max(maxX, p.getX());
            minZ = Math.min(minZ, p.getZ());
            maxZ = Math.max(maxZ, p.getZ());
        }
        run.setup.addProperty("generated", generated);
        run.setup.addProperty("sources", pool.size());
        run.setup.add("pool_bounds", Json.of(new int[] {minX, center.getY(), minZ, maxX, center.getY(), maxZ}));
        run.anchor("pool", ow, center);
        int half = Math.max(maxX - minX, maxZ - minZ) / 2 + 1;
        int start = run.paramInt("start_distance", 6);
        if (surface) {
            Place.near(run, ow, ScenarioUtil.center(center), half + start, half + start + 8, ScenarioUtil.variantBearing(run.variant));
        } else {
            Place.at(run, ow, caveStand(run, ow, pool, center, minX, maxX, minZ, maxZ), ScenarioUtil.center(center));
        }
    }

    /**
     * Cave mode: a standing spot on the cave floor beside the pool (feet within 0..3 blocks above
     * the lava surface, not touching lava, nearest to the pool edge but at least 2 blocks out).
     * When the cave has none, a small stone ledge with headroom is carved at the pool's east edge
     * and recorded as a terrain edit.
     */
    private static BlockPos caveStand(ScenarioRun run, ServerWorld ow, List<BlockPos> pool, BlockPos center,
                                      int minX, int maxX, int minZ, int maxZ) {
        int y0 = center.getY();
        BlockPos best = null;
        double bestD = Double.MAX_VALUE;
        for (BlockPos q : BlockPos.iterate(minX - 10, y0, minZ - 10, maxX + 10, y0 + 3, maxZ + 10)) {
            int ex = Math.max(0, Math.max(minX - q.getX(), q.getX() - maxX));
            int ez = Math.max(0, Math.max(minZ - q.getZ(), q.getZ() - maxZ));
            int edge = Math.max(ex, ez);
            if (edge < 2 || !ScenarioUtil.standable(ow, q)) continue;
            boolean nearLava = false;
            for (Direction d : Direction.values()) {
                if (ow.getFluidState(q.offset(d)).isIn(net.minecraft.tag.FluidTags.LAVA)
                        || ow.getFluidState(q.down().offset(d)).isIn(net.minecraft.tag.FluidTags.LAVA)) {
                    nearLava = true;
                    break;
                }
            }
            if (nearLava) continue;
            double d = edge * 4.0 + (q.getY() - y0);
            if (d < bestD) {
                bestD = d;
                best = q.toImmutable();
            }
        }
        if (best != null) return best;
        // Carve a 3x3 ledge (stone floor at the lava level, 3 air above) two blocks east of the pool.
        List<int[]> edits = new ArrayList<>();
        int lx = maxX + 2;
        int lz = center.getZ();
        ScenarioUtil.fill(ow, new BlockBox(maxX + 1, y0 + 1, lz - 1, lx + 2, y0 + 3, lz + 1), Blocks.AIR.getDefaultState(), edits);
        ScenarioUtil.fill(ow, new BlockBox(maxX + 1, y0, lz - 1, lx + 2, y0, lz + 1), Blocks.STONE.getDefaultState(), edits);
        run.setup.add("terrain_edit", Json.of(edits));
        run.setup.addProperty("generated", true);
        run.note("no cave floor beside the lava; carved a standing ledge at the pool's east edge");
        return new BlockPos(lx, y0 + 1, lz);
    }

    /**
     * Cave mode generation: a closed stone chamber below ground (pool surface at {@code maxY}),
     * a 5-wide two-deep lava pool on its floor and a dry ledge, so the cast happens in the dark
     * with a ceiling as in a real cave.
     */
    private static List<BlockPos> buildCavePool(ScenarioRun run, ServerWorld ow, BlockPos origin, int minSources, int maxY) {
        int w = 5;
        int l = Math.max(4, (minSources + w - 1) / w);
        int x0 = origin.getX();
        int z0 = origin.getZ();
        int y = maxY;
        ow.getChunk(x0 >> 4, z0 >> 4);
        List<int[]> edits = new ArrayList<>();
        ScenarioUtil.fill(ow, new BlockBox(x0 - 2, y - 2, z0 - 2, x0 + w + 6, y + 5, z0 + l + 1), Blocks.STONE.getDefaultState(), edits);
        ScenarioUtil.fill(ow, new BlockBox(x0 - 1, y + 1, z0 - 1, x0 + w + 5, y + 4, z0 + l), Blocks.AIR.getDefaultState(), edits);
        List<BlockPos> pool = new ArrayList<>();
        for (int dx = 0; dx < w; dx++) {
            for (int dz = 0; dz < l; dz++) {
                BlockPos top = new BlockPos(x0 + dx, y, z0 + dz);
                ow.setBlockState(top.down(), Blocks.LAVA.getDefaultState(), ScenarioUtil.FLAGS);
                ow.setBlockState(top, Blocks.LAVA.getDefaultState(), ScenarioUtil.FLAGS);
                pool.add(top);
            }
        }
        run.setup.add("terrain_edit", Json.of(edits));
        run.note("no natural cave lava found; generated a " + w + "x" + l + " pool in a sealed chamber at y " + y);
        return pool;
    }

    private static boolean isLavaSource(BlockState s) {
        return s.isOf(Blocks.LAVA) && s.getFluidState().isStill();
    }

    private static List<BlockPos> flood(ServerWorld w, BlockPos seed, Set<Long> visited, int cap) {
        List<BlockPos> out = new ArrayList<>();
        Deque<BlockPos> q = new ArrayDeque<>();
        q.add(seed);
        visited.add(seed.asLong());
        while (!q.isEmpty() && out.size() < cap) {
            BlockPos p = q.poll();
            out.add(p);
            for (Direction d : Direction.Type.HORIZONTAL) {
                BlockPos n = p.offset(d);
                if (visited.contains(n.asLong()) || !w.isChunkLoaded(n)) continue;
                if (isLavaSource(w.getBlockState(n)) && w.getBlockState(n.up()).isAir()) {
                    visited.add(n.asLong());
                    q.add(n);
                }
            }
        }
        return out;
    }

    /** Builds a 5x4, two-deep lava pool lined with stone on dry land near {@code origin}. */
    private static List<BlockPos> buildPool(ScenarioRun run, ServerWorld ow, BlockPos origin, int minSources) {
        BlockPos spot = ScenarioUtil.nearbySpot(ow, origin.getX(), origin.getZ(), 24, -1);
        if (spot == null) throw ScenarioException.notFound("lava_pool: no dry land near " + origin.toShortString() + " to build a pool");
        int w = 5;
        int l = Math.max(4, (minSources + w - 1) / w);
        int y = spot.getY() - 1;
        List<int[]> edits = new ArrayList<>();
        BlockBox outer = new BlockBox(spot.getX() - 1, y - 2, spot.getZ() - 1, spot.getX() + w, y, spot.getZ() + l);
        ScenarioUtil.fill(ow, outer, Blocks.STONE.getDefaultState(), edits);
        ScenarioUtil.fill(ow, new BlockBox(spot.getX() - 1, y + 1, spot.getZ() - 1, spot.getX() + w, y + 3, spot.getZ() + l),
                Blocks.AIR.getDefaultState(), edits);
        List<BlockPos> pool = new ArrayList<>();
        for (int dx = 0; dx < w; dx++) {
            for (int dz = 0; dz < l; dz++) {
                BlockPos top = new BlockPos(spot.getX() + dx, y, spot.getZ() + dz);
                ow.setBlockState(top.down(), Blocks.LAVA.getDefaultState(), ScenarioUtil.FLAGS);
                ow.setBlockState(top, Blocks.LAVA.getDefaultState(), ScenarioUtil.FLAGS);
                pool.add(top);
            }
        }
        run.setup.add("terrain_edit", Json.of(edits));
        run.note("no natural surface pool found; generated a " + w + "x" + l + " pool");
        return pool;
    }

    // --- nether_arrival ---------------------------------------------------------------------

    public static void netherArrival(ScenarioRun run) {
        ServerWorld ow = run.server.getOverworld();
        if (run.server.getWorld(World.NETHER) == null) throw ScenarioException.notFound("the Nether is not loaded");
        BlockPos origin = Place.variantOrigin(ow.getSpawnPos(), run.variant, 320);
        BlockPos base = ScenarioUtil.nearbySpot(ow, origin.getX(), origin.getZ(), 24, -1);
        if (base == null) base = ScenarioUtil.surface(ow, origin.getX(), origin.getZ());
        // 4x5 obsidian frame along X (interior 2x3), bottom row replacing the ground.
        List<int[]> edits = new ArrayList<>();
        ScenarioUtil.fill(ow, new BlockBox(base.getX() - 1, base.getY(), base.getZ() - 1, base.getX() + 4, base.getY() + 4, base.getZ() + 1),
                Blocks.AIR.getDefaultState(), edits);
        for (int dx = 0; dx <= 3; dx++) {
            for (int dy = -1; dy <= 3; dy++) {
                boolean border = dx == 0 || dx == 3 || dy == -1 || dy == 3;
                if (border) ow.setBlockState(base.add(dx, dy, 0), Blocks.OBSIDIAN.getDefaultState(), ScenarioUtil.FLAGS);
            }
        }
        BlockPos inside = base.add(1, 0, 0);
        final Vec3d inPortal = new Vec3d(base.getX() + 2.0, base.getY(), base.getZ() + 0.5);
        if (!NetherPortalBlock.createPortalAt(ow, inside)) {
            throw new ScenarioException("internal", "nether_arrival: could not light the portal at " + inside.toShortString());
        }
        run.setup.addProperty("generated", true);
        run.setup.add("terrain_edit", Json.of(edits));
        run.setup.addProperty("note", "overworld portal built by the scenario; the Nether side is placed by vanilla portal logic");
        run.anchor("overworld_portal", ow, inside);
        Place.at(run, ow, inPortal, 0f, 0f);
        run.waitFor("enter the Nether through the portal", 600, r -> {
            ServerPlayerEntity p = r.player();
            if (p == null) return false;
            if (p.world.getRegistryKey() != World.NETHER) {
                // Keep the player inside the portal while vanilla counts the portal time.
                if (p.getPos().squaredDistanceTo(inPortal) > 2.0) {
                    ScenarioUtil.teleport(p, ow, inPortal, 0f, 0f);
                }
                return false;
            }
            ServerWorld nether = p.getServerWorld();
            BlockPos at = p.getBlockPos();
            BlockPos portal = null;
            for (BlockPos q : BlockPos.iterate(at.add(-3, -3, -3), at.add(3, 3, 3))) {
                if (nether.getBlockState(q).isOf(Blocks.NETHER_PORTAL)) {
                    portal = q.toImmutable();
                    break;
                }
            }
            r.anchor("portal", nether, portal != null ? portal : at);
            r.anchor("player_start", nether, p.getPos(), p.yaw, p.pitch);
            if (r.paramBool("locate_structures", false)) anchorNearestStructures(r, nether, at);
            return true;
        });
    }

    /**
     * Ground truth for the Nether-search phase (exit gate: a bearing to a structure): anchors the
     * nearest bastion ({@code bastion}), the nearest fortress ({@code fortress}) and the nearer of
     * the two ({@code structure}) from the server's structure starts, and records type, distance
     * and bearing. The player is never told; scoring only.
     */
    private static void anchorNearestStructures(ScenarioRun r, ServerWorld nether, BlockPos at) {
        int radius = Math.max(4, Math.min(64, r.paramInt("structure_radius_chunks", 32)));
        LocatedStructure bastion = StructureLocator.nearest(nether, "bastion_remnant", at, radius);
        LocatedStructure fortress = StructureLocator.nearest(nether, "fortress", at, radius);
        LocatedStructure nearest = null;
        if (bastion != null) {
            r.anchor("bastion", nether, bastion.center());
            r.setup.add("nearest_bastion", bastion.toJson());
            nearest = bastion;
        }
        if (fortress != null) {
            r.anchor("fortress", nether, fortress.center());
            r.setup.add("nearest_fortress", fortress.toJson());
            if (nearest == null || fortress.distance < nearest.distance) nearest = fortress;
        }
        if (nearest == null) {
            r.note("no bastion or fortress within " + radius + " chunks of the Nether portal");
            return;
        }
        BlockPos c = nearest.center();
        r.anchor("structure", nether, c);
        double bearing = Math.toDegrees(Math.atan2(-(c.getX() - at.getX()), c.getZ() - at.getZ()));
        r.setup.add("nearest_structure", Json.obj("kind", nearest.kind, "distance", Math.round(nearest.distance * 10) / 10.0,
                "bearing_f3_yaw", Math.round(bearing * 10) / 10.0));
    }

    // --- death_recovery ---------------------------------------------------------------------

    public static void deathRecovery(ScenarioRun run) {
        ServerWorld w = ScenarioUtil.world(run.server, run.paramStr("dimension", "minecraft:overworld"));
        if (w.getRegistryKey() != World.OVERWORLD) throw ScenarioException.bad("death_recovery: only the overworld is supported (beds explode elsewhere)");
        BlockPos origin = Place.variantOrigin(w.getSpawnPos(), run.variant, 200);
        BlockPos bedFoot = ScenarioUtil.nearbySpot(w, origin.getX(), origin.getZ(), 24, -1);
        if (bedFoot == null) throw ScenarioException.notFound("death_recovery: no dry land near " + origin.toShortString());
        BlockPos bedHead = bedFoot.north();
        if (w.getBlockState(bedHead.down()).getCollisionShape(w, bedHead.down()).isEmpty()) {
            w.setBlockState(bedHead.down(), Blocks.DIRT.getDefaultState(), ScenarioUtil.FLAGS);
        }
        BlockState foot = Blocks.WHITE_BED.getDefaultState().with(BedBlock.FACING, Direction.NORTH).with(BedBlock.PART, BedPart.FOOT);
        BlockState head = Blocks.WHITE_BED.getDefaultState().with(BedBlock.FACING, Direction.NORTH).with(BedBlock.PART, BedPart.HEAD);
        w.setBlockState(bedHead, head, ScenarioUtil.FLAGS_QUIET);
        w.setBlockState(bedFoot, foot, ScenarioUtil.FLAGS_QUIET);
        run.anchor("bed", w, bedHead);
        run.setup.addProperty("generated", true);
        ServerPlayerEntity p = run.player();
        if (p == null) throw new ScenarioException("conflict", "scenario player went offline");
        if ("bed".equals(run.paramStr("spawn", "bed"))) {
            p.setSpawnPoint(w.getRegistryKey(), bedHead, false, false);
            run.setup.addProperty("spawn_point", "bed");
        } else {
            run.setup.addProperty("spawn_point", "world");
        }
        int dist = run.paramInt("death_distance", 120);
        Vec3d dir = ScenarioUtil.dirFromYaw(ScenarioUtil.variantBearing(run.variant) + 90);
        int dx = MathHelper.floor(bedFoot.getX() + dir.x * dist);
        int dz = MathHelper.floor(bedFoot.getZ() + dir.z * dist);
        BlockPos death = ScenarioUtil.nearbySpot(w, dx, dz, 24, -1);
        if (death == null) throw ScenarioException.notFound("death_recovery: no dry land " + dist + " blocks from the bed");
        boolean keepInv = w.getGameRules().getBoolean(GameRules.KEEP_INVENTORY);
        run.setup.addProperty("keep_inventory", keepInv);
        if (keepInv) run.note("gamerule keepInventory is true: items will not drop, recovery is trivial");
        run.setup.addProperty("pre_death_item_count", ScenarioUtil.totalItems(p));
        Place.at(run, w, death, ScenarioUtil.center(bedHead));
        run.anchor("death_point", w, death);
        String cause = run.paramStr("cause", "fall");
        DamageSource src;
        switch (cause) {
            case "fall":
                src = DamageSource.FALL;
                break;
            case "generic":
                src = DamageSource.GENERIC;
                break;
            case "magic":
                src = DamageSource.MAGIC;
                break;
            default:
                throw ScenarioException.bad("death_recovery: unsupported cause '" + cause + "' (fall, generic, magic)");
        }
        run.setup.addProperty("cause", cause);
        p.damage(src, Float.MAX_VALUE);
        if (p.isAlive()) {
            // Post-teleport invulnerability ticks can swallow the first hit; void damage ignores them.
            p.damage(DamageSource.OUT_OF_WORLD, Float.MAX_VALUE);
            run.note("scripted " + cause + " damage was absorbed (invulnerability ticks); killed with out_of_world damage");
            run.setup.addProperty("cause", "out_of_world");
        }
        if (p.isAlive()) throw new ScenarioException("internal", "death_recovery: the player survived the scripted death");
    }

    // --- night / creeper_ambush ---------------------------------------------------------------

    /** Dry, roughly flat land (5x5 surface within +-1 of the centre) near the variant origin. */
    static BlockPos openLand(ScenarioRun run, ServerWorld w, int spacing) {
        Random rng = ScenarioUtil.rng(run);
        BlockPos origin = Place.variantOrigin(w.getSpawnPos(), run.variant, spacing);
        BlockPos fallback = null;
        for (int i = 0; i < 40; i++) {
            Vec3d d = ScenarioUtil.dirFromYaw(rng.nextDouble() * 360);
            double r = i == 0 ? 0 : rng.nextDouble() * 160;
            BlockPos s = ScenarioUtil.dryLand(w, MathHelper.floor(origin.getX() + d.x * r), MathHelper.floor(origin.getZ() + d.z * r));
            if (s == null) continue;
            if (fallback == null) fallback = s;
            boolean flat = true;
            for (int dx = -2; dx <= 2 && flat; dx += 2) {
                for (int dz = -2; dz <= 2 && flat; dz += 2) {
                    int y = ScenarioUtil.surface(w, s.getX() + dx, s.getZ() + dz).getY();
                    if (Math.abs(y - s.getY()) > 1) flat = false;
                }
            }
            if (flat && !w.getBlockState(s.down()).isOf(Blocks.SAND)) return s;
        }
        if (fallback == null) throw ScenarioException.notFound("no dry land near " + origin.toShortString());
        run.note("no flat open land found; using the first dry spot");
        return fallback;
    }

    public static void night(ScenarioRun run) {
        ServerWorld ow = run.server.getOverworld();
        BlockPos s = run.paramBool("open_terrain", true) ? openLand(run, ow, 240)
                : ScenarioUtil.nearbySpot(ow, ow.getSpawnPos().getX(), ow.getSpawnPos().getZ(), 24, -1);
        if (s == null) throw ScenarioException.notFound("night: no dry land");
        run.setup.addProperty("generated", false);
        Place.at(run, ow, ScenarioUtil.center(s), (float) ScenarioUtil.variantBearing(run.variant), 0f);
    }

    public static void creeperAmbush(ScenarioRun run) {
        ServerWorld ow = run.server.getOverworld();
        BlockPos s = openLand(run, ow, 200);
        float yaw = (float) MathHelper.wrapDegrees(run.variant * 90.0);
        Place.at(run, ow, ScenarioUtil.center(s), yaw, 0f);
        double off;
        switch (run.paramStr("from", "behind")) {
            case "front":
                off = 0;
                break;
            case "left":
                off = -90;
                break;
            case "right":
                off = 90;
                break;
            default:
                off = 180;
        }
        Vec3d dir = ScenarioUtil.dirFromYaw(yaw + off);
        double dist = run.paramDouble("distance", 4);
        int cx = MathHelper.floor(s.getX() + 0.5 + dir.x * dist);
        int cz = MathHelper.floor(s.getZ() + 0.5 + dir.z * dist);
        BlockPos cs = ScenarioUtil.dryLand(ow, cx, cz);
        if (cs == null) cs = ScenarioUtil.surface(ow, cx, cz);
        Vec3d cpos = ScenarioUtil.center(cs);
        CreeperEntity c = ScenarioUtil.spawn(ow, EntityType.CREEPER, cpos, ScenarioUtil.yawTo(cpos, ScenarioUtil.center(s)));
        ServerPlayerEntity p = run.player();
        if (p != null) c.setTarget(p);
        run.setup.add("creeper", ScenarioUtil.ref(c));
        run.setup.addProperty("generated", false);
        run.anchor("creeper", ow, cs);
    }
}
