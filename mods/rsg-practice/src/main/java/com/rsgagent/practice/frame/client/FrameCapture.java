package com.rsgagent.practice.frame.client;

import com.google.gson.JsonObject;
import com.mojang.blaze3d.platform.FramebufferInfo;
import com.mojang.blaze3d.platform.GlStateManager;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.frame.FrameStore;
import com.rsgagent.practice.label.LabelComponent;
import com.rsgagent.practice.label.client.Labeller;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.gl.Framebuffer;
import net.minecraft.server.integrated.IntegratedServer;
import org.lwjgl.opengl.ARBSync;
import org.lwjgl.opengl.GL;
import org.lwjgl.opengl.GL11;
import org.lwjgl.opengl.GL12;
import org.lwjgl.opengl.GL15;
import org.lwjgl.opengl.GLCapabilities;

import java.nio.ByteBuffer;

/**
 * Render-thread half of frame export (client only; reached from
 * {@code mixin.frame.MinecraftClientFrameMixin}).
 *
 * <p><b>Hook.</b> {@code MinecraftClient#render(boolean)}, just before
 * {@code this.framebuffer.endWrite()}: the main framebuffer then holds the complete picture the
 * player sees (world, hand, HUD, F3, chat, the open screen, the loading overlay, toasts and the
 * profiler pie) and the next statements only blit it unchanged to the window and swap. So the
 * export is exactly the window's content, at framebuffer resolution (Retina: 2 px per point),
 * whatever covers, hides or minimizes the window.
 *
 * <p><b>Asynchronous readback.</b> While a client wants frames ({@link FrameStore#demand}), at most
 * {@code frame_export.max_hz} times per second: {@code glReadPixels} of the wanted rectangle
 * ({@code GL_BGRA}, {@code GL_UNSIGNED_INT_8_8_8_8_REV}: the driver's native order, no conversion)
 * into the next free pixel-buffer object of a ring of {@code pbo_slots}, plus a fence when
 * {@code ARB_sync} exists. The call only queues a GPU copy and returns. A later frame (fence
 * signalled, or two frames later without fences; forced after six) copies the PBO into a CPU
 * buffer with {@code glGetBufferSubData} and publishes it. The GPU never waits for the CPU and the
 * CPU never waits for the GPU in the common case; the render-thread cost is the queueing plus one
 * memcpy per published frame, both measured ({@code issue_us}, {@code collect_us}, {@code total_us}).
 * Without pixel-buffer objects (GL < 2.1) the read is synchronous ({@code allow_sync_readback}).
 *
 * <p><b>State.</b> Every piece of GL state this code touches is put back as it found it: the read
 * framebuffer (the main framebuffer is normally bound here already, then nothing is re-bound),
 * the {@code GL_PIXEL_PACK_BUFFER} binding and the four pack pixel-store values (alignment, row
 * length, skip rows / pixels; set to the defaults for the read and restored after). Nothing else
 * (viewport, blend, textures, matrices) is touched. On any error the pack buffer is unbound,
 * export is disabled for the game session and its GL objects are freed.
 *
 * <p><b>Gate.</b> {@code FRAME_EXPORT} re-checked every 250 ms; refused: nothing is read and
 * in-flight reads are discarded. Any exception disables export for the rest of the game session
 * (logged; the game is never crashed from here).
 *
 * <p>Owner: frame.
 */
public final class FrameCapture {
    private static final int PACK = 0x88EB; // GL_PIXEL_PACK_BUFFER (GL 2.1 / ARB_pixel_buffer_object)
    private static final int PACK_BINDING = 0x88ED; // GL_PIXEL_PACK_BUFFER_BINDING
    private static final int FRAMEBUFFER_BINDING = 0x8CA6; // GL_FRAMEBUFFER_BINDING (= _EXT, = DRAW binding in GL 3)
    private static final int READ_FRAMEBUFFER_BINDING = 0x8CAA; // GL 3.0 / ARB_framebuffer_object only
    private static final int[] PACK_PARAMS = {GL11.GL_PACK_ALIGNMENT, GL11.GL_PACK_ROW_LENGTH, GL11.GL_PACK_SKIP_ROWS, GL11.GL_PACK_SKIP_PIXELS};
    private static final int[] PACK_DEFAULTS = {4, 0, 0, 0};
    private static final int FORCE_AFTER_FRAMES = 6;
    private static final int UNFENCED_DELAY_FRAMES = 2;
    private static final long GATE_CHECK_MS = 250L;
    private static final int GL_CHECKS = 3;

