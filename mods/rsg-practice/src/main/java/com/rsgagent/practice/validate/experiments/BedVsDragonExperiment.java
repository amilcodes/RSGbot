package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.api.PracticeEvents;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.Blocks;
import net.minecraft.entity.boss.dragon.EnderDragonEntity;
import net.minecraft.entity.boss.dragon.phase.PhaseType;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.hit.BlockHitResult;
import net.minecraft.util.hit.HitResult;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Direction;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.RayTraceContext;
import net.minecraft.world.World;

import java.util.ArrayList;
import java.util.List;

/**
 * V06 {@code bed_vs_dragon} (semi-automatic, operator: agent or human): set up by the
 * {@code end.dragon_perch} scenario when available ({@code force_perch} otherwise sends a live
 * dragon to the fountain). Each detonation is a sample: dragon HP removed and player HP lost in
 * the detonation tick, plus the stance geometry (player, head and bed positions; whether a block
 * lies on the line from the blast to the player's eyes).
 *
 * <p>{@code auto_detonate} (default): while the dragon sits and the player is within
 * {@code reach} of the spot under its head, the experiment places a bed there and uses it with
 * the player (the vanilla BedBlock#onUse path) at most every {@code cooldown_s}. The player
 * chooses the stance (for the fact, behind an obsidian block). Otherwise it records any tick in
 * which the dragon loses health together with an explosion event (manual beds).
 * Owner: validate.
 */
public final class BedVsDragonExperiment extends ObserverExperiment {
    private ServerWorld end;
    private float lastDragonHp = -1;
    private float lastPlayerHp = -1;
    private long lastDetonation = -100000;
    private boolean explosionThisTick;

    @Override
    protected int targetSamples(ExperimentRun run) {
        return run.pInt("detonations", 5);
    }

    @Override
    protected void setup(ExperimentRun run) {
        end = run.lab.world(World.END);
        run.lab.setDifficulty(Lab.difficulty(run.pStr("difficulty", "easy")));
        EnderDragonEntity d = dragon();
        if (d == null) run.note("no live dragon in the End at start; waiting for one");
        else if (run.pBool("force_perch", scenario == null)) d.getPhaseManager().setPhase(PhaseType.LANDING_APPROACH);
    }

    private EnderDragonEntity dragon() {
        List<EnderDragonEntity> ds = end.getAliveEnderDragons();
        return ds.isEmpty() ? null : ds.get(0);
    }

    @Override
    public void onEvent(ExperimentRun run, JsonObject env) {
        if (PracticeEvents.EXPLOSION.equals(Json.str(env, "event", null))) explosionThisTick = true;
    }

    @Override
    protected void everyTick(ExperimentRun run) {
        EnderDragonEntity d = dragon();
        ServerPlayerEntity p = run.lab.player();
        if (d == null || p == null) return;
        float dhp = d.getHealth(), php = Lab.hp(p);
        boolean sitting = d.getPhaseManager().getCurrent().getType().toString().startsWith("Sitting");
        if (run.pBool("auto_detonate", true) && sitting && p.world == end
                && run.ticks - lastDetonation >= 20L * run.pInt("cooldown_s", 5)) {
            BlockPos bed = spotUnderHead(d);
            if (bed != null && p.squaredDistanceTo(Vec3d.ofCenter(bed)) <= Math.pow(run.pDouble("reach", 5.0), 2)) {
                lastDetonation = run.ticks;
                Direction facing = Direction.fromRotation(d.yaw);
                Support.placeBed(run.lab, end, bed, facing);
                run.lab.remember(end, bed);
                run.lab.remember(end, bed.offset(facing.getOpposite()));
                float d0 = d.getHealth(), p0 = Lab.hp(p);
                p.timeUntilRegen = 0;
                Support.use(p, end, bed);
                record(run, d, p, d0 - d.getHealth(), p0 - Lab.hp(p), Vec3d.ofCenter(bed), "auto");
                lastDragonHp = d.getHealth();
                lastPlayerHp = Lab.hp(p);
                explosionThisTick = false;
                return;
            }
        }
        if (lastDragonHp >= 0 && dhp < lastDragonHp && explosionThisTick && !run.pBool("auto_detonate", true)) {
            record(run, d, p, lastDragonHp - dhp, lastPlayerHp - php, null, "manual");
        }
        explosionThisTick = false;
        lastDragonHp = dhp;
        lastPlayerHp = php;
    }

    /** The first air block at or below the head (down to 6 blocks) standing on a solid block. */
    private BlockPos spotUnderHead(EnderDragonEntity d) {
        BlockPos h = d.partHead.getBlockPos();
        for (int dy = 0; dy <= 6; dy++) {
            BlockPos b = h.down(dy);
            if (end.isAir(b) && !end.isAir(b.down()) && end.getBlockState(b.down()).isSolidBlock(end, b.down())) return b;
        }
        return null;
    }

    private void record(ExperimentRun run, EnderDragonEntity d, ServerPlayerEntity p, double dragonLost, double playerLost, Vec3d blast, String how) {
        JsonObject m = Json.obj(
                "dragon_hp_removed", Stats.round(dragonLost),
                "player_hp_lost", Stats.round(playerLost),
                "player_pos", p.getPos(),
                "head_pos", d.partHead.getPos(),
                "blast", blast,
                "phase", d.getPhaseManager().getCurrent().getType().toString(),
                "dragon_health_after", d.getHealth());
        if (blast != null) {
            BlockHitResult hit = end.rayTrace(new RayTraceContext(blast, p.getCameraPosVec(1.0F), RayTraceContext.ShapeType.COLLIDER,
                    RayTraceContext.FluidHandling.NONE, p));
            boolean covered = hit.getType() == HitResult.Type.BLOCK;
            m.addProperty("line_blocked", covered);
            m.addProperty("blocking_block", covered ? end.getBlockState(hit.getBlockPos()).getBlock().toString() : null);
            m.addProperty("obsidian_between", covered && end.getBlockState(hit.getBlockPos()).isOf(Blocks.OBSIDIAN));
            m.addProperty("exposure", Stats.round(Lab.exposure(blast, p)));
        }
        run.sample(Json.obj("how", how, "stance", run.pStr("stance", "obsidian_between")), m, "ok");
        Lab.heal(p);
    }

    @Override
    protected void observe(ExperimentRun run) {
        // all work happens per tick
    }

    @Override
    protected void summarize(ExperimentRun run) {
        List<JsonObject> s = Stats.ok(run, null);
        List<Double> dragonLost = Stats.values(s, "dragon_hp_removed");
        run.summary.add("dragon_hp_removed", Stats.describe(dragonLost));
        run.summary.add("player_hp_lost", Stats.describe(Stats.values(s, "player_hp_lost")));
        if (!dragonLost.isEmpty()) run.measured("dragon.bed_damage_perched", Stats.round(Stats.mean(dragonLost)));
        List<JsonObject> covered = new ArrayList<>();
        for (JsonObject x : s) if (Json.b(Json.o(x, "measured"), "obsidian_between", false)) covered.add(x);
        List<Double> coveredLoss = Stats.values(covered, "player_hp_lost");
        List<Boolean> checks = new ArrayList<>();
        if (!coveredLoss.isEmpty()) {
            double max = 0;
            for (double v : coveredLoss) max = Math.max(max, v);
            run.measured("bed.damage_fully_blocked", Stats.round(max));
            checks.add(max <= 1.0); // facts_core value: 1 hp
        }
        run.verdict = Support.verdict(checks);
    }
}
