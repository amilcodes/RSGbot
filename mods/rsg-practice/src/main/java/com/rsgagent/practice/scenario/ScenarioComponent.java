package com.rsgagent.practice.scenario;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import com.rsgagent.practice.command.ScenarioCommand;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.PracticeComponent;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.Threads;
import com.rsgagent.practice.core.api.OpContext;
import com.rsgagent.practice.core.api.OpException;
import com.rsgagent.practice.core.api.OpRegistry;
import com.rsgagent.practice.core.api.OpSpec;
import com.rsgagent.practice.core.api.OpThread;
import com.rsgagent.practice.core.api.PracticeEvents;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.command.ServerCommandSource;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.function.Supplier;

import static com.rsgagent.practice.core.SafetyGate.Level.MUTATE;
import static com.rsgagent.practice.core.SafetyGate.Level.READ;

/**
 * Scenario system: data-driven definitions + Java procedures, kits, structure location, and the
 * {@code /rsgp scenario|kit|locate|list|player|difficulty|time} commands. Owner: scenario.
 *
 * <p>Ops (PROTOCOL.md section 6/9): {@code scenario.list}, {@code scenario.start} (async; waits for
 * setup, timeout 120 s), {@code scenario.status}, {@code scenario.stop}, {@code scenario.reset}
 * (async), {@code kit.list}, {@code kit.apply}, {@code structures.locate} (async, timeout 60 s).
 */
public final class ScenarioComponent implements PracticeComponent {
    public static final String ID = "scenario";
    private static final long SETUP_TIMEOUT_MS = 120_000L;
    private static final long LOCATE_TIMEOUT_MS = 60_000L;

    private static volatile ScenarioComponent instance;

    private final ScenarioRegistry registry = new ScenarioRegistry();
    private final ScenarioRunner runner = new ScenarioRunner();
    private PracticeContext ctx;

    /** The live component (null before init). For other components' read-only use. */
    public static ScenarioComponent get() {
        return instance;
    }

    public ScenarioRegistry registry() {
        return registry;
    }

    public ScenarioRunner runner() {
        return runner;
    }

    public PracticeContext context() {
        return ctx;
    }

    @Override
    public String id() {
        return ID;
    }

