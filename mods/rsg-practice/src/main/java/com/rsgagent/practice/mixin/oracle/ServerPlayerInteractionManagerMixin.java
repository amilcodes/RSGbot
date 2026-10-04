package com.rsgagent.practice.mixin.oracle;

import com.rsgagent.practice.oracle.EventHooks;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.block.FluidFillable;
import net.minecraft.item.BucketItem;
import net.minecraft.item.Item;
import net.minecraft.item.ItemStack;
import net.minecraft.item.Items;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.network.ServerPlayerInteractionManager;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.ActionResult;
import net.minecraft.util.Hand;
import net.minecraft.util.hit.BlockHitResult;
import net.minecraft.util.hit.HitResult;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.MathHelper;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.RayTraceContext;
import net.minecraft.world.World;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

/**
 * Block events driven by the player's interactions (owner: oracle):
 * <ul>
 *   <li>"block_broken": {@code tryBreakBlock(BlockPos)} HEAD captures the state and tool, RETURN
 *       true posts.</li>
 *   <li>Buckets ({@code interactItem}): HEAD repeats vanilla's bucket raycast (Item#rayTrace:
 *       eye position, look vector, 5 blocks, OUTLINE shape; SOURCE_ONLY fluids for the empty
 *       bucket, NONE otherwise) without side effects; an accepted RETURN posts "block_placed"
 *       ({@code via: "bucket"}) for a filled bucket and "block_broken" ({@code via: "bucket"}) for
 *       scooping a source. This is how lava/water casts (V01) appear in the stream.</li>
 *   <li>Flint and steel / fire charge ({@code interactBlock}): an accepted RETURN posts
 *       "block_placed" for the fire or the lit nether portal.</li>
 * </ul>
 * Read-only: the extra raycast reads blocks only and uses no randomness.
 */
@Mixin(ServerPlayerInteractionManager.class)
public abstract class ServerPlayerInteractionManagerMixin {
    @Shadow
    public ServerWorld world;
    @Shadow
    public ServerPlayerEntity player;

    @Unique
    private BlockState rsgp$breakState;
    @Unique
    private ItemStack rsgp$breakTool;
    @Unique
    private Item rsgp$bucket;
    @Unique
    private BlockPos rsgp$bucketPos;
    @Unique
    private BlockState rsgp$bucketBefore;
    @Unique
    private Item rsgp$igniter;
    @Unique
    private BlockHitResult rsgp$igniteHit;

    // --- breaking --------------------------------------------------------------------------------

    @Inject(method = "tryBreakBlock", at = @At("HEAD"))
    private void rsgp$breakHead(BlockPos pos, CallbackInfoReturnable<Boolean> cir) {
        if (!EventHooks.active()) {
            rsgp$breakState = null;
            return;
        }
        rsgp$breakState = world.getBlockState(pos);
        rsgp$breakTool = player.getMainHandStack().copy();
    }

    @Inject(method = "tryBreakBlock", at = @At("RETURN"))
    private void rsgp$breakReturn(BlockPos pos, CallbackInfoReturnable<Boolean> cir) {
        BlockState s = rsgp$breakState;
        rsgp$breakState = null;
        if (s == null || !cir.getReturnValueZ()) return;
        EventHooks.onBlockBroken(player, world, pos.toImmutable(), s, rsgp$breakTool, "player");
        rsgp$breakTool = null;
    }

    // --- buckets ---------------------------------------------------------------------------------

