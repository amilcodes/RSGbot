package com.rsgagent.practice.tick;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.PracticeComponent;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.api.OpContext;
import com.rsgagent.practice.core.api.OpException;
import com.rsgagent.practice.core.api.OpRegistry;
import com.rsgagent.practice.core.api.OpSpec;
import com.rsgagent.practice.core.api.OpThread;
import com.rsgagent.practice.tick.client.ClientTickGate;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.command.ServerCommandSource;

import java.util.concurrent.CompletableFuture;

import static com.rsgagent.practice.core.SafetyGate.Level.READ;
import static com.rsgagent.practice.core.SafetyGate.Level.TICK;

/**
 * Tick control for TRAINING only (Channel.SYNC_STEPPING in rsg.core.ruleset): freeze, step N,
 * tick rate, and the synchronous step-and-wait / step-and-observe API. Owner: tick.
 *
 * <p>Ops (PROTOCOL.md section 11): {@code tick.status} (READ, IO), {@code tick.freeze},
 * {@code tick.unfreeze}, {@code tick.rate} (TICK, server thread), {@code tick.step},
 * {@code tick.step_observe} (TICK, async). Commands: {@code /rsgp tick ...} (see
 * {@link TickCommands}).
 */
public final class TickComponent implements PracticeComponent {
    public static final String ID = "tick";
    /** Oracle-side ceiling for the async step ops; each request also has its own timeout_ms. */
    static final long STEP_OP_TIMEOUT_MS = TickController.MAX_TIMEOUT_MS + 5_000L;
    private static final TickController CONTROLLER = new TickController();

    /** Read by the tick mixins and (read-only, status()) by the oracle's state.snapshot. */
    public static TickController controller() {
        return CONTROLLER;
    }

    @Override
    public String id() {
        return ID;
    }

    @Override
    public void init(PracticeContext ctx) {
        CONTROLLER.configure(ctx);
        OpRegistry.register(OpSpec.sync(ID, "tick.status", READ, OpThread.IO, "frozen, tps, pending steps",
                (c, a) -> CONTROLLER.status()));
        OpRegistry.register(OpSpec.sync(ID, "tick.freeze", TICK, OpThread.SERVER, "freeze server and client ticks",
                (c, a) -> CONTROLLER.freeze(c.server(), "oracle")));
        OpRegistry.register(OpSpec.sync(ID, "tick.unfreeze", TICK, OpThread.SERVER, "resume normal ticking at the current rate",
                (c, a) -> CONTROLLER.unfreeze(c.server(), "oracle")));
        OpRegistry.register(OpSpec.sync(ID, "tick.rate", TICK, OpThread.SERVER, "set ticks per second {tps} (20 = vanilla)",
                (c, a) -> {
                    if (a == null || !a.has("tps") || a.get("tps").isJsonNull()) throw OpException.badRequest("args.tps is required");
                    double tps;
                    try {
                        tps = a.get("tps").getAsDouble();
                    } catch (RuntimeException e) {
                        throw OpException.badRequest("args.tps must be a number");
                    }
                    return CONTROLLER.setRate(c.server(), tps);
                }));
        OpRegistry.register(OpSpec.async(ID, "tick.step", TICK, STEP_OP_TIMEOUT_MS,
                "step n lockstep ticks while frozen; wait=true returns after the n-th server tick",
                (c, a) -> step(c, a, false)));
        OpRegistry.register(OpSpec.async(ID, "tick.step_observe", TICK, STEP_OP_TIMEOUT_MS,
                "step n ticks, then return state.snapshot taken while still frozen",
                (c, a) -> step(c, a, true)));
    }

    /** Shared handler of tick.step and tick.step_observe (oracle IO thread). */
    private static CompletableFuture<JsonElement> step(OpContext c, JsonObject a, boolean observe) throws OpException {
        int n;
        boolean wait;
        boolean lockstep;
        boolean awaitFrame;
        long timeoutMs;
        JsonObject observeArgs = null;
        try {
            n = Json.i(a, "n", 1);
            wait = observe || Json.b(a, "wait", true);
            lockstep = Json.b(a, "lockstep", true);
            awaitFrame = Json.b(a, "await_frame", false);
            timeoutMs = Json.l(a, "timeout_ms", TickController.DEFAULT_TIMEOUT_MS);
            if (observe) {
                if (a != null && a.has("observe") && !a.get("observe").isJsonNull() && !a.get("observe").isJsonObject()) {
                    throw OpException.badRequest("args.observe must be an object (state.snapshot args)");
                }
                observeArgs = Json.o(a, "observe");
            }
        } catch (OpException e) {
            throw e;
        } catch (RuntimeException e) {
            throw OpException.badRequest("bad tick step args: " + e.getMessage());
        }
        if (timeoutMs < TickController.MIN_TIMEOUT_MS || timeoutMs > TickController.MAX_TIMEOUT_MS) {
            throw OpException.badRequest("timeout_ms must be in [" + TickController.MIN_TIMEOUT_MS + ", " + TickController.MAX_TIMEOUT_MS + "]");
        }
        MinecraftServer server = c.server();
        CompletableFuture<JsonElement> f = CONTROLLER.step(server, n, lockstep, awaitFrame, observeArgs, c, "oracle",
                wait ? timeoutMs : 0L, null);
        if (wait) return f;
        CompletableFuture<JsonElement> queued = new CompletableFuture<>();
        JsonObject st = CONTROLLER.status();
        queued.complete(Json.obj("queued", n, "pending_steps", st.get("pending_steps"), "server_tick", st.get("server_tick")));
        return queued;
    }

    @Override
    public void initClient(PracticeContext ctx) {
        // Client hooks exist only when tick control can ever be used in this game session
        // (both flags are read from the config file at startup and cannot change in game).
        if (ctx.config().devMode && ctx.config().tick.enabled) {
            ClientTickGate.init(CONTROLLER);
        }
    }

    @Override
    public void registerCommands(LiteralArgumentBuilder<ServerCommandSource> root, PracticeContext ctx) {
        TickCommands.register(root, CONTROLLER);
    }

    @Override
    public void onServerStarted(MinecraftServer server) {
        CONTROLLER.reset("world_loaded");
    }

    @Override
    public void onServerStopping(MinecraftServer server) {
        CONTROLLER.reset("world_unloaded");
    }

    @Override
    public JsonObject status() {
        JsonObject s = CONTROLLER.status();
        s.add("gate_detail", Json.of(SafetyGate.explain(s.get("gate").isJsonNull() ? null : s.get("gate").getAsString())));
        return s;
    }
}
