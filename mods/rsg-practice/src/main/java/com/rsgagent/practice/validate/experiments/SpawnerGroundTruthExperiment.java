package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.entity.BlockEntity;
import net.minecraft.block.entity.MobSpawnerBlockEntity;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;

import java.util.ArrayList;
import java.util.List;

/**
 * V10 {@code spawner_ground_truth} (observe-only): while the Python side reads the F3 pie chart,
 * records every {@code interval_ticks} the mob spawners loaded within the server view distance of
 * the player: position, spawned mob, distance and F3-convention bearing from the player, plus the
 * player's view (yaw, pitch) and the server view distance. Read-only. Owner: validate.
 */
public final class SpawnerGroundTruthExperiment extends ObserverExperiment {
    @Override
    protected void setup(ExperimentRun run) {
        run.lab.requirePlayer();
    }

    @Override
    protected void observe(ExperimentRun run) {
        ServerPlayerEntity p = run.lab.player();
        if (p == null) return;
        ServerWorld w = p.getServerWorld();
        int vd = run.server.getPlayerManager().getViewDistance();
        double maxD = vd * 16.0;
        JsonArray spawners = new JsonArray();
        List<BlockEntity> snapshot = new ArrayList<>(w.blockEntities);
        for (BlockEntity be : snapshot) {
            if (!(be instanceof MobSpawnerBlockEntity) || be.isRemoved()) continue;
            BlockPos pos = be.getPos();
            double dx = pos.getX() + 0.5 - p.getX(), dy = pos.getY() + 0.5 - p.getEyeY(), dz = pos.getZ() + 0.5 - p.getZ();
            double horiz = Math.sqrt(dx * dx + dz * dz);
            if (horiz > maxD) continue;
            String mob = null;
            try {
                CompoundTag t = be.toTag(new CompoundTag());
                mob = t.getCompound("SpawnData").getString("id");
            } catch (Throwable ignored) {
                // leave null
            }
            spawners.add(Json.obj("pos", pos, "mob", mob, "distance", Stats.round(Math.sqrt(horiz * horiz + dy * dy)),
                    "horizontal_distance", Stats.round(horiz),
                    "bearing_f3", Stats.round(Lab.f3Yaw(-Math.toDegrees(Math.atan2(dx, dz)))),
                    "pitch_to", Stats.round(-Math.toDegrees(Math.atan2(dy, horiz)))));
        }
        run.sample(Json.obj("interval_ticks", run.pInt("interval_ticks", 20)),
                Json.obj("player_pos", p.getPos(), "dimension", Lab.dimensionId(w), "yaw_f3", Stats.round(Lab.f3Yaw(p.yaw)),
                        "pitch", Stats.round(p.pitch), "server_view_distance", vd, "spawners", spawners), "ok");
    }

    @Override
    protected void summarize(ExperimentRun run) {
        run.summary.addProperty("note", "observe-only: detection rates are computed in Python by matching pie-chart readings to these samples");
        run.verdict = "inconclusive";
    }
}
