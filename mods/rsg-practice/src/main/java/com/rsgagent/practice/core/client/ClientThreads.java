package com.rsgagent.practice.core.client;

import com.rsgagent.practice.core.Threads;
import net.minecraft.client.MinecraftClient;

import java.util.concurrent.CompletableFuture;
import java.util.function.Supplier;

/** Client (render) thread marshalling. Only load from client code. Owner: core. */
public final class ClientThreads {
    private ClientThreads() {}

    public static <T> CompletableFuture<T> client(Supplier<T> fn) {
        MinecraftClient mc = MinecraftClient.getInstance();
        if (mc.isOnThread()) {
            CompletableFuture<T> f = new CompletableFuture<>();
            try {
                f.complete(fn.get());
            } catch (Throwable t) {
                f.completeExceptionally(t);
            }
            return f;
        }
        return mc.submit(fn);
    }

    public static <T> T callClient(Supplier<T> fn, long timeoutMs) throws Exception {
        return Threads.await(client(fn), timeoutMs);
    }
}
