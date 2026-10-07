package com.rsgagent.practice.core;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.annotations.SerializedName;
import net.fabricmc.loader.api.FabricLoader;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * {@code config/rsg-practice.json}. Loaded once at startup (main entrypoint); a missing file is
 * created with safe defaults (everything off) and a fresh random oracle token.
 *
 * <p>Safe defaults: {@code dev_mode=false} turns every gameplay-changing or state-exposing
 * feature off. Only the announcement (F3 tag, window title, marker files) and the read-only
 * {@code /rsgp status} command work without it. See DESIGN.md "Safety boundary".
 *
 * <p>Owner: core. Components read their own section; they never write the file.
 */
public final class PracticeConfig {
    public static final String FILE_NAME = "rsg-practice.json";
    /** Environment override for the oracle token (takes precedence over the file). */
    public static final String TOKEN_ENV = "RSG_PRACTICE_TOKEN";

    public String schema = ModInfo.SCHEMA_CONFIG;

    /** Master switch. False: no oracle, no scenarios, no tick control, no labels, no experiments. */
    @SerializedName("dev_mode")
    public boolean devMode = false;

    /** Optional small "RSG PRACTICE" watermark drawn on the HUD (off: keeps training frames clean). */
    @SerializedName("hud_watermark")
    public boolean hudWatermark = false;

    public Oracle oracle = new Oracle();
    public Labels labels = new Labels();
    public Tick tick = new Tick();
    public Scenario scenario = new Scenario();
    public Validate validate = new Validate();
    public Events events = new Events();
    /** Background (unfocused) input over the oracle: training / practice only. Off by default. */
    @SerializedName("remote_input")
    public RemoteInput remoteInput = new RemoteInput();
    /** The rendered frame served to a background session over a sibling socket: training / practice only. Off by default. */
    @SerializedName("frame_export")
    public FrameExport frameExport = new FrameExport();

    /**
     * Folder name of a singleplayer world under {@code saves/} that the client opens by itself when
     * the title screen first appears after launch ({@code dev_mode} only; empty = off). Lets a
     * scripted restart need only the launcher's Play click. Never active in a ruleset run (the
     * sentinel stops the game from starting at all).
     */
    @SerializedName("autoload_world")
    public String autoloadWorld = "";

    /** Allows the {@code client.quit} op (save the world and quit the game, as the Quit button). Off by default. */
    @SerializedName("allow_client_quit")
    public boolean allowClientQuit = false;

    /** Output root for labels, results and records, relative to the game directory. */
    @SerializedName("output_dir")
    public String outputDir = "rsg-practice";

    public static final class Oracle {
        /** Also requires dev_mode. Bind address is always 127.0.0.1 (not configurable). */
        public boolean enabled = false;
        public int port = 47615;
        /** 64 hex chars; generated on first start. Never logged. */
        public String token = "";
        @SerializedName("max_clients")
        public int maxClients = 4;
        @SerializedName("request_timeout_ms")
        public int requestTimeoutMs = 5000;
        @SerializedName("max_line_bytes")
        public int maxLineBytes = 1 << 20;
        /** Per-session outbound queue (messages). Labels are dropped oldest-first beyond it. */
        @SerializedName("send_queue")
        public int sendQueue = 4096;
    }

    public static final class Labels {
        /** Also requires dev_mode; frames are labelled only while a client subscribes or the file sink is on. */
        public boolean enabled = false;
        @SerializedName("every_n_frames")
        public int everyNFrames = 1;
        @SerializedName("max_entity_distance")
        public double maxEntityDistance = 64.0;
        /** Cube radius (blocks) scanned around the camera for block categories. */
        @SerializedName("block_radius")
        public int blockRadius = 24;
        public List<String> categories = new ArrayList<>(Arrays.asList(
                "entity", "lava", "fire", "nether_portal", "end_portal", "chest", "spawner",
                "obsidian_frame", "end_portal_frame", "eye_of_ender", "end_crystal", "dragon_head", "bed",
                "magma", "dragon_breath", "dragon_part"));
        /** Max block boxes per category per frame (nearest first). */
        @SerializedName("max_per_category")
        public int maxPerCategory = 256;
        /** "none" (one box per block) or "component" (6-connected blocks of one category merged). */
        public String merge = "none";
        /** Raycast sample points per box for the "vis" field (0 disables occlusion estimates). */
        @SerializedName("occlusion_samples")
        public int occlusionSamples = 9;
        /** "stream" (oracle channel), "file" (JSONL under output_dir/labels) or "both". */
        public String sink = "stream";
        /** Draw boxes on screen. Debug only; contaminates frames. */
        @SerializedName("debug_draw")
        public boolean debugDraw = false;
        /** Encode the frame counter in a 1-pixel-high strip at the top-left (alignment aid). Off by default. */
        @SerializedName("frame_tag")
        public boolean frameTag = false;
    }

