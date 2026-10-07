package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.EyeOfEnderAccess;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.EyeOfEnderEntity;
import net.minecraft.entity.ItemEntity;
import net.minecraft.item.ItemStack;
import net.minecraft.item.Items;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.structure.StrongholdGenerator;
import net.minecraft.structure.StructurePiece;
import net.minecraft.structure.StructureStart;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.ChunkPos;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.GameMode;
import net.minecraft.world.Heightmap;
import net.minecraft.world.gen.feature.StructureFeature;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * V11 {@code eye_target}: eyes of ender "thrown" from known horizontal distances and bearings
 * around the nearest stronghold, exactly as {@code EnderEyeItem#use} does: the target is
 * {@code locateStructure(STRONGHOLD, playerBlockPos, 100, false)} from the thrower's position,
 * the eye spawns at the player's body centre and {@code moveTowards(target)} is called. The
 * player is moved (creative, so terrain cannot hurt it) to each throw point so the eye ticks.
 * Records the target point and its chunk-relative offset, the starter staircase chunk, the
 * flight (start, max and end height) and whether the eye rose or sank, and the end outcome.
 * Fully automatic. Owner: validate.
 */
public final class EyeTargetExperiment extends StagedExperiment {
    private ServerWorld world;
    private BlockPos target0;
    private int[] staircaseChunk;
    private int[] staircaseBox;

    @Override
    protected void plan(ExperimentRun run) throws Exception {
        world = run.server.getOverworld();
        ServerPlayerEntity p = run.lab.requirePlayer();
        BlockPos from = p.world == world ? p.getBlockPos() : BlockPos.ORIGIN;
        target0 = world.getChunkManager().getChunkGenerator().locateStructure(world, StructureFeature.STRONGHOLD, from, 100, false);
        if (target0 == null) throw new IllegalStateException("this world has no strongholds");
        StructureStart<?> s = Structures.start(world, StructureFeature.STRONGHOLD, new ChunkPos(target0.getX() >> 4, target0.getZ() >> 4));
        if (s != null) {
            for (StructurePiece piece : s.getChildren()) {
                if (piece instanceof StrongholdGenerator.Start) {
                    staircaseBox = Structures.box(piece.getBoundingBox());
                    staircaseChunk = new int[] {piece.getBoundingBox().getCenter().getX() >> 4, piece.getBoundingBox().getCenter().getZ() >> 4};
                }
            }
        }
        run.summary.add("stronghold_target", Json.of(target0));
        run.summary.add("starter_staircase_box", Json.of(staircaseBox));
        run.summary.add("starter_staircase_chunk", Json.of(staircaseChunk));
        int bearings = Math.max(1, run.pInt("bearings", 4));
        int trackTicks = run.pInt("track_ticks", 80) + 10;
        for (double d : run.pDoubles("distances", 4, 8, 11, 12, 13, 16, 24, 32, 64, 200, 1000)) {
            for (int b = 0; b < bearings; b++) {
                double ang = Math.toRadians(45.0 + 360.0 * b / bearings);
                addThrow(run, d, Math.toDegrees(ang), trackTicks);
            }
        }
    }

    private void addThrow(ExperimentRun run, double distance, double bearingDeg, int trackTicks) {
        JsonObject params = Json.obj("distance", distance, "bearing_deg", Stats.round(bearingDeg));
        EyeOfEnderEntity[] eye = new EyeOfEnderEntity[1];
        JsonObject m = new JsonObject();
        double[] maxY = {-1e9};
        Vec3d[] start = new Vec3d[1];
        BlockPos[] located = new BlockPos[1];
        action("move to throw point d=" + distance, 15, r -> {
            double a = Math.toRadians(bearingDeg);
            double x = target0.getX() + Math.cos(a) * distance;
            double z = target0.getZ() + Math.sin(a) * distance;
            BlockPos col = new BlockPos(x, 0, z);
            world.getChunk(col.getX() >> 4, col.getZ() >> 4);
            BlockPos top = world.getTopPosition(Heightmap.Type.MOTION_BLOCKING, col);
            ServerPlayerEntity p = r.lab.requirePlayer();
            if (p.interactionManager.getGameMode() != GameMode.CREATIVE) p.setGameMode(GameMode.CREATIVE);
            p.inventory.clear();
            Vec3d at = new Vec3d(x, top.getY(), z);
            Lab.teleport(p, world, at, Lab.yawTowards(at, Vec3d.ofCenter(target0)), 0.0F);
        });
        step("throw d=" + distance, (r, t) -> {
            ServerPlayerEntity p = r.lab.requirePlayer();
            if (t == 0) {
                BlockPos tgt = world.getChunkManager().getChunkGenerator().locateStructure(world, StructureFeature.STRONGHOLD, p.getBlockPos(), 100, false);
                EyeOfEnderEntity e = new EyeOfEnderEntity(world, p.getX(), p.getBodyY(0.5), p.getZ());
                e.setItem(new ItemStack(Items.ENDER_EYE));
                e.moveTowards(tgt);
                located[0] = tgt;
                world.spawnEntity(e);
                r.lab.track(e);
                eye[0] = e;
                start[0] = e.getPos();
                EyeOfEnderAccess acc = (EyeOfEnderAccess) e;
                double dx = tgt.getX() - start[0].x, dz = tgt.getZ() - start[0].z;
                m.add("throw_pos", Json.of(start[0]));
                m.add("target", Json.of(tgt));
                m.add("target_chunk", Json.of(new int[] {tgt.getX() >> 4, tgt.getZ() >> 4}));
                m.add("target_chunk_offset", Json.of(new int[] {tgt.getX() & 15, tgt.getZ() & 15}));
                m.addProperty("target_chunk_is_staircase_chunk", staircaseChunk != null
                        && staircaseChunk[0] == tgt.getX() >> 4 && staircaseChunk[1] == tgt.getZ() >> 4);
                m.addProperty("horizontal_distance_at_throw", Stats.round(Math.sqrt(dx * dx + dz * dz)));
                m.add("flight_target", Json.of(new double[] {acc.rsgp$targetX(), acc.rsgp$targetY(), acc.rsgp$targetZ()}));
                m.addProperty("drops_item_roll", acc.rsgp$dropsItem());
                return AGAIN;
            }
            EyeOfEnderEntity e = eye[0];
            if (!e.removed) {
                maxY[0] = Math.max(maxY[0], e.getY());
                if (t == 5) m.addProperty("dy_first_5_ticks", Stats.round(e.getY() - start[0].y));
                m.add("end_pos", Json.of(e.getPos()));
            }
            if (!e.removed && t < trackTicks) return AGAIN;
            Vec3d end = e.getPos();
            m.add("end_pos", Json.of(end));
            if (located[0] != null) // horizontal distance from where the eye stopped to the located target (Python's end_to_target)
                m.addProperty("end_to_target", Stats.round(Math.hypot(end.x - located[0].getX(), end.z - located[0].getZ())));
            m.addProperty("max_y", Stats.round(maxY[0]));
            m.addProperty("rose", maxY[0] > start[0].y + 0.5);
            m.addProperty("sank", end.y < start[0].y - 0.5 && maxY[0] <= start[0].y + 0.5);
            m.addProperty("removed", e.removed);
            m.addProperty("flight_ticks", ((EyeOfEnderAccess) e).rsgp$useCount());
            List<ItemEntity> drops = world.getEntities(EntityType.ITEM, new Box(end.add(-2, -2, -2), end.add(2, 2, 2)),
                    it -> it.getStack().getItem() == Items.ENDER_EYE);
            m.addProperty("outcome", !e.removed ? "still_flying" : (drops.isEmpty() ? "shatter" : "drop"));
            for (ItemEntity it : drops) it.remove();
            r.sample(params, m, e.removed ? "ok" : "invalid");
            r.lab.discard(e);
            return 2;
        });
    }

    @Override
    protected void summarize(ExperimentRun run) {
        Map<String, Integer> offsets = new HashMap<>();
        int staircase = 0, n = 0;
        double maxSink = -1, minRise = Double.MAX_VALUE;
        JsonArray rows = new JsonArray();
        for (JsonObject s : Stats.ok(run, null)) {
            JsonObject m = Json.o(s, "measured");
            n++;
            String off = String.valueOf(m.get("target_chunk_offset"));
            offsets.merge(off, 1, Integer::sum);
            if (Json.b(m, "target_chunk_is_staircase_chunk", false)) staircase++;
            double h = Json.d(m, "horizontal_distance_at_throw", -1);
            boolean sank = Json.b(m, "sank", false);
            boolean rose = Json.b(m, "rose", false);
            if (sank) maxSink = Math.max(maxSink, h);
            if (rose) minRise = Math.min(minRise, h);
            rows.add(Json.obj("distance", h, "rose", rose, "sank", sank, "outcome", Json.str(m, "outcome", null)));
        }
        if (n == 0) return;
        JsonObject offs = new JsonObject();
        String best = null;
        for (Map.Entry<String, Integer> e : offsets.entrySet()) {
            offs.addProperty(e.getKey(), e.getValue());
            if (best == null || e.getValue() > offsets.get(best)) best = e.getKey();
        }
        run.summary.add("target_offsets", offs);
        run.summary.addProperty("target_in_staircase_chunk", staircase + "/" + n);
        run.summary.add("throws", rows);
        run.summary.add("max_sink_distance", maxSink < 0 ? null : Json.of(Stats.round(maxSink)));
        run.summary.add("min_rise_distance", minRise == Double.MAX_VALUE ? null : Json.of(Stats.round(minRise)));
        List<Boolean> checks = new ArrayList<>();
        int[] best2 = null;
        if (best != null) {
            com.google.gson.JsonArray a = new com.google.gson.JsonParser().parse(best).getAsJsonArray();
            best2 = new int[] {a.get(0).getAsInt(), a.get(1).getAsInt()};
            run.measured("eye.target_chunk_offset", best2);
            checks.add(offsets.size() == 1 && best2[0] == 8 && best2[1] == 8);
        }
        if (maxSink >= 0 && minRise < Double.MAX_VALUE) {
            run.measured("eye.sink_distance_blocks", Json.obj("max_sinking_distance", Stats.round(maxSink),
                    "min_rising_distance", Stats.round(minRise), "rule", "rises when horizontal distance > 12 (EyeOfEnderEntity#moveTowards)"));
            checks.add(maxSink <= 12.0 && minRise > 12.0);
        }
        run.verdict = Support.verdict(checks);
    }
}
