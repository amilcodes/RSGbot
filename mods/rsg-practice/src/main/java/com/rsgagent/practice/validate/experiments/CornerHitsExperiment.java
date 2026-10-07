package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;

import java.util.ArrayList;
import java.util.List;

/**
 * V15 {@code corner_hits} (MC-2310): the player is sealed in a roofed cell while {@code mobs}
 * zombies (husks by default: same melee, no daylight burning) with vanilla AI are held in a roofed
 * 1x1 pen at the triggering spot for {@code duration_s} (same geometry as the Python scenario):
 * {@code 1x1} (walls on the four sides only, pen in the open diagonal corner), {@code 1x1_double_wall}
 * and {@code 3x3} (solid rings, pen diagonally outside the corner), {@code control} (1x1 cell open
 * towards an orthogonally adjacent pen; must take hits). {@code mob_present_fraction} is the share of
 * ticks a live mob stood in its pen. Records hits received. Fully automatic. With
 * {@code use_tick_rate} (default true) and the TICK safety level allowed, the server runs at
 * {@code tick_rate} TPS (default 100) via {@link com.rsgagent.practice.validate.Lab#setTickRate}
 * and is restored afterwards; otherwise 20 TPS. Shorten {@code duration_s} for quick runs.
 * Owner: validate.
 */
public final class CornerHitsExperiment extends StagedExperiment {
    private ServerWorld world;
    private BlockPos origin;

    @Override
    protected void plan(ExperimentRun run) {
        world = run.lab.world(run.pStr("dimension", "overworld"));
        origin = run.lab.arenaOrigin(world);
        run.lab.setDifficulty(Lab.difficulty(run.pStr("difficulty", "easy")));
        if (run.pBool("use_tick_rate", true)) {
            double tps = run.pDouble("tick_rate", 100.0);
            String why = run.lab.setTickRate(tps);
            if (why == null) run.note("use_tick_rate: server tick rate set to " + tps + " TPS for the run (restored afterwards); durations are game time");
            else run.note("use_tick_rate: tick rate left at vanilla (" + why + "); ran at 20 TPS");
        }
        for (String config : run.pStrings("configs", "1x1", "1x1_double_wall", "3x3", "control")) addConfig(run, config);
    }

    /** (interior half-width, wall thickness, corners filled) per configuration, as rsg.validation.scenarios.v15_corner_hits. */
    private static int[] geometry(String config) {
        switch (config) {
            case "1x1_double_wall": return new int[] {0, 2, 1};
            case "3x3": return new int[] {1, 1, 1};
            default: return new int[] {0, 1, 0}; // "1x1" (walls on the four sides only) and "control"
        }
    }

    /** Where the mob is penned, relative to the cell centre (same rule as the Python scenario's pen_position). */
    private static BlockPos penOffset(String config) {
        int[] g = geometry(config);
        int outer = g[0] + g[1];
        if (config.equals("control")) return new BlockPos(1, 0, 0); // orthogonally adjacent, the wall between removed
        if (g[2] == 0) return new BlockPos(1, 0, 1);                 // the open corner, diagonally adjacent to the subject
        return new BlockPos(outer + 1, 0, outer + 1);                // diagonally just outside a filled corner
    }

    /**
     * Builds the roofed cell and a roofed 1x1 pen at the triggering spot, so the geometry MC-2310 needs is
     * guaranteed: {@code 1x1} has walls on the four sides only and the pen is its open diagonal corner;
     * {@code 1x1_double_wall} and {@code 3x3} are solid rings with the pen diagonally outside the corner;
     * {@code control} is a 1x1 cell whose wall towards an orthogonally adjacent pen is removed (must take hits).
     */
    private BlockPos build(ExperimentRun r, String config) {
        r.lab.platform(world, origin, 12, 8, Blocks.STONE.getDefaultState());
        BlockState wall = Blocks.STONE_BRICKS.getDefaultState();
        BlockState air = Blocks.AIR.getDefaultState();
        int[] g = geometry(config);
        int interior = g[0];
        int outer = interior + g[1];
        for (int dx = -outer; dx <= outer; dx++) {
            for (int dz = -outer; dz <= outer; dz++) {
                boolean inside = Math.abs(dx) <= interior && Math.abs(dz) <= interior;
                boolean corner = Math.abs(dx) == outer && Math.abs(dz) == outer;
                for (int y = 0; y <= 2; y++) {
                    BlockPos p = origin.add(dx, y, dz);
                    if (y == 2) r.lab.set(world, p, wall); // roof (also over the walls)
                    else if (!inside && !(corner && g[2] == 0)) r.lab.set(world, p, wall);
                }
            }
        }
        BlockPos pen = origin.add(penOffset(config));
        for (int px = -1; px <= 1; px++) {
            for (int pz = -1; pz <= 1; pz++) {
                BlockPos col = pen.add(px, 0, pz);
                boolean cell = Math.abs(col.getX() - origin.getX()) <= interior && Math.abs(col.getZ() - origin.getZ()) <= interior;
                r.lab.set(world, col.up(2), wall); // pen roof
                if ((px == 0 && pz == 0) || cell) continue;
                r.lab.set(world, col, wall);
                r.lab.set(world, col.up(), wall);
            }
        }
        r.lab.set(world, pen, air);
        r.lab.set(world, pen.up(), air);
        return pen;
    }

