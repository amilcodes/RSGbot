package com.rsgagent.practice.scenario;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;

import java.io.IOException;
import java.nio.file.DirectoryStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Collection;
import java.util.Collections;
import java.util.Map;
import java.util.TreeMap;

/**
 * Loads scenario definitions and kit presets: built-ins from the jar
 * ({@code rsg_practice/scenarios.json}, {@code rsg_practice/kits.json}), then overrides from
 * {@code <gamedir>/<scenario.extra_dir>/scenarios/*.json} and {@code .../kits/*.json}
 * (a file holds one object or {@code {"scenarios":[...]}} / {@code {"kits":[...]}}; same id
 * replaces). Owner: scenario.
 */
public final class ScenarioRegistry {
    private final Map<String, ScenarioDefinition> scenarios = new TreeMap<>();
    private final Map<String, KitPreset> kits = new TreeMap<>();

    public void load(Path extraDir) {
        scenarios.clear();
        kits.clear();
        try {
            addAll(Json.readResource("scenarios.json"), "scenarios", true);
            addAll(Json.readResource("kits.json"), "kits", false);
        } catch (Exception e) {
            ModInfo.LOG.error("[rsg-practice] built-in scenario/kit definitions failed to load", e);
        }
        loadDir(extraDir.resolve("scenarios"), "scenarios", true);
        loadDir(extraDir.resolve("kits"), "kits", false);
        ModInfo.LOG.info("[rsg-practice] {} scenarios, {} kits loaded", scenarios.size(), kits.size());
    }

    private void loadDir(Path dir, String key, boolean isScenario) {
        if (!Files.isDirectory(dir)) return;
        try (DirectoryStream<Path> ds = Files.newDirectoryStream(dir, "*.json")) {
            for (Path p : ds) {
                try {
                    addAll(Json.read(p), key, isScenario);
                } catch (Exception e) {
                    ModInfo.LOG.error("[rsg-practice] bad definition file {}: {}", p, e.toString());
                }
            }
        } catch (IOException e) {
            ModInfo.LOG.error("[rsg-practice] cannot list {}: {}", dir, e.toString());
        }
    }

    private void addAll(JsonElement root, String key, boolean isScenario) {
        if (root == null) return;
        JsonArray arr;
        if (root.isJsonArray()) arr = root.getAsJsonArray();
        else if (root.isJsonObject() && root.getAsJsonObject().has(key)) arr = root.getAsJsonObject().getAsJsonArray(key);
        else {
            arr = new JsonArray();
            arr.add(root);
        }
        for (JsonElement e : arr) {
            JsonObject o = e.getAsJsonObject();
            if (isScenario) {
                ScenarioDefinition d = Json.WIRE.fromJson(o, ScenarioDefinition.class);
                if (d.id == null) throw new IllegalArgumentException("scenario without id");
                scenarios.put(d.id, d);
            } else {
                KitPreset k = Json.WIRE.fromJson(o, KitPreset.class);
                if (k.id == null) throw new IllegalArgumentException("kit without id");
                kits.put(k.id, k);
            }
        }
    }

    public ScenarioDefinition scenario(String id) {
        return scenarios.get(id);
    }

    public KitPreset kit(String id) {
        return kits.get(id);
    }

    public Collection<ScenarioDefinition> scenarios() {
        return Collections.unmodifiableCollection(scenarios.values());
    }

    public Collection<KitPreset> kits() {
        return Collections.unmodifiableCollection(kits.values());
    }
}
