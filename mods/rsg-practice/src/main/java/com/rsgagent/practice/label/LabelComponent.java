package com.rsgagent.practice.label;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import com.rsgagent.practice.command.CommandUtil;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeComponent;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.api.OpException;
import com.rsgagent.practice.core.api.OpRegistry;
import com.rsgagent.practice.core.api.OpSpec;
import com.rsgagent.practice.core.api.OpThread;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.command.CommandManager;
import net.minecraft.server.command.ServerCommandSource;
import net.minecraft.text.LiteralText;

import java.nio.file.Path;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;

import static com.rsgagent.practice.core.SafetyGate.Level.READ;

/**
 * Detector auto-labelling (client side): projects entity AABBs and selected block categories to
 * screen-space boxes with the exact camera matrices of each rendered frame, and streams them on
 * the "labels" channel and/or a JSONL file. Draws nothing unless labels.debug_draw / frame_tag.
 *
 * <p>This class is loaded on both physical sides and must not reference client classes. The
 * client half ({@code label.client.*}) installs a {@link ClientBridge} from {@code initClient};
 * on a dedicated server the bridge stays null and the label ops answer {@code not_available}.
 *
 * <p>Owner: label.
 */
public final class LabelComponent implements PracticeComponent {
    public static final String ID = "label";
    public static final long SNAPSHOT_TIMEOUT_MS = 10_000;

    /** Implemented by label.client.Labeller (client only). All methods are callable from any thread. */
    public interface ClientBridge {
        /** {"frame","fps","enabled","sink","file",...}. */
        JsonObject status();

        /** Effective settings after applying {@code args} (labels.configure); IllegalArgumentException on bad args. */
        JsonObject configure(JsonObject args);

        /** Completes with the LabelFrame of the next rendered frame (forced, regardless of every_n_frames). */
        CompletableFuture<JsonObject> snapshot(JsonObject args);
    }

    private static volatile ClientBridge bridge;
    /** Rendered-frame counter (every completed GameRenderer#render); -1 on a dedicated server. */
    private static volatile long frame = -1;

    private PracticeContext ctx;

    @Override
    public String id() {
        return ID;
    }

    /** Rendered-frame counter for {@code clock.sync} (oracle); -1 when there is no client. Any thread. */
    public static long currentFrame() {
        return frame;
    }

    /** Called by label.client.Labeller once per rendered frame. */
    public static void publishFrame(long f) {
        frame = f;
    }

    /** Installed by label.client.Labeller#init (client only). */
    public static void installBridge(ClientBridge b) {
        bridge = b;
    }

    @Override
    public void init(PracticeContext ctx) {
        this.ctx = ctx;
        if (ctx.isClient()) {
            // Replaced with the real handlers by label.client.Labeller#init (initClient).
            OpRegistry.register(OpSpec.todo(ID, "labels.configure", READ, OpThread.CLIENT, "set every_n_frames, categories, max distance, sink (global stream override)"));
            OpRegistry.register(OpSpec.todo(ID, "labels.snapshot", READ, OpThread.CLIENT, "label the next rendered frame and return it"));
            OpRegistry.register(OpSpec.todo(ID, "labels.status", READ, OpThread.CLIENT, "frame counter, fps, sink state"));
        } else {
            for (String op : new String[]{"labels.configure", "labels.snapshot", "labels.status"}) {
                OpRegistry.register(OpSpec.sync(ID, op, READ, OpThread.IO, "detector labels (physical client only)", (c, a) -> {
                    throw new OpException(OpException.NOT_AVAILABLE, "labels need the physical client; this is a dedicated server");
                }));
            }
        }
    }

    /** Real op handlers; called by the client half once its bridge is installed. */
    public static void registerClientOps() {
        OpRegistry.register(OpSpec.sync(ID, "labels.configure", READ, OpThread.IO,
                "set every_n_frames, categories, max distance, sink (global stream override; {\"reset\":true} reverts to config)",
                (c, args) -> {
                    ClientBridge b = requireBridge();
                    try {
                        return b.configure(args);
                    } catch (IllegalArgumentException | IllegalStateException e) {
                        throw OpException.badRequest(e.getMessage());
                    }
                }));
        OpRegistry.register(OpSpec.sync(ID, "labels.status", READ, OpThread.IO, "frame counter, fps, sink state",
                (c, args) -> requireBridge().status()));
        OpRegistry.register(OpSpec.async(ID, "labels.snapshot", READ, SNAPSHOT_TIMEOUT_MS,
                "label the next rendered frame and return it (args: categories?, plus any labels.configure field for this frame only)",
                (c, args) -> {
                    CompletableFuture<JsonObject> f;
                    try {
                        f = requireBridge().snapshot(args);
                    } catch (IllegalArgumentException e) {
                        throw OpException.badRequest(e.getMessage());
                    }
                    return f.thenApply(o -> (JsonElement) o);
                }));
    }

