package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.ItemEntity;
import net.minecraft.item.ItemStack;
import net.minecraft.item.Items;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.Vec3d;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ConcurrentLinkedQueue;

/**
 * V20 {@code pause_freeze} (semi-automatic, operator: the agent): measures whether the world is
 * frozen while the game is paused with Esc (menu) or F3+Esc (no menu). A sampler thread reads,
 * every {@code interval_ms} of wall time, on the server thread (whose task queue keeps running
 * while the integrated server skips ticks): the server tick counter, the world time and the
 * positions of moving entities (a few chickens and a repeatedly tossed item near the
 * player, with {@code spawn_movers}). A pause is a stretch where the tick counter stands still
 * for at least {@code min_pause_ms}; each pause is a sample (duration, world time advanced, max
 * entity displacement, operator marks inside it such as {@code pause_esc} / {@code pause_f3esc}).
 * Frame differences are computed by Python. Ends after {@code pauses} pauses or {@code done}.
 * Owner: validate.
 */
public final class PauseFreezeExperiment extends ObserverExperiment {
    private static final class Reading {
        long wallMs;
        int serverTick;
        long worldTime;
        List<Vec3d> movers = new ArrayList<>();
    }

    private final ConcurrentLinkedQueue<Reading> readings = new ConcurrentLinkedQueue<>();
    private final List<Entity> movers = new ArrayList<>();
    private volatile boolean sampling;
    private Thread sampler;
    private Reading pauseStart;
    private Reading prev;
    private double pauseMaxMove;
    private long pauseTimeAdvance;
    private ServerWorld world;
    private Vec3d sandSpot;

    @Override
    protected int targetSamples(ExperimentRun run) {
        return run.pInt("pauses", Math.max(1, run.definition.sampleSize));
    }

    @Override
    protected void setup(ExperimentRun run) {
        ServerPlayerEntity p = run.lab.requirePlayer();
        world = p.getServerWorld();
        if (run.pBool("spawn_movers", true)) {
            Vec3d base = p.getPos().add(p.getRotationVector().multiply(4.0));
            for (int i = 0; i < run.pInt("chickens", 3); i++) {
                movers.add(run.lab.spawn(world, EntityType.CHICKEN, base.add(i - 1, 0, 0), 0.0F, null));
            }
            sandSpot = base.add(0, 1.5, 2);
        }
        long interval = Math.max(10, run.pLong("interval_ms", 50));
        sampling = true;
        sampler = new Thread(() -> {
            while (sampling) {
                try {
                    run.server.submit(() -> read(run)).get();
                    Thread.sleep(interval);
                } catch (InterruptedException e) {
                    return;
                } catch (Throwable t) {
                    if (sampling) ModInfo.LOG.debug("[rsg-practice] pause sampler: {}", t.toString());
                }
            }
        }, "rsgp-validate-pause-sampler");
        sampler.setDaemon(true);
        sampler.start();
    }

    private Reading read(ExperimentRun run) {
        Reading r = new Reading();
        r.wallMs = System.currentTimeMillis();
        r.serverTick = run.server.getTicks();
        r.worldTime = run.server.getOverworld().getTime();
        for (Entity e : movers) r.movers.add(e.getPos());
        readings.add(r);
        return r;
    }

    @Override
    protected void everyTick(ExperimentRun run) {
        if (sandSpot != null && run.ticks % 40 == 1) {
            // a tossed item: always moving for ~2 s, never changes the world, never picked up
            for (Entity e : movers) if (e instanceof ItemEntity) e.remove();
            movers.removeIf(e -> e instanceof ItemEntity);
            ItemEntity it = new ItemEntity(world, sandSpot.x, sandSpot.y, sandSpot.z, new ItemStack(Items.SNOWBALL));
            it.setPickupDelayInfinite();
            it.setVelocity(0.05, 0.6, 0.0);
            world.spawnEntity(it);
            run.lab.track(it);
            movers.add(it);
        }
        drain(run);
    }

    /** Folds readings into pause intervals (runs on the server thread). */
    private void drain(ExperimentRun run) {
        long minPause = run.pLong("min_pause_ms", 150);
        Reading r;
        while ((r = readings.poll()) != null) {
            if (prev != null && r.serverTick == prev.serverTick) {
                if (pauseStart == null) {
                    pauseStart = prev;
                    pauseMaxMove = 0;
                    pauseTimeAdvance = 0;
                }
                for (int i = 0; i < Math.min(r.movers.size(), pauseStart.movers.size()); i++) {
                    pauseMaxMove = Math.max(pauseMaxMove, Math.sqrt(r.movers.get(i).squaredDistanceTo(pauseStart.movers.get(i))));
                }
                pauseTimeAdvance = r.worldTime - pauseStart.worldTime;
            } else if (pauseStart != null && prev != null) {
                long dur = prev.wallMs - pauseStart.wallMs;
                if (dur >= minPause) {
                    JsonArray marks = new JsonArray();
                    for (JsonElement m : run.marks) {
                        long w = Json.l(m.getAsJsonObject(), "wall_ms", 0);
                        if (w >= pauseStart.wallMs - 2000 && w <= r.wallMs) marks.add(m);
                    }
                    run.sample(Json.obj("pause", run.samples.size()), Json.obj(
                            "start_wall_ms", pauseStart.wallMs, "end_wall_ms", r.wallMs, "duration_ms", r.wallMs - pauseStart.wallMs,
                            "server_tick", pauseStart.serverTick, "ticks_during", 0,
                            "world_time_advanced", pauseTimeAdvance, "max_mover_displacement", Stats.round(pauseMaxMove),
                            "frozen", pauseTimeAdvance == 0 && pauseMaxMove < 1e-6, "marks", marks), "ok");
                }
                pauseStart = null;
            }
            prev = r;
        }
    }

    @Override
    protected void observe(ExperimentRun run) {
        // readings are folded every tick
    }

    @Override
    public void cleanup(ExperimentRun run) {
        sampling = false;
        if (sampler != null) sampler.interrupt();
        super.cleanup(run);
    }

    @Override
    protected void summarize(ExperimentRun run) {
        sampling = false;
        drain(run);
        int n = 0, frozen = 0, f3 = 0, esc = 0;
        for (JsonObject s : Stats.ok(run, null)) {
            JsonObject m = Json.o(s, "measured");
            n++;
            if (Json.b(m, "frozen", false)) frozen++;
            String marks = String.valueOf(m.get("marks"));
            if (marks.contains("f3")) f3++;
            else if (marks.contains("esc")) esc++;
        }
        run.summary.addProperty("pauses", n);
        run.summary.addProperty("frozen_pauses", frozen);
        run.summary.addProperty("pauses_marked_f3esc", f3);
        run.summary.addProperty("pauses_marked_esc", esc);
        if (n == 0) return;
        run.measured("game.menu_freezes_world", frozen == n);
        run.measured("validation.pause_frame_f3esc", Json.obj("world_frozen_in_marked_f3esc_pauses", f3 > 0 && frozen == n,
                "pauses_marked_f3esc", f3, "note", "the menu-free frame half of the fact is decided by Python from the captured frames"));
        List<Boolean> checks = new ArrayList<>();
        checks.add(frozen == n); // facts_core: game.menu_freezes_world = true
        run.verdict = Support.verdict(checks);
    }
}
