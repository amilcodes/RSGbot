package com.rsgagent.practice.frame;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Announcer;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.SafetyGate;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * The frame socket (PROTOCOL.md section 15): a sibling of the oracle on {@code 127.0.0.1},
 * {@code frame_export.port} (default {@code oracle.port + 1}), authenticated with the same token
 * ({@code hello}, constant-time compare, 5 s deadline), carrying JSON header lines each optionally
 * followed by raw pixel bytes. Binary frames get their own socket so a 15 MB frame never delays
 * the oracle's events, acks and input heartbeats.
 *
 * <p>Same transport rules as the oracle: loopback bind and peers only, {@code max_clients}, and the
 * ruleset sentinel closes everything for good. The per-request gate is {@code FRAME_EXPORT}.
 *
 * <p>Owner: frame.
 */
public final class FrameServer {
    private final PracticeConfig config;
    private final FrameStore store;
    private final FrameStatusSource status;
    private final List<FrameSession> sessions = new CopyOnWriteArrayList<>();
    private final AtomicInteger counter = new AtomicInteger();
    final ScheduledExecutorService timer = Executors.newSingleThreadScheduledExecutor(r -> {
        Thread t = new Thread(r, "rsgp-frame-timer");
        t.setDaemon(true);
        return t;
    });
    private volatile ServerSocket socket;
    private volatile boolean shutdown;
    private volatile String lastError;
    private volatile java.util.function.Consumer<String> featureNote;

    /** Capture-side status for {@code frame.status} and timeout diagnostics (the client half). */
    public interface FrameStatusSource {
        JsonObject captureStatus();
    }

    public FrameServer(PracticeConfig config, FrameStore store, FrameStatusSource status) {
        this.config = config;
        this.store = store;
        this.status = status;
    }

    PracticeConfig config() {
        return config;
    }

    /** Called once per session with its id when it first receives a frame (the world marker records it). */
    public void setFeatureNote(java.util.function.Consumer<String> note) {
        this.featureNote = note;
    }

    void noteUse(String sessionId) {
        java.util.function.Consumer<String> n = featureNote;
        if (n == null) return;
        try {
            n.accept(sessionId);
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] frame export: recording the feature failed: {}", t.toString());
        }
    }

    FrameStore store() {
        return store;
    }

    JsonObject captureStatus() {
        try {
            return status == null ? new JsonObject() : status.captureStatus();
        } catch (Throwable t) {
            return Json.obj("error", t.toString());
        }
    }

    public int port() {
        return config.frameExport.effectivePort(config.oracle.port);
    }

    public void start() {
        int port = port();
        try {
            InetAddress loopback = InetAddress.getByAddress("localhost", new byte[]{127, 0, 0, 1});
            ServerSocket ss = new ServerSocket();
            ss.setReuseAddress(true);
            ss.bind(new InetSocketAddress(loopback, port), 8);
            socket = ss;
        } catch (IOException e) {
            lastError = e.toString();
            ModInfo.LOG.error("[rsg-practice] frame export could not bind 127.0.0.1:{}: {}", port, e.toString());
            return;
        }
        Thread t = new Thread(this::acceptLoop, "rsgp-frame-accept");
        t.setDaemon(true);
        t.start();
        timer.scheduleWithFixedDelay(this::watchdog, 1, 1, TimeUnit.SECONDS);
        ModInfo.LOG.warn("[rsg-practice] frame export listening on 127.0.0.1:{} (token required; TRAINING/PRACTICE ONLY)", port);
    }

    private void acceptLoop() {
        while (!shutdown) {
            Socket s;
            try {
                s = socket.accept();
            } catch (IOException e) {
                if (!shutdown) {
                    lastError = e.toString();
                    ModInfo.LOG.warn("[rsg-practice] frame export accept failed: {}", e.toString());
                }
                break;
            }
            try {
                if (!s.getInetAddress().isLoopbackAddress()) {
                    ModInfo.LOG.warn("[rsg-practice] frame export refused non-loopback peer {}", s.getInetAddress());
                    closeQuietly(s);
                    continue;
                }
                if (SafetyGate.rulesetSentinelPresent()) {
                    rejectRaw(s, SafetyGate.RULESET_RUN, SafetyGate.explain(SafetyGate.RULESET_RUN));
                    continue;
                }
                if (sessions.size() >= config.frameExport.maxClients) {
                    rejectRaw(s, "busy", "too many frame sessions (frame_export.max_clients=" + config.frameExport.maxClients + ")");
                    continue;
                }
                s.setTcpNoDelay(true);
                try {
                    s.setSendBufferSize(4 << 20);
                } catch (IOException ignored) {
                    // best effort
                }
                FrameSession sess = new FrameSession(this, s, "f" + counter.incrementAndGet());
                sessions.add(sess);
                sess.start();
            } catch (IOException | RuntimeException e) {
                ModInfo.LOG.warn("[rsg-practice] frame session setup failed: {}", e.toString());
                closeQuietly(s);
            }
        }
    }

    private static void rejectRaw(Socket s, String code, String message) {
        try {
            s.setSoTimeout(1000);
            OutputStream out = s.getOutputStream();
            String line = Json.WIRE.toJson(Json.obj("type", "error", "code", code, "message", message)) + "\n";
            out.write(line.getBytes(StandardCharsets.UTF_8));
            out.flush();
        } catch (IOException ignored) {
            // best effort
        } finally {
            closeQuietly(s);
        }
    }

    static void closeQuietly(Socket s) {
        try {
            s.close();
        } catch (IOException ignored) {
            // nothing to do
        }
    }

    private void watchdog() {
        try {
            if (!shutdown && SafetyGate.rulesetSentinelPresent()) {
                ModInfo.LOG.error("[rsg-practice] ruleset sentinel appeared: closing frame export for good");
                stop(SafetyGate.RULESET_RUN, SafetyGate.explain(SafetyGate.RULESET_RUN));
            }
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] frame export watchdog: {}", t.toString());
        }
    }

    public void stop() {
        stop("shutdown", "frame export stopped");
    }

    void stop(String code, String message) {
        shutdown = true;
        ServerSocket ss = socket;
        if (ss != null) {
            try {
                ss.close();
            } catch (IOException ignored) {
                // closing anyway
            }
        }
        for (FrameSession s : sessions) s.fail(code, message);
        timer.shutdown();
        Announcer.setFlag("frames", null);
    }

    void authenticated() {
        updateFlag();
    }

    void removed(FrameSession s) {
        sessions.remove(s);
        store.unwant(s.id() + ":");
        updateFlag();
    }

    private void updateFlag() {
        if (shutdown) return;
        int n = clientCount();
        // Disclosure on the F3 tag line while an agent reads frames from the client.
        Announcer.setFlag("frames", n > 0 ? "MOD" : null);
    }

    public boolean isListening() {
        ServerSocket ss = socket;
        return !shutdown && ss != null && ss.isBound() && !ss.isClosed();
    }

    public int clientCount() {
        int n = 0;
        for (FrameSession s : sessions) if (s.isAuthenticated()) n++;
        return n;
    }

    public String lastError() {
        return lastError;
    }

    public JsonObject sessionsJson() {
        JsonObject o = new JsonObject();
        for (FrameSession s : sessions) o.add(s.id(), s.describe());
        return o;
    }
}
