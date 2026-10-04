package com.rsgagent.practice.validate;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import com.mojang.brigadier.arguments.StringArgumentType;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import com.mojang.brigadier.context.CommandContext;
import com.mojang.brigadier.suggestion.SuggestionProvider;
import com.rsgagent.practice.command.CommandUtil;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeComponent;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.Threads;
import com.rsgagent.practice.core.api.OpContext;
import com.rsgagent.practice.core.api.OpException;
import com.rsgagent.practice.core.api.OpRegistry;
import com.rsgagent.practice.core.api.OpSpec;
import com.rsgagent.practice.core.api.OpThread;
import com.rsgagent.practice.validate.experiments.Experiments;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.server.command.CommandSource;
import net.minecraft.entity.Entity;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.command.CommandManager;
import net.minecraft.server.command.ServerCommandSource;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.text.LiteralText;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.function.Consumer;

import static com.rsgagent.practice.core.SafetyGate.Level.MUTATE;
import static com.rsgagent.practice.core.SafetyGate.Level.READ;

/**
 * Validation experiments for the facts the mod can measure server-side (validation_facts.yaml
 * V01-V21; DESIGN.md "Validation experiments"). Results are JSON keyed to the fact ids.
 *
 * <p>Commands ({@code /rsgp validate ...}, permission 2, MUTATE gate for anything that runs):
 * <pre>
 *   validate list                       experiments, V-ids, modes
 *   validate &lt;fact-id|V-id|experiment&gt; [json-params]   run the matching experiment(s), queued
 *   validate all                        every automatic experiment, one after another
 *   validate run &lt;experiment&gt; [json-params]
 *   validate status | results | abort
 *   validate mark &lt;key&gt; [value]        operator annotation; "done" finishes a semi-automatic run
 * </pre>
 * Owner: validate.
 */
public final class ValidateComponent implements PracticeComponent {
    public static final String ID = "validate";
    /** validate.run with wait=true may take long (V15 is 15 min of server ticks by default). */
    private static final long RUN_WAIT_TIMEOUT_MS = 4L * 3600L * 1000L;

    private final Map<String, ExperimentDefinition> experiments = new TreeMap<>();
    private PracticeContext ctx;
    private ExperimentManager manager;

    public Map<String, ExperimentDefinition> experiments() {
        return experiments;
    }

    @Override
    public String id() {
        return ID;
    }

    @Override
    public void init(PracticeContext ctx) {
        this.ctx = ctx;
        try {
            JsonElement root = Json.readResource("experiments.json");
            if (root != null) {
                for (JsonElement e : root.getAsJsonObject().getAsJsonArray("experiments")) {
                    ExperimentDefinition d = Json.WIRE.fromJson(e, ExperimentDefinition.class);
                    if (d.params == null) d.params = new JsonObject();
                    experiments.put(d.id, d);
                }
            }
        } catch (Exception e) {
            ModInfo.LOG.error("[rsg-practice] experiments.json failed to load", e);
        }
        Experiments.registerAll();
        manager = new ExperimentManager(ctx, experiments);
        ServerTickEvents.END_SERVER_TICK.register(server -> {
            if (manager.active() != null || manager.queued() > 0) manager.tick(server);
        });

        OpRegistry.register(OpSpec.sync(ID, "validate.list", READ, OpThread.IO, "experiments keyed to validation facts", (c, a) -> {
            JsonArray arr = new JsonArray();
            for (ExperimentDefinition d : experiments.values()) {
                JsonObject o = Json.WIRE.toJsonTree(d).getAsJsonObject();
                o.addProperty("implemented", "not_applicable".equals(d.mode) || (d.procedure != null && ExperimentRegistry.has(d.procedure)));
                arr.add(o);
            }
            return arr;
        }));
        OpRegistry.register(OpSpec.async(ID, "validate.run", MUTATE, RUN_WAIT_TIMEOUT_MS,
                "start an experiment {experiment (id, V-id or fact id), params, operator, player, wait}", this::opRun));
        OpRegistry.register(OpSpec.sync(ID, "validate.status", READ, OpThread.SERVER, "active experiment progress",
                (c, a) -> {
                    JsonObject s = manager.status();
                    return s == null ? JsonNull.INSTANCE : s;
                }));
        OpRegistry.register(OpSpec.sync(ID, "validate.mark", MUTATE, OpThread.SERVER,
                "operator annotation {key, value} for semi-automatic experiments (key \"done\" finishes the run)", (c, a) -> {
                    String key = Json.str(a, "key", null);
                    if (key == null || key.isEmpty()) throw OpException.badRequest("missing 'key'");
                    try {
                        return Json.obj("marks", manager.mark(key, a.has("value") ? a.get("value") : JsonNull.INSTANCE));
                    } catch (IllegalStateException e) {
                        throw new OpException(OpException.CONFLICT, e.getMessage());
                    }
                }));
        OpRegistry.register(OpSpec.sync(ID, "validate.abort", MUTATE, OpThread.SERVER, "abort the active experiment (writes verdict=aborted)",
                (c, a) -> {
                    JsonObject r = manager.abort(Json.str(a, "reason", "requested"));
                    if (r == null) throw new OpException(OpException.CONFLICT, "no experiment is running");
                    return r;
                }));
        OpRegistry.register(OpSpec.sync(ID, "validate.results", READ, OpThread.IO, "list result files written this session {since_ms}",
                (c, a) -> manager.results(Json.l(a, "since_ms", 0L))));
    }

