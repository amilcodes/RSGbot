package com.rsgagent.practice.tick;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.mojang.brigadier.arguments.DoubleArgumentType;
import com.mojang.brigadier.arguments.IntegerArgumentType;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import com.mojang.brigadier.context.CommandContext;
import com.rsgagent.practice.command.CommandUtil;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.api.OpException;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.command.CommandManager;
import net.minecraft.server.command.ServerCommandSource;
import net.minecraft.text.LiteralText;

/**
 * {@code /rsgp tick status|freeze|unfreeze|reset|step [n]|rate <tps>}. Every subcommand except
 * {@code status} needs the TICK gate and permission level 2 ({@link CommandUtil#gate}).
 * Commands run on the server thread, which keeps draining its task queue while frozen, so they
 * work in a frozen game (typed in chat). Owner: tick.
 */
final class TickCommands {
    private TickCommands() {}

    static void register(LiteralArgumentBuilder<ServerCommandSource> root, TickController ctl) {
        root.then(CommandManager.literal("tick")
                .then(CommandManager.literal("status").executes(c -> {
                    if (!CommandUtil.gate(c, SafetyGate.Level.READ)) return 0;
                    CommandUtil.ok(c, "tick: " + Json.WIRE.toJson(ctl.status()));
                    return 1;
                }))
                .then(CommandManager.literal("freeze").executes(c -> run(c, () -> {
                    JsonObject s = ctl.freeze(server(c), "command");
                    return "frozen at server tick " + s.get("server_tick");
                })))
                .then(CommandManager.literal("unfreeze").executes(c -> run(c, () -> {
                    JsonObject s = ctl.unfreeze(server(c), "command");
                    return "unfrozen at " + s.get("tps") + " TPS";
                })))
                .then(CommandManager.literal("reset").executes(c -> run(c, () -> {
                    ctl.reset("command");
                    return "tick control reset to vanilla (unfrozen, 20 TPS)";
                })))
                .then(CommandManager.literal("step")
                        .executes(c -> step(c, ctl, 1))
                        .then(CommandManager.argument("n", IntegerArgumentType.integer(1))
                                .executes(c -> step(c, ctl, IntegerArgumentType.getInteger(c, "n")))))
                .then(CommandManager.literal("rate")
                        .then(CommandManager.argument("tps", DoubleArgumentType.doubleArg(0.01, 10_000.0))
                                .executes(c -> run(c, () -> {
                                    JsonObject s = ctl.setRate(server(c), DoubleArgumentType.getDouble(c, "tps"));
                                    return "tick rate " + s.get("tps") + " TPS (effective " + s.get("effective_tps") + ")";
                                })))));
    }

    private interface Action {
        String run() throws OpException;
    }

    private static MinecraftServer server(CommandContext<ServerCommandSource> c) {
        return c.getSource().getMinecraftServer();
    }

    private static int run(CommandContext<ServerCommandSource> c, Action a) {
        if (!CommandUtil.gate(c, SafetyGate.Level.TICK)) return 0;
        try {
            CommandUtil.ok(c, "[rsg-practice] " + a.run());
            return 1;
        } catch (OpException e) {
            c.getSource().sendError(new LiteralText("[rsg-practice] " + e.code + ": " + e.getMessage()));
            return 0;
        }
    }

    /** Queues n lockstep ticks without blocking the server thread; reports when they ran. */
    private static int step(CommandContext<ServerCommandSource> c, TickController ctl, int n) {
        return run(c, () -> {
            ServerCommandSource src = c.getSource();
            MinecraftServer server = server(c);
            ctl.step(server, n, true, false, null, null, "command", 0L, (JsonObject res) ->
                    server.execute(() -> src.sendFeedback(new LiteralText("[rsg-practice] stepped " + get(res, "stepped")
                            + " ticks, now server tick " + get(res, "server_tick")
                            + (isTrue(res, "lockstep") ? "" : " (server-only)")), false)));
            return "queued " + n + " tick(s)";
        });
    }

    private static String get(JsonObject o, String k) {
        JsonElement e = o.get(k);
        return e == null ? "null" : e.toString();
    }

    private static boolean isTrue(JsonObject o, String k) {
        JsonElement e = o.get(k);
        return e != null && e.isJsonPrimitive() && e.getAsBoolean();
    }
}
