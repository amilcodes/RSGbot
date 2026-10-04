package com.rsgagent.practice.tick;

/**
 * What the (common-side) {@link TickController} needs from the physical client for lockstep
 * stepping. Implemented by {@code tick.client.ClientTickGate} and installed from
 * {@code TickComponent#initClient}; absent on a dedicated server (where TICK is refused anyway).
 *
 * <p>All methods are called from the server thread or an oracle IO thread and must only read
 * volatile state or hand work to the client thread. Owner: tick.
 */
public interface ClientLink {
    /**
     * True when the client is in a world served by this integrated server and has rendered a
     * frame recently, so a granted client tick will actually run.
     */
    boolean available();

    /** True while a pause screen pauses the integrated server (vanilla Esc menu). */
    boolean paused();

    /** Milliseconds since the client last started a frame (Long.MAX_VALUE if never). */
    long msSinceLastFrame();

    /** Client ticks run since the game started (END_CLIENT_TICK count). */
    long clientTicks();

    /** Render frames started while tick control was engaged. */
    long frames();

    /**
     * Asks the client to report, through {@link TickController#onFrameShown(long, long)}, the
     * first frame that was rendered after every packet the server has sent so far was applied
     * on the client thread. Called on the server thread right after the last stepped tick.
     *
     * @return false when it cannot be arranged (no connection); the caller then skips frame sync
     */
    boolean requestFrameSync(long token);
}
