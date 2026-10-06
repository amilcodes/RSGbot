package com.rsgagent.practice.frame;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeComponent;
import com.rsgagent.practice.core.PracticeConfig;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.ServerHolder;
import com.rsgagent.practice.core.Threads;
import com.rsgagent.practice.core.api.OpRegistry;
import com.rsgagent.practice.core.api.OpSpec;
import com.rsgagent.practice.core.api.OpThread;
import com.rsgagent.practice.frame.client.FrameCapture;
import com.rsgagent.practice.oracle.OracleClientAccess;
import net.minecraft.server.MinecraftServer;

import static com.rsgagent.practice.core.SafetyGate.Level.READ;

/**
 * Frame export: TRAINING / PRACTICE ONLY (Python: {@code Channel.FRAME_MOD}).
 *
 * <p>The client reads its own finished frame on the render thread (asynchronous pixel-buffer
 * readback, {@code frame.client.FrameCapture}) and serves it on a sibling localhost socket
 * ({@link FrameServer}, PROTOCOL.md section 15) with the oracle's token. A background session
 * then perceives the game while its window is covered by the operator's applications (the
 * window server stops refreshing a fully covered window's image). Privacy: the mod only ever
 * has the game's own pixels.
 *
 * <p>Gate {@code FRAME_EXPORT}: dev_mode, a cheats-enabled singleplayer world not open to LAN, the
 * physical client and {@code frame_export.enabled} (config file only), re-checked per request,
 * per stream frame and every 250 ms on the render thread. The world marker records
 * {@code features_used.frame_export}; the F3 tag shows {@code frames=MOD} while a frame client is
 * connected. The oracle op {@code frame.status} (READ) reports the port and the capture state.
 *
 * <p>Owner: frame.
 */
public final class FrameExportComponent implements PracticeComponent {
    public static final String ID = "frame";

    private PracticeContext ctx;
    private FrameStore store;
    private FrameServer server;

    @Override
    public String id() {
        return ID;
    }

    @Override
    public void init(PracticeContext ctx) {
        this.ctx = ctx;
        PracticeConfig c = ctx.config();
        OpRegistry.register(OpSpec.sync(ID, "frame.status", READ, OpThread.IO,
                "frame export: enabled, frame socket port, gate, capture mode and per-frame render cost",
                (o, a) -> status()));
        boolean wanted = c.devMode && c.frameExport.enabled;
        if (!wanted) return;
        if (!OracleClientAccess.PHYSICAL_CLIENT) {
            ModInfo.LOG.info("[rsg-practice] frame export needs the physical client; off on this dedicated server");
            return;
        }
        if (!c.oracle.enabled) {
            ModInfo.LOG.warn("[rsg-practice] frame_export.enabled needs oracle.enabled (same token); frame export is off");
            return;
        }
        if (SafetyGate.rulesetSentinelPresent()) return;
        store = new FrameStore(c.frameExport.cpuBuffers);
        server = new FrameServer(c, store, FrameCapture::status);
        server.setFeatureNote(session -> {
            MinecraftServer s = ServerHolder.get();
            if (s == null) return;
            Threads.server(s, () -> {
                ctx.noteFeatureUsed(s, "frame_export", "session " + session);
                return null;
            });
        });
        server.start();
    }

    @Override
    public void initClient(PracticeContext ctx) {
        if (store != null) {
            FrameCapture.install(store, ctx.config().frameExport);
            ModInfo.LOG.warn("[rsg-practice] frame export available (frame_export.enabled, port {}): TRAINING/PRACTICE ONLY",
                    ctx.config().frameExport.effectivePort(ctx.config().oracle.port));
        }
    }

    @Override
    public JsonObject status() {
        PracticeConfig c = ctx == null ? null : ctx.config();
        JsonObject o = OracleClientAccess.PHYSICAL_CLIENT ? FrameCapture.status() : Json.obj("installed", false);
        o.addProperty("enabled", c != null && c.devMode && c.frameExport.enabled);
        o.addProperty("state", server == null ? "off" : (server.isListening() ? "listening" : "stopped"));
        o.add("port", Json.of(c == null ? null : c.frameExport.effectivePort(c.oracle.port)));
        o.add("clients", Json.of(server == null ? 0 : server.clientCount()));
        o.add("error", Json.of(server == null ? null : server.lastError()));
        o.add("gate", Json.of(SafetyGate.refusal(SafetyGate.Level.FRAME_EXPORT, ServerHolder.get())));
        if (store != null) o.add("store", store.status());
        if (server != null) o.add("sessions", server.sessionsJson());
        return o;
    }
}
