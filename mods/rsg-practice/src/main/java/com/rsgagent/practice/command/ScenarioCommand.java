package com.rsgagent.practice.command;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.mojang.brigadier.arguments.StringArgumentType;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import com.mojang.brigadier.context.CommandContext;
import com.mojang.brigadier.suggestion.SuggestionProvider;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.scenario.KitPreset;
import com.rsgagent.practice.scenario.ScenarioComponent;
import com.rsgagent.practice.scenario.ScenarioDefinition;
import com.rsgagent.practice.scenario.ScenarioException;
import com.rsgagent.practice.scenario.ScenarioRun;
import com.rsgagent.practice.scenario.ScenarioRunner;
import com.rsgagent.practice.scenario.StructureLocator;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.command.CommandManager;
import net.minecraft.server.command.CommandSource;
import net.minecraft.server.command.ServerCommandSource;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.world.Difficulty;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * The scenario component's {@code /rsgp} subcommands. Owner: scenario.
 *
 * <pre>
 * /rsgp list                                   scenarios and kits
 * /rsgp scenario list
 * /rsgp scenario start &lt;id&gt; [--variant n | --seed-variant n] [--kit preset] [--param k=v ...]
 * /rsgp scenario &lt;id&gt; [flags]                 shorthand for start
 * /rsgp scenario status | stop | reset
 * /rsgp kit list | apply &lt;preset&gt; [--keep]
 * /rsgp locate &lt;kind&gt; [--type bridge|housing|stables|treasure] [--max n] [--radius chunks] [--dim id]
 * /rsgp player reset [--clear] [--kit preset]  health, food, saturation, fire, effects, velocity
 * /rsgp difficulty &lt;peaceful|easy|normal|hard&gt;
 * /rsgp time &lt;ticks|day|noon|dusk|night|midnight&gt;   time of day, keeping the day count
 * </pre>
 * Everything except the list/status commands needs the MUTATE gate (dev_mode, cheats world) and
 * permission level 2; every gameplay change is recorded in the world marker.
 */
public final class ScenarioCommand {
    private ScenarioCommand() {}

