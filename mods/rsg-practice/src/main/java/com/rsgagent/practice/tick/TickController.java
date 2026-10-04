package com.rsgagent.practice.tick;

import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.ServerHolder;
import com.rsgagent.practice.core.api.Channel;
import com.rsgagent.practice.core.api.OpContext;
import com.rsgagent.practice.core.api.OpException;
import com.rsgagent.practice.core.api.OpRegistry;
import com.rsgagent.practice.core.api.OpSpec;
import com.rsgagent.practice.core.api.Streams;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.world.ServerWorld;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;

/**
 * Training-only tick control for the integrated server and the client (DESIGN.md section 8,
 * PROTOCOL.md section 11). Owner: tick.
 *
 * <h2>Inertness</h2>
 * The mixins read only {@link #engaged()} (one volatile read) before doing anything. It is true
 * only while frozen, while the rate differs from 20 TPS, or for the one loop iteration that
 * re-synchronises the server clock after a change. Otherwise the server loop and the client
 * render tick counter run vanilla code with vanilla constants. Every mutating entry point checks
 * {@link SafetyGate.Level#TICK} itself (defence in depth on top of the oracle/command gate), and
 * the server hook re-checks the gate while engaged and resets to vanilla when it is lost.
 *
 * <h2>Lockstep</h2>
 * One stepped tick k goes through these phases:
 * <ol>
 *   <li>{@code CLIENT_GRANTED}: the next frame's {@code RenderTickCounter#beginRenderTick}
 *       returns 1 ({@link #clientTryBeginTick()} moves to {@code CLIENT_RUNNING}).</li>
 *   <li>{@code CLIENT_RUNNING}: client tick k runs (input, movement packets).
 *       END_CLIENT_TICK ({@link #onClientTickEnd()}) moves to {@code BARRIER}.</li>
 *   <li>{@code BARRIER}: the client sends a marker through the client channel's event loop, then
 *       the server channel's event loop, then the server task queue, so it lands after the
 *       packets client tick k sent. The marker ({@link #onBarrierReached(long)}) moves to
 *       {@code SERVER_READY}.</li>
 *   <li>{@code SERVER_READY}: the server loop runs one real tick ({@code SERVER_RUNNING}). If a
 *       vanilla pause swallowed it, it is retried.</li>
 *   <li>After the n-th tick: {@code COMPLETING} (result and optional snapshot on the server
 *       thread), then optionally {@code FRAME_SYNC} (until a frame showing the post-step state
 *       was presented), then the next request or {@code IDLE}.</li>
 * </ol>
 * Without a usable client (none attached, not in a world, no frame for over a second) a tick
 * runs server-only and the request reports {@code degraded_ticks}.
 *
 * <h2>Threads</h2>
 * State is guarded by {@code this}. Futures and pushes are completed outside the lock.
 * Server hooks run on the server thread, client hooks on the render thread, ops on the oracle
 * IO thread (step) or the server thread (freeze, unfreeze, rate).
 */
public final class TickController {
    /** Server loop period while frozen (polls for steps; frozen iterations do no world work). */
    public static final long FROZEN_POLL_MS = 1L;
    /** A lockstep phase older than this with a dead client degrades to server-only. */
    static final long STALL_MS = 2000L;
    /** The client counts as gone when it has not started a frame for this long. */
    static final long CLIENT_DEAD_MS = 1000L;
    static final int MAX_QUEUED_REQUESTS = 64;
    public static final long MIN_TIMEOUT_MS = 100L;
    public static final long MAX_TIMEOUT_MS = 600_000L;
    public static final long DEFAULT_TIMEOUT_MS = 60_000L;

    enum Phase { IDLE, CLIENT_GRANTED, CLIENT_RUNNING, BARRIER, SERVER_READY, SERVER_RUNNING, COMPLETING, FRAME_SYNC }

    private volatile PracticeConfig.Tick cfg = new PracticeConfig.Tick();
    private volatile PracticeContext ctx;
    private volatile ClientLink client;

    private volatile boolean frozen;
    private volatile double tps = 20.0;
    private volatile boolean clockResync;
    private volatile boolean engaged;