    private static volatile FrameCapture instance;

    private final FrameStore store;
    private final PracticeConfig.FrameExport cfg;

    private Slot[] slots;
    private boolean glReady;
    private boolean pbo;
    private boolean fences;
    private int glChecksLeft = GL_CHECKS;
    private int readBindingQuery = FRAMEBUFFER_BINDING;
    private final int[] savedPack = new int[PACK_PARAMS.length];
    private long renderCount;
    private long issueSeq;
    private long lastIssueNs;
    private long lastGateCheckMs;
    private boolean gateOk;
    private long lastActiveMs;

    // stats (written on the render thread, read anywhere)
    private volatile boolean disabled;
    private volatile String disabledReason;
    private volatile String glInfo;
    private volatile long captures;
    private volatile long collected;
    private volatile long dropped;
    private volatile long busySkips;
    private volatile long forced;
    private volatile double emaIssueUs;
    private volatile double emaCollectUs;
    private volatile double emaTotalUs;
    private volatile long maxTotalUs;
    private volatile long lastTotalUs;
    private volatile double fps;
    private long fpsWindowStart;
    private int fpsFrames;
    private volatile long lastCaptureWallMs;

    private static final class Slot {
        int pbo;
        long capacity;
        boolean busy;
        long fence;
        long issuedAt;
        long order;
        long issueNs;
        FrameStore.Meta meta;
    }

    private FrameCapture(FrameStore store, PracticeConfig.FrameExport cfg) {
        this.store = store;
        this.cfg = cfg;
    }

    /** Installs the render-thread hook (frame component, client init, only with dev_mode and frame_export.enabled). */
    public static void install(FrameStore store, PracticeConfig.FrameExport cfg) {
        instance = new FrameCapture(store, cfg);
    }

    public static boolean installed() {
        return instance != null;
    }

    /** {@code MinecraftClient#render} before {@code Framebuffer#endWrite()} (render thread). */
    public static void onComposited(MinecraftClient mc) {
        FrameCapture c = instance;
        if (c != null) c.frame(mc);
    }

    // -- per frame -------------------------------------------------------------------------------------------

    private void frame(MinecraftClient mc) {
        long t0 = System.nanoTime();
        renderCount++;
        updateFps(t0);
        if (disabled) return;
        try {
            Framebuffer fb = mc.getFramebuffer();
            if (fb == null || fb.fbo < 0) return;
            long nowMs = System.currentTimeMillis();
            if (nowMs - lastGateCheckMs >= GATE_CHECK_MS) {
                lastGateCheckMs = nowMs;
                gateOk = SafetyGate.refusal(SafetyGate.Level.FRAME_EXPORT, mc.getServer()) == null;
            }
            boolean inFlight = anyBusy();
            FrameStore.Demand d = gateOk ? store.demand(nowMs) : null;
            if (!inFlight && d == null) {
                if (glReady && nowMs - lastActiveMs > cfg.idleReleaseMs) release();
                return;
            }
            lastActiveMs = nowMs;
            if (!glReady) initGl();
            if (disabled) return;
            long t1 = System.nanoTime();
            if (inFlight) collect(fb);
            long t2 = System.nanoTime();
            if (d != null && (lastIssueNs == 0 || t2 - lastIssueNs >= (long) (1e9 / Math.min(d.hz, cfg.maxHz)) - 2_000_000L)) {
                issue(mc, fb, d, nowMs);
            }
            long t3 = System.nanoTime();
            account((t3 - t2) / 1000.0, (t2 - t1) / 1000.0, (t3 - t0) / 1000L);
        } catch (Throwable t) {
            disable("render hook error: " + t);
            ModInfo.LOG.error("[rsg-practice] frame export disabled after an error on the render thread", t);
        }
    }

