package com.rsgagent.practice.mixin.label;

import com.rsgagent.practice.label.client.Labeller;
import net.minecraft.client.render.Camera;
import net.minecraft.client.render.GameRenderer;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * <ul>
 *   <li>{@code render(float, long, boolean)} TAIL (the final return; the early return taken when
 *       an unfocused window opens the pause menu renders nothing and is not counted): end of the
 *       frame. Increments the frame counter, runs the Labeller for this frame (every Nth frame,
 *       only with a listener) and draws the optional frame tag strip (labels.frame_tag).</li>
 *   <li>{@code getFov(Camera, float, boolean)} RETURN with {@code changingFov == true}: the world
 *       FOV used for this frame's projection (the hand pass calls it with false).</li>
 * </ul>
 * Both are no-ops for gameplay; nothing is drawn unless labels.frame_tag is set. Owner: label.
 */
@Mixin(GameRenderer.class)
public abstract class GameRendererMixin {
    @Inject(method = "render(FJZ)V", at = @At("TAIL"))
    private void rsgp$frameEnd(float tickDelta, long startTime, boolean tick, CallbackInfo ci) {
        Labeller.onFrameEnd();
    }

    @Inject(method = "getFov(Lnet/minecraft/client/render/Camera;FZ)D", at = @At("RETURN"))
    private void rsgp$worldFov(Camera camera, float tickDelta, boolean changingFov, CallbackInfoReturnable<Double> cir) {
        if (changingFov) Labeller.onWorldFov(cir.getReturnValueD());
    }
}