    // --- guarded by this -----------------------------------------------------------------
    private final ArrayDeque<StepRequest> queue = new ArrayDeque<>();
    private StepRequest current;
    private Phase phase = Phase.IDLE;
    private long phaseSinceMs = System.currentTimeMillis();
    private long token;
    private long nextRequestId = 1;
    private long ticksStepped;
    private long requestsCompleted;
    private long degradedTicks;
    private String lastReset;

    private volatile ScheduledExecutorService worker;

    // =========================================================================================
    // setup
    // =========================================================================================

    /** Called from TickComponent#init. */
    void configure(PracticeContext context) {
        this.ctx = context;
        PracticeConfig.Tick t = context.config().tick;
        if (t != null) this.cfg = t;
    }

    /** Installed by the client gate (physical client, tick enabled at startup). */
    public void setClientLink(ClientLink link) {
        this.client = link;
    }

    // =========================================================================================
    // fast path for the mixins (no locks)
    // =========================================================================================

    /** True while tick control changes anything (frozen, non-vanilla rate, or clock resync pending). */
    public boolean engaged() {
        return engaged;
    }

    /** True when the client's tick counter must be overridden (frozen or non-vanilla rate). */
    public boolean clientEngaged() {
        return frozen || tps != 20.0;
    }

    public boolean isFrozen() {
        return frozen;
    }

    public double tps() {
        return tps;
    }

    /** Milliseconds per server tick at the current rate (50 when vanilla). */
    public long msPerTick() {
        return Math.max(1L, Math.round(1000.0 / tps));
    }

    /**
     * Replacement for the four {@code 50L} constants of {@code MinecraftServer#runServer}.
     * Never returns 0 (the loop divides by it when it is behind).
     */
    public long msPerTick(long vanilla) {
        if (!engaged) return vanilla;
        if (frozen) return FROZEN_POLL_MS;
        return msPerTick();
    }

    /** Milliseconds per client tick for the render tick counter (50 when vanilla). */
    public float clientMsPerTick() {
        return (float) (1000.0 / tps);
    }

    /**
     * Server clock bookkeeping, called by the server mixin before each (possibly skipped) tick
     * while engaged: after a change it restarts the schedule at {@code now} (no catch-up burst),
     * and while frozen it never lets the schedule fall behind (no "Can't keep up" debt).
     */
    public long adjustTimeReference(long timeReference, long nowMs) {
        if (clockResync) {
            clockResync = false;
            recomputeEngaged();
            return nowMs;
        }
        if (frozen) return Math.max(timeReference, nowMs);
        return timeReference;
    }

    private void recomputeEngaged() {
        engaged = frozen || tps != 20.0 || clockResync;
    }

    // =========================================================================================
    // server hooks (server thread)
    // =========================================================================================

    /**
     * Called by the server mixin in place of each {@code tick()} call while engaged.
     *
     * @return true to run the real tick now, false to skip it (frozen)
     */
    public boolean beforeServerTick(MinecraftServer server) {
        String refusal = SafetyGate.refusal(SafetyGate.Level.TICK, server);
        if (refusal != null) {
            reset("gate:" + refusal);
            return true;
        }
        if (!frozen) return true;
        List<Runnable> after = new ArrayList<>(2);
        boolean run = false;
        synchronized (this) {
            if (current != null && current.finished() && phase == Phase.CLIENT_GRANTED) {
                // timed out or cancelled before its client tick started: drop it
                current = null;
                setPhase(Phase.IDLE);
            }
            if (current == null && phase == Phase.IDLE) startNextLocked(after);
            checkStallLocked(after);
            if (phase == Phase.SERVER_READY) {
                setPhase(Phase.SERVER_RUNNING);
                run = true;
            }
        }
        runAll(after);
        return run;
    }

    /**
     * Called by the server mixin after a tick it let run while engaged.
     *
     * @param ran false when the integrated server skipped the world tick (vanilla pause menu)
     */
    public void afterServerTick(MinecraftServer server, boolean ran) {
        StepRequest finished = null;
        synchronized (this) {
            if (phase != Phase.SERVER_RUNNING || current == null) return; // an unfrozen (rate) tick
            if (!ran) {
                setPhase(Phase.SERVER_READY); // paused by a menu: retry when unpaused
                return;
            }
            ticksStepped++;
            StepRequest r = current;
            r.done++;
            if (r.done >= r.n || r.finished()) {
                finished = r;
                setPhase(Phase.COMPLETING);
            } else {
                beginTickLocked();
            }
        }
        if (finished != null) completeOnServer(server, finished);
    }

