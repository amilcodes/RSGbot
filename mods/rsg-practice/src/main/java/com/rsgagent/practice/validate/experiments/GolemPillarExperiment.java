package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.Blocks;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.passive.IronGolemEntity;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;

import java.util.ArrayList;
import java.util.List;

/**
 * V13 {@code golem_pillar}: the player stands on a 1x1 cobblestone pillar of height 3 or 4 while
 * an angry iron golem (vanilla AI, kept angry at the player) tries to reach it for
 * {@code duration_s}. Records golem swings, hits and damage taken, whether the player was knocked
 * off, and the reach geometry: the closest distance from the player's eyes to the golem's box
 * (vanilla survival entity reach 3.0) and, with {@code simulate_player_attacks}, server-side
 * {@code PlayerEntity#attack} swings every 12 ticks while the golem is within 3.0 blocks.
 * Fully automatic. Owner: validate.
 */
public final class GolemPillarExperiment extends StagedExperiment {
    private static final double PLAYER_REACH = 3.0;
    private ServerWorld world;
    private BlockPos origin;

    @Override
    protected void plan(ExperimentRun run) {
        world = run.lab.world(run.pStr("dimension", "overworld"));
        origin = run.lab.arenaOrigin(world);
        run.lab.setDifficulty(Lab.difficulty(run.pStr("difficulty", "easy")));
        for (double hd : run.pDoubles("heights", 3, 4)) {
            int h = (int) hd;
            for (int f = 0; f < run.pInt("fights_per_height", 5); f++) addFight(run, h, f);
        }
    }

    private void addFight(ExperimentRun run, int h, int fight) {
        JsonObject params = Json.obj("height", h, "fight", fight, "duration_s", run.pInt("duration_s", 30));
        IronGolemEntity[] golem = new IronGolemEntity[1];
        int[] c = new int[8]; // 0 swings, 1 hits, 2 heals, 3 reach ticks, 4 player hits landed, 5 prevAttackTicks, 6 knocked off tick
        double[] d = {0.0, Double.MAX_VALUE, 0.0}; // damage, min eye-box distance, golem damage taken
        float[] last = new float[1];
        Vec3d top = new Vec3d(origin.getX() + 0.5, origin.getY() + h, origin.getZ() + 0.5);
        action("setup pillar " + h + " fight " + fight, 10, r -> {
            r.lab.platform(world, origin, 12, 10, Blocks.STONE.getDefaultState());
            for (int y = 0; y < h; y++) r.lab.set(world, origin.up(y), Blocks.COBBLESTONE.getDefaultState());
            ServerPlayerEntity p = r.lab.requirePlayer();
            r.lab.prepareSubject(p, Support.extraHp(r), true);
            Vec3d gpos = new Vec3d(origin.getX() + 3.5, origin.getY(), origin.getZ() + 0.5);
            Lab.teleport(p, world, top, Lab.yawTowards(top, gpos), 45.0F);
            golem[0] = r.lab.spawn(world, EntityType.IRON_GOLEM, gpos, Lab.yawTowards(gpos, top), null);
            c[6] = -1;
        });
        int duration = run.pInt("duration_s", 30) * 20;
        boolean simulate = run.pBool("simulate_player_attacks", true);
        step("fight h=" + h + " #" + fight, (r, t) -> {
            ServerPlayerEntity p = r.lab.requirePlayer();
            IronGolemEntity g = golem[0];
            if (t == 0) {
                last[0] = Lab.hp(p);
                d[2] = g.getHealth();
            }
            g.setTarget(p);
            g.setAngryAt(p.getUuid());
            g.setAngerTime(600);
            int at = g.getAttackTicksLeft();
            if (at > c[5]) c[0]++; // a swing starts (attack ticks jump to 10)
            c[5] = at;
            float hp = Lab.hp(p);
            if (hp < last[0]) {
                c[1]++;
                d[0] += last[0] - hp;
            }
            Vec3d eye = p.getCameraPosVec(1.0F);
            double reach = distanceToBox(eye, g.getBoundingBox());
            d[1] = Math.min(d[1], reach);
            if (reach <= PLAYER_REACH) {
                c[3]++;
                if (simulate && t % 12 == 0) {
                    float gh = g.getHealth();
                    p.attack(g);
                    if (g.getHealth() < gh) c[4]++;
                }
            }
            if (c[6] < 0 && p.getY() < top.y - 0.5) c[6] = t;
            if (p.getHealth() < p.getMaxHealth() * 0.3F) {
                Lab.heal(p);
                c[2]++;
            }
            last[0] = Lab.hp(p);
            if (t < duration && c[6] < 0) return AGAIN;
            r.sample(params, Json.obj(
                    "golem_swings", c[0],
                    "hits_taken", c[1],
                    "damage_taken", Stats.round(d[0]),
                    "heals", c[2],
                    "knocked_off", c[6] >= 0,
                    "knocked_off_tick", c[6] >= 0 ? c[6] : null,
                    "min_eye_to_golem_box", Stats.round(d[1]),
                    "golem_in_player_reach_ticks", c[3],
                    "player_hits_landed", simulate ? c[4] : null,
                    "golem_damage_taken", Stats.round(d[2] - g.getHealth()),
                    "ticks", t), "ok");
            r.lab.discard(g);
            r.lab.clearDebris(world, new Box(origin.add(-13, -2, -13), origin.add(13, 11, 13)));
            HitProbe.reset(r);
            return 10;
        });
    }

