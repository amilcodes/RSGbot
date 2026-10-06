package com.rsgagent.practice.input;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.PracticeComponent;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.Threads;
import com.rsgagent.practice.core.api.OpContext;
import com.rsgagent.practice.core.api.OpException;
import com.rsgagent.practice.core.api.OpRegistry;
import com.rsgagent.practice.core.api.OpSpec;
import com.rsgagent.practice.core.api.OpThread;
import com.rsgagent.practice.core.api.SessionHooks;
import com.rsgagent.practice.input.client.RemoteInputController;
import net.minecraft.server.MinecraftServer;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

import static com.rsgagent.practice.core.SafetyGate.Level.READ;
import static com.rsgagent.practice.core.SafetyGate.Level.REMOTE_INPUT;

/**
 * Remote (background) input: TRAINING / PRACTICE ONLY (Python: {@code Channel.INPUT_MOD}).
 *
 * <p>The agent still perceives only rendered pixels; its keyboard and mouse events arrive over
 * the oracle instead of the OS event stream and are applied inside the client through the
 * vanilla input handlers, so the game keeps playing while another application has focus.
 * Gate level {@code REMOTE_INPUT}: dev_mode, a cheats-enabled integrated world not open to LAN,
 * the physical client and {@code remote_input.enabled} (config file only). Every hard-release
 * trigger (session close, heartbeat lapse, gate loss, world unload, the window gaining focus, a
 * real key or click, {@code input.release_all}, {@code input.disengage}) releases every key the
 * agent held. Ops: PROTOCOL.md section 14; design: DESIGN.md "Remote input".
 *
 * <p>Owner: input.
 */
public final class RemoteInputComponent implements PracticeComponent {
    public static final String ID = "input";
    static final int MAX_EVENTS_PER_REQUEST = 1024;

    private final RemoteInputState state = RemoteInputState.get();
    private PracticeContext ctx;
    private ScheduledExecutorService watchdog;

    @Override
    public String id() {
        return ID;
    }

    @Override
    public void init(PracticeContext ctx) {
        this.ctx = ctx;
        PracticeConfig c = ctx.config();
        state.configure(c.remoteInput);
        SessionHooks.addCloseListener(state::onSessionClosed);
        OpRegistry.register(OpSpec.sync(ID, "input.engage", REMOTE_INPUT, OpThread.IO,
                "take the remote-input lease {heartbeat_timeout_ms?}; returns the lease and the client's input geometry",
                this::engage));
        OpRegistry.register(OpSpec.sync(ID, "input.events", REMOTE_INPUT, OpThread.IO,
                "queue input events {lease, seq?, events:[key|button|look|cursor|scroll|char]} for the render thread",
                this::events));
        OpRegistry.register(OpSpec.sync(ID, "input.heartbeat", READ, OpThread.IO,
                "keep the lease alive {lease, held:[glfw key codes], held_buttons:[0..2]}; keys not listed are released",
                this::heartbeat));
        OpRegistry.register(OpSpec.sync(ID, "input.release_all", READ, OpThread.IO,
                "release every key and button remote input holds {reason?} (any session; never refused while dev_mode is on)",
                (o, a) -> {
                    String why = Json.str(a, "reason", "release_all");
                    List<Integer> held = state.releaseAll("client: " + why);
                    return Json.obj("released", Json.of(held), "phase", state.phase().name().toLowerCase(java.util.Locale.ROOT));
                }));
        OpRegistry.register(OpSpec.sync(ID, "input.disengage", READ, OpThread.IO,
                "release everything and end the engagement {lease}",
                (o, a) -> {
                    if (state.phase() == RemoteInputState.Phase.IDLE) return Json.obj("disengaged", false, "phase", "idle");
                    state.checkLease(o.sessionId(), Json.str(a, "lease", ""), false);
                    state.disengage("client");
                    return Json.obj("disengaged", true, "phase", "idle");
                }));
        OpRegistry.register(OpSpec.sync(ID, "input.status", READ, OpThread.IO,
                "engagement, held keys, focus, fps and counters",
                (o, a) -> {
                    JsonObject s = state.status();
                    s.add("gate", Json.of(SafetyGate.refusal(REMOTE_INPUT, o.server())));
                    return s;
                }));
        if (c.devMode && c.remoteInput.enabled) {
            watchdog = Executors.newSingleThreadScheduledExecutor(r -> {
                Thread t = new Thread(r, "rsgp-input-watchdog");
                t.setDaemon(true);
                return t;
            });
            watchdog.scheduleWithFixedDelay(() -> {
                try {
                    state.checkTimeouts(System.currentTimeMillis());
                } catch (Throwable t) {
                    com.rsgagent.practice.core.ModInfo.LOG.warn("[rsg-practice] remote input watchdog: {}", t.toString());
                }
            }, 100, 100, TimeUnit.MILLISECONDS);
        }
    }