    /** Server-side completion of a request whose last tick just ended (server thread, unlocked). */
    private void completeOnServer(MinecraftServer server, StepRequest r) {
        JsonObject step = new JsonObject();
        step.addProperty("stepped", r.done);
        step.addProperty("requested", r.n);
        step.addProperty("server_tick", server.getTicks());
        ServerWorld ow = server.getOverworld();
        step.add("world_time", ow == null ? JsonNull.INSTANCE : Json.of(ow.getTime()));
        ClientLink cl = client;
        step.add("client_tick", cl == null ? JsonNull.INSTANCE : Json.of(cl.clientTicks()));
        step.addProperty("lockstep", r.lockstep && r.degradedTicks == 0 && cl != null);
        step.addProperty("degraded_ticks", r.degradedTicks);
        JsonObject body = step;
        if (r.observe != null && !r.finished()) {
            body = new JsonObject();
            body.add("step", step);
            takeSnapshot(r, body);
        }
        List<Runnable> after = new ArrayList<>(2);
        synchronized (this) {
            r.result = body;
            if (current != r) return; // reset meanwhile; already failed
            if (r.awaitFrame && !r.finished() && cl != null && cl.available()) {
                setPhase(Phase.FRAME_SYNC);
                long t = token;
                if (cl.requestFrameSync(t)) return; // onFrameShown finishes it
            }
            finishCurrentLocked(null, after);
        }
        runAll(after);
    }

