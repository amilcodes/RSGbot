package com.rsgagent.practice.core.api;

import com.google.gson.JsonObject;

/**
 * Producer side of the push channels. Producers (event mixins, labeller, tick controller,
 * scenario runner, experiments) call {@link #publish}; the oracle installs the transport that
 * fans messages out to subscribed sessions. With no transport (oracle off) publishing is a no-op.
 *
 * <p>{@link #publish} must never block the game: the transport enqueues and returns. Producers
 * that do expensive work (labels) check {@link #hasSubscribers} first.
 *
 * <p>Owner: core (API); transport implementation: oracle.
 */
public final class Streams {
    public interface Transport {
        void publish(Channel channel, JsonObject message);

        boolean hasSubscribers(Channel channel);
    }

    private static volatile Transport transport;

    private Streams() {}

    public static void setTransport(Transport t) {
        transport = t;
    }

    public static void publish(Channel channel, JsonObject message) {
        Transport t = transport;
        if (t != null) t.publish(channel, message);
    }

    public static boolean hasSubscribers(Channel channel) {
        Transport t = transport;
        return t != null && t.hasSubscribers(channel);
    }
}
