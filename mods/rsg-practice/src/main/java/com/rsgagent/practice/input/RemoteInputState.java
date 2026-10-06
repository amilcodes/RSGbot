package com.rsgagent.practice.input;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Announcer;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.api.Channel;
import com.rsgagent.practice.core.api.OpException;
import com.rsgagent.practice.core.api.Streams;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

/**
 * The engagement of remote input (one owner session at a time), the event queue between the
 * oracle IO threads and the render thread, the logical key state used for the deny list and the
 * held-key reconciliation, and the render-thread snapshot the ops report. Common code: no
 * client classes are referenced here, so the oracle ops can run on any physical side.
 *
 * <p>Phases: {@code idle} (vanilla behaviour), {@code engaged} (events accepted, focus overrides
 * active), {@code suspended} (the operator took the window, the heartbeat lapsed or a release
 * was forced: events refused, vanilla behaviour, the client must call {@code input.engage}
 * again). Every transition out of {@code engaged} bumps the release epoch, which makes the render
 * thread release every virtual key and button before it does anything else.
 *
 * <p>Owner: input.
 */
public final class RemoteInputState {
    public enum Phase { IDLE, ENGAGED, SUSPENDED }

    public static final String NOT_ENGAGED = "not_engaged";
    public static final String SUSPENDED = "suspended";
    public static final String DENIED = "denied";

    private static final RemoteInputState INSTANCE = new RemoteInputState();
    private static final SecureRandom RNG = new SecureRandom();

    public static RemoteInputState get() {
        return INSTANCE;
    }

    // -- config (read once) ----------------------------------------------------------------------
    private volatile PracticeConfig.RemoteInput cfg = new PracticeConfig.RemoteInput();
    /** True once the client-side controller is installed (physical client, enabled at startup). */
    private volatile boolean clientInstalled;

    // -- engagement (guarded by this) ------------------------------------------------------------
    private volatile Phase phase = Phase.IDLE;
    private volatile String owner;
    private String lease;
    private volatile String reason;
    private volatile long heartbeatTimeoutMs = 500;
    private volatile long lastBeatMs;
    private volatile long engagedAtMs;
    /** Logically held keys (as of enqueue) -> last time the client asserted them. */
    private final Map<Integer, Long> keys = new HashMap<>();
    private final Map<Integer, Long> buttons = new HashMap<>();

    // -- queue -----------------------------------------------------------------------------------
    private final ConcurrentLinkedQueue<RemoteEvent> queue = new ConcurrentLinkedQueue<>();
    private final AtomicInteger queued = new AtomicInteger();
    private final AtomicLong releaseEpoch = new AtomicLong();
    private final AtomicLong pushSeq = new AtomicLong();

    // -- counters --------------------------------------------------------------------------------
    public final AtomicLong events = new AtomicLong();
    public final AtomicLong applied = new AtomicLong();
    public final AtomicLong lookDropped = new AtomicLong();
    public final AtomicLong physicalDropped = new AtomicLong();
    public final AtomicLong denied = new AtomicLong();
    public final AtomicLong releases = new AtomicLong();
    public final AtomicLong reconciled = new AtomicLong();
    public final AtomicLong applyErrors = new AtomicLong();
    /** Events polled after a release that happened after they were queued (never applied). */
    public final AtomicLong staleDropped = new AtomicLong();

    // -- render-thread snapshot (written by the controller each frame) ----------------------------
    public volatile int windowW;
    public volatile int windowH;
    public volatile int fbW;
    public volatile int fbH;
    public volatile double guiScale;
    public volatile double mouseSensitivity = 0.5;
    public volatile boolean invertY;
    public volatile boolean smoothCamera;
    public volatile boolean focused;
    public volatile boolean screenOpen;
    public volatile String screen;
    public volatile int maxFps;
    public volatile boolean vsync;
    public volatile double fps;
    public volatile long frames;
    public volatile long lastFrameMs;
    public volatile double cursorX = Double.NaN;
    public volatile double cursorY = Double.NaN;
    /** Bound GLFW codes of the chat, command and fullscreen keys (-1 unbound / mouse). */
    public volatile int keyChat = 84;
    public volatile int keyCommand = 47;
    public volatile int keyFullscreen = 300;

