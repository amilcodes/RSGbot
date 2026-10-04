package com.rsgagent.practice.core;

import net.minecraft.server.MinecraftServer;

/**
 * The currently running server (integrated or dedicated), or null between worlds.
 * Set by {@link RsgPracticeMod} from Fabric lifecycle events. Owner: core.
 */
public final class ServerHolder {
    private static volatile MinecraftServer server;

    private ServerHolder() {}

    public static MinecraftServer get() {
        return server;
    }

    static void set(MinecraftServer s) {
        server = s;
    }
}
