package com.rsgagent.practice.command;

import com.google.gson.JsonObject;
import com.mojang.brigadier.CommandDispatcher;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import com.rsgagent.practice.core.ComponentRegistry;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.RsgPracticeMod;
import com.rsgagent.practice.core.SafetyGate;
import net.minecraft.server.command.CommandManager;
import net.minecraft.server.command.ServerCommandSource;
import net.minecraft.text.LiteralText;

/**
 * Registers {@code /rsgp} with the always-available, read-only {@code status} and {@code help}
 * subcommands, then lets each component add its own literal
 * ({@code scenario}, {@code kit}, {@code locate}, {@code oracle}, {@code labels}, {@code tick},
 * {@code validate}). Component subcommands must call {@link CommandUtil#gate} first.
 *
 * <p>Owner: core (this file); the rest of the command package is owned by scenario.
 */
public final class CommandRoot {
    private CommandRoot() {}

    public static void register(CommandDispatcher<ServerCommandSource> dispatcher, PracticeContext ctx) {
        LiteralArgumentBuilder<ServerCommandSource> root = CommandManager.literal("rsgp");
        root.then(CommandManager.literal("status").executes(c -> {
            ServerCommandSource src = c.getSource();
            String gate = SafetyGate.refusal(SafetyGate.Level.MUTATE, src.getMinecraftServer());
            src.sendFeedback(new LiteralText(ModInfo.ANNOUNCE_TAG + " " + ModInfo.version()
                    + " - DEV/TRAINING/VALIDATION ONLY. Never load in a ruleset run."), false);
            src.sendFeedback(new LiteralText("config: " + Json.WIRE.toJson(ctx.config().publicSummary())), false);
            src.sendFeedback(new LiteralText("gate(mutate): " + SafetyGate.explain(gate)), false);
            JsonObject comps = ComponentRegistry.statusAll();
            // Gson 2.8.0 (bundled with 1.16.1) has no JsonObject#keySet.
            for (java.util.Map.Entry<String, com.google.gson.JsonElement> e : comps.entrySet()) {
                src.sendFeedback(new LiteralText(e.getKey() + ": " + Json.WIRE.toJson(e.getValue())), false);
            }
            return 1;
        }));
        root.then(CommandManager.literal("help").executes(c -> {
            c.getSource().sendFeedback(new LiteralText(
                    "/rsgp status | scenario list|start|stop|status|reset | kit list|apply | locate <kind> | "
                            + "oracle status | labels status|once | tick status|freeze|unfreeze|step|rate | "
                            + "validate list|run|status|mark|abort  (see docs/PRACTICE_MOD.md)"), false);
            return 1;
        }));
        RsgPracticeMod.registerComponentCommands(root);
        dispatcher.register(root);
    }
}
