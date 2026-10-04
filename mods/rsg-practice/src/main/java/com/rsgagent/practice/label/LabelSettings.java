package com.rsgagent.practice.label;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeConfig;

import java.util.ArrayList;
import java.util.Collections;
import java.util.EnumSet;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Immutable effective labelling settings: the {@code labels} config section, optionally overridden
 * by {@code labels.configure} (PROTOCOL.md section 6). Safe to share across threads.
 *
 * <p>{@code labels.enabled} and {@code dev_mode} are deliberately NOT overridable here: labelling
 * can only be switched on in the config file. Owner: label.
 */
public final class LabelSettings {
    public static final String SINK_STREAM = "stream", SINK_FILE = "file", SINK_BOTH = "both";
    /** Hard cap on occlusion raycasts per labelled frame (nearest boxes first; the rest get vis = null). */
    public static final int DEFAULT_MAX_RAYS = 2048;

    public final int everyNFrames;
    public final Set<LabelCategory> categories;
    public final double maxEntityDistance;
    public final int blockRadius;
    public final int maxPerCategory;
    /** merge = "component": 6-connected blocks of one category become one box. */
    public final boolean mergeComponents;
    public final int occlusionSamples;
    public final String sink;
    /** Entity type ids to keep (null = all). */
    public final Set<String> entityTypes;
    /** Boxes whose clipped width or height is below this many framebuffer pixels are dropped. */
    public final double minBoxPx;
    public final int maxRays;
    /** Include the row-major projection*view matrix in each message (camera.pv). */
    public final boolean includeMatrix;

    private LabelSettings(int everyNFrames, Set<LabelCategory> categories, double maxEntityDistance, int blockRadius,
                          int maxPerCategory, boolean mergeComponents, int occlusionSamples, String sink,
                          Set<String> entityTypes, double minBoxPx, int maxRays, boolean includeMatrix) {
        this.everyNFrames = everyNFrames;
        this.categories = Collections.unmodifiableSet(categories);
        this.maxEntityDistance = maxEntityDistance;
        this.blockRadius = blockRadius;
        this.maxPerCategory = maxPerCategory;
        this.mergeComponents = mergeComponents;
        this.occlusionSamples = occlusionSamples;
        this.sink = sink;
        this.entityTypes = entityTypes == null ? null : Collections.unmodifiableSet(entityTypes);
        this.minBoxPx = minBoxPx;
        this.maxRays = maxRays;
        this.includeMatrix = includeMatrix;
    }

    public static LabelSettings fromConfig(PracticeConfig.Labels c) {
        List<String> unknown = new ArrayList<>();
        Set<LabelCategory> cats = parseCategories(c.categories, unknown);
        if (!unknown.isEmpty()) {
            ModInfo.LOG.warn("[rsg-practice] labels.categories: unknown categories ignored: {}", unknown);
        }
        return new LabelSettings(clamp(c.everyNFrames, 1, 1000), cats, clampD(c.maxEntityDistance, 0, 256),
                clamp(c.blockRadius, 0, 64), clamp(c.maxPerCategory, 0, 4096), "component".equals(c.merge),
                clamp(c.occlusionSamples, 0, 27), normSink(c.sink), null, 1.0, DEFAULT_MAX_RAYS, true);
    }

    public boolean has(LabelCategory c) {
        return categories.contains(c);
    }

    public boolean anyBlockCategory() {
        for (LabelCategory c : categories) if (c.isBlock()) return true;
        return false;
    }

    public boolean streamSink() {
        return SINK_STREAM.equals(sink) || SINK_BOTH.equals(sink);
    }

    public boolean fileSink() {
        return SINK_FILE.equals(sink) || SINK_BOTH.equals(sink);
    }

