package com.rsgagent.practice.validate;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.api.Channel;
import com.rsgagent.practice.core.api.PracticeEvents;
import com.rsgagent.practice.core.api.Streams;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.network.ServerPlayerEntity;

import java.nio.file.Path;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Consumer;

/**
 * Runs at most one experiment at a time (plus a queue for {@code /rsgp validate all} and
 * fact-id targets), drives it from the server tick, forwards gameplay events and operator marks,
 * writes the result file and publishes on the {@code validate} channel. Server thread only,
 * except {@link #results}, {@link #awaitFinish} and the event inbox. Owner: validate.
 */
final class ExperimentManager {
    /** Default wall-clock-independent limit in server ticks when a definition sets none. */
    private static final int DEFAULT_LIMIT_S_AUTOMATIC = 3600;
    private static final int DEFAULT_LIMIT_S_OPERATOR = 7200;
    private static final DateTimeFormatter RUN_TS = DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss", Locale.ROOT);

    /** One queued start request. */
    static final class Request {
        ExperimentDefinition definition;
        JsonObject overrides;
        String operator;
        UUID player;
        Consumer<String> feedback;
        Consumer<JsonObject> progress;
    }

    private final PracticeContext ctx;
    private final Map<String, ExperimentDefinition> definitions;
    private volatile ExperimentRun active;
    private Experiment activeExperiment;
    private Request activeRequest;
    private final Deque<Request> queue = new ArrayDeque<>();
    private final List<JsonObject> results = new CopyOnWriteArrayList<>();
    private final Map<String, CompletableFuture<JsonObject>> waiters = new ConcurrentHashMap<>();
    private final ConcurrentLinkedQueue<JsonObject> inbox = new ConcurrentLinkedQueue<>();
    private final AtomicInteger counter = new AtomicInteger();
    private final PracticeEvents.Listener listener = env -> {
        if (active != null) inbox.add(env);
    };

    ExperimentManager(PracticeContext ctx, Map<String, ExperimentDefinition> definitions) {
        this.ctx = ctx;
        this.definitions = definitions;
        PracticeEvents.addListener(listener);
    }

    ExperimentRun active() {
        return active;
    }

    int queued() {
        return queue.size();
    }

    // --- target resolution -------------------------------------------------------------------

    /**
     * Experiments matching an experiment id, a validation id (V01..V21), a fact id, or "all"
     * (every automatic experiment, in V order).
     */
    List<ExperimentDefinition> resolve(String target) {
        List<ExperimentDefinition> out = new ArrayList<>();
        if (target == null) return out;
        if (target.equalsIgnoreCase("all")) {
            for (ExperimentDefinition d : sortedByValidationId()) if ("automatic".equals(d.mode)) out.add(d);
            return out;
        }
        ExperimentDefinition byId = definitions.get(target);
        if (byId != null) {
            out.add(byId);
            return out;
        }
        for (ExperimentDefinition d : sortedByValidationId()) {
            if (target.equalsIgnoreCase(d.validationId) || (d.factIds != null && d.factIds.contains(target))) out.add(d);
        }
        return out;
    }

    private List<ExperimentDefinition> sortedByValidationId() {
        List<ExperimentDefinition> l = new ArrayList<>(definitions.values());
        l.sort((a, b) -> String.valueOf(a.validationId).compareTo(String.valueOf(b.validationId)));
        return l;
    }

    // --- start / queue -----------------------------------------------------------------------

    /** Queues requests; starts the first immediately when idle. Returns the started (or queued-first) run, or throws. */
    ExperimentRun submit(MinecraftServer server, List<Request> requests) {
        if (requests.isEmpty()) throw new IllegalArgumentException("no experiment matches");
        if (active != null) throw new IllegalStateException("experiment " + active.definition.id + " (" + active.runId + ") is running; abort it first");
        queue.clear();
        queue.addAll(requests.subList(1, requests.size()));
        return start(server, requests.get(0));
    }

