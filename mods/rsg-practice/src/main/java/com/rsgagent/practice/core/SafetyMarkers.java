package com.rsgagent.practice.core;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import net.fabricmc.loader.api.FabricLoader;
import net.minecraft.server.MinecraftServer;
import net.minecraft.util.WorldSavePath;

import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;

/**
 * Marker files that let the Python side detect the mod (DESIGN.md "Safety boundary"):
 * <ul>
 *   <li>{@code <gamedir>/rsg-practice.marker.json}: written at every game start while the mod is
 *       loaded, whatever dev_mode says. It is never deleted by the mod (a crash must not hide it);
 *       the ruleset preflight refuses to start while it exists.</li>
 *   <li>{@code <world>/data/rsg_practice.json}: written when any world is opened with the mod
 *       loaded, and updated with every gameplay-changing feature used in it. The post-run
 *       evaluator refuses to certify a world carrying it.</li>
 * </ul>
 * Owner: core.
 */
public final class SafetyMarkers {
    public static final String GAME_MARKER = "rsg-practice.marker.json";
    public static final String WORLD_MARKER = "rsg_practice.json";

    private static PracticeConfig config;
    /** Distinct details kept per feature in the world marker. */
    static final int MAX_DETAILS = 64;
    static final String MORE_DETAILS = "(more)";
    /** marker path + feature -> details already recorded this session (guarded by the class). */
    private static final Map<String, Set<String>> SEEN = new HashMap<>();

    private SafetyMarkers() {}

    public static Path gameMarkerPath() {
        return FabricLoader.getInstance().getGameDir().resolve(GAME_MARKER);
    }

    public static Path worldMarkerPath(MinecraftServer server) {
        return server.getSavePath(WorldSavePath.ROOT).resolve("data").resolve(WORLD_MARKER).normalize();
    }

    static void writeGameMarker(PracticeConfig cfg) {
        config = cfg;
        JsonObject o = Json.obj(
                "schema", ModInfo.SCHEMA_MARKER,
                "mod_id", ModInfo.MOD_ID,
                "mod_version", ModInfo.version(),
                "minecraft_version", ModInfo.GAME_VERSION,
                "loaded_at", Instant.now().toString(),
                "process", ManagementFactory.getRuntimeMXBean().getName(),
                "dev_mode", cfg.devMode,
                "oracle_enabled", cfg.oracle.enabled,
                "oracle_port", cfg.oracle.port,
                "tick_enabled", cfg.tick.enabled,
                "labels_enabled", cfg.labels.enabled,
                "warning", "rsg-practice is DEV/TRAINING/VALIDATION/EVALUATION ONLY. A game directory "
                        + "carrying this marker must not be used for a ruleset run. Remove the mod jar and this file first.");
        try {
            Json.writeAtomic(gameMarkerPath(), o);
        } catch (IOException e) {
            ModInfo.LOG.error("[rsg-practice] could not write game marker {}: {}", gameMarkerPath(), e.toString());
        }
    }

    /** Called on SERVER_STARTED (server thread). */
    static void writeWorldMarker(MinecraftServer server) {
        Path p = worldMarkerPath(server);
        synchronized (SafetyMarkers.class) {
            // re-read the file for this world's feature notes (it may have been edited or removed)
            SEEN.keySet().removeIf(k -> k.startsWith(p + "\n"));
        }
        JsonObject o = readOrNew(p);
        String now = Instant.now().toString();
        if (!o.has("first_loaded_at")) o.addProperty("first_loaded_at", now);
        o.addProperty("schema", ModInfo.SCHEMA_WORLD_MARKER);
        o.addProperty("last_loaded_at", now);
        int loads = 0;
        try {
            if (o.has("loads")) loads = o.get("loads").getAsInt();
        } catch (RuntimeException ignored) {
            // hand-edited or corrupt counter: restart it rather than fail the world load
        }
        o.addProperty("loads", loads + 1);
        o.addProperty("mod_version", ModInfo.version());
        o.addProperty("dev_mode_at_last_load", config != null && config.devMode);
        o.addProperty("cheats_allowed", server.getSaveProperties().areCommandsAllowed());
        if (!o.has("features_used")) o.add("features_used", new JsonObject());
        o.addProperty("warning", "This world was opened with rsg-practice loaded. It is not a valid ruleset-run world.");
        write(p, o);
    }

    /**
     * Records feature use in the world marker (deduplicated per feature+detail). Server thread.
     *
     * <p>At most {@link #MAX_DETAILS} distinct details are kept per feature; further ones are
     * folded into one {@link #MORE_DETAILS} entry, so a training harness that issues thousands of
     * distinct {@code world.command}s does not grow the file (re-read and re-written on the server
     * thread) without bound. Already-recorded details are skipped from memory without file IO.
     */
    static synchronized void noteFeatureUsed(MinecraftServer server, String feature, String detail) {
        if (server == null) return;
        Path p = worldMarkerPath(server);
        String d = detail == null ? "" : detail;
        Set<String> seen = SEEN.computeIfAbsent(p + "\n" + feature, k -> new HashSet<>());
        if (seen.contains(d)) return;
        if (seen.size() >= MAX_DETAILS) {
            if (seen.contains(MORE_DETAILS)) return;
            d = MORE_DETAILS;
        }
        seen.add(d);
        JsonObject o = readOrNew(p);
        JsonObject used = o.has("features_used") && o.get("features_used").isJsonObject()
                ? o.getAsJsonObject("features_used") : new JsonObject();
        JsonArray arr = used.has(feature) && used.get(feature).isJsonArray() ? used.getAsJsonArray(feature) : new JsonArray();
        for (JsonElement e : arr) if (e.isJsonPrimitive() && e.getAsString().equals(d)) return;
        if (arr.size() > MAX_DETAILS) {
            boolean more = false;
            for (JsonElement e : arr) if (e.isJsonPrimitive() && MORE_DETAILS.equals(e.getAsString())) more = true;
            if (more) return;
            d = MORE_DETAILS;
        }
        arr.add(d);
        used.add(feature, arr);
        o.add("features_used", used);
        o.addProperty("schema", ModInfo.SCHEMA_WORLD_MARKER);
        write(p, o);
    }

    private static JsonObject readOrNew(Path p) {
        if (Files.isRegularFile(p)) {
            try {
                JsonElement e = Json.read(p);
                if (e.isJsonObject()) return e.getAsJsonObject();
            } catch (Exception ignored) {
                // fall through: rewrite a corrupt marker
            }
        }
        return new JsonObject();
    }

    private static void write(Path p, JsonObject o) {
        try {
            Json.writeAtomic(p, o);
        } catch (IOException e) {
            ModInfo.LOG.error("[rsg-practice] could not write world marker {}: {}", p, e.toString());
        }
    }
}
