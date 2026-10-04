package com.rsgagent.practice.oracle.client;

import com.rsgagent.practice.core.client.ClientThreads;
import net.minecraft.client.MinecraftClient;

import java.util.concurrent.CompletableFuture;
import java.util.function.Supplier;

/**
 * Client-only helpers for the oracle. Only reached through {@code OracleClientAccess}, which checks
 * the physical side first. Owner: oracle.
 */
public final class OracleClientBridge {

    private OracleClientBridge() {}

    public static <T> CompletableFuture<T> submit(Supplier<T> fn) {
        return ClientThreads.client(fn);
    }

    /**
     * The label component's rendered-frame counter, read through the common
     * {@link com.rsgagent.practice.label.LabelComponent#currentFrame()} (published by
     * {@code label.client.Labeller} once per rendered frame); null before the first frame.
     */
    public static Long frame() {
        long f = com.rsgagent.practice.label.LabelComponent.currentFrame();
        return f < 0 ? null : f;
    }

    public static Boolean paused() {
        MinecraftClient mc = MinecraftClient.getInstance();
        return mc == null ? null : mc.isPaused();
    }
}
