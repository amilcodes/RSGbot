package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.Blocks;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;

import java.util.ArrayList;
import java.util.List;

/**
 * V03 {@code projectile_damage}: single hits of a blaze small fireball, skeleton arrow, drowned
 * trident and ghast fireball on the unarmoured player, on Easy and on Normal. Fully automatic.
 * Each shot is the vanilla shooting code of the mob ({@link Shooters}); a miss (arrows and
 * tridents diverge more on Easy) is retried up to {@code max_attempts}. Owner: validate.
 */
public final class ProjectileDamageExperiment extends StagedExperiment {
    private BlockPos origin;
    private ServerWorld world;

    @Override
    protected void plan(ExperimentRun run) {
        world = run.lab.world(run.pStr("dimension", "overworld"));
        origin = run.lab.arenaOrigin(world);
        run.lab.platform(world, origin, 20, 12, Blocks.STONE.getDefaultState());
        double range = run.pDouble("range", 8.0);
        int repeats = run.pInt("repeats", 5);
        int maxAttempts = run.pInt("max_attempts", 6);
        boolean spread = "mob".equals(run.pStr("launch", "mob")) && run.pBool("blaze_spread", false);
        for (String diff : run.pStrings("difficulties", "easy", "normal")) {
            for (String proj : run.pStrings("projectiles", Shooters.BLAZE_SMALL_FIREBALL, Shooters.SKELETON_ARROW,
                    Shooters.DROWNED_TRIDENT, Shooters.GHAST_FIREBALL)) {
                for (int i = 0; i < repeats; i++) {
                    addShot(run, diff, proj, i, range, maxAttempts, spread);
                }
            }
        }
    }

    private void addShot(ExperimentRun run, String diff, String proj, int repeat, double range, int maxAttempts, boolean spread) {
        JsonObject params = Json.obj("projectile", proj, "difficulty", diff, "repeat", repeat, "range", range);
        MobEntity[] shooter = new MobEntity[1];
        HitProbe probe = new HitProbe(4);
        int[] attempts = {0};
        Vec3d playerPos = new Vec3d(origin.getX() + 0.5, origin.getY(), origin.getZ() + 0.5);
        double effRange = proj.equals(Shooters.GHAST_FIREBALL) ? Math.max(range, 10.0) : range;
        Vec3d shooterPos = new Vec3d(origin.getX() + 0.5 + effRange, origin.getY(), origin.getZ() + 0.5);
        action("setup " + proj + " " + diff + " #" + repeat, 5, r -> {
            r.lab.setDifficulty(Lab.difficulty(diff));
            ServerPlayerEntity p = r.lab.requirePlayer();
            r.lab.prepareSubject(p, Support.extraHp(r), true);
            Lab.teleport(p, world, playerPos, Lab.yawTowards(playerPos, shooterPos), 0.0F);
            shooter[0] = Shooters.spawnShooter(r.lab, world, proj, shooterPos, playerPos);
        });
        step("shoot " + proj + " " + diff + " #" + repeat, shotStep(params, shooter, probe, attempts, maxAttempts, proj, spread));
    }

    /** One attempt; on a miss it inserts another attempt (up to maxAttempts). */
    private Step shotStep(JsonObject params, MobEntity[] shooter, HitProbe probe, int[] attempts, int maxAttempts, String proj, boolean spread) {
        return (r, t) -> {
            ServerPlayerEntity p = r.lab.requirePlayer();
            if (t == 0) {
                attempts[0]++;
                Lab.heal(p);
                probe.arm(p);
                Shooters.fire(r.lab, world, proj, shooter[0], p, spread);
                return AGAIN;
            }
            if (probe.poll(p, t)) {
                JsonObject m = probe.result(p);
                m.addProperty("attempts", attempts[0]);
                m.addProperty("difficulty_in_force", r.server.getSaveProperties().getDifficulty().getName());
                r.sample(params, m, "ok");
                finishShot(r, shooter[0]);
                return 10;
            }
            if (!probe.hit() && t > 60) {
                r.lab.clearDebris(world, arenaBox());
                if (attempts[0] < maxAttempts) {
                    next("shoot again " + proj, shotStep(params, shooter, probe, attempts, maxAttempts, proj, spread));
                    return 5;
                }
                JsonObject m = HitProbe.miss(60);
                m.addProperty("attempts", attempts[0]);
                r.sample(params, m, "error");
                finishShot(r, shooter[0]);
                return 5;
            }
            return AGAIN;
        };
    }

