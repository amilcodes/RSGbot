package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonObject;
import com.mojang.datafixers.util.Either;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.StagedExperiment;
import com.rsgagent.practice.validate.Stats;
import com.rsgagent.practice.validate.ValidateHooks;
import net.minecraft.block.Blocks;
import net.minecraft.entity.SpawnGroup;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.entity.player.PlayerEntity;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.ActionResult;
import net.minecraft.util.Unit;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Direction;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;
import net.minecraft.world.GameMode;
import net.minecraft.world.GameRules;
import net.minecraft.world.Heightmap;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.function.Consumer;

/**
 * V08 {@code bed_spawn_dusk}, fully automatic, in the Overworld at the subject's position:
 * <ol>
 *   <li>Daytime bed click: at {@code click_day_time} the player uses a bed through the vanilla
 *       {@code BlockState#onUse} path; records whether the spawn point moved to the bed. With
 *       {@code kill} (default) the player is then killed and, with doImmediateRespawn on for the
 *       run, the client respawns at once; records where (and the vanilla prediction
 *       {@code PlayerEntity#findRespawnPosition}).</li>
 *   <li>Sleep window: probes every day time from {@code sleep_probe_from} to
 *       {@code sleep_probe_to} with clear weather for the first tick {@code World#isDay} is false
 *       (what {@code ServerPlayerEntity#trySleep} checks), then confirms with real
 *       {@code trySleep} calls one tick before and at it.</li>
 *   <li>First outdoor monster spawn: lets time run from {@code observe_from} with the player in a
 *       glass hut beside the bed, and records the first natural monster spawn whose block sees
 *       the sky ({@code mixin.validate.SpawnHelperMixin}).</li>
 * </ol>
 * Weather, time, game rules, blocks and the player (including its old spawn point) are restored.
 * Repeat over 5 fresh worlds for the fact's sample size (Python aggregates). Owner: validate.
 */
public final class BedSpawnDuskExperiment extends StagedExperiment {
    private ServerWorld world;
    private BlockPos stand;
    private BlockPos head;
    private Consumer<MobEntity> spawnListener;
    private final JsonObject spawn = new JsonObject();

