package com.rsgagent.practice.validate.experiments;

import com.rsgagent.practice.scenario.BastionType;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.structure.PoolStructurePiece;
import net.minecraft.structure.StructurePiece;
import net.minecraft.structure.StructureStart;
import net.minecraft.util.math.BlockBox;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.ChunkPos;
import net.minecraft.util.math.ChunkSectionPos;
import net.minecraft.world.gen.ChunkRandom;
import net.minecraft.world.chunk.Chunk;
import net.minecraft.world.chunk.ChunkStatus;
import net.minecraft.world.gen.chunk.ChunkGenerator;
import net.minecraft.world.gen.chunk.StrongholdConfig;
import net.minecraft.world.gen.chunk.StructureConfig;
import net.minecraft.world.gen.feature.StructureFeature;

import java.lang.reflect.Field;
import java.lang.reflect.ParameterizedType;
import java.lang.reflect.Type;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Generator-level structure queries for the validation experiments (V09, V11, V16, V19), read
 * from the server's own structure starts exactly as vanilla computes them (never re-derived from
 * formulas). Server thread only. Owner: validate.
 *
 * <p>The validate component keeps these local (rather than using scenario.StructureLocator) so
 * the experiments do not depend on another component's implementation state; bastion types use
 * the shared public {@link BastionType#fromTemplateId}.
 */
final class Structures {
    private Structures() {}

    private static final Pattern TEMPLATE = Pattern.compile("([a-z0-9_.-]+:[a-z0-9_/.-]+)");

    /**
     * The stronghold start chunks of this world in vanilla generation order (ring by ring),
     * from {@code ChunkGenerator.field_24749} (unnamed in yarn 1.16.1, so the same name in dev and
     * in production). Populated first through {@code locateStructure(STRONGHOLD)}, which is what
     * the eye of ender item calls.
     */
    @SuppressWarnings("unchecked")
    static List<ChunkPos> strongholdChunks(ServerWorld overworld) throws ReflectiveOperationException {
        ChunkGenerator gen = overworld.getChunkManager().getChunkGenerator();
        gen.locateStructure(overworld, StructureFeature.STRONGHOLD, BlockPos.ORIGIN, 100, false);
        Field f = null;
        for (Class<?> c = ChunkGenerator.class; c != null && f == null; c = c.getSuperclass()) {
            try {
                f = c.getDeclaredField("field_24749");
            } catch (NoSuchFieldException ignored) {
                // fall back below
            }
        }
        if (f == null) {
            for (Field x : ChunkGenerator.class.getDeclaredFields()) {
                Type t = x.getGenericType();
                if (List.class.isAssignableFrom(x.getType()) && t instanceof ParameterizedType
                        && ((ParameterizedType) t).getActualTypeArguments()[0] == ChunkPos.class) {
                    f = x;
                    break;
                }
            }
        }
        if (f == null) throw new NoSuchFieldException("ChunkGenerator stronghold position list");
        f.setAccessible(true);
        return new ArrayList<>((List<ChunkPos>) f.get(gen));
    }

    /** Ring sizes of the vanilla stronghold placement for this generator's config (3, 6, 10, ...). */
    static List<Integer> ringSizes(ServerWorld overworld) {
        StrongholdConfig sc = overworld.getChunkManager().getChunkGenerator().getConfig().getStronghold();
        List<Integer> out = new ArrayList<>();
        if (sc == null) return out;
        int count = sc.getCount();
        int k = sc.getSpread();
        int m = 0;
        int inRing = 0;
        for (int n = 0; n < count; n++) {
            inRing++;
            if (inRing == k) {
                out.add(inRing);
                m++;
                inRing = 0;
                k += 2 * k / (m + 1);
                k = Math.min(k, count - n); // vanilla (ChunkGenerator#method_28509), off-by-one included
            }
        }
        if (inRing > 0) out.add(inRing);
        return out;
    }

    /** The structure start of {@code feature} whose start chunk is {@code cp} (loads the chunk at STRUCTURE_STARTS). */
    static StructureStart<?> start(ServerWorld w, StructureFeature<?> feature, ChunkPos cp) {
        Chunk chunk = w.getChunk(cp.x, cp.z, ChunkStatus.STRUCTURE_STARTS);
        StructureStart<?> s = w.getStructureAccessor().getStructureStart(ChunkSectionPos.from(chunk.getPos(), 0), feature, chunk);
        return s != null && s.hasChildren() ? s : null;
    }

    /**
     * The candidate start chunk of every placement region overlapping the square of
     * {@code radiusChunks} around ({@code cx}, {@code cz}) (vanilla {@code StructureFeature#method_27218}).
     */
    static List<ChunkPos> candidates(ServerWorld w, StructureFeature<?> feature, int cx, int cz, int radiusChunks) {
        List<ChunkPos> out = new ArrayList<>();
        StructureConfig cfg = w.getChunkManager().getChunkGenerator().getConfig().method_28600(feature);
        if (cfg == null) return out;
        int spacing = cfg.getSpacing();
        ChunkRandom rnd = new ChunkRandom();
        long seed = w.getSeed();
        int r0x = Math.floorDiv(cx - radiusChunks, spacing), r1x = Math.floorDiv(cx + radiusChunks, spacing);
        int r0z = Math.floorDiv(cz - radiusChunks, spacing), r1z = Math.floorDiv(cz + radiusChunks, spacing);
        for (int rx = r0x; rx <= r1x; rx++) {
            for (int rz = r0z; rz <= r1z; rz++) {
                out.add(feature.method_27218(cfg, seed, rnd, rx * spacing, rz * spacing));
            }
        }
        return out;
    }

    /** Template id of a jigsaw structure's start piece (e.g. minecraft:bastion/units/air_base), or null. */
    static String startTemplate(StructureStart<?> s) {
        if (s == null || s.getChildren().isEmpty()) return null;
        StructurePiece first = s.getChildren().get(0);
        if (!(first instanceof PoolStructurePiece)) return null;
        String txt = String.valueOf(((PoolStructurePiece) first).getPoolElement());
        Matcher m = TEMPLATE.matcher(txt);
        return m.find() ? m.group(1) : null;
    }

    static BastionType bastionType(StructureStart<?> s) {
        return BastionType.fromTemplateId(startTemplate(s));
    }

    static int[] box(BlockBox b) {
        return b == null ? null : new int[] {b.minX, b.minY, b.minZ, b.maxX, b.maxY, b.maxZ};
    }

    /** True when two boxes overlap or share a face (6-adjacency of the block volumes). */
    static boolean touching(BlockBox a, BlockBox b) {
        boolean ox = a.minX <= b.maxX + 1 && b.minX <= a.maxX + 1;
        boolean oy = a.minY <= b.maxY + 1 && b.minY <= a.maxY + 1;
        boolean oz = a.minZ <= b.maxZ + 1 && b.minZ <= a.maxZ + 1;
        if (!(ox && oy && oz)) return false;
        int touchingAxes = 0;
        if (a.minX == b.maxX + 1 || b.minX == a.maxX + 1) touchingAxes++;
        if (a.minY == b.maxY + 1 || b.minY == a.maxY + 1) touchingAxes++;
        if (a.minZ == b.maxZ + 1 || b.minZ == a.maxZ + 1) touchingAxes++;
        return touchingAxes <= 1; // edge/corner contact is not a connection
    }
}
