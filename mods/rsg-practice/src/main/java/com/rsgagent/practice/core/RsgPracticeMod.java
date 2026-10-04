package com.rsgagent.practice.core;

import com.rsgagent.practice.command.CommandRoot;
import com.rsgagent.practice.core.api.PracticeEvents;
import net.fabricmc.api.ModInitializer;
import net.fabricmc.fabric.api.command.v1.CommandRegistrationCallback;
import net.fabricmc.fabric.api.event.lifecycle.v1.ServerLifecycleEvents;

/**
 * Main entrypoint (both physical sides). DEV / TRAINING / VALIDATION / EVALUATION ONLY.
 *
 * <p>Order: ruleset sentinel check (throws inside a ruleset run) -> config -> safety gate and
 * announcer -> game marker -> components -> commands and lifecycle hooks.
 *
 * <p>Owner: core.
 */
public final class RsgPracticeMod implements ModInitializer {
    private static PracticeContext context;

    public static PracticeContext context() {
        return context;
    }

    @Override
    public void onInitialize() {
        SafetyGate.assertNotRulesetRun();
        PracticeConfig cfg = PracticeConfig.load(PracticeConfig.defaultPath());
        SafetyGate.install(cfg);
        Announcer.install(cfg);
        SafetyMarkers.writeGameMarker(cfg);
        context = new PracticeContext(cfg);
        ModInfo.LOG.warn("[rsg-practice] {} {} loaded: DEV/TRAINING/VALIDATION ONLY, never in a ruleset run "
                        + "(dev_mode={}, oracle={}, tick={}, labels={})",
                ModInfo.ANNOUNCE_TAG, ModInfo.version(), cfg.devMode, cfg.oracle.enabled, cfg.tick.enabled, cfg.labels.enabled);

        ComponentRegistry.initAll(context);

        CommandRegistrationCallback.EVENT.register((dispatcher, dedicated) -> CommandRoot.register(dispatcher, context));
        ServerLifecycleEvents.SERVER_STARTING.register(ServerHolder::set);
        ServerLifecycleEvents.SERVER_STARTED.register(server -> {
            ServerHolder.set(server);
            SafetyMarkers.writeWorldMarker(server);
            ComponentRegistry.serverStartedAll(server);
            PracticeEvents.post(server, "server", PracticeEvents.WORLD_LOADED, Json.obj(
                    "dedicated", server.isDedicated(),
                    "cheats_allowed", server.getSaveProperties().areCommandsAllowed(),
                    "world_marker", SafetyMarkers.worldMarkerPath(server).toString()));
        });
        ServerLifecycleEvents.SERVER_STOPPING.register(server -> {
            ComponentRegistry.serverStoppingAll(server);
            PracticeEvents.post(server, "server", PracticeEvents.WORLD_UNLOADED, Json.obj());
        });
        ServerLifecycleEvents.SERVER_STOPPED.register(server -> ServerHolder.set(null));
    }

    /** Package-private hook for CommandRoot. */
    public static void registerComponentCommands(com.mojang.brigadier.builder.LiteralArgumentBuilder<net.minecraft.server.command.ServerCommandSource> root) {
        ComponentRegistry.registerCommandsAll(root, context);
    }
}