    @Override
    public void init(PracticeContext ctx) {
        this.ctx = ctx;
        instance = this;
        registry.load(ctx.gameDir().resolve(ctx.config().scenario.extraDir));
        runner.bind(ctx, registry);
        PracticeEvents.addListener(runner::onEvent);
        ServerTickEvents.END_SERVER_TICK.register(server -> {
            try {
                runner.tick(server);
            } catch (Throwable t) {
                com.rsgagent.practice.core.ModInfo.LOG.error("[rsg-practice] scenario tick failed", t);
            }
        });

        OpRegistry.register(OpSpec.sync(ID, "scenario.list", READ, OpThread.IO, "scenario definitions", (c, a) -> {
            JsonArray arr = new JsonArray();
            for (ScenarioDefinition d : registry.scenarios()) {
                arr.add(Json.obj("id", d.id, "phase", d.phase, "title", d.title, "procedure", d.procedure,
                        "dimension", d.dimension, "kit", d.kit, "variants", d.variants, "set_piece", d.setPiece,
                        "fact_ids", d.factIds, "params", d.params, "time_limit_s", d.timeLimitS,
                        "implemented", Procedures.get(d.procedure) != null));
            }
            return arr;
        }));
        OpRegistry.register(OpSpec.sync(ID, "kit.list", READ, OpThread.IO, "kit presets",
                (c, a) -> Json.WIRE.toJsonTree(registry.kits())));
        OpRegistry.register(OpSpec.async(ID, "scenario.start", MUTATE, SETUP_TIMEOUT_MS,
                "start a scenario {id, variant, kit, params, player, wait_setup}", this::opStart));
        OpRegistry.register(OpSpec.async(ID, "scenario.reset", MUTATE, SETUP_TIMEOUT_MS,
                "restart the last scenario with the same id/variant/kit/params", (c, a) ->
                        onServer(c, () -> runner.reset(c.server())).thenCompose(run -> waitSetup(run, Json.b(a, "wait_setup", true)))));
        OpRegistry.register(OpSpec.sync(ID, "scenario.stop", MUTATE, OpThread.SERVER, "stop the active scenario {reason}", (c, a) -> {
            ScenarioRun r = runner.active();
            if (r == null) return JsonNull.INSTANCE;
            runner.stop(Json.str(a, "reason", "stopped by oracle request"));
            return ScenarioRunner.copy(r.record);
        }));
        OpRegistry.register(OpSpec.sync(ID, "scenario.status", READ, OpThread.SERVER, "active (or last) scenario record", (c, a) -> {
            JsonObject s = runner.statusJson();
            return s == null ? JsonNull.INSTANCE : ScenarioRunner.copy(s);
        }));
        OpRegistry.register(OpSpec.sync(ID, "kit.apply", MUTATE, OpThread.SERVER, "apply a kit preset {kit, clear, player}", (c, a) -> {
            MinecraftServer server = requireServer(c);
            ServerPlayerEntity p = player(server, a);
            KitPreset k = registry.kit(Json.str(a, "kit", ""));
            if (k == null) throw OpException.badRequest("unknown kit '" + Json.str(a, "kit", "") + "'");
            ctx.noteFeatureUsed(server, "kit", k.id); // before the change: a failing apply may be partial
            try {
                runner.applyKit(p, k, Json.b(a, "clear", true));
            } catch (ScenarioException e) {
                throw new OpException(e.code, e.getMessage());
            }
            JsonArray inv = new JsonArray();
            for (int i = 0; i < p.inventory.main.size(); i++) {
                if (!p.inventory.main.get(i).isEmpty()) inv.add(Json.stack(p.inventory.main.get(i), i));
            }
            return Json.obj("applied", k.id, "inventory", inv);
        }));
        OpRegistry.register(OpSpec.async(ID, "structures.locate", READ, LOCATE_TIMEOUT_MS,
                "locate structure starts {kinds|kind, bastion_type, radius_chunks, max, from, dimension}",
                (c, a) -> ScenarioComponent.<JsonElement>onServer(c, () -> locateJson(c.server(), a))));
    }

    // --- ops ------------------------------------------------------------------------------------

    private CompletableFuture<JsonElement> opStart(OpContext c, JsonObject a) throws OpException {
        String id = Json.str(a, "id", null);
        if (id == null) throw OpException.badRequest("args.id is required");
        ScenarioDefinition def = registry.scenario(id);
        if (def == null) throw OpException.badRequest("unknown scenario '" + id + "'");
        int variant = Json.i(a, "variant", 0);
        String kit = Json.str(a, "kit", null);
        JsonObject params = a.has("params") && a.get("params").isJsonObject() ? a.getAsJsonObject("params") : null;
        boolean wait = Json.b(a, "wait_setup", true);
        return onServer(c, () -> runner.start(c.server(), player(c.server(), a), def, variant, kit, params))
                .thenCompose(run -> waitSetup(run, wait));
    }

    private static CompletableFuture<JsonElement> waitSetup(ScenarioRun run, boolean wait) {
        if (!wait || run.setupComplete) return CompletableFuture.completedFuture(ScenarioRunner.copy(run.record));
        CompletableFuture<JsonElement> out = new CompletableFuture<>();
        run.setupFuture.whenComplete((rec, t) -> {
            if (t == null) out.complete(ScenarioRunner.copy(rec));
            else out.completeExceptionally(toOp(t));
        });
        return out;
    }

    /** Runs {@code fn} on the server thread, translating scenario failures into OpExceptions. */
    private static <T> CompletableFuture<T> onServer(OpContext c, Supplier<T> fn) throws OpException {
        MinecraftServer server = requireServer(c);
        CompletableFuture<T> out = new CompletableFuture<>();
        Threads.server(server, fn).whenComplete((v, t) -> {
            if (t == null) out.complete(v);
            else out.completeExceptionally(toOp(t));
        });
        return out;
    }

