package com.rsgagent.practice.mixin.scenario;

import com.mojang.datafixers.util.Either;
import net.minecraft.structure.Structure;
import net.minecraft.structure.pool.SinglePoolElement;
import net.minecraft.util.Identifier;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.gen.Accessor;

/**
 * Read-only accessor for the template location of a {@link SinglePoolElement} (yarn 1.16.1 leaves
 * the field unnamed: {@code field_24015}, which is also its intermediary name, so the explicit
 * target survives remapping in dev and production). Owner: scenario.
 *
 * <p>Used by {@code scenario.StructureLocator} to read a bastion start piece's template id
 * ({@code minecraft:bastion/units/...}, {@code bastion/hoglin_stable/...}, {@code bastion/treasure/...},
 * {@code bastion/bridge/...}) and so the bastion type. Adds no behaviour.
 */
@Mixin(SinglePoolElement.class)
public interface SinglePoolElementAccessor {
    @Accessor("field_24015")
    Either<Identifier, Structure> rsgp$getLocation();
}