    public static final class Tick {
        /** Also requires dev_mode, an integrated (singleplayer) server and a world with cheats allowed. */
        public boolean enabled = false;
        @SerializedName("min_tps")
        public double minTps = 0.5;
        @SerializedName("max_tps")
        public double maxTps = 200.0;
        /** Max ticks one step request may ask for. */
        @SerializedName("max_step")
        public int maxStep = 1200;
    }

    public static final class Scenario {
        /** Extra scenario/kit definitions directory (relative to the game dir), merged over the built-ins. */
        @SerializedName("extra_dir")
        public String extraDir = "config/rsg-practice";
    }

    public static final class Validate {
        @SerializedName("results_subdir")
        public String resultsSubdir = "validation_results";
    }

    public static final class Events {
        /** Block break/place events (can be chatty while mining). */
        public boolean blocks = true;
        /** Item pickup/drop events. */
        public boolean items = true;
    }

    /**
     * {@code remote_input}: keyboard and mouse input sent over the oracle ({@code input.*} ops) and
     * applied inside the client as if it came from the real keyboard and mouse, so the game does
     * not need window focus (DESIGN.md "Remote input"). Read once at startup; no op changes it.
     */
    public static final class RemoteInput {
        /** Also requires dev_mode, the oracle, a cheats-enabled singleplayer world not open to LAN. */
        public boolean enabled = false;
        /** Inputs are released when the owning session sent no heartbeat or event for this long. */
        @SerializedName("heartbeat_timeout_ms")
        public int heartbeatTimeoutMs = 500;
        /** Backstop: a key the client did not re-assert (heartbeat {@code held}) for this long is released. */
        @SerializedName("max_hold_ms")
        public int maxHoldMs = 30_000;
        @SerializedName("max_queue")
        public int maxQueue = 4096;
        @SerializedName("max_events_per_frame")
        public int maxEventsPerFrame = 512;
        /** While engaged, the client does not open the pause menu when its window loses focus. */
        @SerializedName("suppress_focus_pause")
        public boolean suppressFocusPause = true;
        /** The game window gaining focus (the operator clicked it) suspends remote input. */
        @SerializedName("suspend_on_focus_gain")
        public boolean suspendOnFocusGain = true;
        /** A real key or button press in the focused window suspends remote input. */
        @SerializedName("suspend_on_physical_input")
        public boolean suspendOnPhysicalInput = true;
        /** Chat and command keys (refused unless true). */
        @SerializedName("allow_chat")
        public boolean allowChat = false;
        /** F3+C (debug crash after 10 s; refused unless true). */
        @SerializedName("allow_f3c")
        public boolean allowF3c = false;
        /** The fullscreen key (moves the window to its own Space; refused unless true). */
        @SerializedName("allow_fullscreen")
        public boolean allowFullscreen = false;
    }

    /**
     * {@code frame_export}: the client reads its own rendered frame (world, HUD, F3, chat, screens:
     * exactly what the window shows) on the render thread with asynchronous pixel-buffer readback
     * and serves it on a sibling localhost socket (PROTOCOL.md section 15), so a background session
     * sees the game while the window is covered. Read once at startup; no op changes it.
     */
    public static final class FrameExport {
        /** Also requires dev_mode, the oracle, a cheats-enabled singleplayer world not open to LAN (gate FRAME_EXPORT). */
        public boolean enabled = false;
        /** Frame socket port on 127.0.0.1; 0 = oracle.port + 1. */
        public int port = 0;
        /** Highest capture rate while a client polls (frames per second; streams may ask for less). */
        @SerializedName("max_hz")
        public double maxHz = 30.0;
        /** Capture keeps running this long after the last frame.get (so polling finds a fresh frame). */
        @SerializedName("linger_ms")
        public int lingerMs = 1500;
        @SerializedName("max_clients")
        public int maxClients = 4;
        /** Pixel buffer objects in flight (asynchronous readback ring). */
        @SerializedName("pbo_slots")
        public int pboSlots = 3;
        /** CPU-side frame copies (latest frame plus frames being encoded for clients). */
        @SerializedName("cpu_buffers")
        public int cpuBuffers = 3;
        /** GPU and CPU frame buffers are freed after this long without any client demand. */
        @SerializedName("idle_release_ms")
        public int idleReleaseMs = 10_000;
        /** Without pixel buffer objects (GL < 2.1), read synchronously (stalls the frame) instead of refusing. */
        @SerializedName("allow_sync_readback")
        public boolean allowSyncReadback = true;