    static Throwable toOp(Throwable t) {
        Throwable c = t;
        while ((c instanceof java.util.concurrent.CompletionException || c instanceof java.util.concurrent.ExecutionException) && c.getCause() != null) {
            c = c.getCause();
        }
        if (c instanceof ScenarioException) return new OpException(((ScenarioException) c).code, c.getMessage());
        if (c instanceof IllegalArgumentException) return OpException.badRequest(c.getMessage());
        return c;
    }

    private static MinecraftServer requireServer(OpContext c) throws OpException {
        MinecraftServer s = c.server();
        if (s == null) throw new OpException("no_world", "no world is loaded");
        return s;
    }

    static ServerPlayerEntity player(MinecraftServer server, JsonObject a) {
        String name = Json.str(a, "player", null);
        ServerPlayerEntity p = name == null ? ScenarioRunner.firstPlayer(server) : server.getPlayerManager().getPlayer(name);
        if (p == null) throw new ScenarioException("conflict", name == null ? "no player is online" : "player '" + name + "' is not online");
        return p;
    }

    /** {@code structures.locate} (and {@code /rsgp locate}): kinds or kind, bastion_type, radius_chunks, max, from, dimension. */
    public static JsonObject locateJson(MinecraftServer server, JsonObject a) {
        List<String> kinds = new ArrayList<>();
        if (a.has("kinds") && a.get("kinds").isJsonArray()) {
            for (JsonElement e : a.getAsJsonArray("kinds")) kinds.add(e.getAsString());
        }
        if (a.has("kind")) kinds.add(Json.str(a, "kind", ""));
        if (kinds.isEmpty()) kinds.add("bastion_remnant");
        int radius = Math.max(0, Math.min(512, Json.i(a, "radius_chunks", 64)));
        int max = Math.max(1, Math.min(64, Json.i(a, "max", 8)));
        String bt = Json.str(a, "bastion_type", null);
        BastionType type = null;
        if (bt != null) {
            for (BastionType t : BastionType.values()) if (t.wire().equals(bt)) type = t;
            if (type == null) throw ScenarioException.bad("unknown bastion_type '" + bt + "'");
        }
        ServerPlayerEntity p = ScenarioRunner.firstPlayer(server);
        String dim = Json.str(a, "dimension", null);
        ServerWorld world = dim != null ? ScenarioUtil.world(server, dim) : p != null ? p.getServerWorld() : server.getOverworld();
        BlockPos from;
        if (a.has("from") && a.get("from").isJsonArray()) {
            JsonArray f = a.getAsJsonArray("from");
            from = new BlockPos(f.get(0).getAsDouble(), f.get(1).getAsDouble(), f.get(2).getAsDouble());
        } else {
            from = p != null && p.world == world ? p.getBlockPos() : world.getSpawnPos();
        }
        JsonArray out = new JsonArray();
        for (String k : kinds) {
            String canon = StructureLocator.canonicalKind(k);
            if (canon == null) throw ScenarioException.bad("unknown structure kind '" + k + "' (known: " + StructureLocator.kinds() + ")");
            for (LocatedStructure s : StructureLocator.list(world, canon, "bastion_remnant".equals(canon) ? type : null, from, radius, max)) {
                out.add(s.toJson());
            }
        }
        return Json.obj("structures", out, "dimension", ScenarioUtil.dimId(world), "from", from, "radius_chunks", radius);
    }

    // --- lifecycle --------------------------------------------------------------------------------

    @Override
    public void registerCommands(LiteralArgumentBuilder<ServerCommandSource> root, PracticeContext ctx) {
        ScenarioCommand.register(root, this);
    }

    @Override
    public void onServerStopping(MinecraftServer server) {
        runner.onServerStopping(server);
    }

    @Override
    public JsonObject status() {
        ScenarioRun r = runner.active();
        int procs = 0;
        for (String ignored : Procedures.names()) procs++;
        return Json.obj("scenarios", registry.scenarios().size(), "kits", registry.kits().size(), "procedures", procs,
                "active", r == null ? null : r.definition.id,
                "active_run", r == null ? null : r.runId,
                "setup_complete", r == null ? null : r.setupComplete);
    }
}
