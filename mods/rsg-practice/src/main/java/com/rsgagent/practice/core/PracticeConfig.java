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
                "output_dir", outputRoot().toString());
        o.addProperty("config_file", file == null ? null : file.toString());
        return o;
    }
}
