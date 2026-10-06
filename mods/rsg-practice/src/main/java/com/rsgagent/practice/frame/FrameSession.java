package com.rsgagent.practice.frame;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.ServerHolder;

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
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.TimeUnit;

/**
 * One frame-socket connection (PROTOCOL.md section 15).
 *
 * <p>Wire: every message from the mod is one JSON line; when it has a top-level {@code "bytes": N}
 * (N > 0), exactly N raw payload bytes follow the newline. Requests are JSON lines like the
 * oracle's ({@code {"id", "op", "args"}}); the first must be {@code hello} with the oracle token.
 *
 * <p>Threads: a reader ({@code rsgp-frame-<id>-read}) parses requests and queues them (64 at most,
 * else {@code busy}); a worker ({@code rsgp-frame-<id>-work}) answers them in order and runs the
 * optional stream. Waiting for a frame, encoding (crop, downscale, channel order, row flip) and the
 * socket write all happen on the worker: the render thread only ever copies into the store. A
 * frame is referenced only while it is encoded, never while it is written, so a slow client can
 * neither stall the game nor pin capture buffers.
 *
 * <p>Owner: frame.
 */
final class FrameSession {
    static final int FRAME_PROTOCOL = 1;
    private static final int HELLO_TIMEOUT_MS = 5000;
    private static final int HELLO_MAX_BYTES = 8192;
    private static final int MAX_LINE_BYTES = 65536;
    private static final long MAX_WAIT_MS = 10_000;

    private final FrameServer server;
    private final Socket socket;
    private final String id;
    private final PracticeConfig cfg;
    private final FrameStore store;
    private final BlockingQueue<JsonObject> jobs = new ArrayBlockingQueue<>(64);
    private final FrameEncoder encoder = new FrameEncoder();
    private final Object writeLock = new Object();
    private final long connectedAt = System.currentTimeMillis();
    private OutputStream out;
    private volatile boolean authenticated;
    private volatile boolean closed;
    private volatile String role;
    private volatile String clientName;
    private volatile Stream stream;
    private volatile long served;
    private volatile long servedBytes;
    private volatile double lastEncodeMs;
    private boolean featureNoted;

    /** An active {@code frame.subscribe}. */
    private static final class Stream {
        int[] region;
        int scale;
        FrameEncoder.Format format;
        boolean nearest;
        double hz;
        long periodNs;
        long nextDueNs;
        long lastSeq;
        long pushSeq;
        long skipped;
    }

    /** A parsed {@code frame.get} / {@code frame.subscribe} request. */
    private static final class Spec {
        int[] region;
        int scale = 1;
        FrameEncoder.Format format = FrameEncoder.Format.BGR;
        boolean nearest;
    }

    FrameSession(FrameServer server, Socket socket, String id) {
        this.server = server;
        this.socket = socket;
        this.id = id;
        this.cfg = server.config();
        this.store = server.store();
    }

    String id() {
        return id;
    }

    boolean isAuthenticated() {
        return authenticated;
    }

    JsonObject describe() {
        Stream s = stream;
        return Json.obj("authenticated", authenticated, "role", role, "client", clientName,
                "connected_at_ms", connectedAt, "served", served, "served_bytes", servedBytes,
                "last_encode_ms", Math.round(lastEncodeMs * 100.0) / 100.0,
                "stream_hz", s == null ? null : s.hz);
    }

    void start() throws IOException {
        out = new BufferedOutputStream(socket.getOutputStream(), 1 << 16);
        try {
            server.timer.schedule(() -> {
                if (!authenticated) fail("unauthorized", "hello not completed within " + HELLO_TIMEOUT_MS + " ms");
            }, HELLO_TIMEOUT_MS, TimeUnit.MILLISECONDS);
        } catch (RuntimeException e) {
            // timer shut down: the server is stopping
        }
        Thread r = new Thread(this::readLoop, "rsgp-frame-" + id + "-read");
        r.setDaemon(true);
        Thread w = new Thread(this::workLoop, "rsgp-frame-" + id + "-work");
        w.setDaemon(true);
        w.start();
        r.start();
    }

    // -- writing ---------------------------------------------------------------------------------------------

    /** Writes one message (header line plus optional payload) atomically. False when the socket failed. */
    private boolean write(String line, byte[] payload, int len) {
        synchronized (writeLock) {
            if (closed && payload != null) return false;
            try {
                out.write(line.getBytes(StandardCharsets.UTF_8));
                out.write('\n');
                if (payload != null && len > 0) out.write(payload, 0, len);
                out.flush();
                return true;
            } catch (IOException e) {
                close();
                return false;
            }
        }
    }

