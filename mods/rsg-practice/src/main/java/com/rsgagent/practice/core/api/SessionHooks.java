package com.rsgagent.practice.core.api;

import com.rsgagent.practice.core.ModInfo;

import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.function.Consumer;

/**
 * Oracle session lifecycle hooks for components that hold per-session state (the remote-input
 * lease is bound to the session that engaged it and released the moment that session closes).
 *
 * <p>{@link #fireClosed} is called by the oracle transport once per session, on the session's
 * reader thread, after the session was removed (socket closed, bye, error, server stop).
 * Listeners must be fast and must not throw. Owner: core (API); caller: oracle.
 */
public final class SessionHooks {
    private static final List<Consumer<String>> CLOSE = new CopyOnWriteArrayList<>();

    private SessionHooks() {}

    public static void addCloseListener(Consumer<String> listener) {
        CLOSE.add(listener);
    }

    public static void fireClosed(String sessionId) {
        for (Consumer<String> l : CLOSE) {
            try {
                l.accept(sessionId);
            } catch (Throwable t) {
                ModInfo.LOG.warn("[rsg-practice] session close listener failed for {}: {}", sessionId, t.toString());
            }
        }
    }
}
