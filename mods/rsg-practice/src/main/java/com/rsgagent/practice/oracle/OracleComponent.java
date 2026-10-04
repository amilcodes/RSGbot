package com.rsgagent.practice.oracle;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import com.rsgagent.practice.command.CommandUtil;
import com.rsgagent.practice.core.ComponentRegistry;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeComponent;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.api.OpRegistry;
import com.rsgagent.practice.core.api.OpSpec;
import com.rsgagent.practice.core.api.OpThread;
import com.rsgagent.practice.core.api.Streams;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.command.CommandManager;
import net.minecraft.server.command.ServerCommandSource;

import static com.rsgagent.practice.core.SafetyGate.Level.MUTATE;
import static com.rsgagent.practice.core.SafetyGate.Level.READ;

/**
 * Ground-truth oracle: localhost NDJSON server (PROTOCOL.md), state queries and the gameplay
 * event producers (mixin.oracle.*).
 *
 * <p>Owner: oracle. Public API for other components: {@link StateQueries} (state JSON builders),
 * {@link EventHooks} (called by the oracle mixins). The transport is installed into
 * {@link Streams} when the server starts.
 */
public final class OracleComponent implements PracticeComponent {
    public static final String ID = "oracle";
    private OracleServer server;
    private PracticeContext ctx;

    @Override
    public String id() {
        return ID;
    }

    @Override
    public void init(PracticeContext ctx) {
        this.ctx = ctx;
        // --- ops implemented by the oracle itself (session ops hello/subscribe/unsubscribe/
        //     clock.sync/bye are handled inside OracleSession, not in the registry) ---
        OpRegistry.register(OpSpec.sync(ID, "ping", READ, OpThread.IO, "liveness; echoes args",
                (c, a) -> Json.obj("pong", true, "echo", a, "wall_ms", System.currentTimeMillis())));
        OpRegistry.register(OpSpec.sync(ID, "status", READ, OpThread.IO, "mod, config and component status",
                (c, a) -> statusPayload(c.server())));
        OpRegistry.register(OpSpec.sync(ID, "ops.list", READ, OpThread.IO, "all registered ops", (c, a) -> {
            JsonArray arr = new JsonArray();
            for (OpSpec s : OpRegistry.all()) {
                arr.add(Json.obj("op", s.name, "level", s.level, "thread", s.thread, "owner", s.owner,
                        "async", s.async != null, "summary", s.summary));
            }
            return arr;
        }));
        // --- state queries (PROTOCOL.md section 6) ---
        OracleOps ops = new OracleOps(ctx);
        OpRegistry.register(OpSpec.sync(ID, "state.player", READ, OpThread.SERVER,
                "player state (pos, F3 yaw/pitch, dim, health, food, armor, effects, inventory, spawn)", ops::statePlayer));
        OpRegistry.register(OpSpec.sync(ID, "state.world", READ, OpThread.SERVER,
                "time, day time, IGT ticks, difficulty, weather, seed, cheats", ops::stateWorld));
        OpRegistry.register(OpSpec.sync(ID, "state.blocks", READ, OpThread.SERVER,
                "blocks in a box / radius filtered by id or category (loaded chunks only)", ops::stateBlocks));
        OpRegistry.register(OpSpec.sync(ID, "state.entities", READ, OpThread.SERVER,
                "entities with type, pos, health, AABB (nearest first)", ops::stateEntities));
        OpRegistry.register(OpSpec.sync(ID, "state.structures", READ, OpThread.SERVER,
                "located structures via scenario.StructureLocator (bastion type, fortress, stronghold, ...)", ops::stateStructures));
        OpRegistry.register(OpSpec.sync(ID, "state.eye_target", READ, OpThread.SERVER,
                "1.16.1 eye of ender target for a position (vanilla locateStructure)", ops::stateEyeTarget));
        OpRegistry.register(OpSpec.sync(ID, "state.dragon", READ, OpThread.SERVER,
                "dragon phase, health, head pos, crystals, fight state", ops::stateDragon));
        OpRegistry.register(OpSpec.sync(ID, "state.snapshot", READ, OpThread.SERVER,
                "player+world+entities(+dragon,+tick,+eye_target) in one server-thread read", ops::stateSnapshot));
        OpRegistry.register(OpSpec.sync(ID, "world.command", MUTATE, OpThread.SERVER,
                "run a vanilla command at permission 2 (recorded in the world marker)", ops::worldCommand));

        // --- event producers: mixins call EventHooks; the dragon phase is polled per server tick ---
        EventHooks.init(ctx.config());
        ServerTickEvents.END_SERVER_TICK.register(s -> {
            if (SafetyGate.devMode()) EventHooks.pollDragon(s);
        });

        if (SafetyGate.devMode() && ctx.config().oracle.enabled && SafetyGate.refusal(READ, null) == null) {
            server = new OracleServer(ctx.config());
            Streams.setTransport(server);
            server.start();
        } else {
            ModInfo.LOG.info("[rsg-practice] oracle off (dev_mode={}, oracle.enabled={})",
                    ctx.config().devMode, ctx.config().oracle.enabled);
        }
    }

    @Override
    public void registerCommands(LiteralArgumentBuilder<ServerCommandSource> root, PracticeContext ctx) {
        root.then(CommandManager.literal("oracle")
                .then(CommandManager.literal("status").executes(c -> {
                    if (!CommandUtil.gate(c, READ)) return 0;
                    CommandUtil.ok(c, "oracle: " + Json.WIRE.toJson(status()));
                    return 1;
                }))
                .then(CommandManager.literal("sessions").executes(c -> {
                    if (!CommandUtil.gate(c, READ)) return 0;
                    CommandUtil.ok(c, "oracle sessions: " + (server == null ? "{}" : Json.WIRE.toJson(server.sessionsJson())));
                    return 1;
                }))
                .then(CommandManager.literal("eye").executes(c -> {
                    if (!CommandUtil.gate(c, READ)) return 0;
                    net.minecraft.server.network.ServerPlayerEntity p = c.getSource().getPlayer();
                    CommandUtil.ok(c, "eye target: " + Json.WIRE.toJson(StateQueries.eyeTarget(p.getServerWorld(), p.getPos())));
                    return 1;
                })));
    }

    @Override
    public void onServerStopping(MinecraftServer s) {
        // sessions stay connected across worlds; ops answer no_world meanwhile
        EventHooks.reset();
    }

    @Override
    public JsonObject status() {
        return Json.obj(
                "state", server == null ? "off" : (server.isListening() ? "listening" : "stopped"),
                "port", ctx == null ? null : ctx.config().oracle.port,
                "clients", server == null ? 0 : server.clientCount(),
                "error", server == null ? null : server.lastError(),
                "events_active", EventHooks.active());
    }

    private JsonObject statusPayload(MinecraftServer s) {
        return Json.obj(
                "mod_version", ModInfo.version(),
                "protocol", ModInfo.PROTOCOL_VERSION,
                "minecraft_version", ModInfo.GAME_VERSION,
                "config", ctx.config().publicSummary(),
                "world_loaded", s != null,
                "gate", Json.obj(
                        "read", SafetyGate.refusal(SafetyGate.Level.READ, s),
                        "mutate", SafetyGate.refusal(SafetyGate.Level.MUTATE, s),
                        "tick", SafetyGate.refusal(SafetyGate.Level.TICK, s)),
                "components", ComponentRegistry.statusAll());
    }
}
