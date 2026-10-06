package com.rsgagent.practice.mixin.input;

import com.rsgagent.practice.input.client.RemoteInputController;
import net.minecraft.client.MinecraftClient;
import net.minecraft.client.Mouse;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * Remote input, mouse side (owner: input).
 *
 * <ul>
 *   <li>{@code isCursorLocked()} HEAD: true while engaged, unfocused, in game (no screen, no
 *       overlay). Only {@code handleBlockBreaking} is affected: {@code onCursorPos} and
 *       {@code updateMouse} also require focus. The real field is never written, so the cursor is
 *       never grabbed or warped.</li>
 *   <li>{@code onMouseButton / onCursorPos / onMouseScroll} HEAD: the physical-event filter
 *       ({@link RemoteInputController#filterPhysical}); remote input's own calls pass.</li>
 * </ul>
 * Inert unless remote input is engaged.
 */
@Mixin(Mouse.class)
public abstract class MouseMixin {
    @Shadow
    @Final
    private MinecraftClient client;

    @Inject(method = "isCursorLocked", at = @At("HEAD"), cancellable = true)
    private void rsgp$isCursorLocked(CallbackInfoReturnable<Boolean> cir) {
        if (RemoteInputController.cursorLockedOverride(this.client)) cir.setReturnValue(true);
    }

    @Inject(method = "onMouseButton", at = @At("HEAD"), cancellable = true)
    private void rsgp$onMouseButton(long window, int button, int action, int mods, CallbackInfo ci) {
        if (RemoteInputController.filterPhysical(this.client, RemoteInputController.PHYSICAL_BUTTON, action == 1)) ci.cancel();
    }

    @Inject(method = "onCursorPos", at = @At("HEAD"), cancellable = true)
    private void rsgp$onCursorPos(long window, double x, double y, CallbackInfo ci) {
        if (RemoteInputController.filterPhysical(this.client, RemoteInputController.PHYSICAL_CURSOR, true)) ci.cancel();
    }

    @Inject(method = "onMouseScroll", at = @At("HEAD"), cancellable = true)
    private void rsgp$onMouseScroll(long window, double horizontal, double vertical, CallbackInfo ci) {
        if (RemoteInputController.filterPhysical(this.client, RemoteInputController.PHYSICAL_SCROLL, true)) ci.cancel();
    }
}
