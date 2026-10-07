package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.Blocks;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.decoration.EndCrystalEntity;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.Difficulty;

import java.util.ArrayList;
import java.util.List;

/**
 * V07 {@code crystal_melee}: the player punches an End crystal standing on a 1-block obsidian
 * pedestal 2 blocks away, in the open and with an obsidian block between (feet level). The punch
 * is the vanilla {@code PlayerEntity#attack} path (the crystal's own damage handler explodes it).
 * The subject has Health Boost, so a hit that would kill from 20 HP is measured, and reported as
 * {@code lethal_from_20hp}. Fully automatic. Owner: validate.
 */
public final class CrystalMeleeExperiment extends StagedExperiment {
    private ServerWorld world;
    private BlockPos origin;

    @Override
    protected void plan(ExperimentRun run) {
        world = run.lab.world(run.pStr("dimension", "the_end"));
        origin = run.lab.arenaOrigin(world);
        run.lab.setDifficulty(Lab.difficulty(run.pStr("difficulty", "easy")));
        double gap = run.pDouble("crystal_distance", 2.0);
        for (String stance : run.pStrings("stances", "open", "behind_block")) {
            for (int i = 0; i < run.pInt("repeats", 3); i++) {
                JsonObject params = Json.obj("stance", stance, "repeat", i, "crystal_distance", gap);
                EndCrystalEntity[] crystal = new EndCrystalEntity[1];
                Vec3d playerPos = new Vec3d(origin.getX() + 0.5, origin.getY(), origin.getZ() + 0.5);
                action("setup " + stance + " #" + i, 5, r -> {
                    r.lab.platform(world, origin, 10, 8, Blocks.OBSIDIAN.getDefaultState());
                    BlockPos pedestal = origin.add((int) Math.round(gap), 0, 0);
                    r.lab.set(world, pedestal, Blocks.OBSIDIAN.getDefaultState());
                    if (stance.equals("behind_block")) { // a 2-high wall: a feet-level block alone is below the blast's sight lines
                        r.lab.set(world, origin.add(1, 0, 0), Blocks.OBSIDIAN.getDefaultState());
                        r.lab.set(world, origin.add(1, 1, 0), Blocks.OBSIDIAN.getDefaultState());
                    }
                    Vec3d cpos = new Vec3d(pedestal.getX() + 0.5, pedestal.getY() + 1, pedestal.getZ() + 0.5);
                    crystal[0] = r.lab.spawn(world, EntityType.END_CRYSTAL, cpos, 0.0F, c -> c.setShowBottom(false));
                    ServerPlayerEntity p = r.lab.requirePlayer();
                    r.lab.prepareSubject(p, Support.extraHp(r), true);
                    Lab.teleport(p, world, playerPos, Lab.yawTowards(playerPos, cpos), 20.0F);
                });
                step("punch " + stance + " #" + i, (r, t) -> {
                    ServerPlayerEntity p = r.lab.requirePlayer();
                    p.timeUntilRegen = 0;
                    float before = Lab.hp(p);
                    Vec3d center = crystal[0].getPos();
                    double calcRaw = Support.explosionRaw(center, 6.0F, p);
                    p.attack(crystal[0]);
                    double lost = Support.lost(p, before);
                    Difficulty d = r.server.getSaveProperties().getDifficulty();
                    r.sample(params, Json.obj("damage", lost, "crystal_destroyed", crystal[0].removed,
                            "lethal_from_20hp", lost >= 20.0, "exposure", Stats.round(Lab.exposure(center, p)),
                            "calc_player", Support.scaleForPlayer(calcRaw, d), "difficulty", d.getName(),
                            "player_pos", p.getPos(), "crystal_pos", center), crystal[0].removed ? "ok" : "invalid");
                    r.lab.clearDebris(world, new Box(origin.add(-11, -2, -11), origin.add(11, 9, 11)));
                    HitProbe.reset(r);
                    return 10;
                });
            }
        }
    }

    @Override
    protected void summarize(ExperimentRun run) {
        JsonObject outcome = new JsonObject();
        List<Boolean> checks = new ArrayList<>();
        for (String stance : run.pStrings("stances", "open", "behind_block")) {
            List<Double> v = Stats.values(Stats.ok(run, p -> stance.equals(Json.str(p, "stance", ""))), "damage");
            Double mean = Stats.mean(v);
            run.summary.add(stance, Stats.describe(v));
            outcome.add(stance, Json.obj("damage_mean", mean == null ? null : Stats.round(mean),
                    "lethal_from_20hp", mean == null ? null : mean >= 20.0));
            if (stance.equals("open") && mean != null) checks.add(mean >= 20.0); // facts_core value: lethal
        }
        run.measured("end_crystal.melee_outcome", outcome);
        run.verdict = Support.verdict(checks);
    }
}
