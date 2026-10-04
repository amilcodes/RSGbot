package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.entity.boss.dragon.EnderDragonEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.tag.FluidTags;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.MathHelper;
import net.minecraft.world.World;

import java.util.List;

/**
 * V18 {@code dragon_observer} (observe-only, operator: human): while the operator builds and
 * uses the water trap, records every {@code interval_ticks} the dragon's position, phase, health,
 * speed and how many water blocks its box overlaps, plus its alive crystal count. The operator's
 * verdict comes from marks: {@code caught} / {@code not_caught} (value: seconds or notes),
 * {@code trap_built}. Ends on {@code done} or the time limit. Read-only. Owner: validate.
 */
public final class DragonObserverExperiment extends ObserverExperiment {
    private ServerWorld end;
    private int stillInWaterStreak;
    private int maxStillInWaterStreak;

    @Override
    protected int targetSamples(ExperimentRun run) {
        return run.pInt("max_samples", Integer.MAX_VALUE);
    }

    @Override
    protected void setup(ExperimentRun run) {
        end = run.lab.world(World.END);
    }

    @Override
    protected void observe(ExperimentRun run) {
        List<EnderDragonEntity> ds = end.getAliveEnderDragons();
        if (ds.isEmpty()) return;
        EnderDragonEntity d = ds.get(0);
        Box b = d.getBoundingBox();
        int water = 0;
        BlockPos.Mutable m = new BlockPos.Mutable();
        for (int x = MathHelper.floor(b.minX); x <= MathHelper.floor(b.maxX); x++) {
            for (int y = MathHelper.floor(b.minY); y <= MathHelper.floor(b.maxY); y++) {
                for (int z = MathHelper.floor(b.minZ); z <= MathHelper.floor(b.maxZ); z++) {
                    m.set(x, y, z);
                    if (end.getFluidState(m).isIn(FluidTags.WATER)) water++;
                }
            }
        }
        double speed = d.getVelocity().length();
        if (water > 0 && speed < 0.1) {
            stillInWaterStreak += run.pInt("interval_ticks", 5);
            maxStillInWaterStreak = Math.max(maxStillInWaterStreak, stillInWaterStreak);
        } else {
            stillInWaterStreak = 0;
        }
        run.sample(Json.obj("interval_ticks", run.pInt("interval_ticks", 5)), Json.obj(
                "pos", d.getPos(), "phase", d.getPhaseManager().getCurrent().getType().toString(),
                "health", d.getHealth(), "speed", Stats.round(speed), "water_blocks_in_box", water,
                "head_pos", d.partHead.getPos(),
                "crystals_alive", end.getEnderDragonFight() == null ? null : end.getEnderDragonFight().getAliveEndCrystals()), "ok");
    }

    @Override
    protected void summarize(ExperimentRun run) {
        JsonObject caught = marksCount(run, "caught");
        JsonObject notCaught = marksCount(run, "not_caught");
        run.summary.add("marks_caught", caught);
        run.summary.add("marks_not_caught", notCaught);
        run.summary.addProperty("max_ticks_still_in_water", maxStillInWaterStreak);
        int c = caught.get("count").getAsInt(), n = notCaught.get("count").getAsInt();
        if (c + n > 0) {
            run.measured("dragon.water_trap_works", Json.obj("caught", c, "not_caught", n, "works", c > 0,
                    "max_ticks_still_in_water", maxStillInWaterStreak));
        }
        run.verdict = "inconclusive"; // facts_core value is null
    }
}
