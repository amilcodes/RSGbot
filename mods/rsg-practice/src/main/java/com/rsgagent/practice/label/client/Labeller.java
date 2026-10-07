package com.rsgagent.practice.label.client;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeContext;
import com.rsgagent.practice.core.SafetyGate;
import com.rsgagent.practice.core.api.Channel;
import com.rsgagent.practice.core.api.Streams;
import com.rsgagent.practice.label.LabelCategory;
import com.rsgagent.practice.label.LabelClassMap;
import com.rsgagent.practice.label.LabelComponent;
import com.rsgagent.practice.label.LabelSettings;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientLifecycleEvents;
import net.fabricmc.fabric.api.client.event.lifecycle.v1.ClientTickEvents;
import net.minecraft.block.Blocks;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.gui.screen.ChatScreen;
import net.minecraft.client.gui.screen.DeathScreen;
import net.minecraft.client.gui.screen.GameMenuScreen;
import net.minecraft.client.gui.screen.Screen;
import net.minecraft.client.gui.screen.ingame.AbstractFurnaceScreen;
import net.minecraft.client.gui.screen.ingame.CraftingScreen;
import net.minecraft.client.gui.screen.ingame.CreativeInventoryScreen;
import net.minecraft.client.gui.screen.ingame.GenericContainerScreen;
import net.minecraft.client.gui.screen.ingame.InventoryScreen;
import net.minecraft.client.render.Camera;
import net.minecraft.client.util.Window;
import net.minecraft.client.util.math.MatrixStack;
import net.minecraft.client.world.ClientWorld;
import net.minecraft.entity.AreaEffectCloudEntity;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EyeOfEnderEntity;
import net.minecraft.entity.ItemEntity;
import net.minecraft.entity.LivingEntity;
import net.minecraft.entity.boss.dragon.EnderDragonEntity;
import net.minecraft.entity.boss.dragon.EnderDragonPart;
import net.minecraft.entity.decoration.EndCrystalEntity;
import net.minecraft.entity.mob.CreeperEntity;
import net.minecraft.entity.mob.EndermanEntity;
import net.minecraft.item.ItemStack;
import net.minecraft.particle.ParticleTypes;
import net.minecraft.server.integrated.IntegratedServer;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.MathHelper;
import net.minecraft.util.math.Matrix4f;
import net.minecraft.util.math.Vec3d;
import net.minecraft.util.registry.Registry;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentLinkedQueue;

/**
 * Per-frame detector labeller on the render thread (DESIGN.md section 5, PROTOCOL.md section 8).
 *
 * <p>Hooks: {@code mixin.label.WorldRendererMixin} calls {@link #captureCamera} at the head of
 * {@code WorldRenderer#render}; {@code mixin.label.GameRendererMixin} calls {@link #onWorldFov}
 * from {@code GameRenderer#getFov(camera, td, true)} and {@link #onFrameEnd} at the tail of
 * {@code GameRenderer#render}. The frame counter counts every completed {@code GameRenderer#render}.
 *
 * <p>Labelling runs every {@code every_n_frames} frames when {@code dev_mode} and
 * {@code labels.enabled} are on, the ruleset sentinel is absent, and someone listens (a stream
 * subscriber, the file sink, the debug overlay, or a pending {@code labels.snapshot}). Otherwise
 * the per-frame cost is a counter increment and two field reads. The message object is built here
 * (cheap) and never mutated after publishing; serialisation happens on the oracle writer thread or
 * the file sink thread.
 *
 * <p>Owner: label.
 */
public final class Labeller {
    private static final CameraSnapshot CAMERA = new CameraSnapshot();
    private static final BlockScanner SCANNER = new BlockScanner();
    private static final Occlusion OCCLUSION = new Occlusion();
    private static final ConcurrentLinkedQueue<Pending> SNAPSHOTS = new ConcurrentLinkedQueue<>();
    private static final double[] OUT = new double[5];

    private static PracticeContext ctx;
    private static LabelClassMap classMap;
    private static volatile LabelSettings base;
    private static volatile LabelSettings settings;
    private static volatile boolean overridden;

    private static long frame;
    private static volatile long clientTicks;
    private static double pendingFov = Double.NaN;
    /** World FOV of the last world pass (render thread; read by frame export for its frame header). */
    private static double lastWorldFov = Double.NaN;

