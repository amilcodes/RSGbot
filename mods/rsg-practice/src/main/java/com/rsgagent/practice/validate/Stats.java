package com.rsgagent.practice.validate;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.function.Predicate;

/**
 * Small statistics and sample-query helpers for experiment summaries. Owner: validate.
 */
public final class Stats {
    private Stats() {}

    /** {@code {"n","mean","min","max","sd","values"}}; null fields when empty. */
    public static JsonObject describe(List<Double> v) {
        JsonObject o = new JsonObject();
        o.addProperty("n", v.size());
        if (v.isEmpty()) {
            o.add("mean", null);
            o.add("min", null);
            o.add("max", null);
            o.add("sd", null);
        } else {
            double sum = 0, min = Double.MAX_VALUE, max = -Double.MAX_VALUE;
            for (double d : v) {
                sum += d;
                min = Math.min(min, d);
                max = Math.max(max, d);
            }
            double mean = sum / v.size();
            double ss = 0;
            for (double d : v) ss += (d - mean) * (d - mean);
            o.addProperty("mean", round(mean));
            o.addProperty("min", round(min));
            o.addProperty("max", round(max));
            o.addProperty("sd", round(v.size() > 1 ? Math.sqrt(ss / (v.size() - 1)) : 0.0));
        }
        o.add("values", Json.of(v));
        return o;
    }

    public static Double mean(List<Double> v) {
        if (v.isEmpty()) return null;
        double s = 0;
        for (double d : v) s += d;
        return s / v.size();
    }

    public static Double median(List<Double> v) {
        if (v.isEmpty()) return null;
        List<Double> c = new ArrayList<>(v);
        Collections.sort(c);
        int n = c.size();
        return n % 2 == 1 ? c.get(n / 2) : (c.get(n / 2 - 1) + c.get(n / 2)) / 2.0;
    }

    public static double round(double d) {
        return Math.round(d * 1000.0) / 1000.0;
    }

    /** Samples with outcome "ok" whose params match the predicate. */
    public static List<JsonObject> ok(ExperimentRun run, Predicate<JsonObject> paramsMatch) {
        List<JsonObject> out = new ArrayList<>();
        for (JsonElement e : run.samples) {
            JsonObject s = e.getAsJsonObject();
            if (!"ok".equals(Json.str(s, "outcome", ""))) continue;
            if (paramsMatch == null || paramsMatch.test(Json.o(s, "params"))) out.add(s);
        }
        return out;
    }

    /** Numeric field of the "measured" objects of the given samples (non-null only). */
    public static List<Double> values(List<JsonObject> samples, String field) {
        List<Double> out = new ArrayList<>();
        for (JsonObject s : samples) {
            JsonElement e = Json.o(s, "measured").get(field);
            if (e != null && !e.isJsonNull() && e.isJsonPrimitive() && e.getAsJsonPrimitive().isNumber()) out.add(e.getAsDouble());
        }
        return out;
    }

    public static boolean eqStr(JsonObject params, String k, String v) {
        return v.equals(Json.str(params, k, null));
    }

    public static JsonArray array(Object... items) {
        JsonArray a = new JsonArray();
        for (Object o : items) a.add(Json.of(o));
        return a;
    }
}