        /** The port actually bound. */
        public int effectivePort(int oraclePort) {
            if (port > 0) return port;
            return oraclePort < 65535 ? oraclePort + 1 : oraclePort - 1;
        }
    }

    // --- loading ---------------------------------------------------------------------------

    private transient Path file;
    private transient boolean tokenFromEnv;

    public static Path defaultPath() {
        return FabricLoader.getInstance().getConfigDir().resolve(FILE_NAME);
    }

    /** Loads (or creates) the config. Never throws for a bad file: logs and falls back to safe defaults. */
    public static PracticeConfig load(Path path) {
        PracticeConfig cfg = null;
        boolean dirty = false;
        if (Files.isRegularFile(path)) {
            try {
                JsonElement e = Json.read(path);
                cfg = Json.WIRE.fromJson(e, PracticeConfig.class);
            } catch (Exception ex) {
                ModInfo.LOG.error("[rsg-practice] could not parse {} ({}); using safe defaults (all features off)", path, ex.toString());
                cfg = new PracticeConfig();
                cfg.file = path;
                cfg.sanitize();
                return cfg; // never overwrite a file the user is editing
            }
        }
        if (cfg == null) {
            cfg = new PracticeConfig();
            dirty = true;
        }
        cfg.file = path;
        if (cfg.oracle == null) cfg.oracle = new Oracle();
        if (cfg.labels == null) cfg.labels = new Labels();
        if (cfg.tick == null) cfg.tick = new Tick();
        if (cfg.scenario == null) cfg.scenario = new Scenario();
        if (cfg.validate == null) cfg.validate = new Validate();
        if (cfg.events == null) cfg.events = new Events();
        if (cfg.remoteInput == null) cfg.remoteInput = new RemoteInput();
        if (cfg.frameExport == null) cfg.frameExport = new FrameExport();
        if (cfg.oracle.token == null || !cfg.oracle.token.matches("[0-9a-f]{64}")) {
            cfg.oracle.token = newToken();
            dirty = true;
        }
        cfg.sanitize();
        String env = System.getenv(TOKEN_ENV);
        if (env != null && env.matches("[0-9a-f]{64}")) {
            cfg.oracle.token = env;
            cfg.tokenFromEnv = true;
        }
        if (dirty) cfg.saveQuietly();
        return cfg;
    }

