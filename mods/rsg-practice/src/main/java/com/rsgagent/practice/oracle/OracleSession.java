package com.rsgagent.practice.oracle;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonParseException;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.ServerHolder;
import com.rsgagent.practice.core.Threads;
import com.rsgagent.practice.core.api.Channel;
import com.rsgagent.practice.core.api.OpContext;
import com.rsgagent.practice.core.api.OpException;
import com.rsgagent.practice.core.api.OpRegistry;
import com.rsgagent.practice.core.api.OpSpec;
import net.minecraft.server.MinecraftServer;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayDeque;
import java.util.Collections;
import java.util.EnumMap;
import java.util.EnumSet;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * One oracle connection (PROTOCOL.md sections 2-4): hello/auth, the session ops
 * ({@code hello, subscribe, unsubscribe, clock.sync, bye}), dispatch of registry ops with the
 * per-request safety gate, request timeouts, and the bounded outbound queue.
 *
 * <p>Threads: a reader ({@code rsgp-oracle-<id>-read}) parses lines and dispatches; it never
 * blocks on game work, so requests pipeline and responses may arrive out of order. A writer
 * ({@code rsgp-oracle-<id>-write}) drains the outbox and serialises pushes. Game state is touched
 * only on the owning thread ({@code Threads.server}, the client bridge).
 *
 * <p>Backpressure: responses, progress and non-label pushes share a queue of
 * {@code oracle.send_queue} frames; overflow closes the session with {@code slow_consumer}
 * (silent event loss would corrupt scoring). Label pushes have their own queue of the same size
 * that drops the oldest frame; the next label frame carries {@code "dropped": n}.
 *
 * <p>Owner: oracle.
 */
final class OracleSession {
    private static final int HELLO_TIMEOUT_MS = 5000;
    /** Max bytes of the (unauthenticated) hello line. */
    private static final int HELLO_MAX_BYTES = 8192;
    /** Max requests in flight per session before answering busy. */
    private static final int MAX_PENDING = 256;
    private static final Channel[] CHANNELS = Channel.values();

    private final OracleServer server;
    private final Socket socket;
    private final String id;
    private final PracticeConfig cfg;
    private final Outbox outbox;
    private final AtomicInteger pending = new AtomicInteger();
    private final Set<CompletableFuture<?>> inflight = ConcurrentHashMap.newKeySet();
    private final long connectedAt = System.currentTimeMillis();
    private volatile boolean authenticated;
    private volatile String role;
    private volatile String clientName;
    private volatile Subs subs = Subs.NONE;

    OracleSession(OracleServer server, Socket socket, String id) {
        this.server = server;
        this.socket = socket;
        this.id = id;
        this.cfg = server.config();
        this.outbox = new Outbox(cfg.oracle.sendQueue);
    }

    String id() {
        return id;
    }

    boolean isAuthenticated() {
        return authenticated;
    }

    boolean isSubscribed(Channel ch) {
        return authenticated && subs.channels.contains(ch);
    }

    JsonObject describe() {
        JsonArray chans = new JsonArray();
        for (Channel c : subs.channels) chans.add(c.wire);
        return Json.obj("authenticated", authenticated, "role", role, "client", clientName,
                "subscribed", chans, "pending", pending.get(), "connected_at_ms", connectedAt);
    }

    void start() {
        // Hard deadline for authentication. The socket read timeout alone resets on every byte,
        // so a peer trickling bytes could hold one of the max_clients slots indefinitely.
        try {
            server.timer.schedule(() -> {
                if (!authenticated) fail("unauthorized", "hello not completed within " + HELLO_TIMEOUT_MS + " ms");
            }, HELLO_TIMEOUT_MS, TimeUnit.MILLISECONDS);
        } catch (RuntimeException e) {
            // timer shut down: the server is stopping and closes every session itself
        }
        Thread r = new Thread(this::readLoop, "rsgp-oracle-" + id + "-read");
        r.setDaemon(true);
        Thread w = new Thread(this::writeLoop, "rsgp-oracle-" + id + "-write");
        w.setDaemon(true);
        w.start();
        r.start();
    }