    @Override
    public void initClient(PracticeContext ctx) {
        // The render-thread hooks exist only when remote input can ever be used in this game
        // session (both flags are read from the config file at startup).
        if (ctx.config().devMode && ctx.config().remoteInput.enabled) {
            RemoteInputController.install(state);
            com.rsgagent.practice.core.ModInfo.LOG.warn("[rsg-practice] remote input available (remote_input.enabled): TRAINING/PRACTICE ONLY");
        }
    }

    @Override
    public void onServerStopping(MinecraftServer server) {
        state.disengage("world_unloaded");
    }

    @Override
    public JsonObject status() {
        return state.status();
    }

    // -- ops ------------------------------------------------------------------------------------------------

    private JsonElement engage(OpContext o, JsonObject a) throws OpException {
        if (!state.clientInstalled()) {
            throw new OpException(OpException.NOT_AVAILABLE, "remote input is not installed in this client (dev_mode and remote_input.enabled must be true when the game starts)");
        }
        long timeout;
        try {
            timeout = Json.l(a, "heartbeat_timeout_ms", state.cfg().heartbeatTimeoutMs);
        } catch (RuntimeException e) {
            throw OpException.badRequest("heartbeat_timeout_ms must be an integer");
        }
        if (timeout < 250 || timeout > 5000) throw OpException.badRequest("heartbeat_timeout_ms must be in [250, 5000]");
        String lease = state.engage(o.sessionId(), timeout);
        MinecraftServer server = o.server();
        if (server != null && ctx != null) {
            String session = o.sessionId();
            // the world marker records it, so EVAL_POSTRUN refuses to certify this world
            Threads.server(server, () -> {
                ctx.noteFeatureUsed(server, "remote_input", "session " + session);
                return null;
            });
        }
        double f = state.mouseSensitivity * 0.6F + 0.2F;
        double g = f * f * f * 8.0;
        JsonObject r = Json.obj(
                "lease", lease,
                "session", o.sessionId(),
                "heartbeat_timeout_ms", timeout,
                "window", Json.of(new int[]{state.windowW, state.windowH}),
                "fb", Json.of(new int[]{state.fbW, state.fbH}),
                "gui_scale", state.guiScale,
                "mouse_sensitivity", state.mouseSensitivity,
                "invert_y", state.invertY,
                "smooth_camera", state.smoothCamera,
                "deg_per_count", 0.15 * g,
                "max_fps", state.maxFps,
                "vsync", state.vsync,
                "focused", state.focused,
                "screen", state.screen,
                "fps", Math.round(state.fps * 10.0) / 10.0,
                "frame", state.frames);
        return r;
    }

    private JsonElement events(OpContext o, JsonObject a) throws OpException {
        JsonElement ev = a == null ? null : a.get("events");
        if (ev == null || !ev.isJsonArray()) throw OpException.badRequest("args.events must be an array");
        JsonArray arr = ev.getAsJsonArray();
        if (arr.size() > MAX_EVENTS_PER_REQUEST) throw OpException.badRequest("at most " + MAX_EVENTS_PER_REQUEST + " events per request");
        List<RemoteEvent> batch = new ArrayList<>(arr.size());
        int w = state.windowW;
        int h = state.windowH;
        for (int i = 0; i < arr.size(); i++) {
            RemoteEvent e = RemoteEvent.parse(arr.get(i), i);
            if (e.kind == RemoteEvent.Kind.CURSOR && w > 0 && h > 0 && (e.x < 0 || e.y < 0 || e.x >= w || e.y >= h)) {
                throw OpException.badRequest("out_of_window: events[" + i + "] cursor (" + e.x + ", " + e.y + ") outside the " + w + "x" + h + " pt window");
            }
            if (e.kind == RemoteEvent.Kind.LOOK && state.smoothCamera) {
                throw new OpException(OpException.CONFLICT, "smooth camera (cinematic) is on: look counts would not follow the calibrated gain");
            }
            batch.add(e);
        }
        int queued = state.enqueue(o.sessionId(), Json.str(a, "lease", ""), batch);
        JsonElement seq = a.get("seq");
        return Json.obj("accepted", batch.size(), "seq", seq, "queued", queued);
    }

    private JsonElement heartbeat(OpContext o, JsonObject a) throws OpException {
        Set<Integer> keys = ints(a, "held");
        Set<Integer> buttons = ints(a, "held_buttons");
        return state.heartbeat(o.sessionId(), Json.str(a, "lease", ""), keys, buttons);
    }

    private static Set<Integer> ints(JsonObject a, String k) throws OpException {
        JsonElement e = a == null ? null : a.get(k);
        Set<Integer> out = new HashSet<>();
        if (e == null || e.isJsonNull()) return out;
        if (!e.isJsonArray()) throw OpException.badRequest("args." + k + " must be an array of integers");
        try {
            for (JsonElement x : e.getAsJsonArray()) out.add(x.getAsInt());
        } catch (RuntimeException ex) {
            throw OpException.badRequest("args." + k + " must be an array of integers");
        }
        return out;
    }
}
