package com.rsgagent.practice.label;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;

/**
 * Maps a box's wire class ({@code cls}) to the Python detector class ({@code det_cls}, the
 * {@code rsg.core.observation.Detection.cls} namespace: {@code entity.minecraft.blaze},
 * {@code hazard.lava}, {@code hitbox.dragon.head}, {@code item.minecraft.ender_pearl}, ...).
 *
 * <p>Data-driven: built-in {@code rsg_practice/label_classes.json}, merged with
 * {@code <gamedir>/config/rsg-practice/label_classes.json} when present. Immutable after load.
 * Owner: label.
 */
public final class LabelClassMap {
    public static final String RESOURCE = "label_classes.json";
    private static final String[] PY_PREFIXES = {"entity.", "item.", "hazard.", "hitbox.", "structure.", "biome.", "block.", "eye_of_ender"};

    private final String entityDefault;
    /** cls -> template; a present key with a null value means "no detector class". */
    private final Map<String, String> classes;

    private LabelClassMap(String entityDefault, Map<String, String> classes) {
        this.entityDefault = entityDefault;
        this.classes = classes;
    }

    public static LabelClassMap load(Path overrideFile) {
        String def = "entity.{ns}.{path}";
        Map<String, String> m = new HashMap<>();
        try {
            JsonElement e = Json.readResource(RESOURCE);
            if (e != null && e.isJsonObject()) def = merge(e.getAsJsonObject(), def, m);
        } catch (Exception ex) {
            ModInfo.LOG.warn("[rsg-practice] could not read built-in {}: {}", RESOURCE, ex.toString());
        }
        if (overrideFile != null && Files.isRegularFile(overrideFile)) {
            try {
                JsonElement e = Json.read(overrideFile);
                if (e.isJsonObject()) def = merge(e.getAsJsonObject(), def, m);
                ModInfo.LOG.info("[rsg-practice] label class overrides loaded from {}", overrideFile);
            } catch (Exception ex) {
                ModInfo.LOG.warn("[rsg-practice] ignoring bad label class override {}: {}", overrideFile, ex.toString());
            }
        }
        return new LabelClassMap(def, m);
    }

    private static String merge(JsonObject o, String def, Map<String, String> m) {
        if (o.has("entity_default") && !o.get("entity_default").isJsonNull()) def = o.get("entity_default").getAsString();
        JsonObject c = Json.o(o, "classes");
        for (Map.Entry<String, JsonElement> e : c.entrySet()) {
            m.put(e.getKey(), e.getValue() == null || e.getValue().isJsonNull() ? null : e.getValue().getAsString());
        }
        return def;
    }

    /**
     * @param cls     the wire class
     * @param idForNs the entity type id for entity boxes (null for blocks)
     * @param blockId block id for block boxes (null otherwise)
     * @param attrs   box attrs (for {item}, {part}, {kind})
     * @return the Python class name or null
     */
    public String detCls(String cls, String idForNs, String blockId, JsonObject attrs) {
        String tpl;
        if (classes.containsKey(cls)) tpl = classes.get(cls);
        else if (cls.startsWith("entity:")) tpl = entityDefault;
        else tpl = null;
        if (tpl == null) return null;
        String out = tpl;
        if (out.indexOf('{') >= 0) {
            if (idForNs != null) {
                int i = idForNs.indexOf(':');
                out = out.replace("{ns}", i < 0 ? "minecraft" : idForNs.substring(0, i))
                        .replace("{path}", i < 0 ? idForNs : idForNs.substring(i + 1));
            }
            if (blockId != null) out = out.replace("{block}", blockId.replace(':', '.'));
            out = sub(out, "{item}", attrs, "item", true);
            out = sub(out, "{part}", attrs, "part", false);
            out = sub(out, "{kind}", attrs, "kind", false);
            if (out.indexOf('{') >= 0) return null; // unresolved placeholder
        }
        out = out.toLowerCase(Locale.ROOT).replace('/', '.');
        return validPython(out) ? out : null;
    }

    private static String sub(String s, String key, JsonObject attrs, String attr, boolean dotted) {
        if (s.indexOf(key) < 0 || attrs == null) return s;
        JsonElement v = attrs.get(attr);
        if (v == null || v.isJsonNull()) return s;
        String x = v.getAsString();
        return s.replace(key, dotted ? x.replace(':', '.') : x);
    }

    private static boolean validPython(String s) {
        if (s.isEmpty() || s.indexOf(' ') >= 0) return false;
        for (String p : PY_PREFIXES) if (s.equals(p) || s.startsWith(p)) return true;
        return false;
    }

    public JsonObject toJson() {
        JsonObject c = new JsonObject();
        for (Map.Entry<String, String> e : classes.entrySet()) c.add(e.getKey(), Json.of(e.getValue()));
        return Json.obj("entity_default", entityDefault, "classes", c);
    }
}