    private CompletableFuture<JsonElement> opRun(OpContext c, JsonObject a) throws Exception {
        MinecraftServer server = c.server();
        if (server == null) throw new OpException(SafetyGate.NO_WORLD, "no world is loaded");
        String target = Json.str(a, "experiment", null);
        if (target == null) throw OpException.badRequest("missing 'experiment'");
        List<ExperimentDefinition> defs = manager.resolve(target);
        if (defs.isEmpty()) throw OpException.badRequest("no experiment matches '" + target + "' (experiment id, V-id or fact id)");
        JsonObject overrides = Json.o(a, "params");
        String operator = Json.str(a, "operator", null);
        String playerName = Json.str(a, "player", null);
        boolean wait = Json.b(a, "wait", false);
        Object[] started = Threads.await(Threads.server(server, () -> {
            try {
                UUID pid = null;
                if (playerName != null) {
                    ServerPlayerEntity p = server.getPlayerManager().getPlayer(playerName);
                    if (p == null) return new Object[] {null, "no player named " + playerName};
                    pid = p.getUuid();
                }
                List<ExperimentManager.Request> reqs = new ArrayList<>();
                for (ExperimentDefinition d : defs) {
                    ExperimentManager.Request r = new ExperimentManager.Request();
                    r.definition = d;
                    r.overrides = overrides;
                    r.operator = operator;
                    r.player = pid;
                    r.progress = msg -> {
                        try {
                            c.progress(msg);
                        } catch (Throwable ignored) {
                            // session gone
                        }
                    };
                    reqs.add(r);
                }
                ExperimentRun run = manager.submit(server, reqs);
                return new Object[] {run, null};
            } catch (IllegalStateException | IllegalArgumentException e) {
                return new Object[] {null, e.getMessage()};
            }
        }), 10_000L);
        if (started[0] == null) throw new OpException(OpException.CONFLICT, String.valueOf(started[1]));
        ExperimentRun run = (ExperimentRun) started[0];
        JsonArray queued = new JsonArray();
        for (int i = 1; i < defs.size(); i++) queued.add(defs.get(i).id);
        String expected = run.resultPath != null ? run.resultPath
                : ctx.output(ctx.config().validate.resultsSubdir).resolve(run.definition.validationId == null ? "misc" : run.definition.validationId)
                .resolve(run.runId + ".json").toString();
        JsonObject head = Json.obj("run_id", run.runId, "experiment", run.definition.id, "validation_id", run.definition.validationId,
                "result_path", expected, "queued", queued);
        if (!wait) return CompletableFuture.completedFuture(head);
        return manager.awaitFinish(run.runId).thenApply(done -> {
            JsonObject o = Json.obj("run_id", run.runId, "experiment", run.definition.id, "validation_id", run.definition.validationId,
                    "result_path", done.get("result_path"), "queued", queued, "result", done.get("result"));
            return (JsonElement) o;
        });
    }