    private Box arenaBox() {
        return new Box(origin.add(-21, -2, -21), origin.add(21, 14, 21));
    }

    private void finishShot(ExperimentRun r, MobEntity shooter) {
        r.lab.discard(shooter);
        r.lab.clearDebris(world, arenaBox());
        r.lab.platform(world, origin, 20, 12, Blocks.STONE.getDefaultState()); // ghast blasts and fire
        HitProbe.reset(r);
    }

    @Override
    protected void summarize(ExperimentRun run) {
        JsonArray table = new JsonArray();
        Double blazeEasy = null, blazeNormal = null, tridentEasy = null, tridentNormal = null;
        List<Boolean> scaledChecks = new ArrayList<>();
        for (String proj : run.pStrings("projectiles", Shooters.BLAZE_SMALL_FIREBALL, Shooters.SKELETON_ARROW,
                Shooters.DROWNED_TRIDENT, Shooters.GHAST_FIREBALL)) {
            JsonObject row = Json.obj("projectile", proj);
            Double easy = null, normal = null;
            for (String diff : run.pStrings("difficulties", "easy", "normal")) {
                List<Double> v = Stats.values(Stats.ok(run, p -> proj.equals(Json.str(p, "projectile", "")) && diff.equals(Json.str(p, "difficulty", ""))), "damage");
                row.add(diff, Stats.describe(v));
                if (diff.equals("easy")) easy = Stats.mean(v);
                if (diff.equals("normal")) normal = Stats.mean(v);
            }
            if (easy != null && normal != null) {
                boolean scaled = easy < normal - 0.5;
                row.addProperty("easy_lower_than_normal", scaled);
                if (!proj.equals(Shooters.SKELETON_ARROW)) scaledChecks.add(scaled); // arrow damage also rolls with difficulty
            }
            table.add(row);
            if (proj.equals(Shooters.BLAZE_SMALL_FIREBALL)) {
                blazeEasy = easy;
                blazeNormal = normal;
            }
            if (proj.equals(Shooters.DROWNED_TRIDENT)) {
                tridentEasy = easy;
                tridentNormal = normal;
            }
        }
        run.summary.add("table", table);
        run.summary.addProperty("note", "projectile damage sources whose direct source is the projectile are not difficulty-scaled in vanilla 1.16.1 "
                + "(EntityDamageSource#isScaledWithDifficulty needs a living source); a ghast fireball's explosion is");
        List<Boolean> checks = new ArrayList<>();
        if (blazeEasy != null) {
            run.measured("blaze.fireball_damage_easy", Stats.round(blazeEasy));
            checks.add(Math.abs(blazeEasy - 5.0) < 0.5);
        }
        if (tridentNormal != null) {
            run.measured("drowned.trident_damage_normal", Stats.round(tridentNormal));
            checks.add(Math.abs(tridentNormal - 8.0) < 0.5);
        }
        if (!scaledChecks.isEmpty()) {
            boolean anyScaled = false;
            for (boolean b : scaledChecks) anyScaled |= b;
            run.measured("damage.projectiles_scaled_by_easy", anyScaled);
        }
        run.summary.add("blaze_fireball", Json.obj("easy", blazeEasy, "normal", blazeNormal));
        run.summary.add("drowned_trident", Json.obj("easy", tridentEasy, "normal", tridentNormal));
        run.verdict = Support.verdict(checks);
    }
}