    private RemoteInputState() {}

    public void configure(PracticeConfig.RemoteInput c) {
        cfg = c == null ? new PracticeConfig.RemoteInput() : c;
    }

    public PracticeConfig.RemoteInput cfg() {
        return cfg;
    }

    public void markClientInstalled() {
        clientInstalled = true;
    }

    public boolean clientInstalled() {
        return clientInstalled;
    }

    public Phase phase() {
        return phase;
    }

    public boolean engaged() {
        return phase == Phase.ENGAGED;
    }

    public String owner() {
        return owner;
    }

    public long releaseEpoch() {
        return releaseEpoch.get();
    }

    // -- engagement ---------------------------------------------------------------------------------

    /** Engage for {@code session}; returns the new lease. Releases whatever a previous engagement held. */
    public synchronized String engage(String session, long timeoutMs) throws OpException {
        if (phase == Phase.ENGAGED && owner != null && !owner.equals(session)) {
            throw new OpException(OpException.CONFLICT, "remote input is engaged by session " + owner);
        }
        if (phase != Phase.IDLE) releaseLocked("re-engage");
        byte[] b = new byte[16];
        RNG.nextBytes(b);
        StringBuilder sb = new StringBuilder(32);
        for (byte x : b) sb.append(String.format("%02x", x & 0xff));
        lease = sb.toString();
        owner = session;
        reason = null;
        heartbeatTimeoutMs = Math.max(250L, Math.min(5000L, timeoutMs));
        long now = System.currentTimeMillis();
        lastBeatMs = now;
        engagedAtMs = now;
        phase = Phase.ENGAGED;
        Announcer.setFlag("input", "REMOTE");
        publish("engaged", null, new ArrayList<>(), new ArrayList<>());
        ModInfo.LOG.warn("[rsg-practice] remote input ENGAGED by oracle session {} (heartbeat {} ms; training/practice only)", session, heartbeatTimeoutMs);
        return lease;
    }

    /** Lease check: the session must own the engagement and present its lease (constant time). */
    public synchronized void checkLease(String session, String presented, boolean needEngaged) throws OpException {
        if (phase == Phase.IDLE || owner == null || lease == null) throw new OpException(NOT_ENGAGED, "remote input is not engaged (call input.engage)");
        if (!owner.equals(session)) throw new OpException(NOT_ENGAGED, "remote input is engaged by another session");
        byte[] want = lease.getBytes(StandardCharsets.US_ASCII);
        byte[] got = (presented == null ? "" : presented).getBytes(StandardCharsets.US_ASCII);
        if (!MessageDigest.isEqual(want, got)) throw new OpException(NOT_ENGAGED, "lease does not match the current engagement");
        if (needEngaged && phase == Phase.SUSPENDED) throw new OpException(SUSPENDED, "remote input is suspended (" + reason + "); call input.engage again");
    }

    /** Validates (deny list, queue room) and enqueues a batch atomically; returns the queue length. */
    public synchronized int enqueue(String session, String presented, List<RemoteEvent> batch) throws OpException {
        checkLease(session, presented, true);
        PracticeConfig.RemoteInput c = cfg;
        if (queued.get() + batch.size() > c.maxQueue) {
            throw new OpException(OpException.BUSY, "remote input queue is full (" + c.maxQueue + "); the render thread is not draining");
        }
        // simulate the logical key state over the batch to check the deny list before anything is queued
        Set<Integer> held = new HashSet<>(keys.keySet());
        for (RemoteEvent e : batch) {
            if (e.kind != RemoteEvent.Kind.KEY) continue;
            if (e.down) {
                String why = denial(e.code, held, c);
                if (why != null) {
                    denied.incrementAndGet();
                    publish("refused", why, null, null);
                    throw new OpException(DENIED, why);
                }
                held.add(e.code);
            } else {
                held.remove(e.code);
            }
        }
        long now = System.currentTimeMillis();
        for (RemoteEvent e : batch) {
            if (e.kind == RemoteEvent.Kind.KEY) {
                if (e.down) keys.put(e.code, now);
                else keys.remove(e.code);
            } else if (e.kind == RemoteEvent.Kind.BUTTON) {
                if (e.down) buttons.put(e.code, now);
                else buttons.remove(e.code);
            }
            offerLocked(e);
        }
        events.addAndGet(batch.size());
        lastBeatMs = now;
        return queued.get();
    }

