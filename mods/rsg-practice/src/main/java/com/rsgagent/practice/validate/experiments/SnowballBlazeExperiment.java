package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.Blocks;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.ItemEntity;
import net.minecraft.entity.mob.BlazeEntity;
import net.minecraft.entity.projectile.thrown.SnowballEntity;
import net.minecraft.item.Items;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;
import net.minecraft.world.GameRules;

import java.util.ArrayList;
import java.util.List;

/**
 * V17 {@code snowball_blaze}: snowballs whose owner is the player (as when thrown from the
 * hotbar) kill still blazes; counts the blaze rods each kill drops. {@code owner: "none"} runs the
 * ownerless control (no player kill credit). Each snowball is aimed exactly at the blaze centre
 * with the item's speed 1.5; throws are 11 ticks apart (beyond the 10-tick invulnerability).
 * doMobLoot is forced on for the run and restored. Fully automatic. Owner: validate.
 */
public final class SnowballBlazeExperiment extends StagedExperiment {
    private ServerWorld world;
    private BlockPos origin;

    @Override
    protected void plan(ExperimentRun run) {
        world = run.lab.world(run.pStr("dimension", "the_nether"));
        origin = run.lab.arenaOrigin(world);
        run.lab.setDifficulty(Lab.difficulty(run.pStr("difficulty", "easy")));
        run.lab.setRule(GameRules.DO_MOB_LOOT, true);
        run.lab.platform(world, origin, 8, 8, Blocks.STONE.getDefaultState());
        boolean owned = !"none".equals(run.pStr("owner", "player"));
        for (int k = 0; k < run.pInt("kills", 20); k++) addKill(run, k, owned);
    }

    private void addKill(ExperimentRun run, int k, boolean owned) {
        JsonObject params = Json.obj("kill", k, "owner", owned ? "player" : "none");
        BlazeEntity[] blaze = new BlazeEntity[1];
        int[] thrown = {0};
        int[] deadAt = {-1};
        Vec3d[] deathPos = new Vec3d[1];
        Vec3d playerPos = new Vec3d(origin.getX() + 0.5, origin.getY(), origin.getZ() + 0.5);
        Vec3d blazePos = new Vec3d(origin.getX() + 4.5, origin.getY(), origin.getZ() + 0.5);
        action("setup kill " + k, 5, r -> {
            r.lab.clearDebris(world, new Box(origin.add(-9, -2, -9), origin.add(9, 9, 9)));
            ServerPlayerEntity p = r.lab.requirePlayer();
            r.lab.prepareSubject(p, Support.extraHp(r), true);
            Lab.teleport(p, world, playerPos, Lab.yawTowards(playerPos, blazePos), 0.0F);
            blaze[0] = Support.still(r.lab, world, EntityType.BLAZE, blazePos, Lab.yawTowards(blazePos, playerPos));
        });
        step("snowballs " + k, (r, t) -> {
            ServerPlayerEntity p = r.lab.requirePlayer();
            BlazeEntity b = blaze[0];
            if (deadAt[0] < 0 && (b.removed || b.isDead())) {
                deadAt[0] = t;
                deathPos[0] = b.getPos();
            }
            if (deadAt[0] < 0) {
                if (t % 11 == 0) {
                    Vec3d dir = b.getPos().subtract(p.getPos()).normalize();
                    SnowballEntity s = owned ? new SnowballEntity(world, p)
                            : new SnowballEntity(world, p.getX() + dir.x, p.getEyeY() - 0.1, p.getZ() + dir.z); // ownerless: start clear of the player
                    Vec3d aim = b.getPos().add(0, b.getHeight() / 2.0, 0).subtract(s.getPos());
                    s.setVelocity(aim.x, aim.y, aim.z, 1.5F, 0.0F);
                    world.spawnEntity(s);
                    r.lab.track(s);
                    thrown[0]++;
                }
                if (t > 600) {
                    r.sample(params, Json.obj("reason", "blaze not dead after 600 ticks", "thrown", thrown[0]), "error");
                    r.lab.discard(b);
                    return 5;
                }
                return AGAIN;
            }
            if (t - deadAt[0] < 25) return AGAIN; // death animation (20 ticks) then drops
            int rods = 0;
            List<String> other = new ArrayList<>();
            for (ItemEntity it : world.getEntities(EntityType.ITEM, new Box(deathPos[0].add(-4, -3, -4), deathPos[0].add(4, 4, 4)), x -> true)) {
                if (it.getStack().getItem() == Items.BLAZE_ROD) rods += it.getStack().getCount();
                else other.add(Registry.ITEM.getId(it.getStack().getItem()).toString());
            }
            r.sample(params, Json.obj("rods", rods, "snowballs", thrown[0], "other_drops", other,
                    "killed_by_player_credit", owned), "ok");
            r.lab.clearDebris(world, new Box(origin.add(-9, -2, -9), origin.add(9, 9, 9)));
            return 2;
        });
    }

    @Override
    protected void summarize(ExperimentRun run) {
        List<Double> rods = Stats.values(Stats.ok(run, null), "rods");
        run.summary.add("rods_per_kill", Stats.describe(rods));
        int kills = rods.size();
        double total = 0;
        for (double d : rods) total += d;
        run.summary.addProperty("kills", kills);
        run.summary.addProperty("rods_total", total);
        run.summary.addProperty("owner", run.pStr("owner", "player"));
        if (kills == 0) return;
        boolean owned = !"none".equals(run.pStr("owner", "player"));
        if (owned) {
            run.measured("blaze.snowball_kill_drops_rod", Json.obj("drops", total > 0, "rods_per_kill", Stats.round(total / kills), "kills", kills));
        }
        run.verdict = "inconclusive"; // facts_core value is null: nothing to compare against
    }
}
