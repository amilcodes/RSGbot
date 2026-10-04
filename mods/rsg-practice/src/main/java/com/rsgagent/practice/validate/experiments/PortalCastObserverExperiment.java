package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.Block;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.fluid.FluidState;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.tag.FluidTags;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Vec3d;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * V01 {@code portal_cast_observer} (semi-automatic, operator: the agent): set up by the
 * {@code portal.lava_pool_cast} scenario (when the scenario runner can), then watches the block
 * volume around the pool while the agent casts the portal with buckets. Every new obsidian,
 * cobblestone or stone block (from lava meeting water) is a placement sample with the block it
 * replaced and the time into the cast; a lit portal ends a cast (cast sample with duration,
 * placements and mined failures). A {@code cast_start} mark restarts the cast clock; {@code done}
 * ends the run. Owner: validate.
 */
public final class PortalCastObserverExperiment extends ObserverExperiment {
    private ServerWorld world;
    private BlockPos center;
    private final Map<BlockPos, String> last = new HashMap<>();
    private long castStartTick;
    private int casts;
    private int placementsThisCast;
    private int minedThisCast;
    private boolean portalSeen;
    private final Map<String, Integer> outcomes = new HashMap<>();

    @Override
    protected int targetSamples(ExperimentRun run) {
        return Integer.MAX_VALUE; // ends on casts reached, done mark or time limit
    }

    @Override
    protected void setup(ExperimentRun run) {
        ServerPlayerEntity p = run.lab.requirePlayer();
        world = p.getServerWorld();
        Vec3d pool = anchor("pool");
        center = pool != null ? new BlockPos(pool) : p.getBlockPos();
        snapshot(run, true);
        castStartTick = 0;
        run.summary.add("watch_center", Json.of(center));
        run.summary.addProperty("watch_radius", run.pInt("scan_radius", 10));
    }

    private static String classify(BlockState s) {
        Block b = s.getBlock();
        if (b == Blocks.OBSIDIAN) return "obsidian";
        if (b == Blocks.COBBLESTONE) return "cobblestone";
        if (b == Blocks.STONE) return "stone";
        if (b == Blocks.NETHER_PORTAL) return "nether_portal";
        FluidState f = s.getFluidState();
        if (f.isIn(FluidTags.LAVA)) return f.isStill() ? "lava_source" : "lava_flowing";
        if (f.isIn(FluidTags.WATER)) return f.isStill() ? "water_source" : "water_flowing";
        if (s.isAir()) return "air";
        return "other";
    }

    private void snapshot(ExperimentRun run, boolean initial) {
        int r = run.pInt("scan_radius", 10), v = run.pInt("scan_vertical", 6);
        BlockPos.Mutable m = new BlockPos.Mutable();
        boolean portalNow = false;
        for (int dx = -r; dx <= r; dx++) {
            for (int dy = -v; dy <= v; dy++) {
                for (int dz = -r; dz <= r; dz++) {
                    m.set(center.getX() + dx, center.getY() + dy, center.getZ() + dz);
                    String now = classify(world.getBlockState(m));
                    if (now.equals("nether_portal")) portalNow = true;
                    String before = last.get(m);
                    if (initial) {
                        if (!now.equals("air") && !now.equals("other")) last.put(m.toImmutable(), now);
                        continue;
                    }
                    if (before == null) before = "air";
                    if (before.equals(now)) continue;
                    BlockPos key = m.toImmutable();
                    if (now.equals("air") || now.equals("other")) last.remove(key);
                    else last.put(key, now);
                    boolean mixed = now.equals("obsidian") || now.equals("cobblestone") || now.equals("stone");
                    if (mixed && (before.startsWith("lava") || before.startsWith("water") || before.equals("air"))) {
                        placementsThisCast++;
                        outcomes.merge(now, 1, Integer::sum);
                        run.sample(Json.obj("kind", "placement", "cast", casts),
                                Json.obj("pos", key, "result", now, "replaced", before,
                                        "seconds_into_cast", Stats.round((run.ticks - castStartTick) / 20.0)), "ok");
                    }
                    if ((before.equals("cobblestone") || before.equals("stone")) && now.equals("air")) minedThisCast++;
                }
            }
        }
        if (initial) {
            portalSeen = portalNow;
            return;
        }
        if (portalNow && !portalSeen) {
            double secs = (run.ticks - castStartTick) / 20.0;
            run.sample(Json.obj("kind", "cast", "cast", casts), Json.obj("seconds", Stats.round(secs), "placements", placementsThisCast,
                    "mined_failures", minedThisCast, "within_time_box", secs <= run.pInt("time_box_s", 180)), "ok");
            casts++;
            placementsThisCast = 0;
            minedThisCast = 0;
            castStartTick = run.ticks;
        }
        portalSeen = portalNow;
    }

    @Override
    protected void observe(ExperimentRun run) {
        snapshot(run, false);
        if (casts >= run.pInt("casts", 50)) run.stopRequested = true;
    }

    @Override
    public void onMark(ExperimentRun run, String key, JsonElement value) {
        if ("cast_start".equals(key)) {
            castStartTick = run.ticks;
            placementsThisCast = 0;
            minedThisCast = 0;
        }
    }

    @Override
    protected void summarize(ExperimentRun run) {
        JsonObject o = new JsonObject();
        for (Map.Entry<String, Integer> e : outcomes.entrySet()) o.addProperty(e.getKey(), e.getValue());
        run.summary.add("mixing_outcomes", o);
        List<JsonObject> castS = Stats.ok(run, p -> "cast".equals(Json.str(p, "kind", "")));
        List<Double> secs = Stats.values(castS, "seconds");
        int within = 0;
        for (double s : secs) if (s <= run.pInt("time_box_s", 180)) within++;
        run.summary.add("cast_seconds", Stats.describe(secs));
        if (!outcomes.isEmpty()) run.measured("fluid.mixing", Json.obj("outcomes", o, "placements", sum(outcomes)));
        if (!castS.isEmpty()) {
            run.measured("portal.bucket_cast_order", Json.obj("casts", castS.size(), "seconds", Stats.describe(secs),
                    "within_time_box_pct", Stats.round(100.0 * within / castS.size()), "time_box_s", run.pInt("time_box_s", 180),
                    "placements_per_cast", Stats.describe(Stats.values(castS, "placements")),
                    "mined_failures_per_cast", Stats.describe(Stats.values(castS, "mined_failures"))));
        }
        List<Boolean> checks = new ArrayList<>();
        if (!castS.isEmpty()) checks.add(within * 100 >= 99 * castS.size());
        run.verdict = Support.verdict(checks);
    }

    private static int sum(Map<String, Integer> m) {
        int s = 0;
        for (int v : m.values()) s += v;
        return s;
    }
}