    private String denial(int code, Set<Integer> held, PracticeConfig.RemoteInput c) {
        if (!c.allowF3c && ((code == 67 && held.contains(292)) || (code == 292 && held.contains(67)))) {
            return "F3+C (debug crash) is refused (remote_input.allow_f3c)";
        }
        if (!c.allowFullscreen && code == keyFullscreen) return "the fullscreen key is refused (remote_input.allow_fullscreen)";
        if (!c.allowChat && (code == keyChat || code == keyCommand)) return "the chat and command keys are refused (remote_input.allow_chat)";
        return null;
    }

    /**
     * Heartbeat: refresh liveness and reconcile. Keys and buttons the client no longer lists are
     * released (key-up events are queued, so screens and bindings see a normal release); listed
     * ones refresh their hold timer.
     */
    public synchronized JsonObject heartbeat(String session, String presented, Set<Integer> heldKeys, Set<Integer> heldButtons) throws OpException {
        checkLease(session, presented, false);
        long now = System.currentTimeMillis();
        if (phase == Phase.ENGAGED) {
            lastBeatMs = now;
            List<RemoteEvent> ups = new ArrayList<>();
            for (Integer k : new ArrayList<>(keys.keySet())) {
                if (heldKeys != null && heldKeys.contains(k)) keys.put(k, now);
                else {
                    keys.remove(k);
                    ups.add(RemoteEvent.key(k, false));
                }
            }
            for (Integer b : new ArrayList<>(buttons.keySet())) {
                if (heldButtons != null && heldButtons.contains(b)) buttons.put(b, now);
                else {
                    buttons.remove(b);
                    ups.add(RemoteEvent.button(b, false));
                }
            }
            for (RemoteEvent e : ups) offerLocked(e);
            if (!ups.isEmpty()) {
                reconciled.addAndGet(ups.size());
                ModInfo.LOG.info("[rsg-practice] remote input reconciled {} held key(s) the client no longer holds", ups.size());
            }
        }
        return status();
    }

    /** Timer / per-frame check: heartbeat lapse suspends (and releases); stale holds are released. */
    public synchronized void checkTimeouts(long now) {
        if (phase != Phase.ENGAGED) return;
        if (now - lastBeatMs > heartbeatTimeoutMs) {
            suspendLocked("heartbeat_timeout");
            return;
        }
        long maxHold = cfg.maxHoldMs;
        List<RemoteEvent> ups = new ArrayList<>();
        for (Map.Entry<Integer, Long> e : new ArrayList<>(keys.entrySet())) {
            if (now - e.getValue() > maxHold) {
                keys.remove(e.getKey());
                ups.add(RemoteEvent.key(e.getKey(), false));
            }
        }
        for (Map.Entry<Integer, Long> e : new ArrayList<>(buttons.entrySet())) {
            if (now - e.getValue() > maxHold) {
                buttons.remove(e.getKey());
                ups.add(RemoteEvent.button(e.getKey(), false));
            }
        }
        for (RemoteEvent e : ups) offerLocked(e);
        if (!ups.isEmpty()) {
            reconciled.addAndGet(ups.size());
            ModInfo.LOG.warn("[rsg-practice] remote input released {} key(s) held past max_hold_ms", ups.size());
        }
    }

    /** Hard release (queue cleared, every virtual key and button up on the next frame). Any thread. */
    public synchronized List<Integer> releaseAll(String why) {
        List<Integer> held = new ArrayList<>(keys.keySet());
        releaseLocked(why);
        return held;
    }

    public synchronized void suspend(String why) {
        if (phase == Phase.ENGAGED) suspendLocked(why);
    }