    void fail(String code, String message) {
        if (closed) return;
        write(Json.WIRE.toJson(Json.obj("type", "error", "code", code, "message", message)), null, 0);
        close();
    }

    private void close() {
        if (closed) return;
        closed = true;
        FrameServer.closeQuietly(socket);
        jobs.offer(new JsonObject()); // wake the worker
    }

    private static String ok(JsonElement rid, JsonObject result, int bytes) {
        JsonObject o = Json.obj("type", "response", "id", rid, "ok", true);
        if (bytes > 0) o.addProperty("bytes", bytes);
        o.add("result", result == null ? JsonNull.INSTANCE : result);
        return Json.WIRE.toJson(o);
    }

    private static String err(JsonElement rid, String code, String message, JsonElement detail) {
        return Json.WIRE.toJson(Json.obj("type", "response", "id", rid, "ok", false,
                "error", Json.obj("code", code, "message", message, "detail", detail)));
    }

    // -- reading ---------------------------------------------------------------------------------------------

    private void readLoop() {
        try {
            InputStream in = new BufferedInputStream(socket.getInputStream(), 1 << 14);
            socket.setSoTimeout(HELLO_TIMEOUT_MS);
            String first;
            try {
                first = readLine(in, HELLO_MAX_BYTES);
            } catch (SocketTimeoutException e) {
                fail("unauthorized", "hello not received within " + HELLO_TIMEOUT_MS + " ms");
                return;
            }
            if (first == null || !hello(first)) return;
            socket.setSoTimeout(0);
            while (!closed) {
                String line = readLine(in, MAX_LINE_BYTES);
                if (line == null) break;
                if (line.trim().isEmpty()) continue;
                JsonObject req;
                try {
                    req = Json.parseObject(line);
                } catch (RuntimeException e) {
                    write(Json.WIRE.toJson(Json.obj("type", "error", "code", "bad_request", "message", "malformed JSON")), null, 0);
                    continue;
                }
                if (!jobs.offer(req)) {
                    write(err(req.get("id"), "busy", "too many queued requests (64)", null), null, 0);
                }
            }
        } catch (IOException e) {
            // closed or line too long
            if (e.getMessage() != null && e.getMessage().startsWith("line too long")) fail("bad_request", e.getMessage());
        } finally {
            close();
            server.removed(this);
            if (authenticated) ModInfo.LOG.info("[rsg-practice] frame session {} ({}) closed after {} frames", id, role, served);
        }
    }

    private static String readLine(InputStream in, int max) throws IOException {
        ByteArrayOutputStream buf = new ByteArrayOutputStream(256);
        while (true) {
            int b = in.read();
            if (b < 0) return buf.size() == 0 ? null : buf.toString("UTF-8");
            if (b == '\n') break;
            if (buf.size() >= max) throw new IOException("line too long (max " + max + " bytes)");
            buf.write(b);
        }
        String s = buf.toString("UTF-8");
        return s.endsWith("\r") ? s.substring(0, s.length() - 1) : s;
    }

