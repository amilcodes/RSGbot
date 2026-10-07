package com.rsgagent.practice.oracle;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Announcer;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.api.Channel;
import com.rsgagent.practice.core.api.Streams;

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
 * Localhost-only NDJSON server (PROTOCOL.md sections 1-4).
 *
 * <ul>
 *   <li>{@code ServerSocket} bound to the loopback address on {@code oracle.port}; the bind
 *       address is not configurable. Accepted sockets whose peer is not loopback are closed
 *       without a reply. At most {@code oracle.max_clients} sessions; extra connections get one
 *       {@code busy} error frame.</li>
 *   <li>Threads: one daemon acceptor ({@code rsgp-oracle-accept}), one daemon timer
 *       ({@code rsgp-oracle-timer}: request timeouts and the sentinel watchdog), and per session a
 *       reader and a writer ({@link OracleSession}).</li>
 *   <li>{@link Streams.Transport}: {@link #publish} fans out to subscribed sessions without
 *       blocking the calling (game) thread.</li>
 *   <li>Safety: if the ruleset sentinel appears while running, every session is closed with
 *       {@code ruleset_run} and the server stops listening for good.</li>
 * </ul>
 *
 * <p>Owner: oracle.
 */
public final class OracleServer implements Streams.Transport {
    private final PracticeConfig config;
    private final List<OracleSession> sessions = new CopyOnWriteArrayList<>();
    private final AtomicInteger sessionCounter = new AtomicInteger();
    final ScheduledExecutorService timer = Executors.newSingleThreadScheduledExecutor(r -> {
        Thread t = new Thread(r, "rsgp-oracle-timer");
        t.setDaemon(true);
        return t;
    });
    private volatile ServerSocket socket;
    private volatile boolean shutdown;
    private volatile String lastError;

    public OracleServer(PracticeConfig config) {
        this.config = config;
    }

    PracticeConfig config() {
        return config;
    }

    public void start() {
        try {
            // Explicitly IPv4 127.0.0.1 (what the docs and the Python clients use).
            // InetAddress.getLoopbackAddress() is ::1 under -Djava.net.preferIPv6Addresses=true.
            InetAddress loopback = InetAddress.getByAddress("localhost", new byte[]{127, 0, 0, 1});
            ServerSocket ss = new ServerSocket();
            ss.setReuseAddress(true);
            ss.bind(new InetSocketAddress(loopback, config.oracle.port), 16);
            socket = ss;
        } catch (IOException e) {
            lastError = e.toString();
            ModInfo.LOG.error("[rsg-practice] oracle could not bind 127.0.0.1:{}: {}", config.oracle.port, e.toString());
            return;
        }
        Thread t = new Thread(this::acceptLoop, "rsgp-oracle-accept");
        t.setDaemon(true);
        t.start();
        timer.scheduleWithFixedDelay(this::watchdog, 1, 1, TimeUnit.SECONDS);
        updateFlag();
        ModInfo.LOG.warn("[rsg-practice] oracle listening on 127.0.0.1:{} (token required; DEV/TRAINING/VALIDATION ONLY)",
                config.oracle.port);
    }

    private void acceptLoop() {
        while (!shutdown) {
            Socket s;
            try {
                s = socket.accept();
            } catch (IOException e) {
                if (!shutdown) {
                    lastError = e.toString();
                    ModInfo.LOG.warn("[rsg-practice] oracle accept failed: {}", e.toString());
                }
                break;
            }
            try {
                if (!s.getInetAddress().isLoopbackAddress()) {
                    ModInfo.LOG.warn("[rsg-practice] oracle refused non-loopback peer {}", s.getInetAddress());
                    closeQuietly(s);
                    continue;
                }
                String refusal = SafetyGate.rulesetSentinelPresent() ? SafetyGate.RULESET_RUN : null;
                if (refusal != null) {
                    rejectRaw(s, refusal, SafetyGate.explain(refusal));
                    continue;
                }
                if (sessions.size() >= config.oracle.maxClients) {
                    rejectRaw(s, "busy", "too many sessions (max_clients=" + config.oracle.maxClients + ")");
                    continue;
                }
                s.setTcpNoDelay(true);
                OracleSession sess = new OracleSession(this, s, "s" + sessionCounter.incrementAndGet());
                sessions.add(sess);
                sess.start();
            } catch (IOException | RuntimeException e) {
                ModInfo.LOG.warn("[rsg-practice] oracle session setup failed: {}", e.toString());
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
                ModInfo.LOG.error("[rsg-practice] ruleset sentinel appeared: closing the oracle for good");
                stop(SafetyGate.RULESET_RUN, SafetyGate.explain(SafetyGate.RULESET_RUN));
            }
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] oracle watchdog: {}", t.toString());
        }
    }

    public void stop() {
        stop("shutdown", "oracle stopped");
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
        for (OracleSession s : sessions) s.fail(code, message);
        timer.shutdown();
        Announcer.setFlag("oracle", "off");
    }

    void removed(OracleSession s) {
        sessions.remove(s);
        updateFlag();
        com.rsgagent.practice.core.api.SessionHooks.fireClosed(s.id());
    }

    void updateFlag() {
        if (shutdown) return;
        Announcer.setFlag("oracle", String.valueOf(clientCount()));
    }

    public boolean isListening() {
        ServerSocket ss = socket;
        return !shutdown && ss != null && ss.isBound() && !ss.isClosed();
    }

    /** Authenticated sessions. */
    public int clientCount() {
        int n = 0;
        for (OracleSession s : sessions) if (s.isAuthenticated()) n++;
        return n;
    }

    public String lastError() {
        return lastError;
    }

    public JsonObject sessionsJson() {
        JsonObject o = new JsonObject();
        for (OracleSession s : sessions) o.add(s.id(), s.describe());
        return o;
    }

    @Override
    public void publish(Channel channel, JsonObject message) {
        if (shutdown || message == null) return;
        for (OracleSession s : sessions) s.push(channel, message);
    }

    @Override
    public boolean hasSubscribers(Channel channel) {
        if (shutdown) return false;
        for (OracleSession s : sessions) if (s.isSubscribed(channel)) return true;
        return false;
    }
}
