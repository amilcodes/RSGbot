package com.rsgagent.practice.frame;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;

import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.function.Predicate;

/**
 * The hand-over point between the render thread (producer, {@code frame.client.FrameCapture}) and
 * the frame sessions (consumers, {@link FrameSession}). Pure Java: no game classes.
 *
 * <ul>
 *   <li><b>Frames.</b> A small pool of direct CPU buffers ({@code frame_export.cpu_buffers}). The
 *       render thread copies a completed pixel-buffer readback into a buffer nobody references
 *       ({@link #acquireWritable}) and {@link #publish}es it as the latest frame. A session
 *       {@link #acquire}s the latest frame (waiting for one that satisfies its predicate), encodes
 *       it on its own thread and {@link #release}s it. A referenced buffer is never written.</li>
 *   <li><b>Demand.</b> Capture runs only while someone wants frames: each poller and stream
 *       registers a {@link #want} (region or full frame, rate, expiry). The render thread reads
 *       {@link #demand}: the union rectangle of every live want (full frame if any wants it) and
 *       the highest rate. No demand: no readback, and the per-frame cost is one synchronized read.</li>
 * </ul>
 *
 * <p>Pixel layout of a buffer: {@code GL_BGRA} / {@code GL_UNSIGNED_INT_8_8_8_8_REV} bytes
 * (B, G, R, A in memory), {@code w * 4} bytes per row, rows BOTTOM-UP (OpenGL order), covering
 * the rectangle {@code x, y, w, h} given in framebuffer pixels from the TOP-LEFT.
 *
 * <p>Owner: frame.
 */
public final class FrameStore {
    /** What the render thread knew about one captured frame (immutable once published). */
    public static final class Meta {
        /** Client rendered-frame counter (label component), -1 if unknown. */
        public long frame = -1;
        public long wallMs;
        public long monoNs;
        /** Client world time ({@code World#getTime}), null without a world. */
        public Long worldTime;
        /** Integrated server tick ({@code MinecraftServer#getTicks}), null without one. */
        public Integer serverTick;
        public int fbW;
        public int fbH;
        /** Window size in screen points (GLFW window coordinates). */
        public int winW;
        public int winH;
        /** Captured rectangle, framebuffer pixels from the top-left. */
        public int x;
        public int y;
        public int w;
        public int h;
        public double guiScale;
        /** FOV option (degrees). */
        public double fov;
        /** World FOV of the last rendered world pass (sprint / effects applied), NaN if none. */
        public double worldFov = Double.NaN;
        public boolean paused;
        public boolean focused;
        public boolean screenOpen;
        /** "pbo" (asynchronous) or "sync". */
        public String mode = "pbo";

        public long bytes() {
            return 4L * w * h;
        }

        public boolean full() {
            return x == 0 && y == 0 && w == fbW && h == fbH;
        }

        /** Whether {@code r} (top-left framebuffer pixels) lies inside the captured rectangle. */
        public boolean covers(int[] r) {
            if (r == null) return full();
            return r[0] >= x && r[1] >= y && r[0] + r[2] <= x + w && r[1] + r[3] <= y + h;
        }
    }

    /** One CPU frame buffer. Fields are guarded by the store's monitor except the pixels. */
    public static final class CpuFrame {
        private ByteBuffer buf;
        private int refs;
        private Meta meta;
        private long seq;
        private long readbackUs;

        public Meta meta() {
            return meta;
        }

        public long seq() {
            return seq;
        }

        public long readbackUs() {
            return readbackUs;
        }

        /** The pixel buffer for the render thread to fill (position 0, limit = {@code bytes}). */
        public ByteBuffer target(int bytes) {
            buf.clear();
            buf.limit(bytes);
            return buf;
        }

        /** An independent view for one reader (its own position and limit). */
        public ByteBuffer pixels() {
            ByteBuffer d = buf.duplicate();
            d.clear();
            d.limit((int) meta.bytes());
            return d;
        }
    }

    /** One requester's interest. */
    private static final class Want {
        int[] rect; // null = full frame
        double hz;
        long untilMs;
    }

    /** What the render thread should capture this frame. */
    public static final class Demand {
        /** Union rectangle (top-left framebuffer pixels), null = full frame. */
        public final int[] rect;
        public final double hz;

        Demand(int[] rect, double hz) {
            this.rect = rect;
            this.hz = hz;
        }
    }

    private final int maxBuffers;
    private final List<CpuFrame> pool = new ArrayList<>();
    private final Map<String, Want> wants = new HashMap<>();
    private CpuFrame latest;
    private long seq;
    private long published;
    private long writableMisses;
    private long lastDemandMs;
    private volatile int[] fbSize;

    public FrameStore(int maxBuffers) {
        this.maxBuffers = Math.max(2, maxBuffers);
    }

    // -- demand ------------------------------------------------------------------------------------------

    /** Registers (or refreshes) {@code key}'s interest until {@code untilMs} (wall clock). Any thread. */
    public synchronized void want(String key, int[] rect, double hz, long untilMs) {
        Want w = wants.get(key);
        if (w == null) {
            w = new Want();
            wants.put(key, w);
        }
        w.rect = rect == null ? null : rect.clone();
        w.hz = hz;
        w.untilMs = untilMs;
        notifyAll();
    }

