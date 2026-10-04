package com.rsgagent.practice.mixin.core;

import com.rsgagent.practice.core.Announcer;
import net.minecraft.client.MinecraftClient;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * Appends " | RSG PRACTICE" to the window title. Always active while the mod is loaded; the
 * Python window finder refuses a ruleset run against a window with this suffix. Owner: core.
 */
@Mixin(MinecraftClient.class)
public abstract class MinecraftClientTitleMixin {
    @Inject(method = "getWindowTitle", at = @At("RETURN"), cancellable = true)
    private void rsgp$titleSuffix(CallbackInfoReturnable<String> cir) {
        cir.setReturnValue(cir.getReturnValue() + Announcer.titleSuffix());
    }
}