    /**
     * Returns these settings with the fields present in {@code args} replaced. Unknown keys and
     * bad values are rejected with IllegalArgumentException (the op answers bad_request).
     */
    public LabelSettings with(JsonObject args) {
        if (args == null) return this;
        int every = everyNFrames, maxPer = maxPerCategory, occ = occlusionSamples, radius = blockRadius, rays = maxRays;
        double dist = maxEntityDistance, minPx = minBoxPx;
        boolean merge = mergeComponents, matrix = includeMatrix;
        String snk = sink;
        Set<LabelCategory> cats = categories.isEmpty() ? EnumSet.noneOf(LabelCategory.class) : EnumSet.copyOf(categories);
        Set<String> types = entityTypes;
        for (Map.Entry<String, JsonElement> e : args.entrySet()) {
            String k = e.getKey();
            JsonElement v = e.getValue();
            if (v == null || v.isJsonNull()) continue;
            switch (k) {
                case "every_n_frames": every = checkInt(k, v, 1, 1000); break;
                case "max_entity_distance": dist = checkDouble(k, v, 0, 256); break;
                case "block_radius": radius = checkInt(k, v, 0, 64); break;
                case "max_per_category": maxPer = checkInt(k, v, 0, 4096); break;
                case "occlusion_samples": occ = checkInt(k, v, 0, 27); break;
                case "max_rays": rays = checkInt(k, v, 0, 100_000); break;
                case "min_box_px": minPx = checkDouble(k, v, 0, 10_000); break;
                case "include_matrix": matrix = v.getAsBoolean(); break;
                case "merge": {
                    String m = v.getAsString();
                    if (!"none".equals(m) && !"component".equals(m)) throw new IllegalArgumentException("merge must be none|component");
                    merge = "component".equals(m);
                    break;
                }
                case "sink": {
                    String s = v.getAsString();
                    if (!SINK_STREAM.equals(s) && !SINK_FILE.equals(s) && !SINK_BOTH.equals(s)) {
                        throw new IllegalArgumentException("sink must be stream|file|both");
                    }
                    snk = s;
                    break;
                }
                case "categories": {
                    if (!v.isJsonArray()) throw new IllegalArgumentException("categories must be an array");
                    List<String> names = new ArrayList<>();
                    for (JsonElement x : v.getAsJsonArray()) names.add(x.getAsString());
                    List<String> unknown = new ArrayList<>();
                    cats = parseCategories(names, unknown);
                    if (!unknown.isEmpty()) throw new IllegalArgumentException("unknown categories " + unknown + "; known: " + knownCategories());
                    break;
                }
                case "entity_types": {
                    if (!v.isJsonArray()) throw new IllegalArgumentException("entity_types must be an array of entity ids (or null for all)");
                    Set<String> s = new LinkedHashSet<>();
                    for (JsonElement x : v.getAsJsonArray()) {
                        String id = x.getAsString();
                        s.add(id.indexOf(':') < 0 ? "minecraft:" + id : id);
                    }
                    types = s;
                    break;
                }
                case "reset":
                    break; // handled by the caller
                default:
                    throw new IllegalArgumentException("unknown labels setting '" + k + "'");
            }
        }
        if (args.has("entity_types") && args.get("entity_types").isJsonNull()) types = null;
        return new LabelSettings(every, cats, dist, radius, maxPer, merge, occ, snk, types, minPx, rays, matrix);
    }

    public JsonObject toJson() {
        JsonArray cats = new JsonArray();
        for (LabelCategory c : categories) cats.add(c.wire);
        JsonArray types = null;
        if (entityTypes != null) {
            types = new JsonArray();
            for (String t : entityTypes) types.add(t);
        }
        return Json.obj("every_n_frames", everyNFrames, "categories", cats, "max_entity_distance", maxEntityDistance,
                "block_radius", blockRadius, "max_per_category", maxPerCategory, "merge", mergeComponents ? "component" : "none",
                "occlusion_samples", occlusionSamples, "max_rays", maxRays, "min_box_px", minBoxPx, "sink", sink,
                "entity_types", types, "include_matrix", includeMatrix);
    }

    public static List<String> knownCategories() {
        List<String> l = new ArrayList<>();
        for (LabelCategory c : LabelCategory.values()) l.add(c.wire);
        return l;
    }

    private static Set<LabelCategory> parseCategories(List<String> names, List<String> unknown) {
        Set<LabelCategory> s = EnumSet.noneOf(LabelCategory.class);
        if (names == null) return s;
        for (String n : names) {
            LabelCategory c = n == null ? null : LabelCategory.fromWire(n.trim());
            if (c == null) unknown.add(n);
            else s.add(c);
        }
        return s;
    }

    private static String normSink(String s) {
        return SINK_FILE.equals(s) || SINK_BOTH.equals(s) ? s : SINK_STREAM;
    }

    private static int checkInt(String k, JsonElement v, int lo, int hi) {
        int x = v.getAsInt();
        if (x < lo || x > hi) throw new IllegalArgumentException(k + " must be in [" + lo + ", " + hi + "]");
        return x;
    }

    private static double checkDouble(String k, JsonElement v, double lo, double hi) {
        double x = v.getAsDouble();
        if (!(x >= lo && x <= hi)) throw new IllegalArgumentException(k + " must be in [" + lo + ", " + hi + "]");
        return x;
    }

    private static int clamp(int v, int lo, int hi) {
        return Math.max(lo, Math.min(hi, v));
    }

    private static double clampD(double v, double lo, double hi) {
        return Double.isNaN(v) ? hi : Math.max(lo, Math.min(hi, v));
    }
}