    // ------------------------------------------------------------------------------------------
    // outbound
    // ------------------------------------------------------------------------------------------

    /** Called from any thread (usually a game thread). Never blocks. */
    void push(Channel ch, JsonObject msg) {
        if (!authenticated) return;
        Subs s = subs;
        if (!s.channels.contains(ch)) return;
        Set<String> filter = s.filters.get(ch);
        if (filter != null) {
            JsonElement key = msg.get(ch == Channel.EVENTS ? "event" : "kind");
            if (key == null || !key.isJsonPrimitive() || !filter.contains(key.getAsString())) return;
        }
        if (ch == Channel.LABELS) {
            outbox.offerLabel(msg);
        } else if (!outbox.offer(Frame.push(ch, msg))) {
            fail("slow_consumer", "send queue overflow (" + cfg.oracle.sendQueue + " frames) on channel " + ch.wire);
        }
    }

    private void send(String line) {
        if (!outbox.offer(Frame.text(line))) {
            fail("slow_consumer", "send queue overflow (" + cfg.oracle.sendQueue + " frames)");
        }
    }

    /** Session-level error frame, then close. Any thread. */
    void fail(String code, String message) {
        if (!outbox.fail(errorFrame(code, message))) return; // already failing
        // The writer writes the error frame and closes the socket (which unblocks the reader).
        // If the writer is stuck on a peer that stopped reading, force the close shortly after.
        try {
            server.timer.schedule(() -> OracleServer.closeQuietly(socket), 2, TimeUnit.SECONDS);
        } catch (RuntimeException e) {
            OracleServer.closeQuietly(socket);
        }
    }

    private void writeLoop() {
        long[] seq = new long[CHANNELS.length];
        try (OutputStream out = new BufferedOutputStream(socket.getOutputStream(), 1 << 16)) {
            while (true) {
                Frame f = outbox.take();
                if (f == null) break;
                String line;
                if (f.text != null) {
                    line = f.text;
                } else {
                    long n = ++seq[f.ch.ordinal()];
                    JsonObject msg = f.msg;
                    if (f.dropped > 0) {
                        JsonObject copy = new JsonObject();
                        for (Map.Entry<String, JsonElement> e : msg.entrySet()) copy.add(e.getKey(), e.getValue());
                        copy.addProperty("dropped", f.dropped);
                        msg = copy;
                    }
                    String body;
                    try {
                        body = Json.WIRE.toJson(msg);
                    } catch (RuntimeException e) {
                        body = Json.WIRE.toJson(Json.obj("serialization_error", e.toString()));
                    }
                    line = "{\"type\":\"push\",\"ch\":\"" + f.ch.wire + "\",\"seq\":" + n + ",\"msg\":" + body + "}";
                }
                out.write(line.getBytes(StandardCharsets.UTF_8));
                out.write('\n');
                if (outbox.isEmpty()) out.flush();
            }
            String fatal = outbox.fatal();
            if (fatal != null) {
                out.write(fatal.getBytes(StandardCharsets.UTF_8));
                out.write('\n');
                out.flush();
            }
        } catch (IOException e) {
            // peer went away
        } finally {
            OracleServer.closeQuietly(socket);
        }
    }

    // ------------------------------------------------------------------------------------------
    // inbound
    // ------------------------------------------------------------------------------------------

