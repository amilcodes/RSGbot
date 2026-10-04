package com.rsgagent.practice.scenario.procedures;

import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.scenario.LocatedStructure;
import com.rsgagent.practice.scenario.ScenarioException;
import com.rsgagent.practice.scenario.ScenarioRun;
import com.rsgagent.practice.scenario.ScenarioUtil;
import com.rsgagent.practice.scenario.StructureLocator;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.block.EndPortalFrameBlock;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.structure.StructureStart;
import net.minecraft.util.math.BlockBox;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.ChunkPos;
import net.minecraft.util.math.Direction;
import net.minecraft.util.math.MathHelper;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.gen.feature.StructureFeature;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/**
 * Stronghold procedures: {@code eye_start}, {@code stronghold_entry}, {@code stronghold_portal_room}.
 * Owner: scenario.
 *
 * <p>The eye-of-ender target is always what vanilla computes
 * ({@link StructureLocator#eyeTarget}); the record reports its chunk offset rather than assuming
 * (8, 8) (fact V11).
 */
public final class StrongholdProcedures {
    private StrongholdProcedures() {}

    /** Stronghold chunks sorted by distance from the overworld spawn. */
    static List<ChunkPos> sorted(ServerWorld ow) {
        BlockPos s = ow.getSpawnPos();
        List<ChunkPos> l = new ArrayList<>(StructureLocator.strongholdChunks(ow));
        if (l.isEmpty()) throw ScenarioException.notFound("strongholds do not generate in this world");
        l.sort(Comparator.comparingDouble(c -> sq((c.x << 4) + 8 - s.getX()) + sq((c.z << 4) + 8 - s.getZ())));
        return l;
    }

    private static double sq(double v) {
        return v * v;
    }

    /** Index from a "stronghold" parameter: "nearest" = 0, "second" = 1, or a number. */
    static int index(ScenarioRun run, int fallback) {
        String s = run.paramStr("stronghold", null);
        if (s == null) return fallback;
        switch (s) {
            case "nearest":
                return fallback;
            case "second":
                return 1;
            case "third":
                return 2;
            default:
                try {
                    return Integer.parseInt(s);
                } catch (NumberFormatException e) {
                    throw ScenarioException.bad("stronghold must be nearest|second|third|<index>");
                }
        }
    }

    static LocatedStructure stronghold(ScenarioRun run, ServerWorld ow, int idx) {
        List<ChunkPos> l = sorted(ow);
        if (idx < 0 || idx >= l.size()) throw ScenarioException.bad("stronghold index " + idx + " out of range (0.." + (l.size() - 1) + ")");
        ChunkPos c = l.get(idx);
        StructureStart<?> start = StructureLocator.startAt(ow, StructureFeature.STRONGHOLD, c);
        if (start == null) throw ScenarioException.notFound("stronghold start missing at chunk " + c);
        LocatedStructure ls = StructureLocator.describe(ow, start, ow.getSpawnPos());
        run.setup.add("structure", ls.toJson());
        run.setup.addProperty("stronghold_index", idx);
        return ls;
    }

    private static void eyeTargetAnchor(ScenarioRun run, ServerWorld ow, BlockPos from, LocatedStructure chosen) {
        BlockPos t = StructureLocator.eyeTarget(ow, from);
        if (t == null) {
            run.setup.add("eye_target", null);
            return;
        }
        run.anchor("eye_target", ow, t);
        boolean same = chosen == null || (t.getX() >> 4) == chosen.chunkX && (t.getZ() >> 4) == chosen.chunkZ;
        run.setup.add("eye_target", Json.obj(
                "target", t, "target_chunk", new int[] {t.getX() >> 4, t.getZ() >> 4},
                "chunk_offset", new int[] {t.getX() & 15, t.getZ() & 15},
                "horizontal_distance", Math.round(ScenarioUtil.horizDist(ScenarioUtil.center(from), ScenarioUtil.center(t)) * 10) / 10.0,
                "is_chosen_stronghold", same,
                "method", "ChunkGenerator#locateStructure(STRONGHOLD, 100, false)"));
        if (!same) run.note("from the start position the eyes lead to a different stronghold than the chosen one");
    }

    // --- eye_start ----------------------------------------------------------------------------

    public static void eyeStart(ScenarioRun run) {
        ServerWorld ow = run.server.getOverworld();
        LocatedStructure sh = stronghold(run, ow, index(run, 0));
        BlockPos sPos = StructureLocator.eyeTarget(ow, new BlockPos((sh.chunkX << 4) + 8, 64, (sh.chunkZ << 4) + 8));
        if (sPos == null) throw ScenarioException.notFound("eye target unavailable");
        run.anchor("stronghold_start", ow, sPos);
        double bearing = run.params.has("bearing_deg") && !run.params.get("bearing_deg").isJsonNull()
                ? run.paramDouble("bearing_deg", 0) : run.variant * 22.5;
        int dist = run.paramInt("distance", 1000);
        Vec3d dir = ScenarioUtil.dirFromYaw(bearing);
        int x = MathHelper.floor(sPos.getX() + 0.5 + dir.x * dist);
        int z = MathHelper.floor(sPos.getZ() + 0.5 + dir.z * dist);
        BlockPos spot = ScenarioUtil.nearbySpot(ow, x, z, 16, -1);
        if (spot == null) {
            spot = ScenarioUtil.surface(ow, x, z);
            run.note("no dry land at the start point; placed on the surface (possibly water)");
        }
        run.setup.addProperty("bearing_deg", bearing);
        run.setup.addProperty("distance", dist);
        run.setup.addProperty("generated", false);
        float yaw = (float) run.paramDouble("yaw", 0.0);
        Place.at(run, ow, ScenarioUtil.center(spot), yaw, 0f);
        eyeTargetAnchor(run, ow, spot, sh);
    }