    private boolean hello(String line) {
        JsonObject req;
        try {
            req = Json.parseObject(line);
        } catch (RuntimeException e) {
            fail("unauthorized", "first line must be a hello request");
            return false;
        }
        if (!"hello".equals(Json.str(req, "op", null))) {
            fail("unauthorized", "hello must be the first request");
            return false;
        }
        JsonObject args = Json.o(req, "args");
        JsonElement t = args.get("token");
        String token = t != null && t.isJsonPrimitive() ? t.getAsString() : "";
        String expected = cfg.oracle.token == null ? "" : cfg.oracle.token;
        if (expected.isEmpty() || !MessageDigest.isEqual(token.getBytes(StandardCharsets.UTF_8), expected.getBytes(StandardCharsets.UTF_8))) {
            ModInfo.LOG.warn("[rsg-practice] frame session {}: rejected hello with a wrong or missing token", id);
            fail("unauthorized", "wrong or missing token");
            return false;
        }
        int major;
        try {
            JsonElement p = args.get("protocol");
            major = p == null || p.isJsonNull() ? -1 : (int) Math.floor(p.getAsDouble());
        } catch (RuntimeException e) {
            major = -1;
        }
        if (major != ModInfo.PROTOCOL_VERSION) {
            fail("protocol_mismatch", "server speaks protocol " + ModInfo.PROTOCOL_VERSION);
            return false;
        }
        role = Json.str(args, "role", "");
        clientName = Json.str(args, "client", "");
        authenticated = true;
        server.authenticated();
        ModInfo.LOG.info("[rsg-practice] frame session {} authenticated (role={}, client={})", id, role, clientName);
        JsonArray formats = new JsonArray();
        for (FrameEncoder.Format f : FrameEncoder.Format.values()) formats.add(f.wire());
        int[] fb = store.fbSize();
        JsonObject result = Json.obj(
                "session", id,
                "protocol", ModInfo.PROTOCOL_VERSION,
                "frame_protocol", FRAME_PROTOCOL,
                "mod_version", ModInfo.version(),
                "minecraft_version", ModInfo.GAME_VERSION,
                "gate", SafetyGate.refusal(SafetyGate.Level.FRAME_EXPORT, ServerHolder.get()),
                "fb", fb == null ? null : Json.of(fb),
                "max_hz", cfg.frameExport.maxHz,
                "formats", formats,
                "ops", Json.of(java.util.Arrays.asList("frame.get", "frame.subscribe", "frame.unsubscribe", "frame.status", "ping", "bye")),
                "server_wall_ms", System.currentTimeMillis(),
                "server_mono_ns", System.nanoTime());
        write(ok(req.get("id"), result, 0), null, 0);
        return true;
    }

    // -- worker ----------------------------------------------------------------------------------------------

    private void workLoop() {
        try {
            while (!closed) {
                Stream s = stream;
                long waitMs = 1000;
                if (s != null) waitMs = Math.max(0, (s.nextDueNs - System.nanoTime()) / 1_000_000L);
                JsonObject job = waitMs == 0 ? jobs.poll() : jobs.poll(waitMs, TimeUnit.MILLISECONDS);
                if (closed) break;
                if (job != null) {
                    if (job.size() == 0) continue; // wake-up marker
                    handle(job);
                    continue;
                }
                s = stream;
                if (s != null && System.nanoTime() >= s.nextDueNs) emit(s);
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] frame session {} worker failed", id, t);
            fail("internal", t.toString());
        } finally {
            store.unwant(id + ":");
        }
    }

    private void handle(JsonObject req) throws InterruptedException {
        JsonElement rid = req.get("id");
        String op = Json.str(req, "op", "");
        JsonElement a = req.get("args");
        JsonObject args = a != null && a.isJsonObject() ? a.getAsJsonObject() : new JsonObject();
        if (rid == null || rid.isJsonNull() || !rid.isJsonPrimitive() || op.isEmpty()) {
            write(Json.WIRE.toJson(Json.obj("type", "error", "code", "bad_request", "message", "request needs a string \"id\" and \"op\"")), null, 0);
            return;
        }
        switch (op) {
            case "ping":
                write(ok(rid, Json.obj("pong", true, "wall_ms", System.currentTimeMillis()), 0), null, 0);
                return;
            case "bye":
                write(ok(rid, Json.obj("bye", true), 0), null, 0);
                close();
                return;
            case "frame.status":
                write(ok(rid, statusJson(), 0), null, 0);
                return;
            case "hello":
                write(err(rid, "conflict", "already authenticated", null), null, 0);
                return;
            default:
                break;
        }
        String refusal = SafetyGate.refusal(SafetyGate.Level.FRAME_EXPORT, ServerHolder.get());
        if (refusal != null) {
            write(err(rid, refusal, SafetyGate.explain(refusal), null), null, 0);
            return;
        }
        try {
            switch (op) {
                case "frame.get":
                    get(rid, args);
                    return;
                case "frame.subscribe":
                    subscribe(rid, args);
                    return;
                case "frame.unsubscribe":
                    stream = null;
                    store.unwant(id + ":stream");
                    write(ok(rid, Json.obj("subscribed", false), 0), null, 0);
                    return;
                default:
                    write(err(rid, "unknown_op", "unknown op " + op + " on the frame socket", null), null, 0);
            }
        } catch (IllegalArgumentException | ClassCastException | IllegalStateException | UnsupportedOperationException e) {
            write(err(rid, "bad_request", op + ": " + e.getMessage(), null), null, 0);
        }
    }

