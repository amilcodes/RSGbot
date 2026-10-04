package com.rsgagent.practice.mixin.validate;

import com.rsgagent.practice.validate.ValidateHooks;
import net.minecraft.entity.Entity;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.world.SpawnHelper;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.ModifyArg;

/**
 * Natural spawning observation (owner: validate; fact V08 "first outdoor spawn tick").
 *
 * <p>{@code SpawnHelper#spawnEntitiesInChunk(SpawnGroup, ServerWorld, Chunk, BlockPos, Checker, Runner)}:
 * observes the mob passed to {@code ServerWorld#spawnEntity} (the natural-spawn path only; commands,
 * spawners and structures do not go through here) and returns it unchanged. A no-op unless
 * {@link ValidateHooks#active()}.
 */
@Mixin(SpawnHelper.class)
public abstract class SpawnHelperMixin {
    @ModifyArg(
            method = "spawnEntitiesInChunk(Lnet/minecraft/entity/SpawnGroup;Lnet/minecraft/server/world/ServerWorld;Lnet/minecraft/world/chunk/Chunk;Lnet/minecraft/util/math/BlockPos;Lnet/minecraft/world/SpawnHelper$Checker;Lnet/minecraft/world/SpawnHelper$Runner;)V",
            at = @At(value = "INVOKE", target = "Lnet/minecraft/server/world/ServerWorld;spawnEntity(Lnet/minecraft/entity/Entity;)Z"))
    private static Entity rsgp$observeNaturalSpawn(Entity entity) {
        if (entity instanceof MobEntity && ValidateHooks.active()) ValidateHooks.onNaturalSpawn((MobEntity) entity);
        return entity;
    }
}