    private ExperimentRun start(MinecraftServer server, Request req) {
        String refusal = SafetyGate.refusal(SafetyGate.Level.MUTATE, server);
        if (refusal != null) throw new IllegalStateException(SafetyGate.explain(refusal));
        ExperimentDefinition def = req.definition;
        String runId = "vr-" + LocalDateTime.now().format(RUN_TS) + "-" + counter.incrementAndGet() + "-" + def.id;
        JsonObject params = ExperimentRun.mergeParams(def.params, req.overrides);
        ExperimentRun run = new ExperimentRun(runId, def, params, server);
        run.operator = req.operator != null ? req.operator
                : ("none".equals(def.operator) || def.operator == null ? null : ("either".equals(def.operator) ? "agent" : def.operator));
        run.startServerTick = server.getTicks();
        run.sampleListener = s -> {
            Streams.publish(Channel.VALIDATE, Json.obj("kind", "validate_sample", "run_id", runId, "experiment", def.id, "sample", s));
            if (req.progress != null) req.progress.accept(Json.obj("run_id", runId, "samples", run.samples.size()));
        };
        waiters.putIfAbsent(runId, new CompletableFuture<>());
        ctx.noteFeatureUsed(server, "validate", def.id);
        active = run;
        activeRequest = req;
        inbox.clear();
        Streams.publish(Channel.VALIDATE, Json.obj("kind", "validate_started", "run_id", runId, "experiment", def.id,
                "validation_id", def.validationId, "params", params, "operator", run.operator));
        if (req.feedback != null) req.feedback.accept("[rsg-practice] validate " + def.id + " (" + def.validationId + ") started: " + runId);

        if (def.procedure == null || "not_applicable".equals(def.mode)) {
            run.verdict = "inconclusive";
            run.note("not applicable in the mod: " + (def.measures == null ? "measured elsewhere" : def.measures));
            activeExperiment = null;
            finalizeRun("finished", null);
            return run;
        }
        Experiment exp = ExperimentRegistry.create(def.procedure);
        if (exp == null) {
            run.verdict = "error";
            run.note("no Java procedure registered for '" + def.procedure + "'");
            activeExperiment = null;
            finalizeRun("error", null);
            return run;
        }
        activeExperiment = exp;
        try {
            if (exp.needsPlayer()) {
                ServerPlayerEntity p = req.player == null ? null : server.getPlayerManager().getPlayer(req.player);
                if (p == null && !server.getPlayerManager().getPlayerList().isEmpty()) p = server.getPlayerManager().getPlayerList().get(0);
                if (p == null) throw new IllegalStateException("this experiment needs a player online (the subject)");
                run.lab.bindPlayer(p);
            } else if (req.player != null) {
                ServerPlayerEntity p = server.getPlayerManager().getPlayer(req.player);
                if (p != null) run.lab.bindPlayer(p);
            }
            exp.begin(run);
        } catch (Throwable t) {
            ModInfo.LOG.error("[rsg-practice] validate {} failed in begin", def.id, t);
            run.verdict = "error";
            run.note("begin failed: " + t);
            finalizeRun("error", null);
        }
        return run;
    }

    // --- per tick ----------------------------------------------------------------------------

    void tick(MinecraftServer server) {
        ExperimentRun run = active;
        if (run == null) {
            if (!queue.isEmpty()) {
                Request next = queue.poll();
                try {
                    start(server, next);
                } catch (Throwable t) {
                    ModInfo.LOG.warn("[rsg-practice] validate: queued {} not started: {}", next.definition.id, t.toString());
                    if (next.feedback != null) next.feedback.accept("[rsg-practice] validate " + next.definition.id + " not started: " + t.getMessage());
                }
            }
            return;
        }
        if (run.server != server) {
            abort("server_changed");
            return;
        }
        String refusal = SafetyGate.refusal(SafetyGate.Level.MUTATE, server);
        if (refusal != null) {
            abort("gate: " + refusal);
            return;
        }
        Experiment exp = activeExperiment;
        if (exp == null) return;
        JsonObject env;
        while ((env = inbox.poll()) != null) {
            try {
                exp.onEvent(run, env);
            } catch (Throwable t) {
                ModInfo.LOG.warn("[rsg-practice] validate {} onEvent failed: {}", run.definition.id, t.toString());
            }
        }
        run.ticks++;
        long limit = 20L * run.pInt("time_limit_s", "automatic".equals(run.definition.mode) ? DEFAULT_LIMIT_S_AUTOMATIC : DEFAULT_LIMIT_S_OPERATOR);
        boolean more;
        try {
            more = exp.tick(run);
        } catch (Throwable t) {
            ModInfo.LOG.error("[rsg-practice] validate {} failed in tick", run.definition.id, t);
            run.verdict = "error";
            run.note("tick failed at tick " + run.ticks + ": " + t);
            finalizeRun("error", null);
            return;
        }
        if (more && run.ticks >= limit) {
            run.note("time limit reached (" + limit / 20 + " s of server ticks); finishing with the samples so far");
            more = false;
        }
        if (!more) finalizeRun("finished", null);
    }

    // --- operator interaction ------------------------------------------------------------------

