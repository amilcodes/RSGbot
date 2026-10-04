package com.rsgagent.practice.scenario;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Vec3d;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.List;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;

/**
 * State of the active scenario run (at most one per server). Its {@link #record} is the
 * {@code rsg-practice/scenario-record@1} document (PROTOCOL.md) published on the "scenario"
 * channel and written under {@code <output>/scenarios/}. Server thread only. Owner: scenario.
 *
 * <p>Procedures may need the world to tick before setup is complete (a golem to load, the dragon
 * to spawn, the player to pass through a portal). They queue such work with {@link #then} /
 * {@link #waitFor}; the runner drains the queue one step per server tick and only then publishes
 * {@code scenario_started} and starts the clock.
 */
public final class ScenarioRun {
    public final String runId;
    public final ScenarioDefinition definition;
    public final int variant;
    public final String kit;
    public final JsonObject params;
    public final MinecraftServer server;
    /** The player at setup time. After a death the server replaces the entity: use {@link #player()}. */
    public final ServerPlayerEntity player;
    public final UUID playerUuid;
    /** Named positions chosen by the procedure (e.g. "spawner", "booth", "stronghold_start"). */
    public final JsonObject anchors = new JsonObject();
    /** Procedure details (structure, generated terrain, entities spawned...), recorded as {@code setup}. */
    public final JsonObject setup = new JsonObject();
    public final JsonObject record = new JsonObject();
    public long startServerTick = -1;
    public long startWallMs;
    public long startIgtTicks = -1;
    /** Absolute overworld time of day at the start (for day_time_reached). */
    public long startTimeOfDay;
    public boolean setupComplete;
    public boolean finished;
    /** Completed with the record when setup is complete; failed when setup fails. */
    public final CompletableFuture<JsonObject> setupFuture = new CompletableFuture<>();
    final List<String> notes = new ArrayList<>();

    // --- deferred setup steps ----------------------------------------------------------------

    /** A setup step run on a later server tick. Return true when done, false to be called again next tick. */
    @FunctionalInterface
    public interface Step {
        boolean run(ScenarioRun run) throws Exception;
    }

    static final class Pending {
        final String what;
        final Step step;
        int delay;
        final int timeoutTicks;
        int waited;

        Pending(String what, int delay, int timeoutTicks, Step step) {
            this.what = what;
            this.delay = delay;
            this.timeoutTicks = timeoutTicks;
            this.step = step;
        }
    }

    final Deque<Pending> pending = new ArrayDeque<>();

    public ScenarioRun(String runId, ScenarioDefinition definition, int variant, String kit, JsonObject params,
                       MinecraftServer server, ServerPlayerEntity player) {
        this.runId = runId;
        this.definition = definition;
        this.variant = variant;
        this.kit = kit;
        this.params = params;
        this.server = server;
        this.player = player;
        this.playerUuid = player.getUuid();
    }

    /** The current entity of the scenario player (it changes on respawn), or null when offline. */
    public ServerPlayerEntity player() {
        return server.getPlayerManager().getPlayer(playerUuid);
    }

    /** Runs {@code step} once, {@code delayTicks} server ticks after the previous step finished. */
    public void then(String what, int delayTicks, Runnable step) {
        pending.add(new Pending(what, Math.max(0, delayTicks), 1, r -> {
            step.run();
            return true;
        }));
    }

    /** Calls {@code step} every tick until it returns true; setup fails after {@code timeoutTicks}. */
    public void waitFor(String what, int timeoutTicks, Step step) {
        pending.add(new Pending(what, 0, Math.max(1, timeoutTicks), step));
    }

    public void note(String text) {
        notes.add(text);
    }

    // --- parameters ----------------------------------------------------------------------------

    public String paramStr(String k, String def) {
        return Json.str(params, k, def);
    }

    public int paramInt(String k, int def) {
        JsonElement e = params.get(k);
        if (e == null || e.isJsonNull()) return def;
        try {
            return e.getAsInt();
        } catch (RuntimeException ex) {
            return (int) Math.round(Double.parseDouble(e.getAsString()));
        }
    }

    public double paramDouble(String k, double def) {
        JsonElement e = params.get(k);
        if (e == null || e.isJsonNull()) return def;
        try {
            return e.getAsDouble();
        } catch (RuntimeException ex) {
            return Double.parseDouble(e.getAsString());
        }
    }

    public boolean paramBool(String k, boolean def) {
        JsonElement e = params.get(k);
        if (e == null || e.isJsonNull()) return def;
        if (e.isJsonPrimitive() && e.getAsJsonPrimitive().isBoolean()) return e.getAsBoolean();
        String s = e.getAsString().toLowerCase(Locale.ROOT);
        return s.equals("true") || s.equals("1") || s.equals("yes") || s.equals("on");
    }

    /** {@code [a, b]} int range parameter (or a single number for both ends). */
    public int[] paramRange(String k, int a, int b) {
        JsonElement e = params.get(k);
        if (e == null || e.isJsonNull()) return new int[] {a, b};
        if (e.isJsonArray() && e.getAsJsonArray().size() >= 2) {
            return new int[] {e.getAsJsonArray().get(0).getAsInt(), e.getAsJsonArray().get(1).getAsInt()};
        }
        int v = e.getAsInt();
        return new int[] {v, v};
    }

    // --- anchors -----------------------------------------------------------------------------

    public void anchor(String name, ServerWorld world, BlockPos pos) {
        anchors.add(name, Json.obj("pos", pos, "dimension", world.getRegistryKey().getValue().toString()));
    }

    public void anchor(String name, ServerWorld world, Vec3d pos, float yaw, float pitch) {
        anchors.add(name, Json.obj("pos", Json.vec(pos), "yaw", (double) yaw, "pitch", (double) pitch,
                "dimension", world.getRegistryKey().getValue().toString()));
    }

    /** Anchor position (block or exact) as a Vec3d at the block centre for block anchors, or null. */
    public Vec3d anchorPos(String name) {
        JsonElement a = anchors.get(name);
        if (a == null || !a.isJsonObject()) return null;
        JsonElement p = a.getAsJsonObject().get("pos");
        if (p == null || !p.isJsonArray() || p.getAsJsonArray().size() < 3) return null;
        boolean ints = p.getAsJsonArray().get(0).getAsJsonPrimitive().toString().indexOf('.') < 0;
        double x = p.getAsJsonArray().get(0).getAsDouble();
        double y = p.getAsJsonArray().get(1).getAsDouble();
        double z = p.getAsJsonArray().get(2).getAsDouble();
        return ints ? new Vec3d(x + 0.5, y + 0.5, z + 0.5) : new Vec3d(x, y, z);
    }

    public String anchorDimension(String name) {
        JsonElement a = anchors.get(name);
        return a != null && a.isJsonObject() ? Json.str(a.getAsJsonObject(), "dimension", null) : null;
    }
}
