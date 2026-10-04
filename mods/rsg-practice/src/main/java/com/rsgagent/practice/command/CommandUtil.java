package com.rsgagent.practice.command;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.google.gson.JsonPrimitive;
import com.mojang.brigadier.context.CommandContext;
import com.rsgagent.practice.core.SafetyGate;
import net.minecraft.server.command.ServerCommandSource;
import net.minecraft.text.LiteralText;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Helpers for component subcommands. Owner: scenario (shared helper; changes need a heads-up
 * to the other component owners).
 */
public final class CommandUtil {
    /** Vanilla "cheats" permission level. */
    public static final int PERMISSION = 2;

    private CommandUtil() {}

    /**
     * Returns true when the command may run; otherwise sends the refusal to the source.
     * Every gameplay-changing subcommand calls this first.
     */
    public static boolean gate(CommandContext<ServerCommandSource> c, SafetyGate.Level level) {
        ServerCommandSource src = c.getSource();
        String refusal = SafetyGate.refusal(level, src.getMinecraftServer());
        if (refusal != null) {
            src.sendError(new LiteralText("[rsg-practice] refused: " + SafetyGate.explain(refusal)));
            return false;
        }
        if (!src.hasPermissionLevel(PERMISSION)) {
            src.sendError(new LiteralText("[rsg-practice] refused: needs permission level " + PERMISSION));
            return false;
        }
        return true;
    }

    public static void ok(CommandContext<ServerCommandSource> c, String msg) {
        c.getSource().sendFeedback(new LiteralText(msg), false);
    }

    public static int error(CommandContext<ServerCommandSource> c, String msg) {
        c.getSource().sendError(new LiteralText("[rsg-practice] " + msg));
        return 0;
    }

    public static int todo(CommandContext<ServerCommandSource> c, String what) {
        c.getSource().sendError(new LiteralText("[rsg-practice] " + what + " is not implemented yet"));
        return 0;
    }

    /** Optional string argument (null when the command was used without it). */
    public static String optString(CommandContext<ServerCommandSource> c, String name) {
        try {
            return c.getArgument(name, String.class);
        } catch (IllegalArgumentException e) {
            return null;
        }
    }

    /**
     * Parsed {@code --flag value} options. {@code --param k=v} (repeatable) collects into
     * {@link #params}; values are parsed as JSON when possible ({@code 3}, {@code true},
     * {@code [24,64]}, {@code "x"}), else kept as strings. Flags without a value are "true".
     */
    public static final class Flags {
        public final Map<String, String> values = new LinkedHashMap<>();
        public final JsonObject params = new JsonObject();
        public final List<String> positional = new ArrayList<>();

        public String get(String name) {
            return values.get(name);
        }

        public String get(String name, String def) {
            String v = values.get(name);
            return v == null ? def : v;
        }

        public boolean has(String name) {
            return values.containsKey(name);
        }

        public Integer intOrNull(String... names) {
            for (String n : names) {
                String v = values.get(n);
                if (v != null) {
                    try {
                        return Integer.parseInt(v);
                    } catch (NumberFormatException e) {
                        throw new IllegalArgumentException("--" + n + " expects an integer, got '" + v + "'");
                    }
                }
            }
            return null;
        }
    }

    public static Flags parseFlags(String text) {
        Flags f = new Flags();
        if (text == null) return f;
        String[] tok = text.trim().isEmpty() ? new String[0] : text.trim().split("\\s+");
        for (int i = 0; i < tok.length; i++) {
            String t = tok[i];
            if (!t.startsWith("--")) {
                f.positional.add(t);
                continue;
            }
            String name = t.substring(2);
            String value = null;
            int eq = name.indexOf('=');
            if (eq >= 0 && !name.startsWith("param")) {
                value = name.substring(eq + 1);
                name = name.substring(0, eq);
            } else if (i + 1 < tok.length && !tok[i + 1].startsWith("--")) {
                value = tok[++i];
            }
            if (name.equals("param") || name.startsWith("param=")) {
                String kv = name.startsWith("param=") ? name.substring(6) : value;
                if (kv == null || kv.indexOf('=') <= 0) throw new IllegalArgumentException("--param expects key=value");
                String k = kv.substring(0, kv.indexOf('='));
                f.params.add(k, jsonValue(kv.substring(kv.indexOf('=') + 1)));
                continue;
            }
            f.values.put(name, value == null ? "true" : value);
        }
        return f;
    }

    /** JSON value of a command-line string: number, boolean, null, array/object, or a plain string. */
    public static JsonElement jsonValue(String v) {
        try {
            JsonElement e = new JsonParser().parse(v);
            if (e.isJsonPrimitive() && e.getAsJsonPrimitive().isString() && !v.startsWith("\"")) return new JsonPrimitive(v);
            return e;
        } catch (RuntimeException ex) {
            return new JsonPrimitive(v);
        }
    }
}
