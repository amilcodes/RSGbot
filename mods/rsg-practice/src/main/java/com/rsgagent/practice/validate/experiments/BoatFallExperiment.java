package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.LivingEntity;
import net.minecraft.entity.mob.HuskEntity;
import net.minecraft.entity.vehicle.BoatEntity;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.Identifier;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;

import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;

/**
 * V14 {@code boat_fall}: the subject rides a boat dropped from 5..60 blocks onto stone (fall
 * distance = boat start y - landing surface y). Records the rider's damage, whether the boat
 * broke, and the landing height. Fully automatic.
 *
 * <p>Rider "player" (default) is the real player: the client drives a player-ridden boat and the
 * server replays its moves ({@code ServerPlayNetworkHandler#onVehicleMove} calls
 * {@code Entity#move}, so {@code BoatEntity#fall} runs server-side exactly as in a run). Rider
 * "mob" uses a proxy husk so the server simulates the drop by itself (no client). The drop starts
 * by removing a temporary glass block under the boat once the rider is seated. Owner: validate.
 */
public final class BoatFallExperiment extends StagedExperiment {
    private ServerWorld world;
    private BlockPos origin;

    @Override
    protected void plan(ExperimentRun run) {
        world = run.lab.world(run.pStr("dimension", "overworld"));
        BlockPos base = run.lab.arenaOrigin(world);
        int top = run.pInt("height_max", 60);
        int baseY = Math.min(run.pInt("landing_y", 180), 250 - top);
        origin = new BlockPos(base.getX(), baseY, base.getZ());
        BlockState surface = Registry.BLOCK.get(new Identifier(run.pStr("surface", "minecraft:stone"))).getDefaultState();
        run.lab.platform(world, origin, 4, top + 4, surface);
        String rider = run.pStr("rider", "player");
        int step = Math.max(1, run.pInt("step", 1));
        for (int h = run.pInt("height_min", 5); h <= top; h += step) {
            for (int i = 0; i < run.pInt("repeats", 1); i++) addDrop(run, h, i, rider, surface);
        }
    }

    private void addDrop(ExperimentRun run, int h, int repeat, String rider, BlockState surface) {
        JsonObject params = Json.obj("height", h, "repeat", repeat, "rider", rider);
        BoatEntity[] boat = new BoatEntity[1];
        LivingEntity[] proxy = new LivingEntity[1];
        float[] before = new float[1];
        double[] startY = new double[1];
        int[] landedAt = {-1};
        BlockPos support = origin.up(h - 1);
        Vec3d boatPos = new Vec3d(origin.getX() + 0.5, origin.getY() + h, origin.getZ() + 0.5);
        action("setup drop " + h, 4, r -> {
            r.lab.platform(world, origin, 4, run.pInt("height_max", 60) + 4, surface);
            r.lab.set(world, support, Blocks.GLASS.getDefaultState());
            boat[0] = r.lab.spawn(world, EntityType.BOAT, boatPos, 0.0F, null);
            ServerPlayerEntity p = r.lab.requirePlayer();
            r.lab.prepareSubject(p, run.pInt("extra_hp", 80), true);
            if (rider.equals("player")) {
                Lab.teleport(p, world, boatPos.add(0, 0.6, 0), 0.0F, 30.0F);
            } else {
                Lab.teleport(p, world, new Vec3d(origin.getX() + 3.5, origin.getY(), origin.getZ() + 3.5), 0.0F, -60.0F);
                HuskEntity husk = Support.proxy(r.lab, world, boatPos.add(0, 0.6, 0), 0.0F, false);
                proxy[0] = husk;
            }
        });
        action("mount " + h, 6, r -> {
            Entity rid = rider.equals("player") ? r.lab.requirePlayer() : proxy[0];
            rid.startRiding(boat[0], true);
        });
        step("drop " + h, (r, t) -> {
            LivingEntity rid = rider.equals("player") ? r.lab.requirePlayer() : proxy[0];
            if (t == 0) {
                if (rid.getVehicle() != boat[0]) {
                    r.sample(params, Json.obj("reason", "rider not seated"), "invalid");
                    cleanup(r, boat[0], proxy[0]);
                    return 5;
                }
                rid.timeUntilRegen = 0;
                if (rid instanceof ServerPlayerEntity) Lab.heal(rid);
                before[0] = Lab.hp(rid);
                startY[0] = boat[0].getY();
                r.lab.set(world, support, Blocks.AIR.getDefaultState());
                return AGAIN;
            }
            boolean landed = boat[0].removed || (boat[0].isOnGround() && boat[0].getY() < startY[0] - 0.5) || boat[0].getY() < origin.getY() + 0.1;
            if (landed && landedAt[0] < 0) landedAt[0] = t;
            if (landedAt[0] >= 0 && t - landedAt[0] >= 10) {
                double lost = Support.lost(rid, before[0]);
                r.sample(params, Json.obj(
                        "damage", lost,
                        "boat_broke", boat[0].removed,
                        "rider_still_seated", rid.getVehicle() == boat[0],
                        "start_y", startY[0],
                        "landing_y", boat[0].removed ? null : boat[0].getY(),
                        "fall_distance", Stats.round(startY[0] - origin.getY()),
                        "ticks_to_land", landedAt[0],
                        "rider_alive", rid.isAlive()), "ok");
                cleanup(r, boat[0], proxy[0]);
                return 5;
            }
            if (t > 400) {
                r.sample(params, Json.obj("reason", "boat did not land within 400 ticks", "boat_y", boat[0].getY()), "error");
                cleanup(r, boat[0], proxy[0]);
                return 5;
            }
            return AGAIN;
        });
    }

