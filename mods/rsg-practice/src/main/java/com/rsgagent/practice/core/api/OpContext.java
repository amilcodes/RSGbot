package com.rsgagent.practice.core.api;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.PracticeConfig;
import net.minecraft.server.MinecraftServer;

/**
 * What an op handler gets besides its args. Implemented by the oracle session. Owner: core.
 */
public interface OpContext {
    /** Oracle session id (stable for the connection). */
    String sessionId();

    /** Request id echoed in the response. */
    String requestId();

    /** Current server or null when no world is loaded. */
    MinecraftServer server();

    PracticeConfig config();

    /** Push a progress message to this session only ({@code {"type":"progress","id":<request id>,...}}). */
    void progress(JsonObject message);
}
