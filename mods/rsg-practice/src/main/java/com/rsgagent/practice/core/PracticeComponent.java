package com.rsgagent.practice.core;

import com.google.gson.JsonObject;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.command.ServerCommandSource;

/**
 * One of the five feature components (scenario, oracle, label, tick, validate).
 *
 * <p>Lifecycle (driven by {@link ComponentRegistry}):
 * <ol>
 *   <li>{@link #init} from the main entrypoint on both physical sides. Register ops
 *       ({@code OpRegistry}), event listeners and Fabric callbacks here. Do not touch the world.</li>
 *   <li>{@link #initClient} from the client entrypoint (physical client only). Client-only
 *       classes must live in separate classes that are only referenced from here.</li>
 *   <li>{@link #registerCommands} when the server builds its command dispatcher: add your own
 *       literal under {@code /rsgp}. Gate every executes() with {@code SafetyGate}.</li>
 *   <li>{@link #onServerStarted} / {@link #onServerStopping} per world (integrated server).</li>
 * </ol>
 * Components never call each other's internals except through the documented public APIs
 * named in DESIGN.md "Package layout and ownership".
 *
 * <p>Owner: core.
 */
public interface PracticeComponent {
    /** Stable id: "scenario", "oracle", "label", "tick" or "validate". */
    String id();

    void init(PracticeContext ctx);

    default void initClient(PracticeContext ctx) {}

    default void registerCommands(LiteralArgumentBuilder<ServerCommandSource> root, PracticeContext ctx) {}

    default void onServerStarted(MinecraftServer server) {}

    default void onServerStopping(MinecraftServer server) {}

    /** Short status for /rsgp status and the oracle "status" op. Called on any thread. */
    default JsonObject status() {
        return new JsonObject();
    }
}
