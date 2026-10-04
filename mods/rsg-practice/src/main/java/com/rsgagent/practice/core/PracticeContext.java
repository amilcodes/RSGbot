package com.rsgagent.practice.core;

import net.fabricmc.loader.api.FabricLoader;
import net.minecraft.server.MinecraftServer;

import java.nio.file.Path;

/**
 * Shared services handed to every component. Owner: core.
 */
public final class PracticeContext {
    private final PracticeConfig config;

    PracticeContext(PracticeConfig config) {
        this.config = config;
    }

    public PracticeConfig config() {
        return config;
    }

    public Path gameDir() {
        return FabricLoader.getInstance().getGameDir();
    }

    /** {@code <gamedir>/<output_dir>/<sub>}, e.g. sub = "labels". Not created automatically. */
    public Path output(String sub) {
        return config.outputRoot().resolve(sub);
    }

    public MinecraftServer server() {
        return ServerHolder.get();
    }

    /**
     * Records in the world marker that a gameplay-changing feature was used in this world
     * ("scenario", "tick", "validate", "kit", "command"). Call on the server thread.
     */
    public void noteFeatureUsed(MinecraftServer server, String feature, String detail) {
        SafetyMarkers.noteFeatureUsed(server, feature, detail);
    }

    public boolean isClient() {
        return FabricLoader.getInstance().getEnvironmentType() == net.fabricmc.api.EnvType.CLIENT;
    }
}
