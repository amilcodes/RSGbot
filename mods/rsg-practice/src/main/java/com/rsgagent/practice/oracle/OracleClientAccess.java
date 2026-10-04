package com.rsgagent.practice.oracle;

import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonPrimitive;
import com.rsgagent.practice.core.api.OpException;
import com.rsgagent.practice.oracle.client.OracleClientBridge;
import net.fabricmc.api.EnvType;
import net.fabricmc.loader.api.FabricLoader;
import net.minecraft.server.MinecraftServer;

import java.util.concurrent.CompletableFuture;
import java.util.function.Supplier;

/**
 * Common-side gate in front of {@link OracleClientBridge}. Every call checks the physical side
 * first, so the client-only bridge class is never loaded on a dedicated server. Owner: oracle.
 */
public final class OracleClientAccess {
    public static final boolean PHYSICAL_CLIENT = FabricLoader.getInstance().getEnvironmentType() == EnvType.CLIENT;

    private OracleClientAccess() {}

    /** Runs {@code fn} on the client render thread; fails with not_available on a dedicated server. */
    public static <T> CompletableFuture<T> submit(Supplier<T> fn) throws OpException {
        if (!PHYSICAL_CLIENT) throw new OpException(OpException.NOT_AVAILABLE, "client ops are not available on a dedicated server");
        return OracleClientBridge.submit(fn);
    }

    /** Client rendered-frame counter (label component), or null. */
    public static JsonElement frame() {
        if (!PHYSICAL_CLIENT) return JsonNull.INSTANCE;
        Long f = OracleClientBridge.frame();
        return f == null ? JsonNull.INSTANCE : new JsonPrimitive(f);
    }

    /** Whether the integrated game is paused by a menu; null on a dedicated server. */
    public static JsonElement paused(MinecraftServer s) {
        if (!PHYSICAL_CLIENT || (s != null && s.isDedicated())) return JsonNull.INSTANCE;
        Boolean p = OracleClientBridge.paused();
        return p == null ? JsonNull.INSTANCE : new JsonPrimitive(p);
    }
}