    private void addConfig(ExperimentRun run, String config) {
        int nMobs = run.pInt("mobs", run.pInt("zombies", 1));
        JsonObject params = Json.obj("config", config, "duration_s", run.pInt("duration_s", 300), "mobs", nMobs);
        List<MobEntity> mobs = new ArrayList<>();
        int[] c = new int[4]; // hits, heals, reached-adjacent mob-ticks, ticks with a live mob in its pen
        double[] dmg = {0.0};
        float[] last = new float[1];
        BlockPos[] pen = new BlockPos[1];
        action("build " + config, 10, r -> {
            pen[0] = build(r, config);
            ServerPlayerEntity p = r.lab.requirePlayer();
            r.lab.prepareSubject(p, Support.extraHp(r), true);
            Vec3d cell = new Vec3d(origin.getX() + 0.5, origin.getY(), origin.getZ() + 0.5);
            Lab.teleport(p, world, cell, 0.0F, 0.0F);
            EntityType<? extends MobEntity> type = "zombie".equals(r.pStr("mob", "husk")) ? EntityType.ZOMBIE : EntityType.HUSK;
            Vec3d at = new Vec3d(pen[0].getX() + 0.5, pen[0].getY(), pen[0].getZ() + 0.5);
            for (int i = 0; i < nMobs; i++) {
                MobEntity m = r.lab.spawn(world, type, at, Lab.yawTowards(at, cell), x -> { x.setTarget(p); x.setPersistent(); });
                mobs.add(m);
            }
            dmg[0] = 0;
        });
        int duration = run.pInt("duration_s", 300) * 20;
        step("exposure " + config, (r, t) -> {
            ServerPlayerEntity p = r.lab.requirePlayer();
            if (t == 0) last[0] = Lab.hp(p);
            float hp = Lab.hp(p);
            if (hp < last[0]) {
                c[0]++;
                dmg[0] += last[0] - hp;
            }
            boolean inPen = false;
            for (MobEntity m : mobs) {
                if (m.getTarget() != p) m.setTarget(p);
                if (m.squaredDistanceTo(p) < 4.0) c[2]++;
                BlockPos mp = m.getBlockPos();
                if (m.isAlive() && !m.removed && mp.getX() == pen[0].getX() && mp.getZ() == pen[0].getZ()
                        && mp.getY() >= pen[0].getY() && mp.getY() <= pen[0].getY() + 1) inPen = true;
            }
            if (inPen) c[3]++;
            if (p.getHealth() < p.getMaxHealth() * 0.3F) {
                Lab.heal(p);
                c[1]++;
            }
            last[0] = Lab.hp(p);
            if (t < duration) return AGAIN;
            r.sample(params, Json.obj("hits", c[0], "damage", Stats.round(dmg[0]), "heals", c[1],
                    "mob_close_ticks", c[2], "ticks", t,
                    "mob_present_fraction", t > 0 ? Stats.round((double) c[3] / t) : null, // Python's presence: a live mob in its pen
                    "pen", pen[0],
                    "mob_alive_end", mobs.stream().filter(m -> m.isAlive() && !m.removed).count(),
                    "player_pos", p.getPos()), "ok");
            for (MobEntity m : mobs) r.lab.discard(m);
            r.lab.clearDebris(world, new Box(origin.add(-13, -2, -13), origin.add(13, 9, 13)));
            HitProbe.reset(r);
            return 10;
        });
    }

    @Override
    protected void summarize(ExperimentRun run) {
        JsonObject hits = new JsonObject();
        Boolean oneByOneHit = null;
        List<String> zeroHit = new ArrayList<>();
        for (String config : run.pStrings("configs", "1x1", "1x1_double_wall", "3x3")) {
            List<Double> v = Stats.values(Stats.ok(run, p -> config.equals(Json.str(p, "config", ""))), "hits");
            if (v.isEmpty()) continue;
            double total = 0;
            for (double x : v) total += x;
            hits.addProperty(config, total);
            if (config.equals("1x1")) oneByOneHit = total > 0;
            if (total == 0) zeroHit.add(config);
        }
        run.summary.add("hits_per_config", hits);
        run.summary.add("zero_hit_configs", Json.of(zeroHit));
        if (oneByOneHit != null) run.measured("bug.mc2310_corner_hits", oneByOneHit);
        List<Boolean> checks = new ArrayList<>();
        checks.add(oneByOneHit); // facts_core value: true
        run.verdict = Support.verdict(checks);
    }
}