    // --- commands ----------------------------------------------------------------------------

    @Override
    public void registerCommands(LiteralArgumentBuilder<ServerCommandSource> root, PracticeContext ctx) {
        SuggestionProvider<ServerCommandSource> targets = (c, b) -> {
            Set<String> s = new LinkedHashSet<>();
            s.add("all");
            for (ExperimentDefinition d : experiments.values()) {
                s.add(d.id);
                if (d.validationId != null) s.add(d.validationId);
                if (d.factIds != null) s.addAll(d.factIds);
            }
            return CommandSource.suggestMatching(s, b);
        };
        SuggestionProvider<ServerCommandSource> ids = (c, b) -> CommandSource.suggestMatching(experiments.keySet(), b);
        root.then(CommandManager.literal("validate")
                .executes(c -> help(c))
                .then(CommandManager.literal("list").executes(c -> {
                    if (!CommandUtil.gate(c, READ)) return 0;
                    for (ExperimentDefinition d : experiments.values()) {
                        boolean impl = "not_applicable".equals(d.mode) || (d.procedure != null && ExperimentRegistry.has(d.procedure));
                        CommandUtil.ok(c, d.validationId + "  " + d.id + "  [" + d.mode + (impl ? "" : ", not implemented") + "]  "
                                + (d.title == null ? "" : d.title));
                    }
                    return experiments.size();
                }))
                .then(CommandManager.literal("status").executes(c -> {
                    if (!CommandUtil.gate(c, READ)) return 0;
                    JsonObject s = manager.status();
                    CommandUtil.ok(c, s == null ? "[rsg-practice] no experiment running" : "[rsg-practice] " + Json.WIRE.toJson(s));
                    return s == null ? 0 : 1;
                }))
                .then(CommandManager.literal("results").executes(c -> {
                    if (!CommandUtil.gate(c, READ)) return 0;
                    JsonArray r = manager.results(0L);
                    for (JsonElement e : r) {
                        JsonObject o = e.getAsJsonObject();
                        CommandUtil.ok(c, Json.str(o, "validation_id", "?") + " " + Json.str(o, "experiment", "?") + " -> "
                                + Json.str(o, "verdict", "?") + "  " + Json.str(o, "path", ""));
                    }
                    if (r.size() == 0) CommandUtil.ok(c, "[rsg-practice] no results this session");
                    return r.size();
                }))
                .then(CommandManager.literal("abort").executes(c -> {
                    if (!CommandUtil.gate(c, MUTATE)) return 0;
                    JsonObject r = manager.abort("command");
                    CommandUtil.ok(c, r == null ? "[rsg-practice] no experiment running" : "[rsg-practice] aborted");
                    return r == null ? 0 : 1;
                }))
                .then(CommandManager.literal("mark")
                        .then(CommandManager.argument("key", StringArgumentType.word())
                                .executes(c -> mark(c, StringArgumentType.getString(c, "key"), null))
                                .then(CommandManager.argument("value", StringArgumentType.greedyString())
                                        .executes(c -> mark(c, StringArgumentType.getString(c, "key"), StringArgumentType.getString(c, "value"))))))
                .then(CommandManager.literal("run")
                        .then(CommandManager.argument("experiment", StringArgumentType.word()).suggests(ids)
                                .executes(c -> run(c, StringArgumentType.getString(c, "experiment"), null))
                                .then(CommandManager.argument("params", StringArgumentType.greedyString())
                                        .executes(c -> run(c, StringArgumentType.getString(c, "experiment"), StringArgumentType.getString(c, "params"))))))
                .then(CommandManager.argument("target", StringArgumentType.word()).suggests(targets)
                        .executes(c -> run(c, StringArgumentType.getString(c, "target"), null))
                        .then(CommandManager.argument("params", StringArgumentType.greedyString())
                                .executes(c -> run(c, StringArgumentType.getString(c, "target"), StringArgumentType.getString(c, "params"))))));
    }

