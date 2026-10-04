package com.rsgagent.practice.label.client;

import com.mojang.blaze3d.systems.RenderSystem;
import net.minecraft.client.MinecraftClient;
import org.lwjgl.opengl.GL11;

/**
 * Optional frame tag ({@code labels.frame_tag}, off by default because it contaminates frames):
 * the top-left 32x1 framebuffer pixels encode {@code frame & 0xFFFFFFFF} MSB-first, white = 1,
 * black = 0, one framebuffer pixel per bit (PROTOCOL.md section 8).
 *
 * <p>Drawn at the end of {@code GameRenderer#render} (after the HUD, screens and toasts) into the
 * main framebuffer with scissored clears, which is pixel-exact and independent of the GUI
 * projection. The clear colour goes through {@code RenderSystem} so GlStateManager's cache stays
 * coherent; scissor state is not cached by 1.16.1's GlStateManager, so raw GL is safe there.
 * Render thread only. Owner: label.
 */
final class FrameTag {
    static final int BITS = 32;

    private FrameTag() {}

    static void draw(long frame, int fbW, int fbH) {
        if (fbW < BITS || fbH < 1) return;
        int v = (int) frame;
        GL11.glEnable(GL11.GL_SCISSOR_TEST);
        try {
            int i = 0;
            while (i < BITS) {
                int bit = (v >>> (BITS - 1 - i)) & 1;
                int j = i + 1;
                while (j < BITS && ((v >>> (BITS - 1 - j)) & 1) == bit) j++;
                float c = bit;
                RenderSystem.clearColor(c, c, c, 1.0f);
                GL11.glScissor(i, fbH - 1, j - i, 1); // GL origin is bottom-left: fbH-1 is the top row
                RenderSystem.clear(GL11.GL_COLOR_BUFFER_BIT, MinecraftClient.IS_SYSTEM_MAC);
                i = j;
            }
        } finally {
            GL11.glDisable(GL11.GL_SCISSOR_TEST);
        }
    }
}