    @Inject(method = "interactItem", at = @At("HEAD"))
    private void rsgp$itemHead(ServerPlayerEntity p, World w, ItemStack stack, Hand hand, CallbackInfoReturnable<ActionResult> cir) {
        rsgp$bucket = null;
        if (!EventHooks.active() || !(stack.getItem() instanceof BucketItem)) return;
        Item item = stack.getItem();
        boolean empty = item == Items.BUCKET;
        // exactly Item#rayTrace (1.16.1)
        Vec3d start = p.getCameraPosVec(1.0F);
        float h = MathHelper.cos(-p.yaw * 0.017453292F - (float) Math.PI);
        float i = MathHelper.sin(-p.yaw * 0.017453292F - (float) Math.PI);
        float j = -MathHelper.cos(-p.pitch * 0.017453292F);
        float k = MathHelper.sin(-p.pitch * 0.017453292F);
        Vec3d end = start.add((double) (i * j) * 5.0, (double) k * 5.0, (double) (h * j) * 5.0);
        BlockHitResult hit = w.rayTrace(new RayTraceContext(start, end, RayTraceContext.ShapeType.OUTLINE,
                empty ? RayTraceContext.FluidHandling.SOURCE_ONLY : RayTraceContext.FluidHandling.NONE, p));
        if (hit.getType() != HitResult.Type.BLOCK) return;
        BlockPos pos = hit.getBlockPos();
        if (!empty) {
            BlockState at = w.getBlockState(pos);
            boolean fillable = at.getBlock() instanceof FluidFillable && item != Items.LAVA_BUCKET;
            if (!fillable) pos = pos.offset(hit.getSide());
        }
        rsgp$bucket = item;
        rsgp$bucketPos = pos.toImmutable();
        rsgp$bucketBefore = w.getBlockState(rsgp$bucketPos);
    }

    @Inject(method = "interactItem", at = @At("RETURN"))
    private void rsgp$itemReturn(ServerPlayerEntity p, World w, ItemStack stack, Hand hand, CallbackInfoReturnable<ActionResult> cir) {
        Item bucket = rsgp$bucket;
        rsgp$bucket = null;
        if (bucket == null || cir.getReturnValue() == null || !cir.getReturnValue().isAccepted()) return;
        if (bucket == Items.BUCKET) {
            if (w.getBlockState(rsgp$bucketPos) != rsgp$bucketBefore) {
                EventHooks.onBlockBroken(p, (ServerWorld) w, rsgp$bucketPos, rsgp$bucketBefore, new ItemStack(Items.BUCKET), "bucket");
            }
        } else {
            EventHooks.onBlockPlaced(p, w, rsgp$bucketPos, bucket, "bucket");
        }
    }

    // --- flint and steel / fire charge -----------------------------------------------------------

    @Inject(method = "interactBlock", at = @At("HEAD"))
    private void rsgp$blockHead(ServerPlayerEntity p, World w, ItemStack stack, Hand hand, BlockHitResult hit,
                                CallbackInfoReturnable<ActionResult> cir) {
        rsgp$igniter = null;
        if (!EventHooks.active()) return;
        Item item = stack.getItem();
        if (item == Items.FLINT_AND_STEEL || item == Items.FIRE_CHARGE) {
            rsgp$igniter = item;
            rsgp$igniteHit = hit;
        }
    }

    @Inject(method = "interactBlock", at = @At("RETURN"))
    private void rsgp$blockReturn(ServerPlayerEntity p, World w, ItemStack stack, Hand hand, BlockHitResult hit,
                                  CallbackInfoReturnable<ActionResult> cir) {
        Item item = rsgp$igniter;
        rsgp$igniter = null;
        if (item == null || cir.getReturnValue() == null || !cir.getReturnValue().isAccepted()) return;
        BlockHitResult h = rsgp$igniteHit;
        BlockPos side = h.getBlockPos().offset(h.getSide());
        BlockState s = w.getBlockState(side);
        boolean lit = s.getBlock() == Blocks.FIRE || s.getBlock() == Blocks.SOUL_FIRE || s.getBlock() == Blocks.NETHER_PORTAL;
        EventHooks.onBlockPlaced(p, w, lit ? side.toImmutable() : h.getBlockPos().toImmutable(), item,
                item == Items.FLINT_AND_STEEL ? "flint_and_steel" : "fire_charge");
    }
}