    /** state.snapshot through the public op registry, on the server thread, while still frozen. */
    private static void takeSnapshot(StepRequest r, JsonObject body) {
        OpSpec spec = OpRegistry.get("state.snapshot");
        try {
            if (spec == null || spec.sync == null) {
                throw new OpException(OpException.NOT_AVAILABLE, "state.snapshot is not registered");
            }
            body.add("snapshot", spec.sync.handle(r.opCtx, r.observe));
        } catch (OpException e) {
            body.add("snapshot", JsonNull.INSTANCE);
            body.add("snapshot_error", Json.obj("code", e.code, "message", e.getMessage()));
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] tick.step_observe snapshot failed: {}", t.toString());
            body.add("snapshot", JsonNull.INSTANCE);
            body.add("snapshot_error", Json.obj("code", OpException.INTERNAL, "message", t.toString()));
        }
    }

    /** Marker from the client barrier: the packets of client tick k are in the server queue. */
    public void onBarrierReached(long barrierToken) {
        synchronized (this) {
            if (phase == Phase.BARRIER && token == barrierToken) setPhase(Phase.SERVER_READY);
        }
    }

    // =========================================================================================
    // client hooks (render thread)
    // =========================================================================================

    /** Per frame while frozen: 1 when the client may run its lockstep tick now, else 0. */
    public int clientTryBeginTick() {
        synchronized (this) {
            if (phase == Phase.CLIENT_GRANTED && current != null) {
                setPhase(Phase.CLIENT_RUNNING);
                return 1;
            }
            return 0;
        }
    }

    /** END_CLIENT_TICK. Returns a barrier token (> 0) when the client must start the barrier. */
    public long onClientTickEnd() {
        synchronized (this) {
            if (phase == Phase.CLIENT_RUNNING) {
                setPhase(Phase.BARRIER);
                return token;
            }
            return 0L;
        }
    }

    /** The client presented {@code frame}, the first frame after every packet of the step was applied. */
    public void onFrameShown(long syncToken, long frame) {
        List<Runnable> after = new ArrayList<>(2);
        synchronized (this) {
            if (phase != Phase.FRAME_SYNC || token != syncToken || current == null) return;
            finishCurrentLocked(frame, after);
        }
        runAll(after);
    }

    // =========================================================================================
    // public API (ops, commands, other components); every call checks the TICK gate
    // =========================================================================================

    /** Freezes server and client ticks from the next tick boundary. Server thread. */
    public JsonObject freeze(MinecraftServer server, String by) throws OpException {
        requireGate(server);
        boolean changed;
        synchronized (this) {
            changed = !frozen;
            frozen = true;
            recomputeEngaged();
        }
        if (changed) {
            noteUsed(server, "freeze:" + by);
            push("frozen", null, null);
        }
        return status();
    }

    /** Resumes normal ticking at the current rate; fails pending steps. Server thread. */
    public JsonObject unfreeze(MinecraftServer server, String by) throws OpException {
        requireGate(server);
        List<StepRequest> aborted;
        boolean changed;
        synchronized (this) {
            changed = frozen;
            frozen = false;
            aborted = drainLocked();
            clockResync = true;
            recomputeEngaged();
        }
        failAll(aborted, "aborted: unfrozen");
        if (changed) push("unfrozen", by, null);
        return status();
    }

    /** Sets the unfrozen tick rate. Server thread. */
    public JsonObject setRate(MinecraftServer server, double ticksPerSecond) throws OpException {
        requireGate(server);
        PracticeConfig.Tick c = cfg;
        if (!(ticksPerSecond >= c.minTps && ticksPerSecond <= c.maxTps)) {
            throw OpException.badRequest("tps must be in [" + c.minTps + ", " + c.maxTps + "] (20 = vanilla), got " + ticksPerSecond);
        }
        synchronized (this) {
            tps = ticksPerSecond;
            clockResync = true;
            recomputeEngaged();
        }
        noteUsed(server, "rate:" + ticksPerSecond);
        push("rate", null, null);
        return status();
    }

    /**
     * Queues {@code n} lockstep ticks. Any thread. Requires frozen and not paused by a menu.
     *
     * @param timeoutMs 0 = no own timeout (wait=false / commands)
     */
    public CompletableFuture<JsonElement> step(MinecraftServer server, int n, boolean lockstep, boolean awaitFrame,
                                               JsonObject observe, OpContext opCtx, String origin, long timeoutMs,
                                               Consumer<JsonObject> onDone) throws OpException {
        requireGate(server);
        PracticeConfig.Tick c = cfg;
        if (n < 1 || n > c.maxStep) throw OpException.badRequest("n must be in [1, " + c.maxStep + "], got " + n);
        StepRequest r;
        synchronized (this) {
            if (!frozen) throw new OpException(OpException.CONFLICT, "not frozen: call tick.freeze first");
            ClientLink cl = client;
            if (cl != null && cl.paused()) {
                throw new OpException(OpException.CONFLICT, "the game is paused by a menu (close it, and consider pauseOnLostFocus:false)");
            }
            if (queue.size() >= MAX_QUEUED_REQUESTS) {
                throw new OpException(OpException.BUSY, "too many queued step requests (" + MAX_QUEUED_REQUESTS + ")");
            }
            r = new StepRequest(nextRequestId++, n, lockstep, awaitFrame, observe, opCtx, origin, onDone);
            queue.add(r);
        }
        if (timeoutMs > 0) {
            final long ms = Math.max(MIN_TIMEOUT_MS, Math.min(MAX_TIMEOUT_MS, timeoutMs));
            worker().schedule(() -> onTimeout(r, ms), ms, TimeUnit.MILLISECONDS);
        }
        return r.future;
    }

    /** Back to vanilla (unfrozen, 20 TPS); fails pending steps. Safe to call any time, any thread. */
    public void reset(String reason) {
        List<StepRequest> aborted;
        boolean wasActive;
        synchronized (this) {
            wasActive = frozen || tps != 20.0 || current != null || !queue.isEmpty();
            frozen = false;
            tps = 20.0;
            aborted = drainLocked();
            if (wasActive) clockResync = true;
            recomputeEngaged();
            if (wasActive) lastReset = reason;
        }
        failAll(aborted, "aborted: " + reason);
        if (wasActive) push("reset", reason, null);
    }

    /** TickStatus (PROTOCOL.md 6.1) plus diagnostics. Any thread. */
    public JsonObject status() {
        MinecraftServer server = ServerHolder.get();
        ClientLink cl = client;
        PracticeConfig.Tick c = cfg;
        JsonObject o = new JsonObject();
        synchronized (this) {
            o.addProperty("frozen", frozen);
            o.addProperty("tps", tps);
            o.addProperty("effective_tps", frozen ? 0.0 : 1000.0 / msPerTick());
            o.addProperty("stepping", current != null);
            o.addProperty("pending_steps", pendingTicksLocked());
            o.addProperty("queued_requests", queue.size() + (current == null ? 0 : 1));
            o.addProperty("phase", phase.name().toLowerCase(Locale.ROOT));
            o.addProperty("ticks_stepped", ticksStepped);
            o.addProperty("requests_completed", requestsCompleted);
            o.addProperty("degraded_ticks", degradedTicks);
            o.add("last_reset", lastReset == null ? JsonNull.INSTANCE : Json.of(lastReset));
        }
        o.add("server_tick", server == null ? JsonNull.INSTANCE : Json.of(server.getTicks()));
        o.add("client_tick", cl == null ? JsonNull.INSTANCE : Json.of(cl.clientTicks()));
        o.add("frame", cl == null ? JsonNull.INSTANCE : Json.of(cl.frames()));
        o.addProperty("client_attached", cl != null);
        o.add("client_available", cl == null ? JsonNull.INSTANCE : Json.of(cl.available()));
        o.add("client_paused", cl == null ? JsonNull.INSTANCE : Json.of(cl.paused()));
        o.add("gate", Json.of(SafetyGate.refusal(SafetyGate.Level.TICK, server)));
        o.addProperty("min_tps", c.minTps);
        o.addProperty("max_tps", c.maxTps);
        o.addProperty("max_step", c.maxStep);
        o.addProperty("implemented", true);
        return o;
    }

    // =========================================================================================
    // internals
    // =========================================================================================

    private void requireGate(MinecraftServer server) throws OpException {
        String refusal = SafetyGate.refusal(SafetyGate.Level.TICK, server);
        if (refusal != null) throw new OpException(refusal, SafetyGate.explain(refusal));
    }

    private void setPhase(Phase p) {
        phase = p;
        phaseSinceMs = System.currentTimeMillis();
        token++;
    }

    private int pendingTicksLocked() {
        int sum = current == null ? 0 : current.remaining();
        for (StepRequest r : queue) if (!r.finished()) sum += r.n;
        return sum;
    }

    /** Makes the next unfinished queued request current and begins its first tick. */
    private void startNextLocked(List<Runnable> after) {
        while (current == null && !queue.isEmpty()) {
            StepRequest r = queue.poll();
            if (r.finished()) continue;
            current = r;
            r.startNs = System.nanoTime();
        }
        if (current == null) {
            setPhase(Phase.IDLE);
            return;
        }
        beginTickLocked();
    }

    /** Begins the next tick of the current request: client first when lockstep is possible. */
    private void beginTickLocked() {
        ClientLink cl = client;
        if (current.lockstep && cl != null && cl.available()) {
            setPhase(Phase.CLIENT_GRANTED);
        } else {
            if (current.lockstep && cl != null) {
                current.degradedTicks++;
                degradedTicks++;
            }
            setPhase(Phase.SERVER_READY);
        }
    }

    /** Degrades a lockstep phase whose client went away so the server is never stuck. */
    private void checkStallLocked(List<Runnable> after) {
        if (phase != Phase.CLIENT_GRANTED && phase != Phase.CLIENT_RUNNING && phase != Phase.BARRIER
                && phase != Phase.FRAME_SYNC) {
            return;
        }
        if (System.currentTimeMillis() - phaseSinceMs < STALL_MS || current == null) return;
        ClientLink cl = client;
        boolean dead = cl == null || !cl.available() || cl.msSinceLastFrame() > CLIENT_DEAD_MS;
        if (!dead) return; // e.g. a pause menu: wait (the request's timeout still applies)
        if (phase == Phase.FRAME_SYNC) {
            finishCurrentLocked(null, after);
        } else {
            current.degradedTicks++;
            degradedTicks++;
            setPhase(Phase.SERVER_READY);
        }
    }

    /** Completes the current request (result already built) and starts the next one. */
    private void finishCurrentLocked(Long frame, List<Runnable> after) {
        final StepRequest r = current;
        current = null;
        setPhase(Phase.IDLE);
        if (r != null) {
            JsonObject res = r.result == null ? new JsonObject() : r.result;
            JsonObject step = res.has("step") && res.get("step").isJsonObject() ? res.getAsJsonObject("step") : res;
            if (r.awaitFrame) step.add("frame", frame == null ? JsonNull.INSTANCE : Json.of(frame));
            step.addProperty("wall_ms_elapsed", (System.nanoTime() - (r.startNs == 0 ? r.enqueuedNs : r.startNs)) / 1_000_000L);
            requestsCompleted++;
            final JsonObject done = res;
            final JsonObject pushMsg = step;
            // Completed on the tick worker thread: the oracle serialises the (possibly large)
            // result in its completion callback, which must not stall the server or render thread.
            // The result is plain JSON built earlier, so it references no live game state.
            after.add(() -> worker().execute(() -> {
                if (r.future.complete(done)) {
                    push("stepped", null, pushMsg);
                    if (r.onDone != null) {
                        try {
                            r.onDone.accept(done);
                        } catch (Throwable t) {
                            ModInfo.LOG.warn("[rsg-practice] tick step callback failed: {}", t.toString());
                        }
                    }
                }
            }));
        }
        if (frozen) startNextLocked(after);
    }

    private List<StepRequest> drainLocked() {
        List<StepRequest> out = new ArrayList<>();
        if (current != null) out.add(current);
        out.addAll(queue);
        current = null;
        queue.clear();
        setPhase(Phase.IDLE);
        return out;
    }

    private static void failAll(List<StepRequest> rs, String message) {
        for (StepRequest r : rs) {
            r.future.completeExceptionally(new OpException(OpException.CONFLICT, message + " (ran " + r.done + " of " + r.n + " ticks)"));
        }
    }

    private void onTimeout(StepRequest r, long ms) {
        if (r.finished()) return;
        int ran;
        synchronized (this) {
            ran = r.done;
            if (!queue.remove(r) && current == r && phase == Phase.CLIENT_GRANTED) {
                current = null;
                setPhase(Phase.IDLE); // the server loop starts the next request
            }
            // otherwise a tick is in flight; afterServerTick sees finished() and stops there
        }
        r.future.completeExceptionally(new OpException(OpException.TIMEOUT,
                "tick step timed out after " + ms + " ms; ran " + ran + " of " + r.n + " ticks, the rest were cancelled"));
    }

    /** Daemon thread for step timeouts and future completion. */
    private ScheduledExecutorService worker() {
        ScheduledExecutorService t = worker;
        if (t == null) {
            synchronized (this) {
                t = worker;
                if (t == null) {
                    t = Executors.newSingleThreadScheduledExecutor(rn -> {
                        Thread th = new Thread(rn, "rsgp-tick-worker");
                        th.setDaemon(true);
                        return th;
                    });
                    worker = t;
                }
            }
        }
        return t;
    }

    private void noteUsed(MinecraftServer server, String detail) {
        PracticeContext c = ctx;
        if (c == null || server == null) return;
        if (server.isOnThread()) {
            c.noteFeatureUsed(server, "tick", detail);
        } else {
            server.execute(() -> c.noteFeatureUsed(server, "tick", detail));
        }
    }

    /** Tick channel push: {kind, server_tick, client_tick, tps, pending_steps, frozen, reason?, ...extra}. */
    private void push(String kind, String reason, JsonObject extra) {
        if (!Streams.hasSubscribers(Channel.TICK)) return;
        MinecraftServer server = ServerHolder.get();
        ClientLink cl = client;
        JsonObject m = new JsonObject();
        m.addProperty("kind", kind);
        m.add("server_tick", server == null ? JsonNull.INSTANCE : Json.of(server.getTicks()));
        m.add("client_tick", cl == null ? JsonNull.INSTANCE : Json.of(cl.clientTicks()));
        m.addProperty("tps", tps);
        m.addProperty("frozen", frozen);
        synchronized (this) {
            m.addProperty("pending_steps", pendingTicksLocked());
        }
        if (reason != null) m.addProperty("reason", reason);
        if (extra != null) m.add("step", extra);
        Streams.publish(Channel.TICK, m);
    }

    private static void runAll(List<Runnable> rs) {
        for (Runnable r : rs) r.run();
    }
}