    private void initGl() {
        GLCapabilities caps = GL.getCapabilities();
        pbo = caps.OpenGL21 || caps.GL_ARB_pixel_buffer_object;
        fences = caps.OpenGL32 || caps.GL_ARB_sync;
        // glReadPixels reads the READ framebuffer; GL 2.1 + EXT_framebuffer_object has one binding for both
        readBindingQuery = caps.OpenGL30 || caps.GL_ARB_framebuffer_object ? READ_FRAMEBUFFER_BINDING : FRAMEBUFFER_BINDING;
        if (!pbo && !cfg.allowSyncReadback) {
            disable("no pixel buffer objects (GL 2.1) and allow_sync_readback is false");
            return;
        }
        if (pbo) {
            slots = new Slot[cfg.pboSlots];
            for (int i = 0; i < slots.length; i++) {
                slots[i] = new Slot();
                slots[i].pbo = GlStateManager.genBuffers();
            }
        } else {
            slots = new Slot[0];
        }
        String renderer;
        try {
            renderer = GL11.glGetString(GL11.GL_RENDERER) + " / " + GL11.glGetString(GL11.GL_VERSION);
        } catch (Throwable t) {
            renderer = "?";
        }
        glInfo = renderer;
        glReady = true;
        ModInfo.LOG.warn("[rsg-practice] frame export readback ready: mode={}, fences={}, slots={}, GL {}",
                pbo ? "pbo" : "sync", fences, slots.length, renderer);
    }

    /** Frees the GL buffers and the CPU copies after {@code idle_release_ms} without demand. */
    private void release() {
        if (slots != null) {
            for (Slot s : slots) {
                if (s.fence != 0) ARBSync.glDeleteSync(s.fence);
                if (s.pbo != 0) GlStateManager.deleteBuffers(s.pbo);
                s.fence = 0;
                s.pbo = 0;
                s.busy = false;
            }
        }
        slots = null;
        glReady = false;
        store.freeIdle();
    }

    private boolean anyBusy() {
        if (slots == null) return false;
        for (Slot s : slots) if (s.busy) return true;
        return false;
    }

    private Slot oldestBusy() {
        Slot best = null;
        for (Slot s : slots) if (s.busy && (best == null || s.order < best.order)) best = s;
        return best;
    }

    private Slot freeSlot() {
        for (Slot s : slots) if (!s.busy) return s;
        return null;
    }

    // -- readback --------------------------------------------------------------------------------------------

