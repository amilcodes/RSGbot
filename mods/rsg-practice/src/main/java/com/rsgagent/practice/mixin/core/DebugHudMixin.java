package com.rsgagent.practice.mixin.core;

import com.rsgagent.practice.core.Announcer;
import net.minecraft.client.gui.hud.DebugHud;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

import java.util.List;

/**
 * Appends the "RSG PRACTICE" tag to the END of the F3 left column (never inserted above vanilla
 * lines, so the overlay reader's line layout is unchanged). Always active while the mod is
 * loaded. Owner: core.
 */
@Mixin(DebugHud.class)
public abstract class DebugHudMixin {
    @Inject(method = "getLeftText", at = @At("RETURN"))
    private void rsgp$appendPracticeTag(CallbackInfoReturnable<List<String>> cir) {
        List<String> lines = cir.getReturnValue();
        if (lines != null) lines.addAll(Announcer.f3Lines());
    }
}