    private int help(CommandContext<ServerCommandSource> c) {
        CommandUtil.ok(c, "/rsgp validate <fact-id|V-id|experiment|all> [json-params]   run experiment(s)");
        CommandUtil.ok(c, "/rsgp validate list|status|results|abort   /rsgp validate mark <key> [value]   (mark done = finish)");
        return 1;
    }

    private int mark(CommandContext<ServerCommandSource> c, String key, String value) {
        if (!CommandUtil.gate(c, MUTATE)) return 0;
        JsonElement v = JsonNull.INSTANCE;
        if (value != null) {
            try {
                v = new com.google.gson.JsonParser().parse(value);
            } catch (Exception e) {
                v = new JsonPrimitive(value);
            }
        }
        try {
            int n = manager.mark(key, v);
            CommandUtil.ok(c, "[rsg-practice] mark " + key + " recorded (" + n + " marks)");
            return n;
        } catch (IllegalStateException e) {
            c.getSource().sendError(new LiteralText("[rsg-practice] " + e.getMessage()));
            return 0;
        }
    }

    private int run(CommandContext<ServerCommandSource> c, String target, String paramsJson) {
        if (!CommandUtil.gate(c, MUTATE)) return 0;
        ServerCommandSource src = c.getSource();
        List<ExperimentDefinition> defs = manager.resolve(target);
        if (defs.isEmpty()) {
            src.sendError(new LiteralText("[rsg-practice] no experiment matches '" + target + "' (experiment id, V-id, fact id or all)"));
            return 0;
        }
        JsonObject overrides = new JsonObject();
        if (paramsJson != null && !paramsJson.trim().isEmpty()) {
            try {
                overrides = Json.parseObject(paramsJson);
            } catch (Exception e) {
                src.sendError(new LiteralText("[rsg-practice] params must be a JSON object: " + e.getMessage()));
                return 0;
            }
        }
        Entity ent = src.getEntity();
        UUID pid = ent instanceof ServerPlayerEntity ? ent.getUuid() : null;
        Consumer<String> feedback = msg -> {
            try {
                src.sendFeedback(new LiteralText(msg), false);
            } catch (Throwable ignored) {
                // source gone
            }
        };
        List<ExperimentManager.Request> reqs = new ArrayList<>();
        for (ExperimentDefinition d : defs) {
            ExperimentManager.Request r = new ExperimentManager.Request();
            r.definition = d;
            r.overrides = overrides;
            r.operator = "automatic".equals(d.mode) ? null : "human";
            r.player = pid;
            r.feedback = feedback;
            reqs.add(r);
        }
        try {
            ExperimentRun run = manager.submit(src.getMinecraftServer(), reqs);
            if (defs.size() > 1) CommandUtil.ok(c, "[rsg-practice] " + defs.size() + " experiments queued; first: " + run.runId);
            return defs.size();
        } catch (IllegalStateException | IllegalArgumentException e) {
            src.sendError(new LiteralText("[rsg-practice] " + e.getMessage()));
            return 0;
        }
    }

    @Override
    public void onServerStopping(MinecraftServer server) {
        if (manager != null) manager.onServerStopping(server);
        ValidateHooks.reset();
    }

    @Override
    public JsonObject status() {
        ExperimentRun r = manager == null ? null : manager.active();
        return Json.obj("experiments", experiments.size(),
                "active", r == null ? null : r.runId,
                "active_experiment", r == null ? null : r.definition.id,
                "queued", manager == null ? 0 : manager.queued(),
                "results_dir", ctx == null ? null : ctx.output(ctx.config().validate.resultsSubdir).toString());
    }
}
