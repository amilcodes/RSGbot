package com.rsgagent.practice.core.api;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import net.minecraft.server.MinecraftServer;
import net.minecraft.world.World;

import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicLong;

/**
 * In-process gameplay event bus. Producers (oracle event mixins, mostly on the server thread;
 * screen events on the client thread) call {@link #post}; consumers are in-process listeners
 * (scenario scoring, validation experiments) and the oracle {@link Channel#EVENTS} stream.
 *
 * <p>Envelope (PROTOCOL.md "Event stream"):
 * {@code {"schema","seq","event","side","wall_ms","server_tick","world_time","data":{...}}}.
 * Event names are the constants below; payload schemas are in PROTOCOL.md.
 *
 * <p>Listeners run synchronously on the posting thread and must be fast and must not throw.
 *
 * <p>Owner: core (bus); event producers: oracle.
 */
public final class PracticeEvents {
    public static final String DAMAGE = "damage";
    public static final String DEATH = "death";
    public static final String RESPAWN = "respawn";
    public static final String ITEM_PICKUP = "item_pickup";
    public static final String ITEM_DROP = "item_drop";
    public static final String ADVANCEMENT = "advancement";
    public static final String DIMENSION_CHANGE = "dimension_change";
    public static final String BLOCK_BROKEN = "block_broken";
    public static final String BLOCK_PLACED = "block_placed";
    public static final String SCREEN_OPEN = "screen_open";
    public static final String SCREEN_CLOSE = "screen_close";
    public static final String EXPLOSION = "explosion";
    public static final String SPAWN_POINT_SET = "spawn_point_set";
    public static final String EFFECT_ADDED = "effect_added";
    public static final String EFFECT_REMOVED = "effect_removed";
    public static final String ENTITY_KILLED = "entity_killed";
    public static final String BARTER = "barter";
    public static final String EYE_THROWN = "eye_thrown";
    public static final String DRAGON_PHASE = "dragon_phase";
    public static final String CRYSTAL_DESTROYED = "crystal_destroyed";
    public static final String WORLD_LOADED = "world_loaded";
    public static final String WORLD_UNLOADED = "world_unloaded";
    public static final String CHAT = "chat";

    @FunctionalInterface
    public interface Listener {
        void onEvent(JsonObject envelope);
    }

    private static final List<Listener> LISTENERS = new CopyOnWriteArrayList<>();
    private static final AtomicLong SEQ = new AtomicLong();

    private PracticeEvents() {}

    public static void addListener(Listener l) {
        LISTENERS.add(l);
    }

    public static void removeListener(Listener l) {
        LISTENERS.remove(l);
    }

    /**
     * Posts an event. {@code server} may be null (client-side events); {@code side} is
     * "server" or "client".
     */
    public static void post(MinecraftServer server, String side, String event, JsonObject data) {
        JsonObject env = new JsonObject();
        env.addProperty("schema", ModInfo.SCHEMA_EVENT);
        env.addProperty("seq", SEQ.incrementAndGet());
        env.addProperty("event", event);
        env.addProperty("side", side);
        env.addProperty("wall_ms", System.currentTimeMillis());
        env.addProperty("mono_ns", System.nanoTime());
        if (server != null) {
            env.addProperty("server_tick", server.getTicks());
            World ow = server.getOverworld();
            env.add("world_time", ow == null ? null : Json.of(ow.getTime()));
        } else {
            env.add("server_tick", null);
            env.add("world_time", null);
        }
        env.add("data", data == null ? new JsonObject() : data);
        for (Listener l : LISTENERS) {
            try {
                l.onEvent(env);
            } catch (Throwable t) {
                ModInfo.LOG.warn("[rsg-practice] event listener failed on {}: {}", event, t.toString());
            }
        }
        Streams.publish(Channel.EVENTS, env);
    }
}
