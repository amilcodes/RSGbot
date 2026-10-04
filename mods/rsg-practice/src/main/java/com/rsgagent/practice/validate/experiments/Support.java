package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import net.minecraft.block.BedBlock;
import net.minecraft.block.BlockState;
import net.minecraft.block.Blocks;
import net.minecraft.block.enums.BedPart;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EntityType;
import net.minecraft.entity.EquipmentSlot;
import net.minecraft.entity.LivingEntity;
import net.minecraft.entity.attribute.EntityAttributeInstance;
import net.minecraft.entity.attribute.EntityAttributes;
import net.minecraft.entity.mob.HuskEntity;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.entity.player.PlayerEntity;
import net.minecraft.item.ItemStack;
import net.minecraft.item.Items;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.ActionResult;
import net.minecraft.util.Hand;
import net.minecraft.util.hit.BlockHitResult;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Direction;
import net.minecraft.util.math.MathHelper;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.Difficulty;
import net.minecraft.world.explosion.Explosion;

import java.util.List;

/**
 * Shared helpers for experiment procedures (subjects, block use, damage calculators, verdicts).
 * Owner: validate.
 */
final class Support {
    private Support() {}

    /**
     * Stand-in subject for measurements a real client player cannot do server-side (holding a
     * shield up: the client releases the use key at once). A husk (no daylight burning), AI off,
     * silent, armour 0, max health 1000, facing {@code yaw}; optionally a shield in the off hand.
     * Its raw damage equals what a player would receive before the difficulty scaling.
     */
    static HuskEntity proxy(Lab lab, ServerWorld w, Vec3d pos, float yaw, boolean shield) {
        HuskEntity h = lab.spawn(w, EntityType.HUSK, pos, yaw, e -> {
            e.setAiDisabled(true);
            e.setSilent(true);
            e.equipStack(EquipmentSlot.MAINHAND, ItemStack.EMPTY);
            e.equipStack(EquipmentSlot.OFFHAND, shield ? new ItemStack(Items.SHIELD) : ItemStack.EMPTY);
            for (EquipmentSlot s : new EquipmentSlot[] {EquipmentSlot.HEAD, EquipmentSlot.CHEST, EquipmentSlot.LEGS, EquipmentSlot.FEET}) {
                e.equipStack(s, ItemStack.EMPTY);
            }
            setBase(e, EntityAttributes.GENERIC_ARMOR, 0.0);
            setBase(e, EntityAttributes.GENERIC_ARMOR_TOUGHNESS, 0.0);
            setBase(e, EntityAttributes.GENERIC_MAX_HEALTH, 1000.0);
            setBase(e, EntityAttributes.GENERIC_KNOCKBACK_RESISTANCE, 1.0);
            e.setHealth(1000.0F);
            e.pitch = 0.0F;
        });
        if (shield) h.setCurrentHand(Hand.OFF_HAND);
        return h;
    }

    static void setBase(LivingEntity e, net.minecraft.entity.attribute.EntityAttribute a, double v) {
        EntityAttributeInstance i = e.getAttributeInstance(a);
        if (i != null) i.setBaseValue(v);
    }

    /** NoAI, silent, persistent mob of a type, facing yaw. */
    static <T extends MobEntity> T still(Lab lab, ServerWorld w, EntityType<T> type, Vec3d pos, float yaw) {
        return lab.spawn(w, type, pos, yaw, e -> {
            e.setAiDisabled(true);
            e.setSilent(true);
        });
    }

    /** Places a bed whose head is at {@code head}, pointing {@code facing} (foot = head - facing). */
    static void placeBed(Lab lab, ServerWorld w, BlockPos head, Direction facing) {
        BlockState base = Blocks.RED_BED.getDefaultState().with(BedBlock.FACING, facing);
        lab.set(w, head.offset(facing.getOpposite()), base.with(BedBlock.PART, BedPart.FOOT));
        lab.set(w, head, base.with(BedBlock.PART, BedPart.HEAD));
    }

    /** Uses the block at {@code pos} as the player would (right click from above, main hand). */
    static ActionResult use(PlayerEntity p, ServerWorld w, BlockPos pos) {
        BlockHitResult hit = new BlockHitResult(Vec3d.ofCenter(pos), Direction.UP, pos, false);
        return w.getBlockState(pos).onUse(w, p, Hand.MAIN_HAND, hit);
    }

    /**
     * Vanilla explosion damage (Explosion#collectBlocksAndDamageEntities) to {@code e} for a blast
     * at {@code center}: raw amount, before armour and before the player difficulty scaling.
     */
    static double explosionRaw(Vec3d center, float power, Entity e) {
        float q = power * 2.0F;
        double w = MathHelper.sqrt(e.squaredDistanceTo(center)) / q;
        if (w > 1.0) return 0.0;
        double exposure = Explosion.getExposure(center, e);
        double ac = (1.0 - w) * exposure;
        return (int) ((ac * ac + ac) / 2.0 * 7.0 * q + 1.0);
    }

    /** PlayerEntity#damage difficulty scaling for sources that scale with difficulty. */
    static double scaleForPlayer(double amount, Difficulty d) {
        switch (d) {
            case PEACEFUL:
                return 0.0;
            case EASY:
                return Math.min(amount / 2.0 + 1.0, amount);
            case HARD:
                return amount * 3.0 / 2.0;
            default:
                return amount;
        }
    }

    /** supports when every check agrees, contradicts when any disagrees, else inconclusive. */
    static String verdict(List<Boolean> checks) {
        if (checks.isEmpty()) return "inconclusive";
        for (Boolean b : checks) if (b != null && !b) return "contradicts";
        for (Boolean b : checks) if (b == null) return "inconclusive";
        return "supports";
    }

    static JsonObject pos(Vec3d v) {
        return Json.obj("x", v.x, "y", v.y, "z", v.z);
    }

    /** Health lost by {@code e} since {@code before} (positive = damage). */
    static double lost(LivingEntity e, float before) {
        return Math.round((before - Lab.hp(e)) * 1000.0) / 1000.0;
    }

    static int extraHp(ExperimentRun run) {
        return run.pInt("extra_hp", 60);
    }
}
