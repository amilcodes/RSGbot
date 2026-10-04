package com.rsgagent.practice.mixin.oracle;

import com.rsgagent.practice.oracle.EventHooks;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.ItemEntity;
import net.minecraft.entity.player.PlayerEntity;
import net.minecraft.item.Item;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.world.World;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/**
 * "item_pickup" (owner: oracle): {@code onPlayerCollision(PlayerEntity)} HEAD records the stack
 * item and count, RETURN posts the count actually picked up (vanilla restores the count of a fully
 * picked-up stack, so a removal counts as the whole HEAD count). Read-only.
 */
@Mixin(ItemEntity.class)
public abstract class ItemEntityMixin extends Entity {
    @Unique
    private Item rsgp$item;
    @Unique
    private int rsgp$count;
    @Unique
    private boolean rsgp$removed;

    protected ItemEntityMixin(EntityType<?> type, World world) {
        super(type, world);
    }

    @Inject(method = "onPlayerCollision", at = @At("HEAD"))
    private void rsgp$pickupHead(PlayerEntity player, CallbackInfo ci) {
        if (this.world.isClient || !(player instanceof ServerPlayerEntity) || !EventHooks.active()) {
            rsgp$item = null;
            return;
        }
        ItemEntity self = (ItemEntity) (Object) this;
        rsgp$item = self.getStack().getItem();
        rsgp$count = self.getStack().getCount();
        rsgp$removed = this.removed;
    }

    @Inject(method = "onPlayerCollision", at = @At("RETURN"))
    private void rsgp$pickupReturn(PlayerEntity player, CallbackInfo ci) {
        Item item = rsgp$item;
        rsgp$item = null;
        if (item == null) return;
        EventHooks.onPickup((ServerPlayerEntity) player, (ItemEntity) (Object) this, item, rsgp$count, rsgp$removed);
    }
}