    public static void register(LiteralArgumentBuilder<ServerCommandSource> root, ScenarioComponent comp) {
        SuggestionProvider<ServerCommandSource> scenarioIds = (c, b) -> {
            List<String> ids = new ArrayList<>();
            for (ScenarioDefinition d : comp.registry().scenarios()) ids.add(d.id);
            return CommandSource.suggestMatching(ids, b);
        };
        SuggestionProvider<ServerCommandSource> kitIds = (c, b) -> {
            List<String> ids = new ArrayList<>();
            for (KitPreset k : comp.registry().kits()) ids.add(k.id);
            return CommandSource.suggestMatching(ids, b);
        };
        SuggestionProvider<ServerCommandSource> kinds = (c, b) -> CommandSource.suggestMatching(StructureLocator.kinds(), b);

        root.then(CommandManager.literal("list").executes(c -> {
            if (!CommandUtil.gate(c, SafetyGate.Level.READ)) return 0;
            listScenarios(c, comp);
            listKits(c, comp);
            return 1;
        }));

        root.then(CommandManager.literal("scenario")
                .then(CommandManager.literal("list").executes(c -> {
                    if (!CommandUtil.gate(c, SafetyGate.Level.READ)) return 0;
                    return listScenarios(c, comp);
                }))
                .then(CommandManager.literal("start")
                        .then(CommandManager.argument("id", StringArgumentType.string()).suggests(scenarioIds)
                                .executes(c -> start(c, comp, null))
                                .then(CommandManager.argument("flags", StringArgumentType.greedyString())
                                        .executes(c -> start(c, comp, StringArgumentType.getString(c, "flags"))))))
                .then(CommandManager.literal("stop").executes(c -> {
                    if (!CommandUtil.gate(c, SafetyGate.Level.MUTATE)) return 0;
                    ScenarioRun r = comp.runner().active();
                    if (r == null) return CommandUtil.error(c, "no active scenario");
                    comp.runner().stop("stopped by command");
                    CommandUtil.ok(c, "[rsg-practice] scenario " + r.definition.id + " stopped (aborted)");
                    return 1;
                }))
                .then(CommandManager.literal("reset").executes(c -> {
                    if (!CommandUtil.gate(c, SafetyGate.Level.MUTATE)) return 0;
                    try {
                        ScenarioRun r = comp.runner().reset(c.getSource().getMinecraftServer());
                        report(c, r);
                        return 1;
                    } catch (ScenarioException e) {
                        return CommandUtil.error(c, e.getMessage());
                    }
                }))
                .then(CommandManager.literal("status").executes(c -> {
                    if (!CommandUtil.gate(c, SafetyGate.Level.READ)) return 0;
                    return status(c, comp);
                }))
                .then(CommandManager.argument("id", StringArgumentType.string()).suggests(scenarioIds)
                        .executes(c -> start(c, comp, null))
                        .then(CommandManager.argument("flags", StringArgumentType.greedyString())
                                .executes(c -> start(c, comp, StringArgumentType.getString(c, "flags"))))));

        root.then(CommandManager.literal("kit")
                .then(CommandManager.literal("list").executes(c -> {
                    if (!CommandUtil.gate(c, SafetyGate.Level.READ)) return 0;
                    return listKits(c, comp);
                }))
                .then(CommandManager.literal("apply").then(CommandManager.argument("preset", StringArgumentType.string()).suggests(kitIds)
                        .executes(c -> applyKit(c, comp, null))
                        .then(CommandManager.argument("flags", StringArgumentType.greedyString())
                                .executes(c -> applyKit(c, comp, StringArgumentType.getString(c, "flags")))))));

        root.then(CommandManager.literal("locate")
                .then(CommandManager.argument("kind", StringArgumentType.string()).suggests(kinds)
                        .executes(c -> locate(c, null))
                        .then(CommandManager.argument("flags", StringArgumentType.greedyString())
                                .executes(c -> locate(c, StringArgumentType.getString(c, "flags"))))));

        root.then(CommandManager.literal("player")
                .then(CommandManager.literal("reset")
                        .executes(c -> resetPlayer(c, comp, null))
                        .then(CommandManager.argument("flags", StringArgumentType.greedyString())
                                .executes(c -> resetPlayer(c, comp, StringArgumentType.getString(c, "flags"))))));

        root.then(CommandManager.literal("difficulty")
                .then(CommandManager.argument("level", StringArgumentType.word())
                        .suggests((c, b) -> CommandSource.suggestMatching(new String[] {"peaceful", "easy", "normal", "hard"}, b))
                        .executes(c -> {
                            if (!CommandUtil.gate(c, SafetyGate.Level.MUTATE)) return 0;
                            Difficulty d = Difficulty.byName(StringArgumentType.getString(c, "level").toLowerCase(Locale.ROOT));
                            if (d == null) return CommandUtil.error(c, "difficulty must be peaceful, easy, normal or hard");
                            MinecraftServer s = c.getSource().getMinecraftServer();
                            s.setDifficultyLocked(false);
                            s.setDifficulty(d, true);
                            comp.context().noteFeatureUsed(s, "command", "difficulty " + d.getName());
                            CommandUtil.ok(c, "[rsg-practice] difficulty set to " + d.getName()
                                    + (d == Difficulty.EASY ? "" : " (the scenario catalogue and the ruleset use Easy)"));
                            return 1;
                        })));

        root.then(CommandManager.literal("time")
                .then(CommandManager.argument("value", StringArgumentType.word())
                        .suggests((c, b) -> CommandSource.suggestMatching(new String[] {"day", "noon", "dusk", "night", "midnight", "0", "12000"}, b))
                        .executes(c -> {
                            if (!CommandUtil.gate(c, SafetyGate.Level.MUTATE)) return 0;
                            String v = StringArgumentType.getString(c, "value").toLowerCase(Locale.ROOT);
                            long t;
                            switch (v) {
                                case "day": t = 1000; break;
                                case "noon": t = 6000; break;
                                case "dusk": t = 12000; break;
                                case "night": t = 13000; break;
                                case "midnight": t = 18000; break;
                                default:
                                    try {
                                        t = Long.parseLong(v);
                                    } catch (NumberFormatException e) {
                                        return CommandUtil.error(c, "time must be ticks (0-23999) or day|noon|dusk|night|midnight");
                                    }
                            }
                            MinecraftServer s = c.getSource().getMinecraftServer();
                            ScenarioRunner.setTimeOfDay(s, t);
                            comp.context().noteFeatureUsed(s, "command", "time " + t);
                            CommandUtil.ok(c, "[rsg-practice] time of day set to " + Math.floorMod(t, 24000L) + " (day count kept)");
                            return 1;
                        })));
    }

    // --- handlers -------------------------------------------------------------------------------