    // --- stronghold_entry ---------------------------------------------------------------------

    public static void strongholdEntry(ScenarioRun run) {
        ServerWorld ow = run.server.getOverworld();
        LocatedStructure sh = stronghold(run, ow, index(run, 0) + run.variant);
        if (sh.starterStaircase == null || sh.portalRoom == null) throw ScenarioException.notFound("stronghold without starter staircase or portal room");
        BlockBox st = sh.starterStaircase;
        Vec3d stc = ScenarioUtil.center(st);
        run.anchor("starter_staircase", ow, new BlockPos(stc));
        run.anchor("portal_room", ow, new BlockPos(ScenarioUtil.center(sh.portalRoom)));
        run.setup.addProperty("generated", false);
        String start = run.paramStr("start", "surface_above_staircase");
        BlockPos spot;
        if ("inside_staircase".equals(start)) {
            spot = null;
            for (int y = st.maxY; y >= st.minY && spot == null; y--) {
                for (BlockPos q : BlockPos.iterate(st.minX, y, st.minZ, st.maxX, y, st.maxZ)) {
                    if (ScenarioUtil.standable(ow, q)) {
                        spot = q.toImmutable();
                        break;
                    }
                }
            }
            if (spot == null) throw ScenarioException.notFound("no standing spot inside the starter staircase " + java.util.Arrays.toString(LocatedStructure.box(st)));
            Place.at(run, ow, ScenarioUtil.center(spot), (float) ScenarioUtil.variantBearing(run.variant), 30f);
        } else if ("surface_above_staircase".equals(start)) {
            spot = ScenarioUtil.nearbySpot(ow, MathHelper.floor(stc.x), MathHelper.floor(stc.z), 8, -1);
            if (spot == null) {
                spot = ScenarioUtil.surface(ow, MathHelper.floor(stc.x), MathHelper.floor(stc.z));
                run.note("no dry land above the staircase; placed on the surface (possibly water)");
            }
            Place.at(run, ow, ScenarioUtil.center(spot), (float) ScenarioUtil.variantBearing(run.variant), 60f);
        } else {
            throw ScenarioException.bad("start must be surface_above_staircase or inside_staircase");
        }
        run.setup.addProperty("staircase_depth", spot.getY() - st.maxY);
        eyeTargetAnchor(run, ow, spot, sh);
    }

    // --- stronghold_portal_room ---------------------------------------------------------------

    public static void portalRoom(ScenarioRun run) {
        ServerWorld ow = run.server.getOverworld();
        LocatedStructure sh = stronghold(run, ow, index(run, 0) + run.variant);
        BlockBox room = sh.portalRoom;
        if (room == null) throw ScenarioException.notFound("stronghold without a portal room");
        run.anchor("portal_room", ow, new BlockPos(ScenarioUtil.center(room)));
        boolean keepSpawner = run.paramBool("silverfish_spawner", true);
        int frames = 0, eyesRemoved = 0, portalRemoved = 0;
        BlockPos spawner = null;
        for (BlockPos q : BlockPos.iterate(room.minX, room.minY, room.minZ, room.maxX, room.maxY, room.maxZ)) {
            BlockState s = ow.getBlockState(q);
            if (s.isOf(Blocks.END_PORTAL_FRAME)) {
                frames++;
                if (s.get(EndPortalFrameBlock.EYE)) {
                    ow.setBlockState(q, s.with(EndPortalFrameBlock.EYE, false), ScenarioUtil.FLAGS_QUIET);
                    eyesRemoved++;
                }
            } else if (s.isOf(Blocks.END_PORTAL)) {
                ow.setBlockState(q, Blocks.AIR.getDefaultState(), ScenarioUtil.FLAGS_QUIET);
                portalRemoved++;
            } else if (s.isOf(Blocks.SPAWNER)) {
                spawner = q.toImmutable();
                if (!keepSpawner) ow.setBlockState(q, Blocks.AIR.getDefaultState(), ScenarioUtil.FLAGS);
            }
        }
        run.setup.addProperty("frames", frames);
        run.setup.addProperty("eyes_removed", eyesRemoved);
        run.setup.addProperty("portal_blocks_removed", portalRemoved);
        run.setup.addProperty("generated", eyesRemoved > 0 || portalRemoved > 0 || (!keepSpawner && spawner != null));
        if (spawner != null) run.anchor("spawner", ow, spawner);
        if (frames == 0) run.note("no end portal frames found in the portal room bounds");
        // Doorway: the room face opposite its facing (the side it was entered from).
        Direction facing = sh.portalRoomFacing == null ? Direction.NORTH : Direction.byName(sh.portalRoomFacing);
        if (facing == null) facing = Direction.NORTH;
        Direction back = facing.getOpposite();
        Vec3d rc = ScenarioUtil.center(room);
        Vec3d door = new Vec3d(
                back.getOffsetX() > 0 ? room.maxX : back.getOffsetX() < 0 ? room.minX : rc.x,
                room.minY + 1,
                back.getOffsetZ() > 0 ? room.maxZ : back.getOffsetZ() < 0 ? room.minZ : rc.z);
        BlockPos best = null;
        double bestD = Double.MAX_VALUE;
        for (BlockPos q : BlockPos.iterate(room.minX + 1, room.minY, room.minZ + 1, room.maxX - 1, room.maxY - 2, room.maxZ - 1)) {
            if (!ScenarioUtil.standable(ow, q)) continue;
            double d = ScenarioUtil.center(q).squaredDistanceTo(door);
            if (d < bestD) {
                bestD = d;
                best = q.toImmutable();
            }
        }
        if (best == null) throw ScenarioException.notFound("no standing spot inside the portal room");
        Place.at(run, ow, best, rc);
    }
}
