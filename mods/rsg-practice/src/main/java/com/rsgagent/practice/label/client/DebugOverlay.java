package com.rsgagent.practice.label.client;

import com.rsgagent.practice.label.LabelCategory;
import net.fabricmc.fabric.api.client.rendering.v1.HudRenderCallback;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.gui.DrawableHelper;
import net.minecraft.client.util.math.MatrixStack;

/**
 * Optional on-screen box outlines ({@code labels.debug_draw}, off by default: it contaminates
 * frames by design). Draws the boxes of the most recent labelled frame (so one frame late) on the
 * HUD, converting framebuffer pixels to GUI-scaled coordinates. Render thread only. Owner: label.
 */
final class DebugOverlay {
    /** {x0, y0, x1, y1} framebuffer pixels per box, plus a parallel colour array. */
    private static volatile float[][] boxes = new float[0][];
    private static volatile int[] colors = new int[0];

    private DebugOverlay() {}

    static void register() {
        HudRenderCallback.EVENT.register(DebugOverlay::render);
    }

    static void set(float[][] b, int[] c) {
        colors = c;
        boxes = b;
    }

    static void clear() {
        set(new float[0][], new int[0]);
    }

    static int colorFor(LabelCategory c) {
        switch (c) {
            case ENTITY: return 0xFF55FF55;
            case LAVA: case FIRE: case MAGMA: case DRAGON_BREATH: return 0xFFFF5555;
            case NETHER_PORTAL: case END_PORTAL: case OBSIDIAN_FRAME: case END_PORTAL_FRAME: return 0xFFAA55FF;
            case DRAGON_HEAD: case DRAGON_PART: case END_CRYSTAL: return 0xFFFFFF55;
            default: return 0xFF55FFFF;
        }
    }

    private static void render(MatrixStack matrices, float tickDelta) {
        if (!Labeller.debugDrawActive()) return;
        float[][] b = boxes;
        int[] c = colors;
        if (b.length == 0) return;
        MinecraftClient mc = MinecraftClient.getInstance();
        double scale = mc.getWindow().getScaleFactor();
        if (!(scale > 0)) return;
        for (int i = 0; i < b.length && i < c.length; i++) {
            int x0 = (int) Math.floor(b[i][0] / scale), y0 = (int) Math.floor(b[i][1] / scale);
            int x1 = (int) Math.ceil(b[i][2] / scale), y1 = (int) Math.ceil(b[i][3] / scale);
            int col = c[i];
            DrawableHelper.fill(matrices, x0, y0, x1, y0 + 1, col);
            DrawableHelper.fill(matrices, x0, y1 - 1, x1, y1, col);
            DrawableHelper.fill(matrices, x0, y0, x0 + 1, y1, col);
            DrawableHelper.fill(matrices, x1 - 1, y0, x1, y1, col);
        }
    }
}
