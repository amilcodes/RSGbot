package com.rsgagent.practice.core.client;

import com.rsgagent.practice.core.Announcer;
import com.rsgagent.practice.core.ModInfo;
import net.fabricmc.fabric.api.client.rendering.v1.HudRenderCallback;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.font.TextRenderer;

/**
 * Optional HUD watermark ("hud_watermark": true). Off by default because anything drawn on the
 * HUD ends up in captured training frames. Owner: core.
 */
public final class HudWatermark {
    private HudWatermark() {}

    public static void register() {
        HudRenderCallback.EVENT.register((matrices, tickDelta) -> {
            if (!Announcer.hudWatermark()) return;
            MinecraftClient mc = MinecraftClient.getInstance();
            if (mc.options.hudHidden) return;
            TextRenderer tr = mc.textRenderer;
            String s = ModInfo.ANNOUNCE_TAG;
            int w = mc.getWindow().getScaledWidth();
            tr.drawWithShadow(matrices, s, w - tr.getWidth(s) - 2, 2, 0xFFFF5555);
        });
    }
}
