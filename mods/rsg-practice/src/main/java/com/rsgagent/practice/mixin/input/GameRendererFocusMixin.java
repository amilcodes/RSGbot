package com.rsgagent.practice.mixin.input;

import com.rsgagent.practice.input.client.RemoteInputController;
import net.minecraft.client.render.GameRenderer;
import net.minecraft.util.Util;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/**
 * Pause on lost focus, held back while remote input is engaged (owner: input).
 *
 * <p>{@code GameRenderer#render(float, long, boolean)} opens the pause menu once the window has
 * been unfocused for 500 ms with {@code pauseOnLostFocus}. While engaged (and
 * {@code remote_input.suppress_focus_pause}), HEAD keeps {@code lastWindowFocusedTime} at "now",
 * so that check never fires; the user's {@code options.txt} setting is never touched. After
 * disengaging, vanilla's timer runs again from the last engaged frame.
 */
@Mixin(GameRenderer.class)
public abstract class GameRendererFocusMixin {
    @Shadow
    private long lastWindowFocusedTime;

    @Inject(method = "render(FJZ)V", at = @At("HEAD"))
    private void rsgp$holdFocusPause(float tickDelta, long startTime, boolean tick, CallbackInfo ci) {
        if (RemoteInputController.suppressFocusPause()) this.lastWindowFocusedTime = Util.getMeasuringTimeMs();
    }
}
