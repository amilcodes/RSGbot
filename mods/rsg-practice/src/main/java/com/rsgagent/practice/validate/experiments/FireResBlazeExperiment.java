package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.Blocks;
import net.minecraft.entity.Entity;
import net.minecraft.entity.effect.StatusEffectInstance;
import net.minecraft.entity.effect.StatusEffects;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;

import java.util.ArrayList;
import java.util.List;

/**
 * V04 {@code fire_res_blaze}: full blaze volleys (3 small fireballs, 6 ticks apart, the vanilla
 * cadence) and blaze melee hits ({@code MobEntity#tryAttack}, the vanilla close-range attack)
 * against the player with Fire Resistance active, plus a control volley and control melee without
 * the effect (proves the shots connect). Fully automatic. Owner: validate.
 */
public final class FireResBlazeExperiment extends StagedExperiment {
    private ServerWorld world;
    private BlockPos origin;
    private MobEntity blaze;

    @Override
    protected void plan(ExperimentRun run) {
        world = run.lab.world(run.pStr("dimension", "the_nether"));
        origin = run.lab.arenaOrigin(world);
        run.lab.platform(world, origin, 12, 8, Blocks.STONE.getDefaultState());
        run.lab.setDifficulty(Lab.difficulty(run.pStr("difficulty", "easy")));
        int volleys = run.pInt("volleys", 3);
        int melee = run.pInt("melee_hits", 3);
        boolean control = run.pBool("control", true);
        Vec3d playerPos = new Vec3d(origin.getX() + 0.5, origin.getY(), origin.getZ() + 0.5);
        Vec3d blazeFar = new Vec3d(origin.getX() + 0.5 + run.pDouble("range", 6.0), origin.getY(), origin.getZ() + 0.5);
        Vec3d blazeNear = new Vec3d(origin.getX() + 2.0, origin.getY(), origin.getZ() + 0.5);
        action("spawn blaze", 2, r -> blaze = Support.still(r.lab, world, net.minecraft.entity.EntityType.BLAZE, blazeFar, Lab.yawTowards(blazeFar, playerPos)));
        for (boolean fireRes : control ? new boolean[] {false, true} : new boolean[] {true}) {
            int n = fireRes ? volleys : 1;
            for (int i = 0; i < n; i++) addVolley(run, i, fireRes, playerPos, blazeFar);
        }
        for (boolean fireRes : control ? new boolean[] {false, true} : new boolean[] {true}) {
            int n = fireRes ? melee : 1;
            for (int i = 0; i < n; i++) addMelee(run, i, fireRes, playerPos, blazeNear);
        }
    }

    private void prepare(ExperimentRun r, boolean fireRes, Vec3d playerPos, Vec3d blazePos) {
        ServerPlayerEntity p = r.lab.requirePlayer();
        r.lab.prepareSubject(p, Support.extraHp(r), true);
        if (fireRes) p.addStatusEffect(new StatusEffectInstance(StatusEffects.FIRE_RESISTANCE, 20 * 600, 0));
        Lab.teleport(p, world, playerPos, Lab.yawTowards(playerPos, blazePos), 0.0F);
        blaze.refreshPositionAndAngles(blazePos.x, blazePos.y, blazePos.z, Lab.yawTowards(blazePos, playerPos), 0.0F);
    }