    /** End the engagement (lease invalid) and release. */
    public synchronized void disengage(String why) {
        if (phase == Phase.IDLE) return;
        releaseLocked(why);
        phase = Phase.IDLE;
        owner = null;
        lease = null;
        reason = why;
        Announcer.setFlag("input", null);
        publish("disengaged", why, null, null);
        ModInfo.LOG.warn("[rsg-practice] remote input disengaged ({})", why);
    }

    public void onSessionClosed(String session) {
        String o = owner;
        if (o != null && o.equals(session)) disengage("session_closed");
    }

    private void suspendLocked(String why) {
        releaseLocked(why);
        phase = Phase.SUSPENDED;
        reason = why;
        Announcer.setFlag("input", "SUSPENDED");
        publish("suspended", why, null, null);
        ModInfo.LOG.warn("[rsg-practice] remote input suspended ({})", why);
    }

    private void releaseLocked(String why) {
        List<Integer> heldK = new ArrayList<>(keys.keySet());
        List<Integer> heldB = new ArrayList<>(buttons.keySet());
        queue.clear();
        queued.set(0);
        keys.clear();
        buttons.clear();
        releaseEpoch.incrementAndGet();
        releases.incrementAndGet();
        publish("released", why, heldK, heldB);
    }

    /** Queue {@code e} stamped with the current release epoch (callers hold the monitor). */
    private void offerLocked(RemoteEvent e) {
        queue.add(e.inEpoch(releaseEpoch.get()));
        queued.incrementAndGet();
    }

    // -- render-thread queue access ---------------------------------------------------------------

    /** Next queued event or null (render thread). */
    public RemoteEvent poll() {
        RemoteEvent e = queue.poll();
        if (e != null) queued.decrementAndGet();
        return e;
    }

    public int queued() {
        return queued.get();
    }

    // -- reporting --------------------------------------------------------------------------------

    private void publish(String kind, String why, List<Integer> heldK, List<Integer> heldB) {
        JsonObject m = Json.obj("kind", kind, "reason", why, "seq", pushSeq.incrementAndGet(), "session", owner,
                "phase", phase.name().toLowerCase(java.util.Locale.ROOT), "wall_ms", System.currentTimeMillis());
        if (heldK != null) m.add("held", Json.of(new TreeSet<>(heldK)));
        if (heldB != null) m.add("held_buttons", Json.of(new TreeSet<>(heldB)));
        Streams.publish(Channel.INPUT, m);
    }

    public synchronized JsonObject status() {
        long now = System.currentTimeMillis();
        JsonObject counters = Json.obj(
                "events", events.get(), "applied", applied.get(), "look_dropped", lookDropped.get(),
                "physical_dropped", physicalDropped.get(), "denied", denied.get(), "releases", releases.get(),
                "reconciled", reconciled.get(), "apply_errors", applyErrors.get(), "stale_dropped", staleDropped.get());
        JsonArray hk = new JsonArray();
        for (Integer k : new TreeSet<>(keys.keySet())) hk.add(k);
        JsonArray hb = new JsonArray();
        for (Integer b : new TreeSet<>(buttons.keySet())) hb.add(b);
        return Json.obj(
                "enabled", cfg.enabled,
                "client_installed", clientInstalled,
                "phase", phase.name().toLowerCase(java.util.Locale.ROOT),
                "engaged", phase == Phase.ENGAGED,
                "session", owner,
                "reason", reason,
                "held", hk,
                "held_buttons", hb,
                "applied_held", Json.of(VirtualKeys.heldKeys()),
                "queued", queued.get(),
                "heartbeat_timeout_ms", heartbeatTimeoutMs,
                "last_beat_age_ms", phase == Phase.IDLE ? null : now - lastBeatMs,
                "focused", focused,
                "screen", screen,
                "cursor", Double.isNaN(cursorX) ? null : Json.of(new double[]{cursorX, cursorY}),
                "fps", Math.round(fps * 10.0) / 10.0,
                "frame", frames,
                "last_frame_age_ms", lastFrameMs == 0 ? null : now - lastFrameMs,
                "counters", counters);
    }
}