    private void readLoop() {
        // The input stream is deliberately not closed here: closing it closes the socket before the
        // writer has flushed a final error frame. The writer closes the socket when it exits.
        try {
            InputStream in = new BufferedInputStream(socket.getInputStream(), 1 << 16);
            socket.setSoTimeout(HELLO_TIMEOUT_MS);
            String first;
            try {
                first = readLine(in);
            } catch (SocketTimeoutException e) {
                fail("unauthorized", "hello not received within " + HELLO_TIMEOUT_MS + " ms");
                return;
            }
            if (first == null) return;
            if (!hello(first)) return;
            socket.setSoTimeout(0);
            while (!outbox.isClosed()) {
                String line = readLine(in);
                if (line == null) break;
                if (line.trim().isEmpty()) continue;
                try {
                    handle(line);
                } catch (RuntimeException e) {
                    ModInfo.LOG.warn("[rsg-practice] oracle {}: request handling failed", id, e);
                    send(errorFrame("internal", e.toString()));
                }
            }
        } catch (LineTooLong e) {
            fail(OpException.BAD_REQUEST, "line exceeds max_line_bytes (" + cfg.oracle.maxLineBytes + ")");
        } catch (IOException e) {
            // closed
        } finally {
            outbox.closeGracefully();
            for (CompletableFuture<?> f : inflight) f.cancel(false);
            server.removed(this);
            if (authenticated) ModInfo.LOG.info("[rsg-practice] oracle session {} ({}) closed", id, role);
        }
    }

    private static final class LineTooLong extends IOException {
        LineTooLong() {
            super("line too long");
        }
    }

