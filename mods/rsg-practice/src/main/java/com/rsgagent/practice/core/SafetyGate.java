package com.rsgagent.practice.core;

import net.fabricmc.loader.api.FabricLoader;
import net.minecraft.server.MinecraftServer;

import java.nio.file.Files;
import java.nio.file.Path;

/**
 * The single place that decides whether a feature may run. Every command, oracle op, scenario,
 * experiment and tick-control call goes through {@link #refusal(Level, MinecraftServer)}.
 *
 * <p>Levels (DESIGN.md "Safety boundary"):
 * <ul>
 *   <li>{@link Level#READ}: observe only (state queries, event and label streams).
 *       Needs {@code dev_mode}.</li>
 *   <li>{@link Level#MUTATE}: changes the world or the player (scenarios, kits, experiments,
 *       commands). Needs {@code dev_mode} and a loaded world whose cheats are allowed
 *       (singleplayer "Allow Cheats: ON") or a dedicated server.</li>
 *   <li>{@link Level#TICK}: tick freeze / step / rate. Needs MUTATE, {@code tick.enabled} and an
 *       integrated (singleplayer) server that is not open to LAN.</li>
 *   <li>{@link Level#REMOTE_INPUT}: keyboard / mouse input delivered over the oracle into the
 *       client (training / practice background input, {@code input.*} ops). Needs MUTATE,
 *       {@code remote_input.enabled}, an integrated server that is not open to LAN, and the
 *       physical client.</li>
 *   <li>{@link Level#FRAME_EXPORT}: the client's own rendered frame served to a background
 *       session (frame socket, PROTOCOL.md section 15). Same conditions as REMOTE_INPUT, with
 *       {@code frame_export.enabled} instead of {@code remote_input.enabled}.</li>
 * </ul>
 * In every level, the ruleset sentinel file must be absent.
 *
 * <p>The ruleset sentinel {@code <gamedir>/rsg-ruleset-run.lock} is the hard stop: if it exists
 * when the game starts, {@link #assertNotRulesetRun()} throws and the game does not start, so the
 * mod can never be active in a ruleset run even if its jar was left in the mods folder.
 *
 * <p>Owner: core.
 */
public final class SafetyGate {
    public static final String RULESET_SENTINEL = "rsg-ruleset-run.lock";

    public enum Level { READ, MUTATE, TICK, REMOTE_INPUT, FRAME_EXPORT }

    /** Refusal codes (also the oracle error codes for gate failures; PROTOCOL.md). */
    public static final String DEV_MODE_OFF = "dev_mode_off";
    public static final String RULESET_RUN = "ruleset_run";
    public static final String NO_WORLD = "no_world";
    public static final String CHEATS_DISABLED = "cheats_disabled";
    public static final String NOT_INTEGRATED = "not_integrated";
    public static final String TICK_DISABLED = "tick_disabled";
    public static final String LAN_OPEN = "lan_open";
    public static final String REMOTE_INPUT_DISABLED = "remote_input_disabled";
    public static final String FRAME_EXPORT_DISABLED = "frame_export_disabled";
    /** Also {@code OpException.NOT_AVAILABLE}: a client-only feature on a dedicated server. */
    public static final String NOT_AVAILABLE = "not_available";

    private static volatile PracticeConfig config;
    private static volatile long sentinelCheckedAt;
    private static volatile boolean sentinelPresent;

    private SafetyGate() {}

    static void install(PracticeConfig cfg) {
        config = cfg;
    }

    public static Path sentinelPath() {
        return FabricLoader.getInstance().getGameDir().resolve(RULESET_SENTINEL);
    }

    /** Called first thing by the main entrypoint. Throws (aborting game start) inside a ruleset run. */
    public static void assertNotRulesetRun() {
        if (Files.exists(sentinelPath())) {
            throw new IllegalStateException(
                    "rsg-practice is a DEV/TRAINING/VALIDATION-ONLY mod and the ruleset sentinel "
                            + sentinelPath() + " exists: a ruleset run is in progress (or crashed). "
                            + "Remove rsg-practice from the mods folder for ruleset runs. If no ruleset run is "
                            + "active, delete the sentinel file to use the practice mod.");
        }
    }