    private static ClientBridge requireBridge() throws OpException {
        ClientBridge b = bridge;
        if (b == null) throw new OpException(OpException.NOT_AVAILABLE, "label client not initialised");
        return b;
    }

    @Override
    public void initClient(PracticeContext ctx) {
        com.rsgagent.practice.label.client.Labeller.init(ctx);
    }

    @Override
    public void registerCommands(LiteralArgumentBuilder<ServerCommandSource> root, PracticeContext ctx) {
        root.then(CommandManager.literal("labels")
                .then(CommandManager.literal("status").executes(c -> {
                    if (!CommandUtil.gate(c, SafetyGate.Level.READ)) return 0;
                    CommandUtil.ok(c, "labels: " + Json.WIRE.toJson(status()));
                    return 1;
                }))
                .then(CommandManager.literal("once").executes(c -> {
                    if (!CommandUtil.gate(c, SafetyGate.Level.READ)) return 0;
                    return once(c.getSource());
                })));
    }

    /** /rsgp labels once: label the next frame and write it to <output>/labels/once-<frame>.json. */
    private int once(ServerCommandSource src) {
        ClientBridge b = bridge;
        if (b == null) {
            src.sendError(new LiteralText("[rsg-practice] labels need the physical client (not available on a dedicated server)"));
            return 0;
        }
        MinecraftServer server = src.getMinecraftServer();
        CompletableFuture<JsonObject> f;
        try {
            f = b.snapshot(null);
        } catch (RuntimeException e) {
            src.sendError(new LiteralText("[rsg-practice] labels once: " + e.getMessage()));
            return 0;
        }
        withTimeout(f, SNAPSHOT_TIMEOUT_MS).whenComplete((msg, err) -> {
            String text;
            boolean ok = false;
            if (err != null) {
                Throwable t = err.getCause() != null ? err.getCause() : err;
                text = "[rsg-practice] labels once failed: " + t.getMessage();
            } else {
                try {
                    long fr = Json.l(msg, "frame", -1);
                    Path p = ctx.output("labels").resolve("once-" + fr + ".json");
                    Json.writeAtomic(p, msg);
                    int n = msg.has("boxes") && msg.get("boxes").isJsonArray() ? msg.getAsJsonArray("boxes").size() : 0;
                    text = "[rsg-practice] labels once: frame " + fr + ", " + n + " boxes -> " + p;
                    ok = true;
                } catch (Exception e) {
                    text = "[rsg-practice] labels once: could not write file: " + e;
                }
            }
            final String t2 = text;
            final boolean ok2 = ok;
            server.execute(() -> {
                if (ok2) src.sendFeedback(new LiteralText(t2), false);
                else src.sendError(new LiteralText(t2));
            });
        });
        return 1;
    }

    @Override
    public JsonObject status() {
        ClientBridge b = bridge;
        if (b != null) {
            try {
                JsonObject s = b.status();
                s.addProperty("implemented", true);
                return s;
            } catch (RuntimeException e) {
                ModInfo.LOG.debug("[rsg-practice] label status failed: {}", e.toString());
            }
        }
        return Json.obj("enabled", ctx != null && ctx.config().labels.enabled && SafetyGate.devMode(),
                "every_n_frames", ctx == null ? null : ctx.config().labels.everyNFrames,
                "sink", ctx == null ? null : ctx.config().labels.sink,
                "client", false,
                "implemented", true);
    }

    /** Java 8 has no CompletableFuture#orTimeout: fails {@code f} with a TimeoutException after {@code ms}. */
    public static <T> CompletableFuture<T> withTimeout(CompletableFuture<T> f, long ms) {
        if (f.isDone()) return f;
        java.util.concurrent.ScheduledFuture<?> t = TimeoutShim.EXEC.schedule(
                () -> f.completeExceptionally(new java.util.concurrent.TimeoutException("no labelled frame within " + ms + " ms")),
                ms, TimeUnit.MILLISECONDS);
        f.whenComplete((v, e) -> t.cancel(false));
        return f;
    }

    private static final class TimeoutShim {
        private static final java.util.concurrent.ScheduledExecutorService EXEC =
                java.util.concurrent.Executors.newSingleThreadScheduledExecutor(r -> {
                    Thread t = new Thread(r, "rsgp-labels-timeout");
                    t.setDaemon(true);
                    return t;
                });
    }
}