    private static volatile LabelFileSink fileSink;
    private static boolean fileSinkFailed;

    private static long fpsWindowStart;
    private static int fpsFrames;
    private static volatile double fps;
    private static volatile long labelledFrames;
    private static volatile long lastLabelledFrame = -1;
    private static volatile double lastLabelMs;
    private static volatile int lastBoxCount;
    private static long lastErrorLogMs;

    private static final class Pending {
        final LabelSettings settings;
        final CompletableFuture<JsonObject> future = new CompletableFuture<>();

        Pending(LabelSettings settings) {
            this.settings = settings;
        }
    }

    private Labeller() {}

    // --- lifecycle ------------------------------------------------------------------------

    public static void init(PracticeContext c) {
        ctx = c;
        base = LabelSettings.fromConfig(c.config().labels);
        settings = base;
        classMap = LabelClassMap.load(c.gameDir().resolve(c.config().scenario.extraDir).resolve(LabelClassMap.RESOURCE));
        ClientTickEvents.END_CLIENT_TICK.register(mc -> clientTicks++);
        ClientLifecycleEvents.CLIENT_STOPPING.register(mc -> closeFileSink());
        DebugOverlay.register();
        LabelComponent.installBridge(new Bridge());
        LabelComponent.registerClientOps();
    }

    /** Camera snapshot slot written by WorldRendererMixin. */
    public static CameraSnapshot camera() {
        return CAMERA;
    }

    public static long frame() {
        return frame;
    }

    private static boolean enabledCheap() {
        PracticeContext c = ctx;
        return c != null && c.config().labels.enabled && SafetyGate.devMode();
    }

    static boolean debugDrawActive() {
        PracticeContext c = ctx;
        return c != null && c.config().labels.debugDraw && enabledCheap() && !SafetyGate.rulesetSentinelPresent();
    }

    // --- hooks (render thread) ------------------------------------------------------------

    /** GameRenderer#getFov(camera, tickDelta, true) RETURN: the world FOV of the frame being rendered. */
    public static void onWorldFov(double fovDeg) {
        pendingFov = fovDeg;
        lastWorldFov = fovDeg;
    }

    /** World FOV (degrees, sprint and effects applied) of the last rendered world pass, NaN before one. Render thread. */
    public static double lastWorldFov() {
        return lastWorldFov;
    }

    /** WorldRenderer#render HEAD. */
    public static void captureCamera(MatrixStack matrices, float tickDelta, Camera camera, Matrix4f projection) {
        double fov = pendingFov;
        pendingFov = Double.NaN;
        if (!enabledCheap()) return;
        CAMERA.capture(frame + 1, matrices, tickDelta, camera, projection, fov);
    }

    /** GameRenderer#render TAIL (end of the frame, just before the buffer swap). */
    public static void onFrameEnd() {
        long f = ++frame;
        LabelComponent.publishFrame(f);
        long wallMs = System.currentTimeMillis();
        long monoNs = System.nanoTime();
        updateFps(monoNs);
        if (!enabledCheap()) {
            if (!SNAPSHOTS.isEmpty()) failSnapshots("labels are disabled (dev_mode and labels.enabled must be true in config/rsg-practice.json)");
            return;
        }
        if (SafetyGate.rulesetSentinelPresent()) {
            if (!SNAPSHOTS.isEmpty()) failSnapshots(SafetyGate.explain(SafetyGate.RULESET_RUN));
            return;
        }
        MinecraftClient mc = MinecraftClient.getInstance();
        LabelSettings s = settings;
        if (!s.fileSink() && fileSink != null) closeFileSink();
        boolean wantSnapshot = !SNAPSHOTS.isEmpty();
        boolean stream = s.streamSink() && Streams.hasSubscribers(Channel.LABELS);
        boolean file = s.fileSink() && !fileSinkFailed;
        boolean debug = debugDrawActive();
        boolean due = f % s.everyNFrames == 0 && (stream || file || debug);
        if (due || wantSnapshot) {
            JsonObject msg = null;
            try {
                if (due) {
                    msg = labelFrame(mc, f, s, wallMs, monoNs, false, debug);
                    if (msg != null) {
                        if (stream) Streams.publish(Channel.LABELS, msg);
                        if (file) {
                            LabelFileSink sink = ensureFileSink();
                            if (sink != null) sink.offer(msg);
                        }
                    }
                }
                Pending p;
                while ((p = SNAPSHOTS.poll()) != null) {
                    JsonObject m = (msg != null && p.settings == s) ? msg : labelFrame(mc, f, p.settings, wallMs, monoNs, true, false);
                    p.future.complete(m);
                }
            } catch (Throwable t) {
                logError(t);
                failSnapshots("labelling failed: " + t);
            }
        }
        if (ctx.config().labels.frameTag) {
            Window w = mc.getWindow();
            FrameTag.draw(f, w.getFramebufferWidth(), w.getFramebufferHeight());
        }
    }

