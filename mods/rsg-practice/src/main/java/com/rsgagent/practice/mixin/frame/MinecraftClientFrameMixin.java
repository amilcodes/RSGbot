package com.rsgagent.practice.mixin.frame;

import com.rsgagent.practice.frame.client.FrameCapture;
import net.minecraft.client.MinecraftClient;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/**
 * Frame export (owner: frame). {@code MinecraftClient#render(boolean)} just before its only
 * {@code Framebuffer#endWrite()} call: the main framebuffer holds the finished picture (world, HUD,
 * F3, chat, screens, overlay, toasts, profiler pie); what follows only blits it to the window and
 * swaps. {@link FrameCapture#onComposited} is a single volatile read unless frame export was
 * installed at startup (dev_mode and frame_export.enabled).
 */
@Mixin(MinecraftClient.class)
public abstract class MinecraftClientFrameMixin {
    @Inject(method = "render(Z)V", at = @At(value = "INVOKE", target = "Lnet/minecraft/client/gl/Framebuffer;endWrite()V"))
    private void rsgp$frameComposited(boolean tick, CallbackInfo ci) {
        FrameCapture.onComposited((MinecraftClient) (Object) this);
    }
}
