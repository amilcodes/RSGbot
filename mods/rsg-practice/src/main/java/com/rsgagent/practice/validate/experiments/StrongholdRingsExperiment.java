package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.Experiment;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.ChunkPos;

import java.util.ArrayList;
import java.util.List;

/**
 * V19 {@code stronghold_rings}: the stronghold start chunks of this world straight from the
 * generator (vanilla order, ring by ring), with each stronghold's distance from the origin
 * measured to the eye target point (chunk x*16+8, z*16+8). One world gives one sample per
 * stronghold; Python aggregates over many worlds. No player needed; no world changes.
 * Owner: validate.
 */
public final class StrongholdRingsExperiment implements Experiment {
    @Override
    public boolean needsPlayer() {
        return false;
    }

    @Override
    public void begin(ExperimentRun run) throws Exception {
        ServerWorld ow = run.server.getOverworld();
        List<ChunkPos> chunks = Structures.strongholdChunks(ow);
        List<Integer> rings = Structures.ringSizes(ow);
        List<Double> wanted = run.pDoubles("rings", 1);
        int idx = 0;
        List<Double> ring1 = new ArrayList<>();
        for (int ring = 0; ring < rings.size(); ring++) {
            for (int k = 0; k < rings.get(ring) && idx < chunks.size(); k++, idx++) {
                ChunkPos cp = chunks.get(idx);
                double x = (cp.x << 4) + 8, z = (cp.z << 4) + 8;
                double dist = Math.sqrt(x * x + z * z);
                double chunkDist = Math.sqrt((double) (cp.x << 4) * (cp.x << 4) + (double) (cp.z << 4) * (cp.z << 4));
                if (ring == 0) ring1.add(dist);
                if (!wanted.contains((double) (ring + 1)) && !run.pBool("all_rings", false)) continue;
                run.sample(Json.obj("ring", ring + 1, "index", idx),
                        Json.obj("chunk", new int[] {cp.x, cp.z}, "target", new double[] {x, 32, z},
                                "distance", Stats.round(dist), "distance_chunk_corner", Stats.round(chunkDist),
                                "bearing_deg", Stats.round(Math.toDegrees(Math.atan2(z, x)))), "ok");
            }
        }
        run.summary.add("ring_sizes", Json.of(rings));
        run.summary.addProperty("strongholds", chunks.size());
        run.summary.add("ring1_distances", Stats.describe(ring1));
        run.summary.addProperty("world_seed", ow.getSeed());
        if (!ring1.isEmpty()) {
            double min = Double.MAX_VALUE, max = 0;
            for (double d : ring1) {
                min = Math.min(min, d);
                max = Math.max(max, d);
            }
            JsonObject m = Json.obj("min", Stats.round(min), "max", Stats.round(max), "distances", Json.of(ring1),
                    "note", "one world; Python takes the band over many worlds");
            run.measured("stronghold.first_ring_radius", m);
            run.verdict = min >= 1280 && max <= 2816 ? "supports" : "contradicts";
        }
    }

    @Override
    public boolean tick(ExperimentRun run) {
        return false;
    }

    @Override
    public void finish(ExperimentRun run) {
    }
}