    JsonObject statusJson() {
        JsonObject o = server.captureStatus();
        o.add("store", store.status());
        o.add("gate", Json.of(SafetyGate.refusal(SafetyGate.Level.FRAME_EXPORT, ServerHolder.get())));
        o.add("sessions", Json.of(server.clientCount()));
        o.add("port", Json.of(server.port()));
        return o;
    }

    private Spec spec(JsonObject a) {
        Spec s = new Spec();
        JsonElement r = a.get("region");
        if (r != null && !r.isJsonNull()) {
            if (!r.isJsonArray() || r.getAsJsonArray().size() != 4) throw new IllegalArgumentException("region must be [x, y, w, h] framebuffer pixels from the top-left");
            int[] v = new int[4];
            for (int i = 0; i < 4; i++) v[i] = r.getAsJsonArray().get(i).getAsInt();
            if (v[0] < 0 || v[1] < 0 || v[2] <= 0 || v[3] <= 0) throw new IllegalArgumentException("region needs x, y >= 0 and w, h > 0");
            int[] fb = store.fbSize();
            if (fb != null && (v[0] + v[2] > fb[0] || v[1] + v[3] > fb[1])) {
                throw new IllegalArgumentException("region " + java.util.Arrays.toString(v) + " outside the " + fb[0] + "x" + fb[1] + " framebuffer");
            }
            if (fb != null && v[0] == 0 && v[1] == 0 && v[2] == fb[0] && v[3] == fb[1]) v = null; // the full frame
            s.region = v;
        }
        s.scale = Json.i(a, "scale", 1);
        if (s.scale < 1 || s.scale > 16) throw new IllegalArgumentException("scale must be an integer in [1, 16]");
        s.format = FrameEncoder.Format.parse(Json.str(a, "format", "bgr"));
        String rs = Json.str(a, "resample", "box");
        if (!"box".equals(rs) && !"nearest".equals(rs)) throw new IllegalArgumentException("resample must be box or nearest");
        s.nearest = "nearest".equals(rs);
        return s;
    }

    private void get(JsonElement rid, JsonObject a) throws InterruptedException {
        Spec s = spec(a);
        long maxAge = Json.l(a, "max_age_ms", 200);
        long minFrame = Json.l(a, "min_frame", -1);
        long afterSeq = Json.l(a, "after_seq", 0);
        long timeout = Json.l(a, "timeout_ms", 2000);
        if (timeout < 0 || timeout > MAX_WAIT_MS) throw new IllegalArgumentException("timeout_ms must be in [0, " + MAX_WAIT_MS + "]");
        long now = System.currentTimeMillis();
        store.want(id + ":get", s.region, cfg.frameExport.maxHz, now + cfg.frameExport.lingerMs + timeout);
        FrameStore.CpuFrame f = store.acquire(fr -> {
            FrameStore.Meta m = fr.meta();
            return m.covers(s.region)
                    && fr.seq() > afterSeq
                    && (minFrame < 0 || m.frame >= minFrame)
                    && (maxAge < 0 || System.currentTimeMillis() - m.wallMs <= maxAge);
        }, timeout);
        if (f == null) {
            JsonObject detail = server.captureStatus();
            detail.add("store", store.status());
            write(err(rid, "timeout", "no frame matching the request within " + timeout + " ms (capture starts on the first request and needs 2-3 rendered frames; is the client rendering?)", detail), null, 0);
            return;
        }
        Encoded e;
        try {
            e = encode(f, s);
        } finally {
            store.release(f);
        }
        e.header.addProperty("age_ms", System.currentTimeMillis() - e.wallMs);
        if (write(ok(rid, e.header, e.len), encoder.output(), e.len)) served(e.len);
    }

    private void subscribe(JsonElement rid, JsonObject a) {
        Spec sp = spec(a);
        double hz = Json.d(a, "hz", 10.0);
        if (!(hz > 0) || hz > cfg.frameExport.maxHz) throw new IllegalArgumentException("hz must be in (0, frame_export.max_hz=" + cfg.frameExport.maxHz + "]");
        Stream s = new Stream();
        s.region = sp.region;
        s.scale = sp.scale;
        s.format = sp.format;
        s.nearest = sp.nearest;
        s.hz = hz;
        s.periodNs = (long) (1e9 / hz);
        s.nextDueNs = System.nanoTime();
        stream = s;
        store.want(id + ":stream", s.region, hz, System.currentTimeMillis() + 2 * (s.periodNs / 1_000_000L) + cfg.frameExport.lingerMs);
        write(ok(rid, Json.obj("subscribed", true, "ch", "frames", "hz", hz, "scale", s.scale, "format", s.format.wire(),
                "region", s.region == null ? null : Json.of(s.region)), 0), null, 0);
    }