    private static int listScenarios(CommandContext<ServerCommandSource> c, ScenarioComponent comp) {
        for (ScenarioDefinition d : comp.registry().scenarios()) {
            CommandUtil.ok(c, d.id + "  [" + d.phase + "]  " + (d.title == null ? "" : d.title)
                    + "  (variants " + d.variants + ", kit " + d.kit + (d.setPiece ? ", set piece" : "") + ")");
        }
        return comp.registry().scenarios().size();
    }

    private static int listKits(CommandContext<ServerCommandSource> c, ScenarioComponent comp) {
        for (KitPreset k : comp.registry().kits()) CommandUtil.ok(c, "kit " + k.id + "  " + (k.description == null ? "" : k.description));
        return comp.registry().kits().size();
    }

    private static int start(CommandContext<ServerCommandSource> c, ScenarioComponent comp, String flagText) {
        if (!CommandUtil.gate(c, SafetyGate.Level.MUTATE)) return 0;
        String id = StringArgumentType.getString(c, "id");
        ScenarioDefinition def = comp.registry().scenario(id);
        if (def == null) return CommandUtil.error(c, "unknown scenario '" + id + "' (try /rsgp scenario list)");
        CommandUtil.Flags f;
        Integer variant;
        try {
            f = CommandUtil.parseFlags(flagText);
            variant = f.intOrNull("variant", "seed-variant", "v");
        } catch (IllegalArgumentException e) {
            return CommandUtil.error(c, e.getMessage());
        }
        ServerPlayerEntity p = player(c);
        if (p == null) return CommandUtil.error(c, "run this as a player (or from a player's command block context)");
        try {
            ScenarioRun r = comp.runner().start(c.getSource().getMinecraftServer(), p, def, variant == null ? 0 : variant,
                    f.get("kit"), f.params.entrySet().isEmpty() ? null : f.params);
            report(c, r);
            return 1;
        } catch (ScenarioException e) {
            return CommandUtil.error(c, "scenario " + id + ": " + e.getMessage());
        }
    }

    private static void report(CommandContext<ServerCommandSource> c, ScenarioRun r) {
        ServerCommandSource src = c.getSource();
        if (r.setupComplete) {
            CommandUtil.ok(c, "[rsg-practice] scenario " + r.definition.id + " v" + r.variant + " started (run " + r.runId + ")");
            return;
        }
        CommandUtil.ok(c, "[rsg-practice] setting up " + r.definition.id + " v" + r.variant + " ...");
        r.setupFuture.whenComplete((rec, t) -> {
            if (t == null) {
                src.sendFeedback(new net.minecraft.text.LiteralText("[rsg-practice] scenario " + r.definition.id + " v" + r.variant
                        + " started (run " + r.runId + ")"), false);
            } else {
                src.sendError(new net.minecraft.text.LiteralText("[rsg-practice] scenario " + r.definition.id + " setup failed: " + t.getMessage()));
            }
        });
    }

    private static int status(CommandContext<ServerCommandSource> c, ScenarioComponent comp) {
        JsonObject s = comp.runner().statusJson();
        if (s == null) {
            CommandUtil.ok(c, "[rsg-practice] no scenario has run in this session");
            return 0;
        }
        ScenarioRun r = comp.runner().last();
        long elapsed = r != null && r.startServerTick >= 0 ? (c.getSource().getMinecraftServer().getTicks() - r.startServerTick) / 20 : 0;
        CommandUtil.ok(c, "[rsg-practice] " + Json.str(s, "scenario", "?") + " v" + Json.i(s, "variant", 0) + " run " + Json.str(s, "run_id", "?")
                + "  outcome: " + Json.str(s, "outcome", r != null && r.setupComplete ? "running" : "setting up")
                + (Json.str(s, "outcome", null) == null ? "  elapsed " + elapsed + " s" : ""));
        for (String key : new String[] {"success", "fail"}) {
            JsonElement arr = s.get(key);
            if (arr == null || !arr.isJsonArray()) continue;
            for (JsonElement e : (JsonArray) arr) {
                JsonObject o = e.getAsJsonObject();
                CommandUtil.ok(c, "  " + key + " " + Json.str(o, "kind", "?") + " met=" + Json.b(o, "met", false));
            }
        }
        if (r != null && !r.anchors.entrySet().isEmpty()) CommandUtil.ok(c, "  anchors: " + Json.WIRE.toJson(r.anchors));
        return 1;
    }

