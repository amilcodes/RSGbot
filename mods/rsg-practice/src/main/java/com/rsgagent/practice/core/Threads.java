package com.rsgagent.practice.core;

import net.minecraft.server.MinecraftServer;

import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.function.Supplier;

/**
 * Marshalling helpers. Game state is only touched on its owning thread:
 * server state on the server thread, client state (camera, screens, client world) on the
 * render thread. See DESIGN.md "Threading model". Client-side helpers live in
 * {@code core.client.ClientThreads} so this class stays loadable on a dedicated server.
 *
 * <p>Note on tick control: the server thread keeps draining its task queue while ticks are
 * frozen (the tick mixin must preserve this), so these calls still complete when frozen.
 *
 * <p>Owner: core.
 */
public final class Threads {
    private Threads() {}

    /** Schedules {@code fn} on the server thread (or runs it inline when already there). */
    public static <T> CompletableFuture<T> server(MinecraftServer server, Supplier<T> fn) {
        if (server.isOnThread()) {
            CompletableFuture<T> f = new CompletableFuture<>();
            try {
                f.complete(fn.get());
            } catch (Throwable t) {
                f.completeExceptionally(t);
            }
            return f;
        }
        return server.submit(fn);
    }

    /** Blocking variant with a timeout; unwraps ExecutionException. */
    public static <T> T callServer(MinecraftServer server, Supplier<T> fn, long timeoutMs) throws Exception {
        return await(server(server, fn), timeoutMs);
    }

    public static <T> T await(CompletableFuture<T> f, long timeoutMs) throws Exception {
        try {
            return f.get(timeoutMs, TimeUnit.MILLISECONDS);
        } catch (ExecutionException e) {
            Throwable c = e.getCause();
            if (c instanceof Exception) throw (Exception) c;
            throw e;
        } catch (TimeoutException e) {
            f.cancel(false);
            throw e;
        }
    }
}
