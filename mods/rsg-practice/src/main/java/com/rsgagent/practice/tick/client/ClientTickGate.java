package com.rsgagent.practice.tick.client;

import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.tick.ClientLink;
import com.rsgagent.practice.tick.TickController;
import io.netty.channel.Channel;
import io.netty.channel.local.LocalChannel;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.network.ClientPlayNetworkHandler;
import net.minecraft.client.render.RenderTickCounter;
import net.minecraft.network.ClientConnection;
import net.minecraft.server.integrated.IntegratedServer;

import java.lang.reflect.Field;

/**
 * Client half of lockstep stepping (physical client only). Installed by
 * {@code TickComponent#initClient} only when {@code dev_mode} and {@code tick.enabled} are set
 * in the config file at startup; otherwise {@link #INSTANCE} stays null and every hook returns
 * at once, leaving the client vanilla.
 *
 * <p>{@code mixin.tick.client.RenderTickCounterMixin} calls {@link #onFrameStart(Object)} at the
 * head of {@code RenderTickCounter#beginRenderTick} for the client's own counter. While frozen,
 * the frame runs {@link #grantTicks()} client ticks (0, or 1 for a lockstep step) and holds
 * {@code tickDelta} at 1 so the frame shows exactly the state after the last client tick. At a
 * non-vanilla rate the counter uses {@code 1000 / tps} ms per client tick.
 *
 * <p>After a granted client tick (END_CLIENT_TICK) this class sends the barrier marker through
 * the client channel's event loop, the server channel's event loop and the server task queue,
 * so the server tick runs after the packets that client tick sent. Frame sync goes the other
 * way: server channel loop, client channel loop, client task queue, then the next frame start.
 *
 * <p>Owner: tick.
 */
public final class ClientTickGate implements ClientLink {
    private static volatile ClientTickGate INSTANCE;
    private static volatile Field channelField;
    private static volatile boolean channelFieldResolved;
    private static volatile Field peerField;
    private static volatile boolean peerFieldResolved;

    private final TickController controller;
    private volatile MinecraftClient mcRef;
    private volatile Object mainCounter;
    private volatile boolean counterResolved;

    private volatile boolean available;
    private volatile boolean paused;
    private volatile long lastFrameNs;
    private volatile long clientTicks;
    private volatile long frames;
    private volatile Channel channel;

    /** Frame-sync marker state (render thread only). */
    private long syncToken;
    private long syncFrame = -1;

    private ClientTickGate(TickController controller) {
        this.controller = controller;
    }

    /** The client instance (resolved lazily: the entrypoint may run while it is being constructed). */
    private MinecraftClient mc() {
        MinecraftClient m = mcRef;
        if (m == null) {
            m = MinecraftClient.getInstance();
            mcRef = m;
        }
        return m;
    }

    public static void init(TickController c) {
        ClientTickGate g = new ClientTickGate(c);
        ClientTickEvents.END_CLIENT_TICK.register(client -> g.onEndClientTick());
        INSTANCE = g;
        c.setClientLink(g);
        ModInfo.LOG.info("[rsg-practice] tick control client lockstep installed (training only)");
    }

    // =========================================================================================
    // mixin entry points (render thread)
    // =========================================================================================

    /**
     * Called at the head of every {@code beginRenderTick}. Records the frame for the client's own
     * counter and reports whether tick control overrides this frame's tick count.
     */
    public static boolean onFrameStart(Object counter) {
        ClientTickGate g = INSTANCE;
        if (g == null || !g.isMainCounter(counter)) return false;
        g.frameStart();
        // Only while the client plays in this game's own integrated world: on the title screen,
        // in a loading screen or connected to a remote server the client ticks vanilla, whatever
        // state the (server-side) controller is in.
        return g.available && g.controller.clientEngaged();
    }

    public static boolean frozen() {
        ClientTickGate g = INSTANCE;
        return g != null && g.controller.isFrozen();
    }

    /** Milliseconds per client tick at the current rate. */
    public static float clientMsPerTick() {
        ClientTickGate g = INSTANCE;
        return g == null ? 50.0F : g.controller.clientMsPerTick();
    }

    /** Client ticks this frozen frame may run: 1 when a lockstep tick is granted, else 0. */
    public static int grantTicks() {
        ClientTickGate g = INSTANCE;
        if (g == null || g.paused || !g.available) return 0;
        return g.controller.clientTryBeginTick();
    }

    // =========================================================================================
    // ClientLink (any thread)
    // =========================================================================================

    @Override
    public boolean available() {
        return available;
    }

    @Override
    public boolean paused() {
        return paused;
    }

    @Override
    public long msSinceLastFrame() {
        long t = lastFrameNs;
        return t == 0 ? Long.MAX_VALUE : (System.nanoTime() - t) / 1_000_000L;
    }

    @Override
    public long clientTicks() {
        return clientTicks;
    }

    @Override
    public long frames() {
        return frames;
    }

