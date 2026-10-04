package com.rsgagent.practice.mixin.oracle;

import com.rsgagent.practice.oracle.EventHooks;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.ItemEntity;
import net.minecraft.entity.damage.DamageSource;
import net.minecraft.item.ItemStack;
import net.minecraft.network.MessageType;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.text.Text;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.registry.RegistryKey;
import net.minecraft.world.World;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

import java.util.UUID;

/**
 * Oracle events from {@code ServerPlayerEntity} (owner: oracle): "death" (onDeath HEAD),
 * "dimension_change" (changeDimension and teleport(ServerWorld, ...) HEAD/RETURN), "item_drop"
 * (dropItem RETURN), "spawn_point_set" (setSpawnPoint HEAD/RETURN, only when it changed), "chat"
 * (both sendMessage overloads, HEAD), and the raw pre-difficulty damage amount (damage HEAD).
 * Read-only; every hook returns at once unless {@code EventHooks.active()}.
 */
@Mixin(ServerPlayerEntity.class)
public abstract class ServerPlayerEntityMixin extends Entity {
    protected ServerPlayerEntityMixin(EntityType<?> type, World world) {
        super(type, world);
    }

    @Unique
    private EventHooks.DimCapture rsgp$dim;
    @Unique
    private EventHooks.SpawnCapture rsgp$spawn;

    @Unique
    private ServerPlayerEntity rsgp$self() {
        return (ServerPlayerEntity) (Object) this;
    }

    @Inject(method = "damage", at = @At("HEAD"))
    private void rsgp$damageRaw(DamageSource source, float amount, CallbackInfoReturnable<Boolean> cir) {
        if (EventHooks.active()) EventHooks.notePlayerDamageRaw(rsgp$self(), amount);
    }

    @Inject(method = "onDeath", at = @At("HEAD"))
    private void rsgp$onDeath(DamageSource source, CallbackInfo ci) {
        if (EventHooks.active()) EventHooks.onPlayerDeath(rsgp$self(), source);
    }

    @Inject(method = "changeDimension", at = @At("HEAD"))
    private void rsgp$changeDimHead(ServerWorld destination, CallbackInfoReturnable<?> cir) {
        rsgp$dim = EventHooks.active() ? EventHooks.onDimensionStart(rsgp$self(), this.inNetherPortal) : null;
    }

    @Inject(method = "changeDimension", at = @At("RETURN"))
    private void rsgp$changeDimReturn(ServerWorld destination, CallbackInfoReturnable<?> cir) {
        EventHooks.DimCapture c = rsgp$dim;
        rsgp$dim = null;
        if (c != null) EventHooks.onDimensionEnd(c, rsgp$self(), destination, false);
    }

    @Inject(method = "teleport(Lnet/minecraft/server/world/ServerWorld;DDDFF)V", at = @At("HEAD"))
    private void rsgp$teleportHead(ServerWorld targetWorld, double x, double y, double z, float yaw, float pitch, CallbackInfo ci) {
        rsgp$dim = EventHooks.active() && targetWorld != rsgp$self().world ? EventHooks.onDimensionStart(rsgp$self(), false) : null;
    }

    @Inject(method = "teleport(Lnet/minecraft/server/world/ServerWorld;DDDFF)V", at = @At("RETURN"))
    private void rsgp$teleportReturn(ServerWorld targetWorld, double x, double y, double z, float yaw, float pitch, CallbackInfo ci) {
        EventHooks.DimCapture c = rsgp$dim;
        rsgp$dim = null;
        if (c != null) EventHooks.onDimensionEnd(c, rsgp$self(), targetWorld, true);
    }

    @Inject(method = "dropItem(Lnet/minecraft/item/ItemStack;ZZ)Lnet/minecraft/entity/ItemEntity;", at = @At("RETURN"))
    private void rsgp$dropItem(ItemStack stack, boolean throwRandomly, boolean retainOwnership, CallbackInfoReturnable<ItemEntity> cir) {
        if (EventHooks.active()) EventHooks.onDrop(rsgp$self(), cir.getReturnValue(), retainOwnership);
    }

    @Inject(method = "setSpawnPoint", at = @At("HEAD"))
    private void rsgp$spawnHead(RegistryKey<World> dimension, BlockPos pos, boolean forced, boolean sendMessage, CallbackInfo ci) {
        rsgp$spawn = EventHooks.active() ? EventHooks.onSpawnPointStart(rsgp$self()) : null;
    }

    @Inject(method = "setSpawnPoint", at = @At("RETURN"))
    private void rsgp$spawnReturn(RegistryKey<World> dimension, BlockPos pos, boolean forced, boolean sendMessage, CallbackInfo ci) {
        EventHooks.SpawnCapture c = rsgp$spawn;
        rsgp$spawn = null;
        if (c != null) EventHooks.onSpawnPointEnd(c, rsgp$self(), sendMessage);
    }

    @Inject(method = "sendMessage(Lnet/minecraft/text/Text;Lnet/minecraft/network/MessageType;Ljava/util/UUID;)V", at = @At("HEAD"))
    private void rsgp$message(Text message, MessageType type, UUID senderUuid, CallbackInfo ci) {
        if (EventHooks.active()) {
            EventHooks.onChat(rsgp$self(), message, type.name().toLowerCase(java.util.Locale.ROOT), type == MessageType.GAME_INFO);
        }
    }

    @Inject(method = "sendMessage(Lnet/minecraft/text/Text;Z)V", at = @At("HEAD"))
    private void rsgp$messageBar(Text message, boolean actionBar, CallbackInfo ci) {
        if (EventHooks.active()) EventHooks.onChat(rsgp$self(), message, actionBar ? "game_info" : "chat", actionBar);
    }
}
