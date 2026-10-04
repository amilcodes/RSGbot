package com.rsgagent.practice.mixin.oracle;

import com.rsgagent.practice.oracle.EventHooks;
import net.minecraft.item.BlockItem;
import net.minecraft.item.Item;
import net.minecraft.item.ItemPlacementContext;
import net.minecraft.util.ActionResult;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * "block_placed" (owner: oracle): {@code place(ItemPlacementContext)} HEAD remembers the item
 * (the stack may be empty afterwards), an accepted RETURN on the server posts the placed state
 * ({@code via: "item"}). Buckets and flint and steel are reported by
 * ServerPlayerInteractionManagerMixin. Read-only.
 */
@Mixin(BlockItem.class)
public abstract class BlockItemMixin {
    @Unique
    private static final ThreadLocal<Item> RSGP$ITEM = new ThreadLocal<>();

    @Inject(method = "place(Lnet/minecraft/item/ItemPlacementContext;)Lnet/minecraft/util/ActionResult;", at = @At("HEAD"))
    private void rsgp$placeHead(ItemPlacementContext context, CallbackInfoReturnable<ActionResult> cir) {
        if (context.getWorld().isClient || !EventHooks.active()) return;
        RSGP$ITEM.set(context.getStack().getItem());
    }

    @Inject(method = "place(Lnet/minecraft/item/ItemPlacementContext;)Lnet/minecraft/util/ActionResult;", at = @At("RETURN"))
    private void rsgp$placeReturn(ItemPlacementContext context, CallbackInfoReturnable<ActionResult> cir) {
        if (context.getWorld().isClient) return;
        Item item = RSGP$ITEM.get();
        RSGP$ITEM.remove();
        if (item == null || cir.getReturnValue() == null || !cir.getReturnValue().isAccepted()) return;
        EventHooks.onBlockPlaced(context.getPlayer(), context.getWorld(), context.getBlockPos().toImmutable(), item, "item");
    }
}
