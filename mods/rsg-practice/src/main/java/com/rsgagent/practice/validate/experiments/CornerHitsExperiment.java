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
 * V15 {@code corner_hits} (MC-2310): the player is sealed in a cell (floor, walls at feet and
 * head height, roof) while zombies (husks by default: same melee, no daylight burning) with
 * vanilla AI attack from outside for {@code duration_s}. Configurations: {@code 1x1} (1x1
 * interior, 1-thick walls), {@code 1x1_double_wall} (1x1 interior, 2-thick walls), {@code 3x3}
 * (3x3 interior, player in the centre). Records hits received. Fully automatic. With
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
        for (String config : run.pStrings("configs", "1x1", "1x1_double_wall", "3x3")) addConfig(run, config);
    }

    private void build(ExperimentRun r, String config) {
        r.lab.platform(world, origin, 12, 8, Blocks.STONE.getDefaultState());
        int interior = config.equals("3x3") ? 1 : 0;           // half-size of the interior
        int thick = config.equals("1x1_double_wall") ? 2 : 1;  // wall thickness
        BlockState wall = Blocks.STONE_BRICKS.getDefaultState();
        int outer = interior + thick;
        for (int dx = -outer; dx <= outer; dx++) {
            for (int dz = -outer; dz <= outer; dz++) {
                boolean inside = Math.abs(dx) <= interior && Math.abs(dz) <= interior;
                for (int y = 0; y <= 2; y++) {
                    BlockPos p = origin.add(dx, y, dz);
                    if (y == 2) r.lab.set(world, p, wall); // roof (also over the walls)
                    else if (!inside) r.lab.set(world, p, wall);
                }
            }
        }
    }

    private void addConfig(ExperimentRun run, String config) {
        JsonObject params = Json.obj("config", config, "duration_s", run.pInt("duration_s", 300), "zombies", run.pInt("zombies", 2));
        List<MobEntity> mobs = new ArrayList<>();
        int[] c = new int[3]; // hits, heals, reached-adjacent ticks
        double[] dmg = {0.0};
        float[] last = new float[1];
        action("build " + config, 10, r -> {
            build(r, config);
            ServerPlayerEntity p = r.lab.requirePlayer();
            r.lab.prepareSubject(p, Support.extraHp(r), true);
            Vec3d cell = new Vec3d(origin.getX() + 0.5, origin.getY(), origin.getZ() + 0.5);
            Lab.teleport(p, world, cell, 0.0F, 0.0F);
            int n = r.pInt("zombies", 2);
            EntityType<? extends MobEntity> type = "zombie".equals(r.pStr("mob", "husk")) ? EntityType.ZOMBIE : EntityType.HUSK;
            for (int i = 0; i < n; i++) {
                double ang = Math.PI / 4 + i * 2 * Math.PI / n;
                Vec3d pos = cell.add(Math.cos(ang) * 4.0, 0, Math.sin(ang) * 4.0);
                MobEntity m = r.lab.spawn(world, type, pos, Lab.yawTowards(pos, cell), x -> x.setTarget(p));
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
            for (MobEntity m : mobs) {
                if (m.getTarget() != p) m.setTarget(p);
                if (m.squaredDistanceTo(p) < 4.0) c[2]++;
            }
            if (p.getHealth() < p.getMaxHealth() * 0.3F) {
                Lab.heal(p);
                c[1]++;
            }
            last[0] = Lab.hp(p);
            if (t < duration) return AGAIN;
            r.sample(params, Json.obj("hits", c[0], "damage", Stats.round(dmg[0]), "heals", c[1],
                    "mob_close_ticks", c[2], "ticks", t, "player_pos", p.getPos()), "ok");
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
