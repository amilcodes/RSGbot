package com.rsgagent.practice.validate.experiments;

import com.rsgagent.practice.validate.Lab;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.EquipmentSlot;
import net.minecraft.entity.LivingEntity;
import net.minecraft.entity.mob.BlazeEntity;
import net.minecraft.entity.mob.DrownedEntity;
import net.minecraft.entity.mob.GhastEntity;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.entity.mob.SkeletonEntity;
import net.minecraft.entity.projectile.FireballEntity;
import net.minecraft.entity.projectile.SmallFireballEntity;
import net.minecraft.item.ItemStack;
import net.minecraft.item.Items;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.MathHelper;
import net.minecraft.util.math.Vec3d;

/**
 * Projectile launchers that reproduce the vanilla 1.16.1 shooting code of each mob, with the
 * mob as the projectile owner, so damage sources (and difficulty handling) are exactly vanilla.
 * Skeleton and drowned use their own {@code RangedAttackMob#attack} (vanilla velocity, divergence
 * and arrow damage roll); blaze and ghast have no such method, so their goal code is copied
 * (blaze: {@code BlazeEntity.ShootFireballGoal}, optional gaussian spread; ghast:
 * {@code GhastEntity.ShootFireballGoal}). Owner: validate.
 */
final class Shooters {
    private Shooters() {}

    static final String BLAZE_SMALL_FIREBALL = "blaze_small_fireball";
    static final String SKELETON_ARROW = "skeleton_arrow";
    static final String DROWNED_TRIDENT = "drowned_trident";
    static final String GHAST_FIREBALL = "ghast_fireball";

    static EntityType<? extends MobEntity> shooterType(String projectile) {
        switch (projectile) {
            case BLAZE_SMALL_FIREBALL:
                return EntityType.BLAZE;
            case SKELETON_ARROW:
                return EntityType.SKELETON;
            case DROWNED_TRIDENT:
                return EntityType.DROWNED;
            case GHAST_FIREBALL:
                return EntityType.GHAST;
            default:
                throw new IllegalArgumentException("unknown projectile " + projectile);
        }
    }

    /** Spawns a still (NoAI) shooter at {@code pos} facing {@code target}, equipped as vanilla would be. */
    static MobEntity spawnShooter(Lab lab, ServerWorld w, String projectile, Vec3d pos, Vec3d target) {
        MobEntity m = Support.still(lab, w, shooterType(projectile), pos, Lab.yawTowards(pos, target));
        if (m instanceof SkeletonEntity) m.equipStack(EquipmentSlot.MAINHAND, new ItemStack(Items.BOW));
        if (m instanceof DrownedEntity) m.equipStack(EquipmentSlot.MAINHAND, new ItemStack(Items.TRIDENT));
        return m;
    }

    /**
     * Fires one projectile from {@code shooter} at {@code target} the vanilla way.
     * @param spread blaze only: apply the goal's gaussian spread (vanilla) or aim exactly
     * @return the projectile entity when the launcher creates it here (blaze, ghast), else null
     */
    static Entity fire(Lab lab, ServerWorld w, String projectile, MobEntity shooter, LivingEntity target, boolean spread) {
        shooter.yaw = Lab.yawTowards(shooter.getPos(), target.getPos());
        shooter.headYaw = shooter.yaw;
        shooter.bodyYaw = shooter.yaw;
        switch (projectile) {
            case SKELETON_ARROW:
                ((SkeletonEntity) shooter).attack(target, 1.0F);
                return null;
            case DROWNED_TRIDENT:
                ((DrownedEntity) shooter).attack(target, 1.0F);
                return null;
            case BLAZE_SMALL_FIREBALL: {
                BlazeEntity blaze = (BlazeEntity) shooter;
                double d = blaze.squaredDistanceTo(target);
                double e = target.getX() - blaze.getX();
                double f = target.getBodyY(0.5) - blaze.getBodyY(0.5);
                double g = target.getZ() - blaze.getZ();
                float h = spread ? MathHelper.sqrt(MathHelper.sqrt(d)) * 0.5F : 0.0F;
                SmallFireballEntity fb = new SmallFireballEntity(w, blaze,
                        e + blaze.getRandom().nextGaussian() * h, f, g + blaze.getRandom().nextGaussian() * h);
                fb.updatePosition(fb.getX(), blaze.getBodyY(0.5) + 0.5, fb.getZ());
                w.spawnEntity(fb);
                return lab.track(fb);
            }
            case GHAST_FIREBALL: {
                GhastEntity ghast = (GhastEntity) shooter;
                ghast.pitch = 0.0F;
                Vec3d look = ghast.getRotationVec(1.0F);
                double f = target.getX() - (ghast.getX() + look.x * 4.0);
                double g = target.getBodyY(0.5) - (0.5 + ghast.getBodyY(0.5));
                double h = target.getZ() - (ghast.getZ() + look.z * 4.0);
                FireballEntity fb = new FireballEntity(w, ghast, f, g, h);
                fb.explosionPower = ghast.getFireballStrength();
                fb.updatePosition(ghast.getX() + look.x * 4.0, ghast.getBodyY(0.5) + 0.5, fb.getZ() + look.z * 4.0);
                w.spawnEntity(fb);
                return lab.track(fb);
            }
            default:
                throw new IllegalArgumentException("unknown projectile " + projectile);
        }
    }
}