    // --- labelling ------------------------------------------------------------------------

    private static final class Rec {
        LabelCategory cat;
        String cls;
        String typeId;
        String blockId;
        Integer id;
        String uuid;
        JsonArray pos;
        Box box;
        BlockPos blockPos;
        Box mergedBlocks;
        JsonObject attrs;
        double[] bbox;
        double[] clip;
        boolean nearClipped;
        double depth;
        Double vis;
    }

    /**
     * Builds one rsg-practice/labels@1 message. Returns null when the frame has no valid camera
     * (no world rendered this frame), unless {@code force} (snapshots), which then reports an
     * empty frame with {@code camera: null}.
     */
    private static JsonObject labelFrame(MinecraftClient mc, long f, LabelSettings s, long wallMs, long monoNs,
                                         boolean force, boolean debug) {
        long t0 = System.nanoTime();
        ClientWorld world = mc.world;
        boolean camValid = world != null && CAMERA.frame == f;
        if (!camValid && !force) return null;
        Window win = mc.getWindow();
        int fbW = win.getFramebufferWidth(), fbH = win.getFramebufferHeight();

        JsonObject msg = new JsonObject();
        msg.addProperty("schema", ModInfo.SCHEMA_LABELS);
        msg.addProperty("frame", f);
        msg.addProperty("wall_ms", wallMs);
        msg.addProperty("mono_ns", monoNs);
        msg.addProperty("client_tick", clientTicks);
        msg.add("tick_delta", camValid ? Json.of(r4(CAMERA.tickDelta)) : null);
        IntegratedServer srv = mc.getServer();
        msg.add("server_tick", srv == null ? null : Json.of(srv.getTicks()));
        msg.add("world_time", world == null ? null : Json.of(world.getTime()));
        msg.add("dimension", world == null ? null : Json.of(world.getRegistryKey().getValue().toString()));
        msg.add("fb", Json.of(new int[]{fbW, fbH}));
        msg.add("window", Json.of(new int[]{win.getWidth(), win.getHeight()}));
        msg.addProperty("gui_scale", win.getScaleFactor());
        msg.addProperty("gui_scale_setting", mc.options.guiScale);
        msg.add("camera", camValid ? cameraJson(mc, s) : null);
        msg.add("screen", Json.of(screenName(mc.currentScreen)));
        msg.addProperty("hud_hidden", mc.options.hudHidden);
        msg.addProperty("debug_hud", mc.options.debugEnabled);
        msg.addProperty("paused", mc.isPaused());

        List<Rec> recs = new ArrayList<>();
        int entitiesSeen = 0, blockTargets = 0;
        OCCLUSION.beginFrame();
        if (camValid) {
            Vec3d cam = CAMERA.cameraPos;
            entitiesSeen = collectEntities(mc, world, s, cam, recs);
            if (s.anyBlockCategory()) {
                List<BlockScanner.Target> targets = SCANNER.scan(world, new BlockPos(cam), s);
                blockTargets = targets.size();
                for (BlockScanner.Target t : targets) {
                    Rec r = new Rec();
                    r.cat = t.category;
                    r.cls = t.category.wire;
                    r.blockId = t.blockId;
                    r.blockPos = t.pos;
                    r.box = t.box;
                    r.mergedBlocks = t.members > 1 ? t.box : null;
                    r.pos = Json.pos(t.pos);
                    r.attrs = t.attrs;
                    recs.add(r);
                }
            }
            // project, drop off-screen / tiny boxes
            List<Rec> kept = new ArrayList<>(recs.size());
            for (Rec r : recs) {
                Box b = r.box;
                if (!Projector.project(CAMERA.pv, cam.x, cam.y, cam.z, b.minX, b.minY, b.minZ, b.maxX, b.maxY, b.maxZ, fbW, fbH, OUT)) continue;
                double[] bbox = {OUT[0], OUT[1], OUT[2], OUT[3]};
                double[] clip = Projector.clipToScreen(bbox, fbW, fbH);
                if (clip == null || clip[2] - clip[0] < s.minBoxPx || clip[3] - clip[1] < s.minBoxPx) continue;
                r.bbox = bbox;
                r.clip = clip;
                r.nearClipped = OUT[Projector.NEAR_CLIPPED] != 0;
                double dx = (b.minX + b.maxX) * 0.5 - cam.x, dy = (b.minY + b.maxY) * 0.5 - cam.y, dz = (b.minZ + b.maxZ) * 0.5 - cam.z;
                r.depth = Math.sqrt(dx * dx + dy * dy + dz * dz);
                kept.add(r);
            }
            kept.sort((a, b) -> Double.compare(a.depth, b.depth));
            Entity viewer = mc.getCameraEntity() != null ? mc.getCameraEntity() : mc.player;
            for (Rec r : kept) {
                r.vis = OCCLUSION.visibility(world, viewer, cam, r.box, r.blockPos, r.mergedBlocks, s.occlusionSamples, s.maxRays);
            }
            recs = kept;
        } else {
            recs.clear();
        }

        JsonArray boxes = new JsonArray();
        float[][] dbg = debug ? new float[recs.size()][] : null;
        int[] dbgColors = debug ? new int[recs.size()] : null;
        int i = 0;
        for (Rec r : recs) {
            JsonObject o = new JsonObject();
            o.addProperty("cls", r.cls);
            o.add("det_cls", Json.of(classMap.detCls(r.cls, r.typeId, r.blockId, r.attrs)));
            o.add("id", Json.of(r.id));
            o.add("uuid", Json.of(r.uuid));
            o.add("block", Json.of(r.blockId));
            o.add("pos", r.pos);
            o.add("bbox", round2(r.bbox));
            o.add("bbox_clipped", round2(r.clip));
            o.addProperty("truncated", r.nearClipped || r.bbox[0] < r.clip[0] || r.bbox[1] < r.clip[1] || r.bbox[2] > r.clip[2] || r.bbox[3] > r.clip[3]);
            o.addProperty("near_clipped", r.nearClipped);
            o.addProperty("depth", r2(r.depth));
            o.add("vis", r.vis == null ? null : Json.of(r3(r.vis)));
            o.add("attrs", r.attrs);
            boxes.add(o);
            if (debug) {
                dbg[i] = new float[]{(float) r.clip[0], (float) r.clip[1], (float) r.clip[2], (float) r.clip[3]};
                dbgColors[i] = DebugOverlay.colorFor(r.cat);
            }
            i++;
        }
        msg.add("boxes", boxes);
        double ms = (System.nanoTime() - t0) / 1e6;
        msg.add("stats", Json.obj("entities_seen", entitiesSeen, "block_targets", blockTargets,
                "blocks_scanned", SCANNER.lastScannedBlocks, "rays", OCCLUSION.raysThisFrame,
                "ray_budget_hit", OCCLUSION.budgetHit, "label_ms", r2(ms)));
        if (debug) DebugOverlay.set(dbg, dbgColors);
        labelledFrames++;
        lastLabelledFrame = f;
        lastLabelMs = ms;
        lastBoxCount = recs.size();
        return msg;
    }

