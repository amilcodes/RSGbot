package com.rsgagent.practice.mixin.oracle;

import com.rsgagent.practice.oracle.EventHooks;
import net.minecraft.advancement.Advancement;
import net.minecraft.advancement.AdvancementProgress;
import net.minecraft.advancement.PlayerAdvancementTracker;
import net.minecraft.server.network.ServerPlayerEntity;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * "advancement" (owner: oracle): {@code grantCriterion(Advancement, String)} HEAD records whether
 * the advancement was already done; RETURN posts when this criterion completed it (recipe unlocks
 * are skipped). Read-only.
 */
@Mixin(PlayerAdvancementTracker.class)
public abstract class PlayerAdvancementTrackerMixin {
    @Shadow
    private ServerPlayerEntity owner;

    @Shadow
    public abstract AdvancementProgress getProgress(Advancement advancement);

    @Unique
    private boolean rsgp$wasDone;

    @Inject(method = "grantCriterion", at = @At("HEAD"))
    private void rsgp$grantHead(Advancement advancement, String criterionName, CallbackInfoReturnable<Boolean> cir) {
        if (EventHooks.active()) rsgp$wasDone = getProgress(advancement).isDone();
    }

    @Inject(method = "grantCriterion", at = @At("RETURN"))
    private void rsgp$grantReturn(Advancement advancement, String criterionName, CallbackInfoReturnable<Boolean> cir) {
        if (!cir.getReturnValueZ() || rsgp$wasDone || !EventHooks.active()) return;
        if (getProgress(advancement).isDone()) EventHooks.onAdvancement(owner, advancement, criterionName);
    }
}