    /** Removes every want whose key starts with {@code prefix} (a session closing). */
    public synchronized void unwant(String prefix) {
        wants.keySet().removeIf(k -> k.startsWith(prefix));
    }

    /** The current demand (null = nothing wanted). Called by the render thread every frame. */
    public synchronized Demand demand(long nowMs) {
        if (wants.isEmpty()) return null;
        int[] u = null;
        boolean full = false;
        double hz = 0;
        Iterator<Map.Entry<String, Want>> it = wants.entrySet().iterator();
        while (it.hasNext()) {
            Want w = it.next().getValue();
            if (w.untilMs < nowMs) {
                it.remove();
                continue;
            }
            hz = Math.max(hz, w.hz);
            if (w.rect == null) {
                full = true;
            } else if (!full) {
                if (u == null) {
                    u = w.rect.clone();
                } else {
                    int x0 = Math.min(u[0], w.rect[0]);
                    int y0 = Math.min(u[1], w.rect[1]);
                    int x1 = Math.max(u[0] + u[2], w.rect[0] + w.rect[2]);
                    int y1 = Math.max(u[1] + u[3], w.rect[1] + w.rect[3]);
                    u = new int[]{x0, y0, x1 - x0, y1 - y0};
                }
            }
        }
        if (wants.isEmpty() || hz <= 0) return null;
        lastDemandMs = nowMs;
        return new Demand(full ? null : u, hz);
    }

    public synchronized boolean hasWants() {
        return !wants.isEmpty();
    }

    // -- frames ---------------------------------------------------------------------------------------------

    /** Render thread: a buffer of at least {@code bytes} that nobody references, or null (counted). */
    public synchronized CpuFrame acquireWritable(long bytes) {
        if (bytes <= 0 || bytes > Integer.MAX_VALUE) return null;
        CpuFrame small = null;
        for (CpuFrame f : pool) {
            if (f.refs != 0 || f == latest) continue;
            if (f.buf.capacity() >= bytes) return f;
            if (small == null) small = f;
        }
        if (small != null) {
            small.buf = ByteBuffer.allocateDirect((int) bytes);
            return small;
        }
        if (pool.size() < maxBuffers) {
            CpuFrame f = new CpuFrame();
            f.buf = ByteBuffer.allocateDirect((int) bytes);
            pool.add(f);
            return f;
        }
        writableMisses++;
        return null;
    }

    /** Render thread: {@code f} (filled through {@link CpuFrame#target}) becomes the latest frame. */
    public synchronized void publish(CpuFrame f, Meta meta, long readbackUs) {
        f.meta = meta;
        f.readbackUs = readbackUs;
        f.seq = ++seq;
        latest = f;
        published++;
        fbSize = new int[]{meta.fbW, meta.fbH};
        notifyAll();
    }

    /**
     * Waits up to {@code timeoutMs} for a latest frame that satisfies {@code ok}, references it and
     * returns it; null on timeout. The caller must {@link #release} it. Any thread but render.
     */
    public synchronized CpuFrame acquire(Predicate<CpuFrame> ok, long timeoutMs) throws InterruptedException {
        long deadline = System.nanoTime() + Math.max(0, timeoutMs) * 1_000_000L;
        while (true) {
            CpuFrame f = latest;
            if (f != null && ok.test(f)) {
                f.refs++;
                return f;
            }
            long left = deadline - System.nanoTime();
            if (left <= 0) return null;
            long ms = left / 1_000_000L;
            int ns = (int) (left % 1_000_000L);
            wait(ms, ns);
        }
    }

    public synchronized void release(CpuFrame f) {
        if (f != null && f.refs > 0) f.refs--;
    }

    /** Latest frame metadata (no reference taken), or null. */
    public synchronized Meta latestMeta() {
        return latest == null ? null : latest.meta;
    }

    /** Framebuffer size of the last published frame, or null. Any thread. */
    public int[] fbSize() {
        int[] s = fbSize;
        return s == null ? null : s.clone();
    }

    /** Idle: drops every unreferenced buffer (the GC frees the direct memory). */
    public synchronized void freeIdle() {
        Iterator<CpuFrame> it = pool.iterator();
        while (it.hasNext()) {
            CpuFrame f = it.next();
            if (f.refs == 0) {
                if (f == latest) latest = null;
                it.remove();
            }
        }
    }

    public synchronized long lastDemandMs() {
        return lastDemandMs;
    }

    public synchronized JsonObject status() {
        long bytes = 0;
        for (CpuFrame f : pool) bytes += f.buf.capacity();
        Meta m = latest == null ? null : latest.meta;
        return Json.obj(
                "published", published,
                "seq", seq,
                "buffers", pool.size(),
                "max_buffers", maxBuffers,
                "buffer_bytes", bytes,
                "writable_misses", writableMisses,
                "wants", wants.size(),
                "latest_frame", m == null ? null : m.frame,
                "latest_age_ms", m == null ? null : System.currentTimeMillis() - m.wallMs,
                "latest_rect", m == null ? null : Json.of(new int[]{m.x, m.y, m.w, m.h}),
                "fb", m == null ? null : Json.of(new int[]{m.fbW, m.fbH}));
    }
}