    private static int collectEntities(MinecraftClient mc, ClientWorld world, LabelSettings s, Vec3d cam, List<Rec> out) {
        boolean wantEntity = s.has(LabelCategory.ENTITY), wantEye = s.has(LabelCategory.EYE_OF_ENDER),
                wantCrystal = s.has(LabelCategory.END_CRYSTAL), wantBreath = s.has(LabelCategory.DRAGON_BREATH),
                wantHead = s.has(LabelCategory.DRAGON_HEAD), wantPart = s.has(LabelCategory.DRAGON_PART);
        if (!(wantEntity || wantEye || wantCrystal || wantBreath || wantHead || wantPart)) return 0;
        float td = CAMERA.tickDelta;
        Entity focused = mc.gameRenderer.getCamera().getFocusedEntity();
        double maxD2 = s.maxEntityDistance * s.maxEntityDistance;
        int seen = 0;
        for (Entity e : world.getEntities()) {
            if (e instanceof EnderDragonPart) continue; // emitted through the dragon
            if (e == focused && !CAMERA.thirdPerson) continue;
            if (mc.player != null && e.isInvisibleTo(mc.player)) continue;
            double ix = MathHelper.lerp(td, e.lastRenderX, e.getX());
            double iy = MathHelper.lerp(td, e.lastRenderY, e.getY());
            double iz = MathHelper.lerp(td, e.lastRenderZ, e.getZ());
            boolean dragon = e instanceof EnderDragonEntity;
            double dx = ix - cam.x, dy = iy - cam.y, dz = iz - cam.z;
            double lim = dragon ? (s.maxEntityDistance + 16) * (s.maxEntityDistance + 16) : maxD2;
            if (dx * dx + dy * dy + dz * dz > lim) continue;
            seen++;
            String typeId = Registry.ENTITY_TYPE.getId(e.getType()).toString();
            LabelCategory cat = LabelCategory.ENTITY;
            if (e instanceof EyeOfEnderEntity && wantEye) cat = LabelCategory.EYE_OF_ENDER;
            else if (e instanceof EndCrystalEntity && wantCrystal) cat = LabelCategory.END_CRYSTAL;
            else if (e instanceof AreaEffectCloudEntity && wantBreath && isDragonBreath((AreaEffectCloudEntity) e)) cat = LabelCategory.DRAGON_BREATH;
            boolean emit = cat != LabelCategory.ENTITY
                    || (wantEntity && (s.entityTypes == null || s.entityTypes.contains(typeId)));
            if (emit) {
                Rec r = new Rec();
                r.cat = cat;
                r.cls = cat == LabelCategory.ENTITY ? "entity:" + typeId : cat.wire;
                r.typeId = typeId;
                r.id = e.getEntityId();
                r.uuid = e.getUuidAsString();
                r.pos = Json.vec(new Vec3d(ix, iy, iz));
                r.box = e.getBoundingBox().offset(ix - e.getX(), iy - e.getY(), iz - e.getZ());
                r.attrs = entityAttrs(world, e, typeId, td);
                out.add(r);
            }
            if (dragon && (wantHead || wantPart)) {
                for (EnderDragonPart part : ((EnderDragonEntity) e).getBodyParts()) {
                    boolean head = "head".equals(part.name);
                    if (head ? !wantHead : !wantPart) continue;
                    double px = MathHelper.lerp(td, part.lastRenderX, part.getX());
                    double py = MathHelper.lerp(td, part.lastRenderY, part.getY());
                    double pz = MathHelper.lerp(td, part.lastRenderZ, part.getZ());
                    Rec r = new Rec();
                    r.cat = head ? LabelCategory.DRAGON_HEAD : LabelCategory.DRAGON_PART;
                    r.cls = r.cat.wire;
                    r.typeId = typeId;
                    r.id = part.getEntityId();
                    r.uuid = e.getUuidAsString();
                    r.pos = Json.vec(new Vec3d(px, py, pz));
                    r.box = part.getBoundingBox().offset(px - part.getX(), py - part.getY(), pz - part.getZ());
                    JsonObject a = new JsonObject();
                    a.addProperty("part", part.name);
                    a.addProperty("dragon_health", ((EnderDragonEntity) e).getHealth());
                    r.attrs = a;
                    out.add(r);
                }
            }
        }
        return seen;
    }