    private void emit(Stream s) throws InterruptedException {
        long periodMs = Math.max(1, s.periodNs / 1_000_000L);
        String refusal = SafetyGate.refusal(SafetyGate.Level.FRAME_EXPORT, ServerHolder.get());
        if (refusal != null) {
            stream = null;
            store.unwant(id + ":stream");
            write(Json.WIRE.toJson(Json.obj("type", "push", "ch", "frames", "seq", ++s.pushSeq,
                    "msg", Json.obj("kind", "stopped", "reason", refusal))), null, 0);
            return;
        }
        store.want(id + ":stream", s.region, s.hz, System.currentTimeMillis() + 2 * periodMs + cfg.frameExport.lingerMs);
        long last = s.lastSeq;
        FrameStore.CpuFrame f = store.acquire(fr -> fr.seq() > last && fr.meta().covers(s.region), Math.min(periodMs, 250));
        long now = System.nanoTime();
        s.nextDueNs += s.periodNs;
        if (s.nextDueNs < now - s.periodNs) s.nextDueNs = now + s.periodNs; // fell behind: do not burst
        if (f == null) {
            s.skipped++;
            return;
        }
        Encoded e;
        try {
            e = encode(f, s.region, s.scale, s.format, s.nearest);
            s.lastSeq = f.seq();
        } finally {
            store.release(f);
        }
        e.header.addProperty("age_ms", System.currentTimeMillis() - e.wallMs);
        e.header.addProperty("kind", "frame");
        String line = Json.WIRE.toJson(Json.obj("type", "push", "ch", "frames", "seq", ++s.pushSeq, "bytes", e.len, "msg", e.header));
        if (write(line, encoder.output(), e.len)) served(e.len);
    }

    private void served(int len) {
        served++;
        servedBytes += len;
        if (!featureNoted) {
            featureNoted = true;
            server.noteUse(id);
        }
    }

    private static final class Encoded {
        JsonObject header;
        int len;
        long wallMs;
    }

    private Encoded encode(FrameStore.CpuFrame f, Spec s) {
        return encode(f, s.region, s.scale, s.format, s.nearest);
    }

    private Encoded encode(FrameStore.CpuFrame f, int[] region, int scale, FrameEncoder.Format fmt, boolean nearest) {
        FrameStore.Meta m = f.meta();
        int[] r = region == null ? new int[]{m.x, m.y, m.w, m.h} : region;
        long t0 = System.nanoTime();
        int len = encoder.encode(f.pixels(), m.w, m.h, r[0] - m.x, r[1] - m.y, r[2], r[3], scale, fmt, nearest);
        lastEncodeMs = (System.nanoTime() - t0) / 1e6;
        int ow = r[2] / scale;
        int oh = r[3] / scale;
        Encoded e = new Encoded();
        e.len = len;
        e.wallMs = m.wallMs;
        e.header = Json.obj(
                "marker", "rsg-practice/frame@1",
                "capture_path", "mod",
                "seq", f.seq(),
                "frame", m.frame,
                "wall_ms", m.wallMs,
                "mono_ns", m.monoNs,
                "world_time", m.worldTime,
                "server_tick", m.serverTick,
                "width", ow,
                "height", oh,
                "channels", fmt.channels,
                "format", fmt.wire(),
                "layout", "rows top-down, H x W x C uint8",
                "region", Json.of(new int[]{r[0], r[1], ow * scale, oh * scale}),
                "scale", scale,
                "resample", nearest ? "nearest" : "box",
                "fb", Json.of(new int[]{m.fbW, m.fbH}),
                "window", Json.of(new int[]{m.winW, m.winH}),
                "content_scale", m.winW > 0 ? (double) m.fbW / m.winW : null,
                "gui_scale", m.guiScale,
                "fov", m.fov,
                "world_fov", Double.isNaN(m.worldFov) ? null : m.worldFov,
                "paused", m.paused,
                "focused", m.focused,
                "screen_open", m.screenOpen,
                "readback", m.mode,
                "readback_us", f.readbackUs(),
                "encode_ms", Math.round(lastEncodeMs * 100.0) / 100.0);
        return e;
    }
}
