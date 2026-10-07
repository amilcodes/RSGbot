package com.rsgagent.practice.core;

import com.google.gson.JsonObject;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import com.rsgagent.practice.control.ClientControlComponent;
import com.rsgagent.practice.frame.FrameExportComponent;
import com.rsgagent.practice.input.RemoteInputComponent;
import com.rsgagent.practice.label.LabelComponent;
import com.rsgagent.practice.oracle.OracleComponent;
import com.rsgagent.practice.scenario.ScenarioComponent;
import com.rsgagent.practice.tick.TickComponent;
import com.rsgagent.practice.validate.ValidateComponent;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.command.ServerCommandSource;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Holds the components (oracle, scenario, label, tick, validate, input, frame, control) and fans lifecycle calls out to them. A component that throws
 * during init is marked failed and skipped afterwards; the others keep working.
 *
 * <p>Order matters: oracle registers the transport before others publish; scenario before
 * validate (experiments reuse scenario procedures).
 *
 * <p>Owner: core.
 */
public final class ComponentRegistry {
    private static final List<PracticeComponent> COMPONENTS = Collections.unmodifiableList(Arrays.asList(
            new OracleComponent(),
            new ScenarioComponent(),
            new LabelComponent(),
            new TickComponent(),
            new ValidateComponent(),
            new RemoteInputComponent(),
            new FrameExportComponent(),
            new ClientControlComponent()));

    private static final Map<String, String> FAILED = new LinkedHashMap<>();

    private ComponentRegistry() {}

    public static List<PracticeComponent> all() {
        return COMPONENTS;
    }

    @SuppressWarnings("unchecked")
    public static <T extends PracticeComponent> T get(Class<T> type) {
        for (PracticeComponent c : COMPONENTS) if (type.isInstance(c)) return (T) c;
        throw new IllegalArgumentException(type.getName());
    }

    static void initAll(PracticeContext ctx) {
        for (PracticeComponent c : COMPONENTS) guard(c, "init", () -> c.init(ctx));
    }

    static void initClientAll(PracticeContext ctx) {
        for (PracticeComponent c : live()) guard(c, "initClient", () -> c.initClient(ctx));
    }

    static void registerCommandsAll(LiteralArgumentBuilder<ServerCommandSource> root, PracticeContext ctx) {
        for (PracticeComponent c : live()) guard(c, "registerCommands", () -> c.registerCommands(root, ctx));
    }

    static void serverStartedAll(MinecraftServer s) {
        for (PracticeComponent c : live()) guard(c, "onServerStarted", () -> c.onServerStarted(s));
    }

    static void serverStoppingAll(MinecraftServer s) {
        for (PracticeComponent c : live()) guard(c, "onServerStopping", () -> c.onServerStopping(s));
    }

    public static JsonObject statusAll() {
        JsonObject o = new JsonObject();
        for (PracticeComponent c : COMPONENTS) {
            JsonObject s;
            if (FAILED.containsKey(c.id())) {
                s = Json.obj("state", "failed", "error", FAILED.get(c.id()));
            } else {
                try {
                    s = c.status();
                    if (!s.has("state")) s.addProperty("state", "ok");
                } catch (Throwable t) {
                    s = Json.obj("state", "error", "error", t.toString());
                }
            }
            o.add(c.id(), s);
        }
        return o;
    }

    private static List<PracticeComponent> live() {
        List<PracticeComponent> l = new ArrayList<>();
        for (PracticeComponent c : COMPONENTS) if (!FAILED.containsKey(c.id())) l.add(c);
        return l;
    }

    private static void guard(PracticeComponent c, String phase, Runnable r) {
        try {
            r.run();
        } catch (Throwable t) {
            FAILED.put(c.id(), phase + ": " + t);
            ModInfo.LOG.error("[rsg-practice] component {} failed in {}; disabled", c.id(), phase, t);
        }
    }
}