    private static int applyKit(CommandContext<ServerCommandSource> c, ScenarioComponent comp, String flagText) {
        if (!CommandUtil.gate(c, SafetyGate.Level.MUTATE)) return 0;
        String id = StringArgumentType.getString(c, "preset");
        KitPreset k = comp.registry().kit(id);
        if (k == null) return CommandUtil.error(c, "unknown kit '" + id + "' (try /rsgp kit list)");
        ServerPlayerEntity p = player(c);
        if (p == null) return CommandUtil.error(c, "run this as a player");
        boolean keep = CommandUtil.parseFlags(flagText).has("keep");
        comp.context().noteFeatureUsed(c.getSource().getMinecraftServer(), "kit", k.id); // before a possibly partial apply
        try {
            comp.runner().applyKit(p, k, !keep);
        } catch (ScenarioException e) {
            return CommandUtil.error(c, e.getMessage());
        }
        CommandUtil.ok(c, "[rsg-practice] kit " + k.id + " applied" + (keep ? " (inventory kept)" : ""));
        return 1;
    }

    private static int locate(CommandContext<ServerCommandSource> c, String flagText) {
        if (!CommandUtil.gate(c, SafetyGate.Level.READ)) return 0;
        try {
            CommandUtil.Flags f = CommandUtil.parseFlags(flagText);
            JsonObject a = Json.obj("kind", StringArgumentType.getString(c, "kind"));
            if (f.has("type")) a.addProperty("bastion_type", f.get("type"));
            Integer max = f.intOrNull("max");
            Integer radius = f.intOrNull("radius");
            if (max != null) a.addProperty("max", max);
            if (radius != null) a.addProperty("radius_chunks", radius);
            if (f.has("dim")) a.addProperty("dimension", f.get("dim"));
            ServerPlayerEntity p = player(c);
            if (p != null && !f.has("dim")) {
                a.addProperty("dimension", p.world.getRegistryKey().getValue().toString());
                a.add("from", Json.vec(p.getPos()));
            }
            JsonObject res = ScenarioComponent.locateJson(c.getSource().getMinecraftServer(), a);
            JsonArray list = res.getAsJsonArray("structures");
            if (list.size() == 0) {
                CommandUtil.ok(c, "[rsg-practice] none found within " + Json.i(res, "radius_chunks", 0) + " chunks in " + Json.str(res, "dimension", "?"));
                return 0;
            }
            for (JsonElement e : list) {
                JsonObject s = e.getAsJsonObject();
                CommandUtil.ok(c, Json.str(s, "kind", "?") + (s.get("bastion_type").isJsonNull() ? "" : " (" + Json.str(s, "bastion_type", "") + ")")
                        + " chunk " + s.get("chunk") + " bounds " + s.get("bounds") + " distance " + s.get("distance"));
            }
            return list.size();
        } catch (IllegalArgumentException | ScenarioException e) {
            return CommandUtil.error(c, e.getMessage());
        }
    }

    private static int resetPlayer(CommandContext<ServerCommandSource> c, ScenarioComponent comp, String flagText) {
        if (!CommandUtil.gate(c, SafetyGate.Level.MUTATE)) return 0;
        ServerPlayerEntity p = player(c);
        if (p == null) return CommandUtil.error(c, "run this as a player");
        CommandUtil.Flags f = CommandUtil.parseFlags(flagText);
        KitPreset k = f.has("kit") ? comp.registry().kit(f.get("kit")) : null;
        // validate before changing anything, and record before the change
        if (f.has("kit") && k == null) return CommandUtil.error(c, "unknown kit '" + f.get("kit") + "'");
        comp.context().noteFeatureUsed(c.getSource().getMinecraftServer(), "command", "player reset");
        ScenarioRunner.resetPlayer(p, new ScenarioDefinition.PlayerSetup());
        if (f.has("clear")) p.inventory.clear();
        if (k != null) {
            try {
                comp.runner().applyKit(p, k, false);
            } catch (ScenarioException e) {
                return CommandUtil.error(c, e.getMessage());
            }
        }
        p.playerScreenHandler.sendContentUpdates();
        CommandUtil.ok(c, "[rsg-practice] player reset (health 20, food 20, saturation 5, effects and fire cleared"
                + (f.has("clear") ? ", inventory cleared" : "") + (f.has("kit") ? ", kit " + f.get("kit") : "") + ")");
        return 1;
    }

    private static ServerPlayerEntity player(CommandContext<ServerCommandSource> c) {
        net.minecraft.entity.Entity e = c.getSource().getEntity();
        return e instanceof ServerPlayerEntity ? (ServerPlayerEntity) e : null;
    }
}