    private static boolean isDragonBreath(AreaEffectCloudEntity c) {
        try {
            return c.getParticleType() != null && c.getParticleType().getType() == ParticleTypes.DRAGON_BREATH;
        } catch (RuntimeException ex) {
            return false;
        }
    }

    private static JsonObject entityAttrs(ClientWorld world, Entity e, String typeId, float td) {
        JsonObject a = new JsonObject();
        if (e instanceof LivingEntity) {
            LivingEntity l = (LivingEntity) e;
            a.addProperty("health", l.getHealth());
            a.addProperty("max_health", l.getMaxHealth());
            a.addProperty("baby", l.isBaby());
            ItemStack held = l.getMainHandStack();
            a.add("held", held == null || held.isEmpty() ? null : Json.of(Registry.ITEM.getId(held.getItem()).toString()));
        }
        if (e instanceof ItemEntity) {
            ItemStack st = ((ItemEntity) e).getStack();
            a.add("item", st.isEmpty() ? null : Json.of(Registry.ITEM.getId(st.getItem()).toString()));
            a.addProperty("item_count", st.getCount());
        }
        if (e instanceof EndermanEntity) a.addProperty("angry", ((EndermanEntity) e).isAngry());
        if (e instanceof CreeperEntity) {
            CreeperEntity c = (CreeperEntity) e;
            a.addProperty("fusing", c.getFuseSpeed() > 0);
            a.addProperty("fuse", r3(c.getClientFuseTime(td)));
        }
        if (e instanceof EndCrystalEntity) {
            EndCrystalEntity c = (EndCrystalEntity) e;
            a.addProperty("show_bottom", c.getShowBottom());
            BlockPos t = c.getBeamTarget();
            a.add("beam_target", t == null ? null : Json.pos(t));
            a.addProperty("caged", caged(world, e.getBlockPos()));
        }
        if (e instanceof AreaEffectCloudEntity) {
            AreaEffectCloudEntity c = (AreaEffectCloudEntity) e;
            a.addProperty("radius", r2(c.getRadius()));
            String particle = null;
            try {
                particle = Registry.PARTICLE_TYPE.getId(c.getParticleType().getType()).toString();
            } catch (RuntimeException ignored) {
                // unknown particle
            }
            a.add("particle", Json.of(particle));
        }
        if (e.isOnFire()) a.addProperty("on_fire", true);
        return a;
    }

