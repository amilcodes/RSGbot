package com.rsgagent.practice.mixin.label;

import com.rsgagent.practice.label.client.Labeller;
import net.minecraft.client.render.Camera;
import net.minecraft.client.render.GameRenderer;
import net.minecraft.client.render.LightmapTextureManager;
import net.minecraft.client.render.WorldRenderer;
import net.minecraft.client.util.math.MatrixStack;
import net.minecraft.util.math.Matrix4f;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/**
 * {@code WorldRenderer#render(MatrixStack, float, long, boolean, Camera, GameRenderer,
 * LightmapTextureManager, Matrix4f)} HEAD: snapshots the view-rotation matrix (top of the
 * MatrixStack built by GameRenderer#renderWorld), the projection argument (FOV, view bobbing,
 * hurt tilt and nausea exactly as rendered), the camera position and tickDelta into
 * label.client.CameraSnapshot. Read-only; a no-op unless dev_mode and labels.enabled.
 * Owner: label.
 */
@Mixin(WorldRenderer.class)
public abstract class WorldRendererMixin {
    @Inject(method = "render", at = @At("HEAD"))
    private void rsgp$captureCamera(MatrixStack matrices, float tickDelta, long limitTime, boolean renderBlockOutline,
                                    Camera camera, GameRenderer gameRenderer, LightmapTextureManager lightmap,
                                    Matrix4f projection, CallbackInfo ci) {
        Labeller.captureCamera(matrices, tickDelta, camera, projection);
    }
}