    int mark(String key, JsonElement value) {
        ExperimentRun run = active;
        if (run == null) throw new IllegalStateException("no experiment is running");
        JsonObject m = Json.obj("key", key, "value", value, "server_tick", run.server.getTicks(),
                "wall_ms", System.currentTimeMillis(), "run_tick", run.ticks);
        run.marks.add(m);
        if ("done".equals(key) || "stop".equals(key)) run.stopRequested = true;
        Experiment exp = activeExperiment;
        if (exp != null) {
            try {
                exp.onMark(run, key, value);
            } catch (Throwable t) {
                ModInfo.LOG.warn("[rsg-practice] validate {} onMark failed: {}", run.definition.id, t.toString());
            }
        }
        Streams.publish(Channel.VALIDATE, Json.obj("kind", "validate_mark", "run_id", run.runId, "mark", m));
        return run.marks.size();
    }

    /** Aborts the active run (verdict "aborted"), drops the queue; returns the final result or null. */
    JsonObject abort(String reason) {
        queue.clear();
        if (active == null) return null;
        active.note("aborted: " + (reason == null ? "requested" : reason));
        return finalizeRun("aborted", reason);
    }

    JsonObject status() {
        ExperimentRun run = active;
        if (run == null) return queue.isEmpty() ? null : Json.obj("run_id", null, "queued", queue.size());
        JsonObject o = Json.obj("run_id", run.runId, "experiment", run.definition.id, "validation_id", run.definition.validationId,
                "samples", run.samples.size(), "marks", run.marks.size(), "state", run.state, "ticks", run.ticks,
                "operator", run.operator, "queued", queue.size());
        if (activeExperiment instanceof StagedExperiment) {
            StagedExperiment s = (StagedExperiment) activeExperiment;
            o.addProperty("step", s.currentStep());
            o.addProperty("step_index", s.stepIndex());
            o.addProperty("steps_total", s.stepsTotal());
        }
        return o;
    }

    JsonArray results(long sinceMs) {
        JsonArray a = new JsonArray();
        for (JsonObject r : results) if (r.get("finished_ms").getAsLong() >= sinceMs) a.add(r);
        return a;
    }

    CompletableFuture<JsonObject> awaitFinish(String runId) {
        return waiters.computeIfAbsent(runId, k -> new CompletableFuture<>());
    }

    void onServerStopping(MinecraftServer server) {
        if (active != null) abort("server_stopping");
        queue.clear();
        inbox.clear();
    }

    // --- finishing ---------------------------------------------------------------------------

    private JsonObject finalizeRun(String state, String abortReason) {
        ExperimentRun run = active;
        Experiment exp = activeExperiment;
        Request req = activeRequest;
        if (run == null) return null;
        run.state = "finishing";
        if (exp != null && !"error".equals(state)) {
            try {
                exp.finish(run);
            } catch (Throwable t) {
                ModInfo.LOG.error("[rsg-practice] validate {} failed in finish", run.definition.id, t);
                run.note("finish failed: " + t);
                if (!"aborted".equals(state)) run.verdict = "error";
            }
        }
        if ("aborted".equals(state)) run.verdict = "aborted";
        if ("error".equals(state)) run.verdict = "error";
        try {
            if (exp != null) exp.cleanup(run);
            else run.lab.restoreAll();
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] validate {} cleanup failed: {}", run.definition.id, t.toString());
            run.note("cleanup failed: " + t);
        }
        JsonObject doc = ValidationResultWriter.build(run);
        String path = null;
        try {
            Path p = ValidationResultWriter.write(ctx, run);
            path = p.toString();
        } catch (Throwable t) {
            ModInfo.LOG.error("[rsg-practice] validate {} could not write its result", run.definition.id, t);
        }
        run.resultPath = path;
        run.state = state;
        results.add(Json.obj("run_id", run.runId, "experiment", run.definition.id, "validation_id", run.definition.validationId,
                "path", path, "verdict", run.verdict, "samples", run.samples.size(), "finished_ms", System.currentTimeMillis()));
        Streams.publish(Channel.VALIDATE, Json.obj("kind", "validate_finished", "run_id", run.runId, "experiment", run.definition.id,
                "result_path", path, "result", doc));
        if (req != null && req.feedback != null) {
            req.feedback.accept("[rsg-practice] validate " + run.definition.id + " " + state + ": verdict " + run.verdict
                    + ", " + run.samples.size() + " samples" + (path == null ? "" : ", " + path));
        }
        active = null;
        activeExperiment = null;
        activeRequest = null;
        inbox.clear();
        CompletableFuture<JsonObject> f = waiters.computeIfAbsent(run.runId, k -> new CompletableFuture<>());
        if (f != null) f.complete(Json.obj("run_id", run.runId, "result_path", path, "result", doc));
        if ("aborted".equals(state)) queue.clear();
        return doc;
    }
}
