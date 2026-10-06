package com.rsgagent.practice.mixin.input;

import com.rsgagent.practice.input.VirtualKeys;
import net.minecraft.client.util.InputUtil;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * Every vanilla read of physical key state goes through {@code InputUtil.isKeyPressed}
 * (Shift/Ctrl/Alt in screens, shift-click, the F3 combinations, {@code KeyBinding
 * .updatePressedStates}). A key remote input holds reads as pressed here, real OR virtual, so a
 * virtual modifier behaves like a real one. Inert (one volatile read) while nothing is held.
 * Owner: input.
 */
@Mixin(InputUtil.class)
public abstract class InputUtilMixin {
    @Inject(method = "isKeyPressed", at = @At("HEAD"), cancellable = true)
    private static void rsgp$isKeyPressed(long handle, int code, CallbackInfoReturnable<Boolean> cir) {
        if (VirtualKeys.any() && VirtualKeys.keyDown(code)) cir.setReturnValue(true);
    }
}
