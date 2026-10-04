package com.rsgagent.practice.core.api;

/** Where a synchronous op handler runs. Owner: core. */
public enum OpThread {
    /** The oracle session's IO thread (no game state access). */
    IO,
    /** The server thread (integrated or dedicated). Fails with no_world when no server runs. */
    SERVER,
    /** The client render thread. Fails with not_available on a dedicated server. */
    CLIENT
}