    private void issue(MinecraftClient mc, Framebuffer fb, FrameStore.Demand d, long nowMs) {
        int fbW = fb.viewportWidth;
        int fbH = fb.viewportHeight;
        if (fbW <= 0 || fbH <= 0) return;
        int x = 0, y = 0, w = fbW, h = fbH;
        if (d.rect != null) {
            x = Math.max(0, Math.min(d.rect[0], fbW - 1));
            y = Math.max(0, Math.min(d.rect[1], fbH - 1));
            w = Math.max(1, Math.min(d.rect[2], fbW - x));
            h = Math.max(1, Math.min(d.rect[3], fbH - y));
        }
        long bytes = 4L * w * h;
        Slot slot = null;
        if (pbo) {
            slot = freeSlot();
            if (slot == null) {
                busySkips++;
                return;
            }
        }
        FrameStore.Meta m = meta(mc, fbW, fbH, x, y, w, h, nowMs);
        int glY = fbH - y - h; // OpenGL rows start at the bottom
        boolean check = glChecksLeft > 0;
        if (check) GL11.glGetError(); // clear anything pending before our own calls are checked
        FrameStore.CpuFrame syncTarget = null;
        if (!pbo) {
            syncTarget = store.acquireWritable(bytes);
            if (syncTarget == null) {
                dropped++;
                return;
            }
        }
        // save what we change (all cheap client-side queries), read, restore
        int prevFb = GL11.glGetInteger(readBindingQuery);
        boolean rebind = prevFb != fb.fbo;
        int readTarget = readBindingQuery == READ_FRAMEBUFFER_BINDING ? 0x8CA8 /* GL_READ_FRAMEBUFFER */ : FramebufferInfo.FRAME_BUFFER;
        if (rebind) GlStateManager.bindFramebuffer(readTarget, fb.fbo);
        int prevPack = pbo ? GL11.glGetInteger(PACK_BINDING) : 0;
        for (int i = 0; i < PACK_PARAMS.length; i++) {
            savedPack[i] = GL11.glGetInteger(PACK_PARAMS[i]);
            if (savedPack[i] != PACK_DEFAULTS[i]) GlStateManager.pixelStore(PACK_PARAMS[i], PACK_DEFAULTS[i]);
        }
        long t0 = System.nanoTime();
        try {
            if (pbo) {
                GlStateManager.bindBuffers(PACK, slot.pbo);
                if (slot.capacity < bytes) {
                    GL15.glBufferData(PACK, bytes, GL15.GL_STREAM_READ);
                    slot.capacity = bytes;
                }
                GL11.glReadPixels(x, glY, w, h, GL12.GL_BGRA, GL12.GL_UNSIGNED_INT_8_8_8_8_REV, 0L);
                if (fences) slot.fence = ARBSync.glFenceSync(ARBSync.GL_SYNC_GPU_COMMANDS_COMPLETE, 0);
                slot.busy = true;
                slot.issuedAt = renderCount;
                slot.order = ++issueSeq;
                slot.issueNs = t0;
                slot.meta = m;
            } else {
                m.mode = "sync";
                ByteBuffer target = syncTarget.target((int) bytes);
                GL11.glReadPixels(x, glY, w, h, GL12.GL_BGRA, GL12.GL_UNSIGNED_INT_8_8_8_8_REV, target);
                store.publish(syncTarget, m, (System.nanoTime() - t0) / 1000L);
                collected++;
                lastCaptureWallMs = m.wallMs;
            }
        } finally {
            if (pbo) GlStateManager.bindBuffers(PACK, prevPack);
            for (int i = 0; i < PACK_PARAMS.length; i++) {
                if (savedPack[i] != PACK_DEFAULTS[i]) GlStateManager.pixelStore(PACK_PARAMS[i], savedPack[i]);
            }
            if (rebind) GlStateManager.bindFramebuffer(readTarget, prevFb);
        }
        if (check) {
            int err = GL11.glGetError();
            if (err != GL11.GL_NO_ERROR) {
                disable("GL error 0x" + Integer.toHexString(err) + " after glReadPixels (" + w + "x" + h + ")");
                return;
            }
            glChecksLeft--;
        }
        lastIssueNs = System.nanoTime();
        captures++;
    }

    /** Publishes every finished readback, oldest first. */
    private void collect(Framebuffer fb) {
        while (true) {
            Slot s = oldestBusy();
            if (s == null) return;
            long age = renderCount - s.issuedAt;
            boolean ready;
            if (s.fence != 0) {
                int st = ARBSync.glClientWaitSync(s.fence, 0, 0L);
                ready = st == ARBSync.GL_ALREADY_SIGNALED || st == ARBSync.GL_CONDITION_SATISFIED || st == ARBSync.GL_WAIT_FAILED;
            } else {
                ready = age >= UNFENCED_DELAY_FRAMES;
            }
            if (!ready) {
                if (age < FORCE_AFTER_FRAMES) return;
                forced++; // glGetBufferSubData below waits for the copy
            }
            finish(s);
        }
    }

    private void finish(Slot s) {
        if (s.fence != 0) {
            ARBSync.glDeleteSync(s.fence);
            s.fence = 0;
        }
        s.busy = false;
        if (!gateOk) {
            dropped++;
            return;
        }
        FrameStore.Meta m = s.meta;
        long bytes = m.bytes();
        FrameStore.CpuFrame cf = store.acquireWritable(bytes);
        if (cf == null) {
            dropped++;
            return;
        }
        int prevPack = GL11.glGetInteger(PACK_BINDING);
        GlStateManager.bindBuffers(PACK, s.pbo);
        try {
            GL15.glGetBufferSubData(PACK, 0L, cf.target((int) bytes));
        } finally {
            GlStateManager.bindBuffers(PACK, prevPack);
        }
        long readbackUs = (System.nanoTime() - s.issueNs) / 1000L;
        store.publish(cf, m, readbackUs);
        collected++;
        lastCaptureWallMs = m.wallMs;
    }

