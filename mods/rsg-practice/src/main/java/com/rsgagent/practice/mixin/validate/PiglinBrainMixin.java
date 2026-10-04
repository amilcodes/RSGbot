package com.rsgagent.practice.mixin.validate;

import com.rsgagent.practice.validate.ValidateHooks;
import net.minecraft.entity.ItemEntity;
import net.minecraft.entity.mob.PiglinBrain;
import net.minecraft.entity.mob.PiglinEntity;
import net.minecraft.item.ItemStack;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

import java.util.List;

/**
 * Piglin bartering observation (owner: validate; fact V12 and the "barter" event).
 *
 * <ul>
 *   <li>{@code loot(PiglinEntity, ItemEntity)} HEAD: a piglin picks up an item (gold thrown into
 *       the booth, including pickups by babies, which never barter).</li>
 *   <li>{@code consumeOffHandItem(PiglinEntity, boolean)} HEAD: remembers the input item.</li>
 *   <li>{@code doBarter(PiglinEntity, List)} HEAD: the outputs -> "barter" event.</li>
 * </ul>
 * All hooks return immediately unless {@link ValidateHooks#active()} and never change the brain.
 */
@Mixin(PiglinBrain.class)
public abstract class PiglinBrainMixin {
    @Inject(method = "loot", at = @At("HEAD"))
    private static void rsgp$onLoot(PiglinEntity piglin, ItemEntity drop, CallbackInfo ci) {
        if (ValidateHooks.active()) ValidateHooks.onPiglinLoot(piglin, drop);
    }

    @Inject(method = "consumeOffHandItem", at = @At("HEAD"))
    private static void rsgp$onConsumeOffHand(PiglinEntity piglin, boolean barter, CallbackInfo ci) {
        if (ValidateHooks.active()) ValidateHooks.onPiglinConsumeOffHand(piglin, barter);
    }

    @Inject(method = "doBarter", at = @At("HEAD"))
    private static void rsgp$onBarter(PiglinEntity piglin, List<ItemStack> outputs, CallbackInfo ci) {
        if (ValidateHooks.active()) ValidateHooks.onPiglinBarter(piglin, outputs);
    }
}