    private void cleanup(ExperimentRun r, BoatEntity boat, LivingEntity proxy) {
        ServerPlayerEntity p = r.lab.player();
        if (p != null) {
            p.stopRiding();
            Lab.heal(p);
        }
        r.lab.discard(proxy);
        r.lab.discard(boat);
        r.lab.clearDebris(world, new Box(origin.add(-5, -2, -5), origin.add(5, 70, 5)));
    }

    @Override
    protected void summarize(ExperimentRun run) {
        Set<Integer> unsafe = new TreeSet<>();
        Set<Integer> measured = new TreeSet<>();
        JsonArray rows = new JsonArray();
        for (JsonObject s : Stats.ok(run, null)) {
            int h = Json.i(Json.o(s, "params"), "height", -1);
            JsonObject m = Json.o(s, "measured");
            measured.add(h);
            if (Json.d(m, "damage", 0) > 0) unsafe.add(h); // fall immunity failed: the rider took damage
            rows.add(Json.obj("height", h, "damage", Json.d(m, "damage", 0), "boat_broke", Json.b(m, "boat_broke", false)));
        }
        run.summary.add("table", rows);
        run.summary.add("unsafe_heights", Json.of(new ArrayList<>(unsafe)));
        run.summary.add("heights_measured", Json.of(new ArrayList<>(measured)));
        run.summary.addProperty("rider", run.pStr("rider", "player"));
        if (measured.isEmpty()) return;
        run.measured("boat.fall_immunity_exceptions", new ArrayList<>(unsafe));
        Set<Integer> fact = new TreeSet<>(java.util.Arrays.asList(12, 13, 49, 51));
        boolean complete = true;
        for (int h = run.pInt("height_min", 5); h <= run.pInt("height_max", 60); h += Math.max(1, run.pInt("step", 1))) {
            if (!measured.contains(h)) complete = false;
        }
        List<Boolean> checks = new ArrayList<>();
        Set<Integer> factInRange = new TreeSet<>();
        for (int f : fact) if (measured.contains(f)) factInRange.add(f);
        boolean agree = unsafe.equals(factInRange);
        checks.add(complete || !agree ? agree : null);
        run.verdict = Support.verdict(checks);
    }
}