    private void addVolley(ExperimentRun run, int i, boolean fireRes, Vec3d playerPos, Vec3d blazePos) {
        JsonObject params = Json.obj("kind", "volley", "fire_resistance", fireRes, "index", i, "volley_size", run.pInt("volley_size", 3));
        float[] before = new float[1];
        int[] removedNear = {0};
        List<Entity> shots = new ArrayList<>();
        action("prepare volley " + i + (fireRes ? " (fire res)" : " (control)"), 5, r -> prepare(r, fireRes, playerPos, blazePos));
        step("volley " + i, (r, t) -> {
            ServerPlayerEntity p = r.lab.requirePlayer();
            int size = r.pInt("volley_size", 3);
            if (t == 0) {
                p.timeUntilRegen = 0;
                before[0] = Lab.hp(p);
            }
            if (t % 6 == 0 && t / 6 < size) {
                shots.add(Shooters.fire(r.lab, world, Shooters.BLAZE_SMALL_FIREBALL, blaze, p, r.pBool("spread", false)));
            }
            for (Entity s : shots) {
                if (s != null && s.removed && s.squaredDistanceTo(p) < 9.0 && !s.getScoreboardTags().contains("rsgp_counted")) {
                    s.addScoreboardTag("rsgp_counted");
                    removedNear[0]++;
                }
            }
            if (!fireRes && p.isOnFire()) p.extinguish(); // control: count the impacts, not the burning
            if (t < 6 * size + 30) return AGAIN;
            r.sample(params, Json.obj("damage", Support.lost(p, before[0]), "fireballs", size,
                    "fireballs_ended_at_player", removedNear[0], "on_fire_at_end", p.isOnFire(),
                    "fire_resistance_active", p.hasStatusEffect(StatusEffects.FIRE_RESISTANCE)), "ok");
            r.lab.clearDebris(world, new Box(origin.add(-13, -2, -13), origin.add(13, 9, 13)));
            r.lab.platform(world, origin, 12, 8, Blocks.STONE.getDefaultState());
            HitProbe.reset(r);
            return 10;
        });
    }

    private void addMelee(ExperimentRun run, int i, boolean fireRes, Vec3d playerPos, Vec3d blazePos) {
        JsonObject params = Json.obj("kind", "melee", "fire_resistance", fireRes, "index", i);
        action("prepare melee " + i, 5, r -> prepare(r, fireRes, playerPos, blazePos));
        step("melee " + i, (r, t) -> {
            ServerPlayerEntity p = r.lab.requirePlayer();
            p.timeUntilRegen = 0;
            float before = Lab.hp(p);
            boolean landed = blaze.tryAttack(p);
            r.sample(params, Json.obj("damage", Support.lost(p, before), "attack_landed", landed,
                    "distance", Stats.round(blaze.distanceTo(p)),
                    "difficulty", r.server.getSaveProperties().getDifficulty().getName()), "ok");
            HitProbe.reset(r);
            return 15;
        });
    }

    @Override
    protected void summarize(ExperimentRun run) {
        List<Double> volleyFr = Stats.values(Stats.ok(run, p -> "volley".equals(Json.str(p, "kind", "")) && Json.b(p, "fire_resistance", false)), "damage");
        List<Double> volleyCtl = Stats.values(Stats.ok(run, p -> "volley".equals(Json.str(p, "kind", "")) && !Json.b(p, "fire_resistance", true)), "damage");
        List<Double> meleeFr = Stats.values(Stats.ok(run, p -> "melee".equals(Json.str(p, "kind", "")) && Json.b(p, "fire_resistance", false)), "damage");
        List<Double> meleeCtl = Stats.values(Stats.ok(run, p -> "melee".equals(Json.str(p, "kind", "")) && !Json.b(p, "fire_resistance", true)), "damage");
        run.summary.add("volley_fire_resistance", Stats.describe(volleyFr));
        run.summary.add("volley_control", Stats.describe(volleyCtl));
        run.summary.add("melee_fire_resistance", Stats.describe(meleeFr));
        run.summary.add("melee_control", Stats.describe(meleeCtl));
        List<Boolean> checks = new ArrayList<>();
        Double vf = Stats.mean(volleyFr), vc = Stats.mean(volleyCtl), mf = Stats.mean(meleeFr);
        if (vf != null && (vc == null || vc > 0)) {
            boolean blocks = vf == 0.0;
            run.measured("fire_resistance.blocks_blaze_fireball", blocks);
            checks.add(blocks); // facts_core value: true
        }
        if (mf != null) {
            boolean blocks = mf == 0.0;
            run.measured("fire_resistance.blocks_blaze_melee", blocks);
            checks.add(!blocks); // facts_core value: false
        }
        run.verdict = Support.verdict(checks);
    }
}