    /** Iron bars ring of a caged End spike around the crystal (EndSpikeFeature cage: +-2 blocks, top 3 layers). */
    private static boolean caged(ClientWorld world, BlockPos p) {
        int[][] ring = {{2, 0}, {-2, 0}, {0, 2}, {0, -2}};
        for (int[] o : ring) {
            for (int dy = -1; dy <= 1; dy++) {
                if (world.getBlockState(p.add(o[0], dy, o[1])).getBlock() == Blocks.IRON_BARS) return true;
            }
        }
        return false;
    }

    private static JsonObject cameraJson(MinecraftClient mc, LabelSettings s) {
        JsonObject c = new JsonObject();
        c.add("pos", Json.vec(CAMERA.cameraPos));
        c.addProperty("yaw", r4(f3Yaw(CAMERA.yaw)));
        c.addProperty("pitch", r4(CAMERA.pitch));
        c.add("fov", Double.isNaN(CAMERA.fov) ? null : Json.of(r4(CAMERA.fov)));
        c.addProperty("fov_setting", mc.options.fov);
        c.addProperty("third_person", CAMERA.thirdPerson);
        if (s.includeMatrix) {
            JsonArray m = new JsonArray();
            for (double v : CAMERA.pv) m.add(v);
            c.add("pv", m);
        }
        return c;
    }

    /** F3 convention: wrapped to (-180, 180], 0 = south, 90 = west. */
    static double f3Yaw(float yaw) {
        double w = MathHelper.wrapDegrees((double) yaw);
        return w <= -180.0 ? w + 360.0 : w;
    }

    private static String screenName(Screen s) {
        if (s == null) return null;
        if (s instanceof CreativeInventoryScreen) return "creative_inventory";
        if (s instanceof InventoryScreen) return "inventory";
        if (s instanceof CraftingScreen) return "crafting";
        if (s instanceof AbstractFurnaceScreen) return "furnace";
        if (s instanceof GenericContainerScreen) return "generic_container";
        if (s instanceof GameMenuScreen) return "game_menu";
        if (s instanceof DeathScreen) return "death";
        if (s instanceof ChatScreen) return "chat";
        return s.getClass().getSimpleName();
    }

    // --- sinks, snapshots, status ---------------------------------------------------------