    static double distanceToBox(Vec3d p, Box b) {
        double dx = Math.max(Math.max(b.minX - p.x, 0), p.x - b.maxX);
        double dy = Math.max(Math.max(b.minY - p.y, 0), p.y - b.maxY);
        double dz = Math.max(Math.max(b.minZ - p.z, 0), p.z - b.maxZ);
        return Math.sqrt(dx * dx + dy * dy + dz * dz);
    }

    @Override
    protected void summarize(ExperimentRun run) {
        JsonArray rows = new JsonArray();
        Integer safe = null;
        Integer maxHit = null;
        boolean simulate = run.pBool("simulate_player_attacks", true);
        List<Double> heights = run.pDoubles("heights", 3, 4);
        java.util.Collections.sort(heights);
        for (double hd : heights) {
            int h = (int) hd;
            List<JsonObject> s = Stats.ok(run, p -> Json.i(p, "height", -1) == h);
            if (s.isEmpty()) continue;
            List<Double> hits = Stats.values(s, "hits_taken");
            List<Double> landed = Stats.values(s, "player_hits_landed");
            List<Double> reachTicks = Stats.values(s, "golem_in_player_reach_ticks");
            double totalHits = 0;
            for (double x : hits) totalHits += x;
            double totalLanded = 0;
            for (double x : landed) totalLanded += x;
            double totalReach = 0;
            for (double x : reachTicks) totalReach += x;
            boolean canHitBack = simulate ? totalLanded > 0 : totalReach > 0;
            rows.add(Json.obj("height", h, "fights", s.size(), "hits_taken", Stats.describe(hits),
                    "damage_taken", Stats.describe(Stats.values(s, "damage_taken")),
                    "player_hits_landed", Stats.describe(landed), "golem_reachable", canHitBack,
                    "min_eye_to_golem_box", Stats.describe(Stats.values(s, "min_eye_to_golem_box"))));
            if (totalHits > 0) maxHit = h;
            if (safe == null && totalHits == 0 && canHitBack) safe = h;
        }
        run.summary.add("table", rows);
        run.summary.add("max_height_hit", Json.of(maxHit));
        if (safe != null) run.measured("golem.safe_pillar_height", safe);
        run.measured("golem.cannot_attack_above", Json.obj("max_pillar_height_hit", maxHit, "min_pillar_height_safe", safe,
                "note", "pillar heights in blocks; the fact's 2.75 is a vertical offset, Python maps it"));
        List<Boolean> checks = new ArrayList<>();
        checks.add(safe == null ? null : safe == 3); // facts_core value: 3
        run.verdict = Support.verdict(checks);
    }
}