    /** Sentinel presence, re-checked at most once per second. */
    public static boolean rulesetSentinelPresent() {
        long now = System.currentTimeMillis();
        if (now - sentinelCheckedAt > 1000L) {
            sentinelPresent = Files.exists(sentinelPath());
            sentinelCheckedAt = now;
        }
        return sentinelPresent;
    }

    public static boolean devMode() {
        PracticeConfig c = config;
        return c != null && c.devMode;
    }

    /**
     * @return null when allowed, else a refusal code. Must be called on any thread; it reads
     *     only immutable / volatile state (MinecraftServer#getSaveProperties is safe to read).
     */
    public static String refusal(Level level, MinecraftServer server) {
        PracticeConfig c = config;
        if (rulesetSentinelPresent()) return RULESET_RUN;
        if (c == null || !c.devMode) return DEV_MODE_OFF;
        if (level == Level.READ) return null;
        if (server == null) return NO_WORLD;
        if (!server.isDedicated() && !server.getSaveProperties().areCommandsAllowed()) return CHEATS_DISABLED;
        if (level == Level.MUTATE) return null;
        if (level == Level.REMOTE_INPUT || level == Level.FRAME_EXPORT) {
            if (level == Level.REMOTE_INPUT && (c.remoteInput == null || !c.remoteInput.enabled)) return REMOTE_INPUT_DISABLED;
            if (level == Level.FRAME_EXPORT && (c.frameExport == null || !c.frameExport.enabled)) return FRAME_EXPORT_DISABLED;
            if (server.isDedicated()) return NOT_INTEGRATED;
            if (server.isRemote()) return LAN_OPEN;
            if (FabricLoader.getInstance().getEnvironmentType() != net.fabricmc.api.EnvType.CLIENT) return NOT_AVAILABLE;
            return null;
        }
        if (!c.tick.enabled) return TICK_DISABLED;
        if (server.isDedicated()) return NOT_INTEGRATED;
        // Open to LAN: freezing or re-timing ticks would also hit the other players.
        if (server.isRemote()) return LAN_OPEN;
        return null;
    }

    public static boolean allowed(Level level, MinecraftServer server) {
        return refusal(level, server) == null;
    }

    /** Human-readable explanation for a refusal code (commands and oracle error messages). */
    public static String explain(String code) {
        if (code == null) return "allowed";
        switch (code) {
            case DEV_MODE_OFF:
                return "rsg-practice dev_mode is off (set \"dev_mode\": true in config/rsg-practice.json and restart)";
            case RULESET_RUN:
                return "ruleset sentinel present (" + RULESET_SENTINEL + "): practice features are disabled";
            case NO_WORLD:
                return "no world is loaded";
            case CHEATS_DISABLED:
                return "this world does not allow cheats; practice features only run in worlds created with Allow Cheats: ON";
            case NOT_INTEGRATED:
                return "tick control only runs on the integrated (singleplayer) server";
            case LAN_OPEN:
                return "tick control, remote input and frame export are refused while the world is open to LAN";
            case TICK_DISABLED:
                return "tick control is off (set \"tick\": {\"enabled\": true} in config/rsg-practice.json)";
            case REMOTE_INPUT_DISABLED:
                return "remote input is off (set \"remote_input\": {\"enabled\": true} in config/rsg-practice.json and restart the game)";
            case FRAME_EXPORT_DISABLED:
                return "frame export is off (set \"frame_export\": {\"enabled\": true} in config/rsg-practice.json and restart the game)";
            case NOT_AVAILABLE:
                return "remote input and frame export need the physical client";
            default:
                return code;
        }
    }
}