    private void sanitize() {
        if (oracle.port < 1024 || oracle.port > 65535) oracle.port = 47615;
        oracle.maxClients = clamp(oracle.maxClients, 1, 16);
        oracle.requestTimeoutMs = clamp(oracle.requestTimeoutMs, 100, 600_000);
        oracle.maxLineBytes = clamp(oracle.maxLineBytes, 4096, 64 << 20);
        oracle.sendQueue = clamp(oracle.sendQueue, 64, 1 << 20);
        labels.everyNFrames = clamp(labels.everyNFrames, 1, 1000);
        labels.blockRadius = clamp(labels.blockRadius, 0, 64);
        labels.occlusionSamples = clamp(labels.occlusionSamples, 0, 27);
        if (!Arrays.asList("stream", "file", "both").contains(labels.sink)) labels.sink = "stream";
        labels.maxPerCategory = clamp(labels.maxPerCategory, 0, 4096);
        if (!"component".equals(labels.merge)) labels.merge = "none";
        if (labels.categories == null) labels.categories = new ArrayList<>();
        if (!(tick.minTps > 0)) tick.minTps = 0.5;
        if (!(tick.maxTps >= tick.minTps)) tick.maxTps = Math.max(200.0, tick.minTps);
        tick.maxStep = clamp(tick.maxStep, 1, 72_000);
        if (outputDir == null || outputDir.trim().isEmpty()) outputDir = "rsg-practice";
        if (remoteInput == null) remoteInput = new RemoteInput();
        remoteInput.heartbeatTimeoutMs = clamp(remoteInput.heartbeatTimeoutMs, 250, 5000);
        remoteInput.maxHoldMs = clamp(remoteInput.maxHoldMs, 1000, 600_000);
        remoteInput.maxQueue = clamp(remoteInput.maxQueue, 16, 65_536);
        remoteInput.maxEventsPerFrame = clamp(remoteInput.maxEventsPerFrame, 1, 4096);
        if (frameExport == null) frameExport = new FrameExport();
        if (frameExport.port != 0 && (frameExport.port < 1024 || frameExport.port > 65535 || frameExport.port == oracle.port)) {
            ModInfo.LOG.warn("[rsg-practice] frame_export.port {} is invalid or equals oracle.port; using oracle.port + 1", frameExport.port);
            frameExport.port = 0;
        }
        if (!(frameExport.maxHz >= 1.0)) frameExport.maxHz = 1.0;
        if (frameExport.maxHz > 240.0) frameExport.maxHz = 240.0;
        frameExport.lingerMs = clamp(frameExport.lingerMs, 100, 60_000);
        frameExport.maxClients = clamp(frameExport.maxClients, 1, 8);
        frameExport.pboSlots = clamp(frameExport.pboSlots, 2, 6);
        frameExport.cpuBuffers = clamp(frameExport.cpuBuffers, 2, 8);
        frameExport.idleReleaseMs = clamp(frameExport.idleReleaseMs, 1000, 600_000);
        autoloadWorld = sanitizeWorldName(autoloadWorld);
    }

    /** A plain folder name under saves/ (no separators, no "..", no leading dot), else "" (off). */
    static String sanitizeWorldName(String name) {
        if (name == null) return "";
        String n = name.trim();
        if (n.isEmpty()) return "";
        if (n.contains("/") || n.contains("\\") || n.contains("..") || n.startsWith(".") || n.length() > 128) {
            ModInfo.LOG.warn("[rsg-practice] autoload_world {} is not a plain folder name under saves/; autoload is off", name);
            return "";
        }
        return n;
    }

    private static int clamp(int v, int lo, int hi) {
        return Math.max(lo, Math.min(hi, v));
    }

    static String newToken() {
        byte[] b = new byte[32];
        new SecureRandom().nextBytes(b);
        StringBuilder sb = new StringBuilder(64);
        for (byte x : b) sb.append(String.format("%02x", x & 0xff));
        return sb.toString();
    }

    private void saveQuietly() {
        try {
            JsonElement tree = Json.WIRE.toJsonTree(this);
            Json.writeAtomic(file, tree);
            try {
                // Best effort: owner-only permissions for the token file (POSIX only).
                Files.setPosixFilePermissions(file, java.nio.file.attribute.PosixFilePermissions.fromString("rw-------"));
            } catch (UnsupportedOperationException | IOException ignored) {
                // non-POSIX file system
            }
        } catch (IOException e) {
            ModInfo.LOG.warn("[rsg-practice] could not write {}: {}", file, e.toString());
        }
    }

    public Path file() {
        return file;
    }

    public boolean tokenFromEnv() {
        return tokenFromEnv;
    }

    /** Output root ({@code <gamedir>/rsg-practice} by default). */
    public Path outputRoot() {
        return FabricLoader.getInstance().getGameDir().resolve(outputDir).normalize();
    }

    /** Summary safe to show in /rsgp status and the oracle hello (never includes the token). */
    public JsonObject publicSummary() {
        JsonObject o = Json.obj(
                "dev_mode", devMode,
                "hud_watermark", hudWatermark,
                "oracle_enabled", oracle.enabled,
                "oracle_port", oracle.port,
                "labels_enabled", labels.enabled,
                "labels_sink", labels.sink,
                "tick_enabled", tick.enabled,
                "remote_input_enabled", remoteInput != null && remoteInput.enabled,
                "frame_export_enabled", frameExport != null && frameExport.enabled,
                "frame_export_port", frameExport == null ? null : frameExport.effectivePort(oracle.port),
                "autoload_world", autoloadWorld == null || autoloadWorld.isEmpty() ? null : autoloadWorld,
                "allow_client_quit", allowClientQuit,
                "output_dir", outputRoot().toString());
        o.addProperty("config_file", file == null ? null : file.toString());
        return o;
    }
}
