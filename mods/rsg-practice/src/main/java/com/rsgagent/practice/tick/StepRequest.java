package com.rsgagent.practice.tick;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.api.OpContext;

import java.util.concurrent.CompletableFuture;
import java.util.function.Consumer;

/**
 * One queued {@code tick.step} / {@code tick.step_observe} request (or {@code /rsgp tick step}).
 * Mutable fields are guarded by the owning {@link TickController}'s monitor, except where noted.
 * Owner: tick.
 */
final class StepRequest {
    final long id;
    final int n;
    final boolean lockstep;
    final boolean awaitFrame;
    /** state.snapshot args, or null when no snapshot is wanted (plain tick.step). */
    final JsonObject observe;
    /** Oracle request context, or null for a command. */
    final OpContext opCtx;
    /** "oracle" or "command". */
    final String origin;
    /** Called once with the final result (any thread) after the future completed normally. */
    final Consumer<JsonObject> onDone;
    final CompletableFuture<JsonElement> future = new CompletableFuture<>();
    final long enqueuedNs = System.nanoTime();

    /** Ticks completed so far. */
    int done;
    /** Ticks that ran server-only although lockstep was requested (client absent or stalled). */
    int degradedTicks;
    /** Set when the request became current (first tick began). */
    long startNs;
    /** Result built on the server thread after the last tick (StepResult or step_observe body). */
    JsonObject result;

    StepRequest(long id, int n, boolean lockstep, boolean awaitFrame, JsonObject observe, OpContext opCtx,
                String origin, Consumer<JsonObject> onDone) {
        this.id = id;
        this.n = n;
        this.lockstep = lockstep;
        this.awaitFrame = awaitFrame;
        this.observe = observe;
        this.opCtx = opCtx;
        this.origin = origin;
        this.onDone = onDone;
    }

    int remaining() {
        return Math.max(0, n - done);
    }

    /** Completed, failed, timed out or cancelled by the oracle. Thread-safe. */
    boolean finished() {
        return future.isDone();
    }
}