    private static FrameStore.Meta meta(MinecraftClient mc, int fbW, int fbH, int x, int y, int w, int h, long nowMs) {
        FrameStore.Meta m = new FrameStore.Meta();
        m.frame = LabelComponent.currentFrame();
        m.wallMs = nowMs;
        m.monoNs = System.nanoTime();
        m.worldTime = mc.world != null ? mc.world.getTime() : null;
        IntegratedServer srv = mc.getServer();
        m.serverTick = srv != null ? srv.getTicks() : null;
        m.fbW = fbW;
        m.fbH = fbH;
        m.winW = mc.getWindow().getWidth();
        m.winH = mc.getWindow().getHeight();
        m.x = x;
        m.y = y;
        m.w = w;
        m.h = h;
        m.guiScale = mc.getWindow().getScaleFactor();
        m.fov = mc.options.fov;
        m.worldFov = Labeller.lastWorldFov();
        m.paused = mc.isPaused();
        m.focused = mc.isWindowFocused();
        m.screenOpen = mc.currentScreen != null;
        return m;
    }

    // -- bookkeeping -----------------------------------------------------------------------------------------

    /** Render thread: export off for the rest of the game session; GL objects and CPU buffers are freed (best effort). */
    private void disable(String why) {
        disabled = true;
        disabledReason = why;
        ModInfo.LOG.error("[rsg-practice] frame export disabled: {}", why);
        try {
            if (pbo) GlStateManager.bindBuffers(PACK, 0);
            if (glReady) release();
        } catch (Throwable ignored) {
            // best effort: the game must keep running
        }
    }

    private void account(double issueUs, double collectUs, long totalUs) {
        final double a = 0.05;
        emaIssueUs = emaIssueUs == 0 ? issueUs : emaIssueUs + a * (issueUs - emaIssueUs);
        emaCollectUs = emaCollectUs == 0 ? collectUs : emaCollectUs + a * (collectUs - emaCollectUs);
        emaTotalUs = emaTotalUs == 0 ? totalUs : emaTotalUs + a * (totalUs - emaTotalUs);
        lastTotalUs = totalUs;
        if (totalUs > maxTotalUs) maxTotalUs = totalUs;
    }

    private void updateFps(long nowNs) {
        if (fpsWindowStart == 0) fpsWindowStart = nowNs;
        fpsFrames++;
        long span = nowNs - fpsWindowStart;
        if (span >= 1_000_000_000L) {
            fps = fpsFrames * 1e9 / span;
            fpsFrames = 0;
            fpsWindowStart = nowNs;
        }
    }

    /** Capture status for {@code frame.status} (any thread). */
    public static JsonObject status() {
        FrameCapture c = instance;
        if (c == null) return Json.obj("installed", false);
        return Json.obj(
                "installed", true,
                "disabled", c.disabled,
                "disabled_reason", c.disabledReason,
                "gl", c.glInfo,
                "mode", !c.glReady ? null : (c.pbo ? "pbo" : "sync"),
                "fences", c.glReady ? c.fences : null,
                "fps", Math.round(c.fps * 10.0) / 10.0,
                "captures", c.captures,
                "published", c.collected,
                "dropped", c.dropped,
                "busy_skips", c.busySkips,
                "forced_waits", c.forced,
                "render_cost_us", Json.obj(
                        "issue_ema", Math.round(c.emaIssueUs),
                        "collect_ema", Math.round(c.emaCollectUs),
                        "total_ema", Math.round(c.emaTotalUs),
                        "total_last", c.lastTotalUs,
                        "total_max", c.maxTotalUs),
                "last_capture_age_ms", c.lastCaptureWallMs == 0 ? null : System.currentTimeMillis() - c.lastCaptureWallMs,
                "max_hz", c.cfg.maxHz);
    }
}
