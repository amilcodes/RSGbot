package com.rsgagent.practice.core;

import com.rsgagent.practice.core.client.HudWatermark;
import net.fabricmc.api.ClientModInitializer;

/**
 * Client entrypoint (physical client only). Runs after {@link RsgPracticeMod#onInitialize()}.
 * Owner: core.
 */
public final class RsgPracticeClient implements ClientModInitializer {
    @Override
    public void onInitializeClient() {
        PracticeContext ctx = RsgPracticeMod.context();
        if (ctx == null) return; // main entrypoint failed; nothing to do
        HudWatermark.register();
        ComponentRegistry.initClientAll(ctx);
    }
}
