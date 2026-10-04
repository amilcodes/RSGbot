package com.rsgagent.practice.scenario;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import net.minecraft.structure.StructureStart;
import net.minecraft.util.math.BlockBox;
import net.minecraft.util.math.BlockPos;

import java.util.ArrayList;
import java.util.List;

/**
 * A located structure start (PROTOCOL.md "Structure" schema). Owner: scenario.
 *
 * <p>Everything here comes from the server's structure start (the generator's own record of the
 * structure), never from what the player can see.
 */
public final class LocatedStructure {
    /** bastion_remnant | fortress | stronghold | village | shipwreck | buried_treasure | ruined_portal | ... */
    public String kind;
    public String dimension;
    public int chunkX;
    public int chunkZ;
    /** StructureStart#getPos() as vanilla reports it (for the stronghold, compare with state.eye_target; fact V11). */
    public BlockPos startPos;
    public BlockBox bounds;
    /** Bastion only. */
    public BastionType bastionType;
    /** Template id of the start piece (jigsaw structures). */
    public String startTemplate;
    /** Stronghold only: starter staircase chunk, staircase piece bounds and portal room bounds. */
    public int[] starterStaircaseChunk;
    public BlockBox starterStaircase;
    public BlockBox portalRoom;
    /** Portal room facing (stronghold) as a lower-case direction name, or null. */
    public String portalRoomFacing;
    /** Fortress only: bounds of the blaze spawner platform pieces. */
    public List<BlockBox> spawnerPieces = new ArrayList<>();
    /** Number of pieces in the start. */
    public int pieceCount;
    /** Horizontal distance (blocks) from the query position to the centre of {@link #bounds}. */
    public double distance;
    /** The live start (not serialised). */
    public transient StructureStart<?> start;

    public BlockPos center() {
        if (bounds == null) return startPos;
        return new BlockPos((bounds.minX + bounds.maxX) / 2, (bounds.minY + bounds.maxY) / 2, (bounds.minZ + bounds.maxZ) / 2);
    }

    public static int[] box(BlockBox b) {
        return b == null ? null : new int[] {b.minX, b.minY, b.minZ, b.maxX, b.maxY, b.maxZ};
    }

    public JsonObject toJson() {
        JsonArray spawners = new JsonArray();
        for (BlockBox b : spawnerPieces) spawners.add(Json.of(box(b)));
        return Json.obj(
                "kind", kind, "dimension", dimension,
                "chunk", new int[] {chunkX, chunkZ},
                "start_pos", startPos,
                "bounds", box(bounds),
                "bastion_type", bastionType == null ? null : bastionType.wire(),
                "start_template", startTemplate,
                "starter_staircase_chunk", starterStaircaseChunk,
                "starter_staircase", box(starterStaircase),
                "portal_room", box(portalRoom),
                "portal_room_facing", portalRoomFacing,
                "spawner_pieces", "fortress".equals(kind) ? spawners : null,
                "pieces", pieceCount,
                "distance", Math.round(distance * 10.0) / 10.0);
    }
}