    /** One '\n'-terminated UTF-8 line (a trailing '\r' is dropped); null at EOF. */
    private String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream buf = new ByteArrayOutputStream(256);
        // Before authentication only a small hello line is accepted.
        int max = authenticated ? cfg.oracle.maxLineBytes : Math.min(cfg.oracle.maxLineBytes, HELLO_MAX_BYTES);
        while (true) {
            int b = in.read();
            if (b < 0) {
                return buf.size() == 0 ? null : buf.toString("UTF-8");
            }
            if (b == '\n') break;
            if (buf.size() >= max) throw new LineTooLong();
            buf.write(b);
        }
        String s = buf.toString("UTF-8");
        if (s.endsWith("\r")) s = s.substring(0, s.length() - 1);
        return s;
    }

    private boolean hello(String line) {
        JsonObject req;
        try {
            req = Json.parseObject(line);
        } catch (RuntimeException e) {
            fail("unauthorized", "first line must be a hello request");
            return false;
        }
        JsonElement rid = req.get("id");
        if (!"hello".equals(Json.str(req, "op", null))) {
            fail("unauthorized", "hello must be the first request");
            return false;
        }
        JsonObject args = Json.o(req, "args");
        String token = strOrEmpty(args, "token");
        String expected = cfg.oracle.token == null ? "" : cfg.oracle.token;
        boolean ok = !expected.isEmpty() && MessageDigest.isEqual(
                token.getBytes(StandardCharsets.UTF_8), expected.getBytes(StandardCharsets.UTF_8));
        if (!ok) {
            ModInfo.LOG.warn("[rsg-practice] oracle {}: rejected hello with a wrong or missing token", id);
            fail("unauthorized", "wrong or missing token");
            return false;
        }
        JsonElement proto = args.get("protocol");
        int major;
        try {
            major = proto == null || proto.isJsonNull() ? -1 : (int) Math.floor(proto.getAsDouble());
        } catch (RuntimeException e) {
            major = -1;
        }
        if (major != ModInfo.PROTOCOL_VERSION) {
            fail("protocol_mismatch", "server speaks protocol " + ModInfo.PROTOCOL_VERSION + ", client sent " + proto);
            return false;
        }
        role = strOrEmpty(args, "role");
        clientName = strOrEmpty(args, "client");
        authenticated = true;
        server.updateFlag();
        ModInfo.LOG.info("[rsg-practice] oracle session {} authenticated (role={}, client={})", id, role, clientName);

        MinecraftServer mc = ServerHolder.get();
        JsonArray channels = new JsonArray();
        for (Channel c : CHANNELS) channels.add(c.wire);
        JsonArray ops = new JsonArray();
        for (OpSpec s : OpRegistry.all()) ops.add(s.name);
        JsonObject result = Json.obj(
                "session", id,
                "protocol", ModInfo.PROTOCOL_VERSION,
                "mod_version", ModInfo.version(),
                "minecraft_version", ModInfo.GAME_VERSION,
                "dev_mode", SafetyGate.devMode(),
                "world_loaded", mc != null,
                "gate", gates(mc),
                "channels", channels,
                "ops", ops,
                "session_ops", Json.of(java.util.Arrays.asList("hello", "subscribe", "unsubscribe", "clock.sync", "bye")),
                "server_wall_ms", System.currentTimeMillis(),
                "server_mono_ns", System.nanoTime());
        send(okFrame(rid, result));
        return true;
    }

    static JsonObject gates(MinecraftServer mc) {
        return Json.obj(
                "read", SafetyGate.refusal(SafetyGate.Level.READ, mc),
                "mutate", SafetyGate.refusal(SafetyGate.Level.MUTATE, mc),
                "tick", SafetyGate.refusal(SafetyGate.Level.TICK, mc),
                "remote_input", SafetyGate.refusal(SafetyGate.Level.REMOTE_INPUT, mc),
                "frame_export", SafetyGate.refusal(SafetyGate.Level.FRAME_EXPORT, mc));
    }

    private static String strOrEmpty(JsonObject o, String k) {
        JsonElement e = o.get(k);
        return e != null && e.isJsonPrimitive() ? e.getAsString() : "";
    }

    private void handle(String line) {
        JsonObject req;
        try {
            req = Json.parseObject(line);
        } catch (RuntimeException e) {
            send(errorFrame(OpException.BAD_REQUEST, "malformed JSON: " + e.getMessage()));
            return;
        }
        JsonElement rid = req.get("id");
        JsonElement opEl = req.get("op");
        if (rid == null || rid.isJsonNull() || !rid.isJsonPrimitive() || opEl == null || !opEl.isJsonPrimitive()) {
            send(errorFrame(OpException.BAD_REQUEST, "request needs a string \"id\" and \"op\""));
            return;
        }
        String op = opEl.getAsString();
        JsonElement argsEl = req.get("args");
        JsonObject args = argsEl != null && argsEl.isJsonObject() ? argsEl.getAsJsonObject() : new JsonObject();
        switch (op) {
            case "hello":
                send(errFrame(rid, "conflict", "already authenticated"));
                return;
            case "subscribe":
                subscribe(rid, args);
                return;
            case "unsubscribe":
                unsubscribe(rid, args);
                return;
            case "clock.sync":
                clockSync(rid, args);
                return;
            case "bye":
                send(okFrame(rid, Json.obj("bye", true)));
                outbox.closeGracefully();
                return;
            default:
                dispatch(rid, op, args);
        }
    }

    // --- session ops --------------------------------------------------------------------------

    private void subscribe(JsonElement rid, JsonObject args) {
        Subs cur = subs;
        EnumSet<Channel> chans = cur.channels.isEmpty() ? EnumSet.noneOf(Channel.class) : EnumSet.copyOf(cur.channels);
        Map<Channel, Set<String>> filters = new EnumMap<>(Channel.class);
        filters.putAll(cur.filters);
        JsonElement list = args.get("channels");
        if (list == null || !list.isJsonArray()) {
            send(errFrame(rid, OpException.BAD_REQUEST, "args.channels must be an array of channel names"));
            return;
        }
        for (JsonElement e : list.getAsJsonArray()) {
            Channel c = e.isJsonPrimitive() ? Channel.fromWire(e.getAsString()) : null;
            if (c == null) {
                send(errFrame(rid, OpException.BAD_REQUEST, "unknown channel " + e));
                return;
            }
            chans.add(c);
            filters.remove(c); // a re-subscribe without a filter clears the old one
        }
        JsonElement fil = args.get("filter");
        if (fil != null && fil.isJsonObject()) {
            for (Map.Entry<String, JsonElement> e : fil.getAsJsonObject().entrySet()) {
                Channel c = Channel.fromWire(e.getKey());
                if (c == null || !e.getValue().isJsonArray()) {
                    send(errFrame(rid, OpException.BAD_REQUEST, "bad filter for " + e.getKey()));
                    return;
                }
                Set<String> names = new HashSet<>();
                for (JsonElement n : e.getValue().getAsJsonArray()) names.add(n.getAsString());
                filters.put(c, Collections.unmodifiableSet(names));
            }
        }
        subs = new Subs(chans, filters);
        send(okFrame(rid, subscribedJson()));
    }

    private void unsubscribe(JsonElement rid, JsonObject args) {
        JsonElement list = args.get("channels");
        if (list == null || !list.isJsonArray() || list.getAsJsonArray().size() == 0) {
            subs = Subs.NONE;
        } else {
            Subs cur = subs;
            EnumSet<Channel> chans = cur.channels.isEmpty() ? EnumSet.noneOf(Channel.class) : EnumSet.copyOf(cur.channels);
            Map<Channel, Set<String>> filters = new EnumMap<>(Channel.class);
            filters.putAll(cur.filters);
            for (JsonElement e : list.getAsJsonArray()) {
                Channel c = e.isJsonPrimitive() ? Channel.fromWire(e.getAsString()) : null;
                if (c == null) {
                    send(errFrame(rid, OpException.BAD_REQUEST, "unknown channel " + e));
                    return;
                }
                chans.remove(c);
                filters.remove(c);
            }
            subs = new Subs(chans, filters);
        }
        send(okFrame(rid, subscribedJson()));
    }

    private JsonObject subscribedJson() {
        JsonArray a = new JsonArray();
        for (Channel c : subs.channels) a.add(c.wire);
        JsonObject f = new JsonObject();
        for (Map.Entry<Channel, Set<String>> e : subs.filters.entrySet()) f.add(e.getKey().wire, Json.of(e.getValue()));
        return Json.obj("subscribed", a, "filters", f);
    }

    private void clockSync(JsonElement rid, JsonObject args) {
        long mono = System.nanoTime();
        long wall = System.currentTimeMillis();
        MinecraftServer mc = ServerHolder.get();
        JsonElement t0 = args.get("t0_ns");
        send(okFrame(rid, Json.obj(
                "t0_ns", t0 == null ? JsonNull.INSTANCE : t0,
                "wall_ms", wall,
                "mono_ns", mono,
                "frame", OracleClientAccess.frame(),
                "server_tick", mc == null ? null : mc.getTicks())));
    }

    // --- registry ops -------------------------------------------------------------------------

    private void dispatch(JsonElement rid, String op, JsonObject args) {
        OpSpec spec = OpRegistry.get(op);
        if (spec == null) {
            send(errFrame(rid, OpException.UNKNOWN_OP, "unknown op " + op));
            return;
        }
        MinecraftServer mc = ServerHolder.get();
        String refusal = SafetyGate.refusal(spec.level, mc);
        if (refusal != null) {
            send(errFrame(rid, refusal, SafetyGate.explain(refusal)));
            return;
        }
        if (pending.incrementAndGet() > MAX_PENDING) {
            pending.decrementAndGet();
            send(errFrame(rid, OpException.BUSY, "too many requests in flight (" + MAX_PENDING + ")"));
            return;
        }
        final Req ctx = new Req(rid, mc);
        long timeout = spec.timeoutMs > 0 ? spec.timeoutMs : cfg.oracle.requestTimeoutMs;
        CompletableFuture<String> fut;
        try {
            if (spec.async != null) {
                CompletableFuture<JsonElement> f = spec.async.handle(ctx, args);
                if (f == null) throw new IllegalStateException(op + " returned no future");
                fut = f.thenApply(r -> okFrame(rid, r));
            } else {
                switch (spec.thread) {
                    case IO:
                        fut = CompletableFuture.completedFuture(okFrame(rid, spec.sync.handle(ctx, args)));
                        break;
                    case SERVER:
                        if (mc == null) throw new OpException(SafetyGate.NO_WORLD, SafetyGate.explain(SafetyGate.NO_WORLD));
                        fut = Threads.server(mc, () -> {
                            try {
                                // serialise on the server thread: results may reference live state
                                return okFrame(rid, spec.sync.handle(ctx, args));
                            } catch (Exception e) {
                                throw new CompletionException(e);
                            }
                        });
                        break;
                    case CLIENT:
                        fut = OracleClientAccess.submit(() -> {
                            try {
                                return okFrame(rid, spec.sync.handle(ctx, args));
                            } catch (Exception e) {
                                throw new CompletionException(e);
                            }
                        });
                        break;
                    default:
                        throw new IllegalStateException("thread " + spec.thread);
                }
            }
        } catch (Throwable t) {
            pending.decrementAndGet();
            send(errorResponse(rid, op, t));
            return;
        }
        track(rid, op, fut, timeout);
    }

    private void track(JsonElement rid, String op, CompletableFuture<String> fut, long timeoutMs) {
        AtomicBoolean done = new AtomicBoolean();
        inflight.add(fut);
        ScheduledFuture<?> to;
        try {
            to = server.timer.schedule(() -> {
                if (done.compareAndSet(false, true)) {
                    fut.cancel(false);
                    finish(fut);
                    send(errFrame(rid, OpException.TIMEOUT, op + " exceeded " + timeoutMs + " ms"));
                }
            }, timeoutMs, TimeUnit.MILLISECONDS);
        } catch (RuntimeException e) { // timer shut down
            to = null;
        }
        final ScheduledFuture<?> timeoutTask = to;
        fut.whenComplete((line, ex) -> {
            if (!done.compareAndSet(false, true)) return;
            if (timeoutTask != null) timeoutTask.cancel(false);
            finish(fut);
            send(ex == null ? line : errorResponse(rid, op, ex));
        });
    }

    private void finish(CompletableFuture<?> fut) {
        inflight.remove(fut);
        pending.decrementAndGet();
    }

    // ------------------------------------------------------------------------------------------
    // frames
    // ------------------------------------------------------------------------------------------

    static String okFrame(JsonElement rid, JsonElement result) {
        return "{\"type\":\"response\",\"id\":" + Json.WIRE.toJson(rid) + ",\"ok\":true,\"result\":"
                + Json.WIRE.toJson(result == null ? JsonNull.INSTANCE : result) + "}";
    }

    static String errFrame(JsonElement rid, String code, String message) {
        JsonObject o = Json.obj("type", "response", "id", rid, "ok", false,
                "error", Json.obj("code", code, "message", message, "detail", null));
        return Json.WIRE.toJson(o);
    }

    static String errorFrame(String code, String message) {
        return Json.WIRE.toJson(Json.obj("type", "error", "code", code, "message", message));
    }

    private String errorResponse(JsonElement rid, String op, Throwable t) {
        Throwable c = t;
        while ((c instanceof CompletionException || c instanceof ExecutionException) && c.getCause() != null) {
            c = c.getCause();
        }
        if (c instanceof OpException) return errFrame(rid, ((OpException) c).code, c.getMessage());
        if (c instanceof TimeoutException) return errFrame(rid, OpException.TIMEOUT, op + " timed out");
        if (c instanceof CancellationException) return errFrame(rid, OpException.CONFLICT, op + " was cancelled");
        if (c instanceof UnsupportedOperationException) {
            String m = String.valueOf(c.getMessage());
            if (m.contains("not implemented")) return errFrame(rid, OpException.NOT_IMPLEMENTED, m);
            return errFrame(rid, OpException.BAD_REQUEST, "bad args for " + op + ": " + c);
        }
        if (c instanceof IllegalArgumentException || c instanceof JsonParseException
                || c instanceof ClassCastException || c instanceof IllegalStateException
                || c instanceof IndexOutOfBoundsException) {
            return errFrame(rid, OpException.BAD_REQUEST, op + ": " + c.getMessage());
        }
        ModInfo.LOG.warn("[rsg-practice] oracle op {} failed", op, c);
        return errFrame(rid, OpException.INTERNAL, c.getClass().getName() + ": " + c.getMessage());
    }

    // ------------------------------------------------------------------------------------------
    // per-request context
    // ------------------------------------------------------------------------------------------

    private final class Req implements OpContext {
        private final JsonElement rid;
        private final MinecraftServer server;

        Req(JsonElement rid, MinecraftServer server) {
            this.rid = rid;
            this.server = server;
        }

        @Override
        public String sessionId() {
            return id;
        }

        @Override
        public String requestId() {
            return rid.getAsString();
        }

        @Override
        public MinecraftServer server() {
            return server;
        }

        @Override
        public PracticeConfig config() {
            return cfg;
        }

        @Override
        public void progress(JsonObject message) {
            JsonObject o = new JsonObject();
            o.addProperty("type", "progress");
            o.add("id", rid);
            if (message != null) {
                for (Map.Entry<String, JsonElement> e : message.entrySet()) {
                    if (!"type".equals(e.getKey()) && !"id".equals(e.getKey())) o.add(e.getKey(), e.getValue());
                }
            }
            send(Json.WIRE.toJson(o));
        }
    }

    // ------------------------------------------------------------------------------------------
    // subscriptions (immutable snapshots swapped atomically)
    // ------------------------------------------------------------------------------------------

    private static final class Subs {
        static final Subs NONE = new Subs(EnumSet.noneOf(Channel.class), new EnumMap<>(Channel.class));
        final Set<Channel> channels;
        final Map<Channel, Set<String>> filters;

        Subs(EnumSet<Channel> channels, Map<Channel, Set<String>> filters) {
            this.channels = Collections.unmodifiableSet(channels);
            this.filters = Collections.unmodifiableMap(filters);
        }
    }

    // ------------------------------------------------------------------------------------------
    // outbox
    // ------------------------------------------------------------------------------------------

    private static final class Frame {
        final String text;
        final Channel ch;
        final JsonObject msg;
        int dropped;

        private Frame(String text, Channel ch, JsonObject msg) {
            this.text = text;
            this.ch = ch;
            this.msg = msg;
        }

        static Frame text(String line) {
            return new Frame(line, null, null);
        }

        static Frame push(Channel ch, JsonObject msg) {
            return new Frame(null, ch, msg);
        }
    }

    /** Two bounded queues under one monitor; all operations are O(1) and never block producers. */
    private static final class Outbox {
        private final int capacity;
        private final ArrayDeque<Frame> main = new ArrayDeque<>();
        private final ArrayDeque<Frame> labels = new ArrayDeque<>();
        private int droppedLabels;
        private boolean closed;   // no more offers; writer drains then exits
        private String fatal;     // error frame written last (queue discarded)

        Outbox(int capacity) {
            this.capacity = capacity;
        }

        synchronized boolean offer(Frame f) {
            if (closed) return true; // closing: drop silently
            if (main.size() >= capacity) return false;
            main.addLast(f);
            notifyAll();
            return true;
        }

        synchronized void offerLabel(JsonObject msg) {
            if (closed) return;
            if (labels.size() >= capacity) {
                labels.pollFirst();
                droppedLabels++;
            }
            labels.addLast(Frame.push(Channel.LABELS, msg));
            notifyAll();
        }

        /** Next frame, or null once closed and drained. */
        synchronized Frame take() throws IOException {
            while (true) {
                if (fatal != null) return null;
                Frame f = main.pollFirst();
                if (f != null) return f;
                f = labels.pollFirst();
                if (f != null) {
                    f.dropped = droppedLabels;
                    droppedLabels = 0;
                    return f;
                }
                if (closed) return null;
                try {
                    wait();
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    throw new IOException("interrupted");
                }
            }
        }

        synchronized boolean isEmpty() {
            return main.isEmpty() && labels.isEmpty();
        }

        synchronized boolean isClosed() {
            return closed;
        }

        synchronized void closeGracefully() {
            closed = true;
            notifyAll();
        }

        /** @return false when the outbox had already failed. */
        synchronized boolean fail(String errorLine) {
            if (fatal != null) return false;
            fatal = errorLine;
            closed = true;
            main.clear();
            labels.clear();
            notifyAll();
            return true;
        }

        synchronized String fatal() {
            return fatal;
        }
    }
}