    private static LabelFileSink ensureFileSink() {
        LabelFileSink s = fileSink;
        if (s != null || fileSinkFailed) return s;
        try {
            s = LabelFileSink.open(ctx.output("labels"));
            fileSink = s;
        } catch (IOException e) {
            fileSinkFailed = true;
            ModInfo.LOG.warn("[rsg-practice] could not open the label file sink: {}", e.toString());
        }
        return s;
    }

    private static void closeFileSink() {
        LabelFileSink s = fileSink;
        fileSink = null;
        if (s != null) s.close();
    }

    private static void failSnapshots(String why) {
        Pending p;
        while ((p = SNAPSHOTS.poll()) != null) p.future.completeExceptionally(new IllegalStateException(why));
    }

    private static void updateFps(long nowNs) {
        if (fpsWindowStart == 0) fpsWindowStart = nowNs;
        fpsFrames++;
        long dt = nowNs - fpsWindowStart;
        if (dt >= 1_000_000_000L) {
            fps = fpsFrames * 1e9 / dt;
            fpsFrames = 0;
            fpsWindowStart = nowNs;
        }
    }

    private static void logError(Throwable t) {
        long now = System.currentTimeMillis();
        if (now - lastErrorLogMs > 10_000) {
            lastErrorLogMs = now;
            ModInfo.LOG.error("[rsg-practice] labelling failed (further errors suppressed for 10 s)", t);
        }
    }

    private static final class Bridge implements LabelComponent.ClientBridge {
        @Override
        public JsonObject status() {
            LabelFileSink fs = fileSink;
            LabelSettings s = settings;
            PracticeContext c = ctx;
            return Json.obj("client", true,
                    "enabled", enabledCheap() && !SafetyGate.rulesetSentinelPresent(),
                    "config_enabled", c != null && c.config().labels.enabled,
                    "dev_mode", SafetyGate.devMode(),
                    "frame", LabelComponent.currentFrame(),
                    "client_tick", clientTicks,
                    "fps", r2(fps),
                    "every_n_frames", s.everyNFrames,
                    "sink", s.sink,
                    "stream_subscribers", Streams.hasSubscribers(Channel.LABELS),
                    "file", fs == null ? null : fs.file().toString(),
                    "file_written", fs == null ? null : fs.written(),
                    "file_dropped", fs == null ? null : fs.dropped(),
                    "labelled_frames", labelledFrames,
                    "last_labelled_frame", lastLabelledFrame < 0 ? null : lastLabelledFrame,
                    "last_label_ms", r2(lastLabelMs),
                    "last_box_count", lastBoxCount,
                    "debug_draw", c != null && c.config().labels.debugDraw,
                    "frame_tag", c != null && c.config().labels.frameTag,
                    "overridden", overridden,
                    "settings", s.toJson());
        }

        @Override
        public JsonObject configure(JsonObject args) {
            if (args != null && args.has("reset") && args.get("reset").getAsBoolean()) {
                settings = base;
                overridden = false;
            } else {
                settings = settings.with(args);
                overridden = true;
            }
            return Json.obj("settings", settings.toJson(), "overridden", overridden, "config", base.toJson(),
                    "note", "global override (all sessions and the file sink); {\"reset\": true} reverts to the config file");
        }

        @Override
        public CompletableFuture<JsonObject> snapshot(JsonObject args) {
            LabelSettings s = settings;
            if (args != null && args.size() > 0) s = s.with(args);
            if (!enabledCheap()) {
                CompletableFuture<JsonObject> f = new CompletableFuture<>();
                f.completeExceptionally(new IllegalStateException("labels are disabled (dev_mode and labels.enabled must be true in config/rsg-practice.json)"));
                return f;
            }
            Pending p = new Pending(s);
            SNAPSHOTS.add(p);
            return p.future;
        }
    }

    // --- rounding -------------------------------------------------------------------------

    private static JsonArray round2(double[] v) {
        JsonArray a = new JsonArray();
        for (double d : v) a.add(r2(d));
        return a;
    }

    private static double r2(double v) {
        return Math.round(v * 100.0) / 100.0;
    }

    private static double r3(double v) {
        return Math.round(v * 1000.0) / 1000.0;
    }

    private static double r4(double v) {
        return Math.round(v * 10000.0) / 10000.0;
    }
}
