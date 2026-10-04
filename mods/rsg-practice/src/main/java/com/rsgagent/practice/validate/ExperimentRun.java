package com.rsgagent.practice.validate;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import net.minecraft.server.MinecraftServer;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;

/**
 * Mutable state of one experiment run; becomes a {@code rsg-practice/validation-result@1}
 * document (PROTOCOL.md "Validation results") via {@link ValidationResultWriter}. Owner: validate.
 */
public final class ExperimentRun {
    public final String runId;
    public final ExperimentDefinition definition;
    /** Effective parameters: the definition's params overlaid with the request's overrides. */
    public final JsonObject params;
    public final MinecraftServer server;
    public final JsonArray samples = new JsonArray();
    public final JsonArray marks = new JsonArray();
    public final JsonObject summary = new JsonObject();
    /** Proposed measured values keyed by fact id (the Python side decides the fact status). */
    public final JsonObject measuredValues = new JsonObject();
    public final long startWallMs = System.currentTimeMillis();
    public long startServerTick;
    /** supports | contradicts | inconclusive | aborted | error. */
    public String verdict = "inconclusive";
    public String operator;
    public String notes;
    /** World/player changes and their undo (never null). */
    public final Lab lab;
    /** Server ticks since begin (incremented by the manager before each tick call). */
    public long ticks;
    /** Set by a {@code done} mark or {@code validate.stop}: semi-automatic experiments finish at their next tick. */
    public volatile boolean stopRequested;
    /** "running" | "finishing" | "finished" | "aborted" | "error". */
    public volatile String state = "running";
    /** Path of the result file once written. */
    public volatile String resultPath;
    private final List<String> noteLines = new ArrayList<>();
    /** Manager hook: publishes validate_sample on the validate channel and progress frames. */
    Consumer<JsonObject> sampleListener;

    public ExperimentRun(String runId, ExperimentDefinition definition, JsonObject params, MinecraftServer server) {
        this.runId = runId;
        this.definition = definition;
        this.params = params == null ? new JsonObject() : params;
        this.server = server;
        this.lab = new Lab(server, this);
    }

    /** Appends one sample: {@code {"i","server_tick","wall_ms","params":{...},"measured":{...},"outcome"}}. */
    public JsonObject sample(JsonObject sampleParams, JsonObject measured, String outcome) {
        JsonObject s = Json.obj(
                "i", samples.size(),
                "server_tick", server == null ? null : server.getTicks(),
                "wall_ms", System.currentTimeMillis(),
                "params", sampleParams == null ? new JsonObject() : sampleParams,
                "measured", measured == null ? new JsonObject() : measured,
                "outcome", outcome == null ? "ok" : outcome);
        samples.add(s);
        Consumer<JsonObject> l = sampleListener;
        if (l != null) {
            try {
                l.accept(s);
            } catch (Throwable ignored) {
                // never let a slow consumer break the experiment
            }
        }
        return s;
    }

    /** Free-text note line (joined into {@code notes}). */
    public void note(String line) {
        noteLines.add(line);
        notes = String.join("\n", noteLines);
    }

    public void measured(String factId, Object value) {
        measuredValues.add(factId, Json.of(value));
    }

    // --- parameters -------------------------------------------------------------------------

    public int pInt(String k, int def) {
        return Json.i(params, k, def);
    }

    public long pLong(String k, long def) {
        return Json.l(params, k, def);
    }

    public double pDouble(String k, double def) {
        return Json.d(params, k, def);
    }

    public boolean pBool(String k, boolean def) {
        return Json.b(params, k, def);
    }

    public String pStr(String k, String def) {
        return Json.str(params, k, def);
    }

    public JsonElement p(String k) {
        JsonElement e = params.get(k);
        return e == null ? JsonNull.INSTANCE : e;
    }

    public List<String> pStrings(String k, String... def) {
        List<String> out = new ArrayList<>();
        JsonElement e = params.get(k);
        if (e != null && e.isJsonArray()) {
            for (JsonElement x : e.getAsJsonArray()) out.add(x.getAsString());
        } else if (e != null && e.isJsonPrimitive()) {
            out.add(e.getAsString());
        } else {
            for (String d : def) out.add(d);
        }
        return out;
    }

    public List<Double> pDoubles(String k, double... def) {
        List<Double> out = new ArrayList<>();
        JsonElement e = params.get(k);
        if (e != null && e.isJsonArray()) {
            for (JsonElement x : e.getAsJsonArray()) out.add(x.getAsDouble());
        } else if (e != null && e.isJsonPrimitive()) {
            out.add(e.getAsDouble());
        } else {
            for (double d : def) out.add(d);
        }
        return out;
    }

    public List<Boolean> pBools(String k, boolean... def) {
        List<Boolean> out = new ArrayList<>();
        JsonElement e = params.get(k);
        if (e != null && e.isJsonArray()) {
            for (JsonElement x : e.getAsJsonArray()) out.add(x.getAsBoolean());
        } else if (e != null && e.isJsonPrimitive()) {
            out.add(e.getAsBoolean());
        } else {
            for (boolean d : def) out.add(d);
        }
        return out;
    }

    /** Merges request overrides over definition defaults (shallow). */
    public static JsonObject mergeParams(JsonObject defaults, JsonObject overrides) {
        JsonObject out = new JsonObject();
        if (defaults != null) for (Map.Entry<String, JsonElement> e : defaults.entrySet()) out.add(e.getKey(), e.getValue());
        if (overrides != null) for (Map.Entry<String, JsonElement> e : overrides.entrySet()) out.add(e.getKey(), e.getValue());
        return out;
    }
}