    @Override
    protected void plan(ExperimentRun run) {
        world = run.server.getOverworld();
        ServerPlayerEntity p0 = run.lab.requirePlayer();
        BlockPos col = p0.world == world ? p0.getBlockPos() : world.getSpawnPos();
        world.getChunk(col.getX() >> 4, col.getZ() >> 4);
        stand = world.getTopPosition(Heightmap.Type.MOTION_BLOCKING_NO_LEAVES, col);
        head = stand.east(2);
        run.lab.clearWeather();
        run.lab.setDifficulty(Lab.difficulty(run.pStr("difficulty", "easy")));
        run.lab.setRule(GameRules.DO_DAYLIGHT_CYCLE, true);

        action("build bed site", 5, r -> {
            r.lab.fill(world, stand.add(-2, -1, -2), stand.add(4, -1, 2), Blocks.STONE.getDefaultState());
            r.lab.fill(world, stand.add(-2, 0, -2), stand.add(4, 3, 2), Blocks.AIR.getDefaultState());
            Support.placeBed(r.lab, world, head, Direction.EAST);
            ServerPlayerEntity p = r.lab.requirePlayer();
            r.lab.prepareSubject(p, 0, true);
            Lab.setFood(p, 20, 5.0F);
            r.lab.setTimeOfDay(world, r.pLong("click_day_time", 6000));
            Lab.teleport(p, world, Vec3d.ofBottomCenter(stand), -90.0F, 30.0F);
        });
        step("daytime click", (r, t) -> {
            ServerPlayerEntity p = r.lab.requirePlayer();
            BlockPos before = p.getSpawnPointPosition();
            boolean beforeSet = p.isSpawnPointSet();
            world.calculateAmbientDarkness();
            boolean isDay = world.isDay();
            ActionResult res = Support.use(p, world, head);
            BlockPos after = p.getSpawnPointPosition();
            boolean changed = after != null && !after.equals(before);
            Optional<Vec3d> predicted = after == null ? Optional.empty()
                    : PlayerEntity.findRespawnPosition(world, after, p.isSpawnPointSet(), false);
            r.summary.add("click", Json.obj("day_time", world.getTimeOfDay() % 24000L, "is_day", isDay,
                    "use_result", res.name(), "spawn_before", before, "spawn_before_set", beforeSet, "spawn_after", after,
                    "spawn_dimension", p.getSpawnPointDimension().getValue().toString(), "spawn_changed", changed,
                    "spawn_at_bed", head.equals(after) || head.west().equals(after),
                    "message_key", changed ? "block.minecraft.set_spawn" : null,
                    "sleep_refusal_key", isDay ? "block.minecraft.bed.no_sleep" : null,
                    "predicted_respawn", predicted.orElse(null), "sleeping_now", p.isSleeping()));
            if (p.isSleeping()) p.wakeUp(false, true);
            r.sample(Json.obj("part", "daytime_click", "day_time", r.pLong("click_day_time", 6000)),
                    Json.obj("spawn_changed", changed, "spawn_at_bed", head.equals(after) || head.west().equals(after),
                            "predicted_respawn", predicted.orElse(null)), "ok");
            return 2;
        });
        if (run.pBool("kill", true)) {
            ServerPlayerEntity[] dead = new ServerPlayerEntity[1];
            action("kill", 1, r -> {
                r.lab.setRule(GameRules.DO_IMMEDIATE_RESPAWN, true);
                ServerPlayerEntity p = r.lab.requirePlayer();
                p.inventory.clear();
                dead[0] = p;
                p.kill();
            });
            step("await respawn", (r, t) -> {
                ServerPlayerEntity p = r.lab.player();
                int wait = r.pInt("respawn_wait_s", 30) * 20;
                if (p != null && p != dead[0] && p.isAlive()) {
                    Vec3d pos = p.getPos();
                    double dist = Math.sqrt(pos.squaredDistanceTo(Vec3d.ofBottomCenter(head)));
                    r.sample(Json.obj("part", "respawn"), Json.obj("respawn_pos", pos,
                            "respawn_dimension", Lab.dimensionId(p.world), "distance_to_bed", Stats.round(dist),
                            "respawned_at_bed", dist <= 3.0, "ticks", t), "ok");
                    return 5;
                }
                if (t < wait) return AGAIN;
                r.sample(Json.obj("part", "respawn"), Json.obj("reason", "player did not respawn within " + wait / 20
                        + " s (the client must press Respawn if doImmediateRespawn is ignored)"), "invalid");
                return 0;
            });
        }
        step("sleep window probe", (r, t) -> {
            long from = r.pLong("sleep_probe_from", 12000), to = r.pLong("sleep_probe_to", 13000);
            long base = world.getTimeOfDay() - Math.floorMod(world.getTimeOfDay(), 24000L);
            Long first = null;
            for (long d = from; d <= to; d++) {
                r.lab.setTimeOfDay(world, base + d);
                world.calculateAmbientDarkness();
                if (!world.isDay()) {
                    first = d;
                    break;
                }
            }
            JsonObject m = Json.obj("first_night_tick", first, "weather", "clear");
            ServerPlayerEntity p = r.lab.player();
            if (first != null && p != null && p.isAlive()) {
                Lab.teleport(p, world, Vec3d.ofBottomCenter(stand), -90.0F, 30.0F);
                if (p.interactionManager.getGameMode() != GameMode.SURVIVAL) p.setGameMode(GameMode.SURVIVAL);
                for (long d : new long[] {first - 1, first}) {
                    r.lab.setTimeOfDay(world, base + d);
                    world.calculateAmbientDarkness();
                    Either<PlayerEntity.SleepFailureReason, Unit> res = p.trySleep(head);
                    m.addProperty("try_sleep_at_" + d, res.left().map(Enum::name).orElse("SLEPT"));
                    if (p.isSleeping()) p.wakeUp(false, true);
                }
            }
            r.sample(Json.obj("part", "sleep_window", "from", from, "to", to), m, first == null ? "invalid" : "ok");
            return 2;
        });
        if (run.pBool("observe_first_spawn", true)) {
            action("prepare spawn watch", 2, r -> {
                ServerPlayerEntity p = r.lab.requirePlayer();
                Lab.teleport(p, world, Vec3d.ofBottomCenter(stand), -90.0F, 0.0F);
                for (int dx = -1; dx <= 1; dx++) {
                    for (int dz = -1; dz <= 1; dz++) {
                        for (int dy = 0; dy <= 2; dy++) {
                            if (dx == 0 && dz == 0 && dy < 2) continue;
                            BlockPos g = stand.add(dx, dy, dz);
                            if (world.isAir(g)) r.lab.set(world, g, Blocks.GLASS.getDefaultState()); // never over the bed
                        }
                    }
                }
                r.lab.setRule(GameRules.DO_MOB_SPAWNING, true);
                long base = world.getTimeOfDay() - Math.floorMod(world.getTimeOfDay(), 24000L);
                r.lab.setTimeOfDay(world, base + r.pLong("observe_from", 12000));
                spawnListener = mob -> {
                    if (mob.world != world || mob.getType().getSpawnGroup() != SpawnGroup.MONSTER) return;
                    boolean sky = world.isSkyVisible(mob.getBlockPos());
                    JsonObject e = Json.obj("day_time", world.getTimeOfDay() % 24000L, "type", Registry.ENTITY_TYPE.getId(mob.getType()).toString(),
                            "pos", mob.getPos(), "sky_visible", sky, "distance_to_player", Stats.round(Math.sqrt(mob.squaredDistanceTo(Vec3d.ofBottomCenter(stand)))));
                    if (!spawn.has("first_any")) spawn.add("first_any", e);
                    if (sky && !spawn.has("first_outdoor")) spawn.add("first_outdoor", e);
                };
                ValidateHooks.SPAWN_LISTENERS.add(spawnListener);
            });
            step("watch first outdoor spawn", (r, t) -> {
                long dayTime = world.getTimeOfDay() % 24000L;
                ServerPlayerEntity p = r.lab.player();
                if (p != null) Lab.setFood(p, 20, 5.0F);
                if (!spawn.has("first_outdoor") && dayTime < r.pLong("observe_until", 14500)) return AGAIN;
                ValidateHooks.SPAWN_LISTENERS.remove(spawnListener);
                spawnListener = null;
                JsonObject m = Json.obj("first_outdoor", spawn.get("first_outdoor"), "first_any", spawn.get("first_any"),
                        "first_monster_since_server_start", ValidateHooks.firstMonsterSpawn(), "watched_until", dayTime);
                r.sample(Json.obj("part", "first_outdoor_spawn", "from", r.pLong("observe_from", 12000)), m,
                        spawn.has("first_outdoor") ? "ok" : "invalid");
                return 0;
            });
        }
    }

