package com.rsgagent.practice.mixin.input;

import com.rsgagent.practice.input.client.RemoteInputController;
import net.minecraft.client.Keyboard;
import net.minecraft.client.MinecraftClient;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/**
 * Remote input, keyboard side (owner: input): the physical-event filter at the HEAD of
 * {@code onKey} and {@code onChar} ({@link RemoteInputController#filterPhysical}); remote input's
 * own calls pass. Inert unless remote input is engaged.
 */
@Mixin(Keyboard.class)
public abstract class KeyboardMixin {
    @Shadow
    @Final
    private MinecraftClient client;

    @Inject(method = "onKey", at = @At("HEAD"), cancellable = true)
    private void rsgp$onKey(long window, int key, int scancode, int action, int mods, CallbackInfo ci) {
        // action 1 = press, 2 = repeat (a repeat of a real key in the focused window is a press too)
        if (RemoteInputController.filterPhysical(this.client, RemoteInputController.PHYSICAL_KEY, action != 0)) ci.cancel();
    }

    @Inject(method = "onChar", at = @At("HEAD"), cancellable = true)
    private void rsgp$onChar(long window, int codePoint, int mods, CallbackInfo ci) {
        if (RemoteInputController.filterPhysical(this.client, RemoteInputController.PHYSICAL_CHAR, true)) ci.cancel();
    }
}
