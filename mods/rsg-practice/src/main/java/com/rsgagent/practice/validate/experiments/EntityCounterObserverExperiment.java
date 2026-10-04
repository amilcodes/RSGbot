package com.rsgagent.practice.validate.experiments;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.scenario.BastionType;
import com.rsgagent.practice.validate.ExperimentRun;
import com.rsgagent.practice.validate.Lab;
import com.rsgagent.practice.validate.Stats;
import net.minecraft.entity.Entity;
import net.minecraft.entity.ItemEntity;
import net.minecraft.entity.mob.MobEntity;
import net.minecraft.entity.player.PlayerEntity;
import net.minecraft.server.network.ServerPlayerEntity;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.structure.StructureStart;
import net.minecraft.util.math.BlockBox;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Box;
import net.minecraft.util.math.ChunkPos;
import net.minecraft.world.gen.feature.StructureFeature;

import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * V09 {@code entity_counter_observer} (observe-only): while the operator reads the F3 entity
 * line ({@code E: a/b}, read by Python from the client), records server ground truth every
 * {@code interval_ticks}: the nearest bastion (start position, type from the start piece's
 * template, box), its horizontal distance and F3-convention bearing from the player, the
 * player's yaw, the entities inside the bastion box (all, mobs, persistent mobs, items), and the
 * non-player entities within the server view distance of the player (the closest server-side
 * analogue of the client's loaded-entity count). Read-only. Owner: validate.
 */
public final class EntityCounterObserverExperiment extends ObserverExperiment {
    private final Map<BlockPos, JsonObject> bastions = new HashMap<>();
    private final Map<BlockPos, BlockBox> boxes = new HashMap<>();

    @Override
    protected void setup(ExperimentRun run) {
        ServerPlayerEntity p = run.lab.requirePlayer();
        if (!Lab.dimensionId(p.world).equals("minecraft:the_nether")) run.note("player not in the Nether at start; samples wait until it is");
    }

    @Override
    protected void observe(ExperimentRun run) {
        ServerPlayerEntity p = run.lab.player();
        if (p == null || !Lab.dimensionId(p.world).equals("minecraft:the_nether")) return;
        ServerWorld w = p.getServerWorld();
        BlockPos sp = w.getChunkManager().getChunkGenerator().locateStructure(w, StructureFeature.BASTION_REMNANT, p.getBlockPos(),
                run.pInt("locate_radius", 8), false);
        JsonObject b = null;
        BlockBox box = null;
        if (sp != null) {
            b = bastions.get(sp);
            if (b == null) {
                StructureStart<?> s = Structures.start(w, StructureFeature.BASTION_REMNANT, new ChunkPos(sp.getX() >> 4, sp.getZ() >> 4));
                BastionType type = Structures.bastionType(s);
                box = s == null ? null : s.getBoundingBox();
                b = Json.obj("start_pos", sp, "type", type.wire(), "template", Structures.startTemplate(s), "box", Structures.box(box));
                bastions.put(sp, b);
                boxes.put(sp, box);
            }
            box = boxes.get(sp);
        }
        JsonObject m = Json.obj("player_pos", p.getPos(), "player_yaw_f3", Stats.round(Lab.f3Yaw(p.yaw)), "bastion", b);
        if (box != null) {
            double cx = (box.minX + box.maxX + 1) / 2.0, cz = (box.minZ + box.maxZ + 1) / 2.0;
            double dx = cx - p.getX(), dz = cz - p.getZ();
            m.addProperty("bastion_distance", Stats.round(Math.sqrt(dx * dx + dz * dz)));
            m.addProperty("bastion_bearing_f3", Stats.round(Lab.f3Yaw(-Math.toDegrees(Math.atan2(dx, dz)))));
            Box bb = new Box(box.minX, box.minY, box.minZ, box.maxX + 1, box.maxY + 1, box.maxZ + 1);
            int all = 0, mobs = 0, persistent = 0, items = 0;
            for (Entity e : w.getEntities((Entity) null, bb, e -> !(e instanceof PlayerEntity))) {
                all++;
                if (e instanceof MobEntity) {
                    mobs++;
                    if (((MobEntity) e).isPersistent()) persistent++;
                }
                if (e instanceof ItemEntity) items++;
            }
            m.add("bastion_entities", Json.obj("all", all, "mobs", mobs, "persistent_mobs", persistent, "items", items));
        }
        int vd = run.server.getPlayerManager().getViewDistance();
        double r = vd * 16.0;
        Box around = new Box(p.getX() - r, 0, p.getZ() - r, p.getX() + r, 256, p.getZ() + r);
        List<Entity> near = w.getEntities((Entity) null, around, e -> !(e instanceof PlayerEntity));
        m.addProperty("entities_within_view_distance", near.size());
        m.addProperty("server_view_distance", vd);
        run.sample(Json.obj("interval_ticks", run.pInt("interval_ticks", 20)), m, "ok");
    }

    @Override
    protected void summarize(ExperimentRun run) {
        run.summary.add("bastions_seen", Json.of(bastions.values()));
        run.summary.addProperty("note", "observe-only: the threshold is calibrated in Python from the F3 readings against these ground-truth samples");
        run.verdict = "inconclusive";
    }
}
