package com.rsgagent.practice.oracle;

import net.minecraft.util.math.BlockPos;

import java.util.UUID;

/**
 * Duck interface implemented on {@code EnderDragonFight} by {@code mixin.oracle.EnderDragonFightMixin},
 * exposing private fight state for {@code state.dragon}. Cast with
 * {@code (DragonFightAccess) (Object) fight}. Server thread only. Owner: oracle.
 */
public interface DragonFightAccess {
    boolean rsgp$dragonKilled();

    BlockPos rsgp$exitPortalLocation();

    UUID rsgp$dragonUuid();
}