    @Override
    public void cleanup(ExperimentRun run) {
        if (spawnListener != null) ValidateHooks.SPAWN_LISTENERS.remove(spawnListener);
        ServerPlayerEntity p = run.lab.player();
        if (p != null && p.isSleeping()) p.wakeUp(false, true);
        run.lab.restoreAll();
    }

    @Override
    protected void summarize(ExperimentRun run) {
        List<Boolean> checks = new ArrayList<>();
        List<JsonObject> click = Stats.ok(run, p -> "daytime_click".equals(Json.str(p, "part", "")));
        List<JsonObject> resp = Stats.ok(run, p -> "respawn".equals(Json.str(p, "part", "")));
        if (!click.isEmpty()) {
            boolean set = Json.b(Json.o(click.get(0), "measured"), "spawn_at_bed", false);
            Boolean atBed = resp.isEmpty() ? null : Json.b(Json.o(resp.get(0), "measured"), "respawned_at_bed", false);
            boolean value = set && (atBed == null || atBed);
            run.measured("bed.daytime_click_sets_spawn", Json.obj("value", value, "spawn_point_moved_to_bed", set,
                    "respawned_at_bed", atBed, "message_key", set ? "block.minecraft.set_spawn" : null));
            checks.add(value); // facts_core value: true
        }
        List<JsonObject> sleep = Stats.ok(run, p -> "sleep_window".equals(Json.str(p, "part", "")));
        if (!sleep.isEmpty()) {
            long first = Json.l(Json.o(sleep.get(0), "measured"), "first_night_tick", -1);
            run.measured("daycycle.sleep_window_start_tick", first);
            checks.add(first == 12523);
        }
        List<JsonObject> spawnS = Stats.ok(run, p -> "first_outdoor_spawn".equals(Json.str(p, "part", "")));
        if (!spawnS.isEmpty()) {
            JsonObject fo = Json.o(Json.o(spawnS.get(0), "measured"), "first_outdoor");
            if (fo.has("day_time")) {
                run.measured("daycycle.first_outdoor_spawn_tick", Json.obj("day_time", fo.get("day_time"), "type", fo.get("type"),
                        "note", "one night in one world; the fact needs >= 5 worlds (Python aggregates the minimum and spread)"));
            }
        }
        run.verdict = Support.verdict(checks);
    }
}
