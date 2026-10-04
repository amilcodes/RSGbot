package com.rsgagent.practice.core;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.google.gson.JsonPrimitive;
import net.minecraft.item.ItemStack;
import net.minecraft.util.Identifier;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;

import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.Reader;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;

/**
 * JSON helpers over Gson (bundled with Minecraft 1.16.1, Gson 2.8.0).
 *
 * <p>Conventions used everywhere on the wire (PROTOCOL.md "Conventions"):
 * positions are {@code [x, y, z]} doubles (feet position, as on the F3 XYZ line), block
 * positions {@code [x, y, z]} ints, boxes {@code [minX, minY, minZ, maxX, maxY, maxZ]},
 * identifiers are namespaced strings, and missing values are JSON {@code null}, never 0.
 *
 * <p>Owner: core.
 */
public final class Json {
    /** Compact, null-preserving Gson for the wire (one message per line). */
    public static final Gson WIRE = new GsonBuilder().serializeNulls().disableHtmlEscaping().create();
    /** Pretty Gson for files humans read (config, results, markers). */
    public static final Gson PRETTY = new GsonBuilder().serializeNulls().disableHtmlEscaping().setPrettyPrinting().create();

    private Json() {}

    public static JsonObject obj() {
        return new JsonObject();
    }

    public static JsonObject obj(Object... kv) {
        if (kv.length % 2 != 0) throw new IllegalArgumentException("obj(k, v, ...) needs pairs");
        JsonObject o = new JsonObject();
        for (int i = 0; i < kv.length; i += 2) o.add((String) kv[i], of(kv[i + 1]));
        return o;
    }

    /** Converts common Java / Minecraft values to JSON. Unknown types use their toString(). */
    public static JsonElement of(Object v) {
        if (v == null) return JsonNull.INSTANCE;
        if (v instanceof JsonElement) return (JsonElement) v;
        if (v instanceof Boolean) return new JsonPrimitive((Boolean) v);
        if (v instanceof Number) return new JsonPrimitive((Number) v);
        if (v instanceof String) return new JsonPrimitive((String) v);
        if (v instanceof Character) return new JsonPrimitive((Character) v);
        if (v instanceof Identifier) return new JsonPrimitive(v.toString());
        if (v instanceof Vec3d) return vec((Vec3d) v);
        if (v instanceof BlockPos) return pos((BlockPos) v);
        if (v instanceof Box) return box((Box) v);
        if (v instanceof ItemStack) return stack((ItemStack) v, -1);
        if (v instanceof Enum) return new JsonPrimitive(((Enum<?>) v).name().toLowerCase(java.util.Locale.ROOT));
        if (v instanceof double[]) {
            JsonArray a = new JsonArray();
            for (double d : (double[]) v) a.add(d);
            return a;
        }
        if (v instanceof int[]) {
            JsonArray a = new JsonArray();
            for (int d : (int[]) v) a.add(d);
            return a;
        }
        if (v instanceof Iterable) {
            JsonArray a = new JsonArray();
            for (Object o : (Iterable<?>) v) a.add(of(o));
            return a;
        }
        return new JsonPrimitive(v.toString());
    }

    public static JsonArray vec(Vec3d v) {
        JsonArray a = new JsonArray();
        a.add(v.x);
        a.add(v.y);
        a.add(v.z);
        return a;
    }

    public static JsonArray pos(BlockPos p) {
        JsonArray a = new JsonArray();
        a.add(p.getX());
        a.add(p.getY());
        a.add(p.getZ());
        return a;
    }

    public static JsonArray box(Box b) {
        JsonArray a = new JsonArray();
        a.add(b.minX);
        a.add(b.minY);
        a.add(b.minZ);
        a.add(b.maxX);
        a.add(b.maxY);
        a.add(b.maxZ);
        return a;
    }

    /** Item stack as {@code {"slot", "item", "count", "damage", "max_damage", "nbt"}}; empty -> null. */
    public static JsonElement stack(ItemStack s, int slot) {
        if (s == null || s.isEmpty()) return JsonNull.INSTANCE;
        JsonObject o = new JsonObject();
        if (slot >= 0) o.addProperty("slot", slot);
        o.addProperty("item", Registry.ITEM.getId(s.getItem()).toString());
        o.addProperty("count", s.getCount());
        if (s.isDamageable()) {
            o.addProperty("damage", s.getDamage());
            o.addProperty("max_damage", s.getMaxDamage());
        } else {
            o.add("damage", JsonNull.INSTANCE);
            o.add("max_damage", JsonNull.INSTANCE);
        }
        o.add("nbt", s.hasTag() ? new JsonPrimitive(s.getTag().toString()) : JsonNull.INSTANCE);
        return o;
    }

    public static JsonObject parseObject(String line) {
        JsonElement e = new JsonParser().parse(line);
        if (!e.isJsonObject()) throw new IllegalArgumentException("expected a JSON object");
        return e.getAsJsonObject();
    }

    public static JsonElement read(Path path) throws IOException {
        try (Reader r = Files.newBufferedReader(path, StandardCharsets.UTF_8)) {
            return new JsonParser().parse(r);
        }
    }

    /** Reads a classpath resource under {@link ModInfo#RESOURCE_ROOT}; returns null when absent. */
    public static JsonElement readResource(String relative) throws IOException {
        InputStream in = Json.class.getResourceAsStream(ModInfo.RESOURCE_ROOT + relative);
        if (in == null) return null;
        try (Reader r = new InputStreamReader(in, StandardCharsets.UTF_8)) {
            return new JsonParser().parse(r);
        }
    }

    /** Atomic write (temp file + move) of pretty JSON. Creates parent directories. */
    public static void writeAtomic(Path path, JsonElement value) throws IOException {
        Files.createDirectories(path.toAbsolutePath().getParent());
        Path tmp = path.resolveSibling(path.getFileName() + ".tmp");
        try (Writer w = Files.newBufferedWriter(tmp, StandardCharsets.UTF_8)) {
            PRETTY.toJson(value, w);
            w.write('\n');
        }
        try {
            Files.move(tmp, path, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
        } catch (AtomicMoveNotSupportedException e) {
            Files.move(tmp, path, StandardCopyOption.REPLACE_EXISTING);
        }
    }

    // --- typed getters with defaults (for request args and definition files) ---------------

    public static String str(JsonObject o, String k, String def) {
        JsonElement e = o == null ? null : o.get(k);
        return e == null || e.isJsonNull() ? def : e.getAsString();
    }

    public static int i(JsonObject o, String k, int def) {
        JsonElement e = o == null ? null : o.get(k);
        return e == null || e.isJsonNull() ? def : e.getAsInt();
    }

    public static long l(JsonObject o, String k, long def) {
        JsonElement e = o == null ? null : o.get(k);
        return e == null || e.isJsonNull() ? def : e.getAsLong();
    }

    public static double d(JsonObject o, String k, double def) {
        JsonElement e = o == null ? null : o.get(k);
        return e == null || e.isJsonNull() ? def : e.getAsDouble();
    }

    public static boolean b(JsonObject o, String k, boolean def) {
        JsonElement e = o == null ? null : o.get(k);
        return e == null || e.isJsonNull() ? def : e.getAsBoolean();
    }

    public static JsonObject o(JsonObject o, String k) {
        JsonElement e = o == null ? null : o.get(k);
        return e != null && e.isJsonObject() ? e.getAsJsonObject() : new JsonObject();
    }
}