    /** Server thread: route a marker behind every packet sent so far, then wait for a frame. */
    @Override
    public boolean requestFrameSync(long token) {
        final Channel ch = channel;
        if (!(ch instanceof LocalChannel)) return false;
        final Channel peer = peerOf(ch);
        if (peer == null) return false;
        final MinecraftClient mc = mc();
        if (mc == null) return false;
        final Runnable toClient = () -> mc.execute(() -> markFrameSync(token));
        peer.eventLoop().execute(() -> ch.eventLoop().execute(toClient));
        return true;
    }

    // =========================================================================================
    // internals
    // =========================================================================================

    private void frameStart() {
        long f = ++frames; // render thread is the only writer
        MinecraftClient mc = mc();
        lastFrameNs = System.nanoTime();
        ClientPlayNetworkHandler nh = mc.getNetworkHandler();
        IntegratedServer srv = mc.getServer();
        available = mc.world != null && nh != null && srv != null && mc.isIntegratedServerRunning();
        paused = mc.isPaused();
        channel = nh == null ? null : channelOf(nh.getConnection());
        if (syncToken != 0 && f > syncFrame) {
            long t = syncToken;
            long shown = syncFrame;
            syncToken = 0;
            syncFrame = -1;
            controller.onFrameShown(t, shown);
        }
    }

    /** Runs on the render thread in runTasks, after the packets of the step were applied. */
    private void markFrameSync(long token) {
        syncToken = token;
        syncFrame = frames; // this frame already started; it renders the post-step state
    }

    private void onEndClientTick() {
        clientTicks++;
        long tok = controller.onClientTickEnd();
        if (tok != 0L) startBarrier(tok);
    }

    /** Render thread, right after a granted client tick. */
    private void startBarrier(long tok) {
        final IntegratedServer srv = mc().getServer();
        if (srv == null) return; // the controller's stall check degrades the step
        final Runnable toServer = () -> srv.execute(() -> controller.onBarrierReached(tok));
        final Channel ch = channel;
        if (ch instanceof LocalChannel) {
            ch.eventLoop().execute(() -> {
                Channel peer = peerOf(ch);
                if (peer != null) {
                    peer.eventLoop().execute(toServer);
                } else {
                    toServer.run();
                }
            });
        } else {
            // No local channel (should not happen for the integrated host): best effort ordering.
            toServer.run();
        }
    }

    private boolean isMainCounter(Object counter) {
        if (!counterResolved) {
            Object found = null;
            try {
                for (Field f : MinecraftClient.class.getDeclaredFields()) {
                    if (f.getType() == RenderTickCounter.class && !java.lang.reflect.Modifier.isStatic(f.getModifiers())) {
                        f.setAccessible(true);
                        found = f.get(mc());
                        break;
                    }
                }
            } catch (Throwable t) {
                ModInfo.LOG.warn("[rsg-practice] could not resolve the client render tick counter: {}", t.toString());
            }
            if (found != null) {
                mainCounter = found;
                counterResolved = true;
            } else {
                return false;
            }
        }
        return counter == mainCounter;
    }

    /**
     * The other end of a netty {@link LocalChannel} (the server side of the integrated host's
     * connection). Netty 4.1.25, bundled with 1.16.1, keeps it in the private field "peer".
     */
    static Channel peerOf(Channel ch) {
        if (!(ch instanceof LocalChannel)) return null;
        Field f = peerField;
        if (!peerFieldResolved) {
            synchronized (ClientTickGate.class) {
                if (!peerFieldResolved) {
                    try {
                        Field cand = LocalChannel.class.getDeclaredField("peer");
                        cand.setAccessible(true);
                        peerField = cand;
                    } catch (Throwable t) {
                        ModInfo.LOG.warn("[rsg-practice] could not resolve LocalChannel#peer: {}", t.toString());
                    }
                    peerFieldResolved = true;
                }
            }
            f = peerField;
        }
        if (f == null) return null;
        try {
            return (Channel) f.get(ch);
        } catch (IllegalAccessException e) {
            return null;
        }
    }

    /** The netty channel of a connection, found by type (works with yarn and intermediary names). */
    static Channel channelOf(ClientConnection conn) {
        if (conn == null) return null;
        Field f = channelField;
        if (!channelFieldResolved) {
            synchronized (ClientTickGate.class) {
                if (!channelFieldResolved) {
                    try {
                        for (Field cand : ClientConnection.class.getDeclaredFields()) {
                            if (Channel.class.isAssignableFrom(cand.getType())
                                    && !java.lang.reflect.Modifier.isStatic(cand.getModifiers())) {
                                cand.setAccessible(true);
                                f = cand;
                                break;
                            }
                        }
                    } catch (Throwable t) {
                        ModInfo.LOG.warn("[rsg-practice] could not resolve ClientConnection#channel: {}", t.toString());
                    }
                    channelField = f;
                    channelFieldResolved = true;
                }
            }
            f = channelField;
        }
        if (f == null) return null;
        try {
            return (Channel) f.get(conn);
        } catch (IllegalAccessException e) {
            return null;
        }
    }
}
