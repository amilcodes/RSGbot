package com.rsgagent.practice.core;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.ConcurrentHashMap;

/**
 * The visible "RSG PRACTICE" announcement (DESIGN.md "Safety boundary"):
 * <ul>
 *   <li>F3 left column: always, appended at the END of the column so the overlay reader's
 *       line positions for vanilla lines are unchanged (mixin.core.DebugHudMixin);</li>
 *   <li>window title suffix: always (mixin.core.MinecraftClientTitleMixin), so the Python window
 *       finder can refuse a practice client before a ruleset run;</li>
 *   <li>HUD watermark: optional ({@code hud_watermark}), off by default to keep frames clean.</li>
 * </ul>
 * Components publish short status flags (e.g. tick=FROZEN, oracle=1 client) shown after the tag.
 *
 * <p>Owner: core.
 */
public final class Announcer {
    private static final Map<String, String> FLAGS = new ConcurrentHashMap<>();
    private static volatile PracticeConfig config;

    private Announcer() {}

    static void install(PracticeConfig cfg) {
        config = cfg;
    }

    /** Sets (or with null clears) a status flag shown on the F3 tag line. Any thread. */
    public static void setFlag(String key, String value) {
        if (value == null) FLAGS.remove(key);
        else FLAGS.put(key, value);
    }

    public static String tagLine() {
        PracticeConfig c = config;
        StringBuilder sb = new StringBuilder(ModInfo.ANNOUNCE_TAG).append(' ').append(ModInfo.version());
        sb.append(c != null && c.devMode ? " [dev]" : " [inactive]");
        for (Map.Entry<String, String> e : new TreeMap<>(FLAGS).entrySet()) {
            sb.append(' ').append(e.getKey()).append('=').append(e.getValue());
        }
        return sb.toString();
    }

    /** Lines appended to the F3 left column (a blank separator, then the tag line). */
    public static List<String> f3Lines() {
        List<String> l = new ArrayList<>(2);
        l.add("");
        l.add(tagLine());
        return l;
    }

    public static String titleSuffix() {
        return " | " + ModInfo.ANNOUNCE_TAG;
    }

    public static boolean hudWatermark() {
        PracticeConfig c = config;
        return c != null && c.hudWatermark;
    }
}
