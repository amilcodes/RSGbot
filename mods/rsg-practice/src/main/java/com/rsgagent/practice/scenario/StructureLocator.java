package com.rsgagent.practice.scenario;

import com.mojang.datafixers.util.Either;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.mixin.scenario.SinglePoolElementAccessor;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.structure.NetherFortressGenerator;
import net.minecraft.structure.PoolStructurePiece;
import net.minecraft.structure.Structure;
import net.minecraft.structure.StructurePiece;
import net.minecraft.structure.StructureStart;
import net.minecraft.structure.StrongholdGenerator;
import net.minecraft.structure.pool.SinglePoolElement;
import net.minecraft.structure.pool.StructurePoolElement;
import net.minecraft.util.Identifier;
import net.minecraft.util.math.BlockBox;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.ChunkPos;
import net.minecraft.util.math.ChunkSectionPos;
import net.minecraft.world.chunk.Chunk;
import net.minecraft.world.chunk.ChunkStatus;
import net.minecraft.world.gen.ChunkRandom;
import net.minecraft.world.gen.chunk.ChunkGenerator;
import net.minecraft.world.gen.chunk.StructureConfig;
import net.minecraft.world.gen.feature.StructureFeature;

import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;

/**
 * Structure location from the server's structure starts (not from the player's view). Used by
 * scenario procedures, the oracle's {@code state.structures} / {@code state.eye_target}, and
 * validation experiments V11 / V16 / V19. <b>Server thread only.</b> Owner: scenario.
 *
 * <p>How it works (yarn 1.16.1):
 * <ul>
 *   <li>Region-grid structures: for every region within the search radius, the candidate start chunk
 *       is {@code StructureFeature#method_27218} (the same call {@code StructureFeature#locateStructure}
 *       makes); the chunk is loaded to {@link ChunkStatus#STRUCTURE_STARTS} and the start read with
 *       {@code StructureAccessor#getStructureStart}. A start with children is a real structure. This is
 *       exactly the vanilla {@code /locate} test, but it collects every hit instead of stopping at the
 *       first, so "variant n" = the n-th nearest start.</li>
 *   <li>Strongholds: the generator's ring positions ({@code ChunkGenerator.field_24749}, private,
 *       unnamed in yarn 1.16.1, read by reflection on its type) after one vanilla
 *       {@code locateStructure(STRONGHOLD)} call has populated them.</li>
 *   <li>Bastion type: the first child is a {@link PoolStructurePiece}; its {@link SinglePoolElement}
 *       template id (via {@link SinglePoolElementAccessor}) gives {@link BastionType}.</li>
 *   <li>Stronghold: {@link StrongholdGenerator.Start} is the starter staircase and
 *       {@link StrongholdGenerator.PortalRoom} the portal room.</li>
 *   <li>The eye target is whatever {@code ChunkGenerator#locateStructure(STRONGHOLD, pos, 100, false)}
 *       returns, the call {@code EnderEyeItem#use} makes. It is never re-derived (fact V11).</li>
 * </ul>
 * Loading chunks to STRUCTURE_STARTS is cheap compared to full generation but still costs time for
 * large radii; callers bound the radius.
 */
public final class StructureLocator {
    private StructureLocator() {}

    /** Hard cap on regions scanned per query (protects the server thread). */
    public static final int MAX_REGIONS = 4096;

    private static final Map<String, String> ALIASES = new TreeMap<>();

    static {
        ALIASES.put("bastion", "bastion_remnant");
        ALIASES.put("nether_fortress", "fortress");
        ALIASES.put("end_city", "endcity");
        ALIASES.put("treasure", "buried_treasure");
        ALIASES.put("portal", "ruined_portal");
        ALIASES.put("outpost", "pillager_outpost");
        ALIASES.put("witch_hut", "swamp_hut");
        ALIASES.put("ocean_monument", "monument");
        ALIASES.put("woodland_mansion", "mansion");
        ALIASES.put("fossil", "nether_fossil");
    }

    /** Canonical lower-case kind names ({@code StructureFeature.STRUCTURES} keys, lower-cased). */
    public static List<String> kinds() {
        List<String> out = new ArrayList<>();
        for (String k : StructureFeature.STRUCTURES.keySet()) out.add(k.toLowerCase(Locale.ROOT));
        Collections.sort(out);
        return out;
    }

    /** Canonical kind for a user-supplied name, or null when unknown. */
    public static String canonicalKind(String kind) {
        if (kind == null) return null;
        String k = kind.toLowerCase(Locale.ROOT);
        if (k.startsWith("minecraft:")) k = k.substring("minecraft:".length());
        k = ALIASES.getOrDefault(k, k);
        return feature(k) == null ? null : k;
    }

    public static StructureFeature<?> feature(String kind) {
        if (kind == null) return null;
        String k = ALIASES.getOrDefault(kind.toLowerCase(Locale.ROOT), kind.toLowerCase(Locale.ROOT));
        for (Map.Entry<String, StructureFeature<?>> e : StructureFeature.STRUCTURES.entrySet()) {
            if (e.getKey().toLowerCase(Locale.ROOT).equals(k)) return e.getValue();
        }
        return null;
    }

    public static String kindOf(StructureFeature<?> f) {
        String n = StructureFeature.STRUCTURES.inverse().get(f);
        return n == null ? "unknown" : n.toLowerCase(Locale.ROOT);
    }

    /** Nearest start of {@code kind} (see {@link LocatedStructure#kind}) within {@code radiusChunks}, or null. */
    public static LocatedStructure nearest(ServerWorld world, String kind, BlockPos from, int radiusChunks) {
        List<LocatedStructure> l = list(world, kind, null, from, radiusChunks, 1);
        return l.isEmpty() ? null : l.get(0);
    }

    /**
     * Up to {@code max} starts of {@code kind} within {@code radiusChunks} (horizontal, from {@code from}),
     * nearest first (bastions optionally filtered by type). Empty when the structure cannot generate in
     * this dimension. Throws IllegalArgumentException for an unknown kind.
     */
    public static List<LocatedStructure> list(ServerWorld world, String kind, BastionType bastionType, BlockPos from,
                                              int radiusChunks, int max) {
        StructureFeature<?> feature = feature(kind);
        if (feature == null) throw new IllegalArgumentException("unknown structure kind '" + kind + "' (known: " + kinds() + ")");
        ChunkGenerator gen = world.getChunkManager().getChunkGenerator();
        List<LocatedStructure> out = new ArrayList<>();
        if (max <= 0 || !gen.getBiomeSource().hasStructureFeature(feature)) return out;
        radiusChunks = Math.max(0, radiusChunks);
        double maxDist = radiusChunks * 16.0 + 8.0;

        List<ChunkPos> candidates = new ArrayList<>();
        if (feature == StructureFeature.STRONGHOLD) {
            candidates.addAll(strongholdChunks(world));
        } else {
            StructureConfig cfg = gen.getConfig().method_28600(feature);
            if (cfg == null) return out;
            int spacing = Math.max(1, cfg.getSpacing());
            int regions = (int) Math.ceil(radiusChunks / (double) spacing) + 1;
            if ((2L * regions + 1) * (2L * regions + 1) > MAX_REGIONS) {
                regions = (int) ((Math.sqrt(MAX_REGIONS) - 1) / 2);
            }
            int cx = from.getX() >> 4;
            int cz = from.getZ() >> 4;
            ChunkRandom rnd = new ChunkRandom();
            Set<Long> seen = new HashSet<>();
            long seed = world.getSeed();
            for (int dx = -regions; dx <= regions; dx++) {
                for (int dz = -regions; dz <= regions; dz++) {
                    ChunkPos c = feature.method_27218(cfg, seed, rnd, cx + spacing * dx, cz + spacing * dz);
                    if (seen.add(c.toLong())) candidates.add(c);
                }
            }
        }
        // Distance prefilter on the candidate chunk centre, nearest first.
        final BlockPos f = from;
        candidates.removeIf(c -> horiz(f, (c.x << 4) + 8, (c.z << 4) + 8) > maxDist + 128);
        candidates.sort(Comparator.comparingDouble(c -> horiz(f, (c.x << 4) + 8, (c.z << 4) + 8)));

        for (ChunkPos c : candidates) {
            StructureStart<?> start = startAt(world, feature, c);
            if (start == null) continue;
            LocatedStructure ls = describe(world, start, from);
            if (ls.distance > maxDist) continue;
            if (bastionType != null && bastionType != BastionType.UNKNOWN && ls.bastionType != bastionType) continue;
            out.add(ls);
        }
        out.sort(Comparator.comparingDouble(s -> s.distance));
        return out.size() > max ? new ArrayList<>(out.subList(0, max)) : out;
    }

    /** The structure start of {@code feature} whose start chunk is {@code c}, or null (no structure). */
    public static StructureStart<?> startAt(ServerWorld world, StructureFeature<?> feature, ChunkPos c) {
        Chunk chunk = world.getChunk(c.x, c.z, ChunkStatus.STRUCTURE_STARTS);
        StructureStart<?> start = world.getStructureAccessor().getStructureStart(ChunkSectionPos.from(chunk.getPos(), 0), feature, chunk);
        return start != null && start.hasChildren() ? start : null;
    }

    /** Builds the {@link LocatedStructure} record of a start. */
    public static LocatedStructure describe(ServerWorld world, StructureStart<?> start, BlockPos from) {
        LocatedStructure ls = new LocatedStructure();
        ls.start = start;
        ls.kind = kindOf(start.getFeature());
        ls.dimension = world.getRegistryKey().getValue().toString();
        ls.chunkX = start.getChunkX();
        ls.chunkZ = start.getChunkZ();
        ls.startPos = start.getPos();
        ls.bounds = new BlockBox(start.getBoundingBox());
        List<StructurePiece> children = start.getChildren();
        ls.pieceCount = children.size();
        if (!children.isEmpty()) {
            StructurePiece first = children.get(0);
            if (first instanceof PoolStructurePiece) {
                ls.startTemplate = templateId(((PoolStructurePiece) first).getPoolElement());
            }
        }
        if (start.getFeature() == StructureFeature.BASTION_REMNANT) {
            ls.bastionType = BastionType.fromTemplateId(ls.startTemplate);
        }
        for (StructurePiece p : children) {
            if (p instanceof StrongholdGenerator.Start) {
                ls.starterStaircase = new BlockBox(p.getBoundingBox());
                BlockBox b = p.getBoundingBox();
                ls.starterStaircaseChunk = new int[] {((b.minX + b.maxX) / 2) >> 4, ((b.minZ + b.maxZ) / 2) >> 4};
            } else if (p instanceof StrongholdGenerator.PortalRoom) {
                ls.portalRoom = new BlockBox(p.getBoundingBox());
                ls.portalRoomFacing = p.getFacing() == null ? null : p.getFacing().asString();
            } else if (p instanceof NetherFortressGenerator.BridgePlatform) {
                ls.spawnerPieces.add(new BlockBox(p.getBoundingBox()));
            }
        }
        BlockPos c = ls.center();
        ls.distance = horiz(from, c.getX() + 0.5, c.getZ() + 0.5);
        return ls;
    }

    /** Template id of a single pool element ("minecraft:bastion/units/air_base"), or null. */
    public static String templateId(StructurePoolElement element) {
        if (!(element instanceof SinglePoolElement)) return null;
        try {
            Either<Identifier, Structure> loc = ((SinglePoolElementAccessor) element).rsgp$getLocation();
            return loc == null ? null : loc.left().map(Identifier::toString).orElse(null);
        } catch (Throwable t) {
            ModInfo.LOG.warn("[rsg-practice] cannot read pool element template: {}", t.toString());
            return null;
        }
    }

    /**
     * The generator's stronghold ring chunk positions (all 128 in a default overworld), or an empty
     * list when strongholds do not generate in this dimension.
     */
    @SuppressWarnings("unchecked")
    public static List<ChunkPos> strongholdChunks(ServerWorld world) {
        ChunkGenerator gen = world.getChunkManager().getChunkGenerator();
        if (!gen.getBiomeSource().hasStructureFeature(StructureFeature.STRONGHOLD)) return Collections.emptyList();
        // Populates the private list (ChunkGenerator#method_28509) exactly as an eye of ender would.
        gen.locateStructure(world, StructureFeature.STRONGHOLD, BlockPos.ORIGIN, 100, false);
        try {
            for (Field fld : ChunkGenerator.class.getDeclaredFields()) {
                if (List.class.isAssignableFrom(fld.getType()) && !java.lang.reflect.Modifier.isStatic(fld.getModifiers())) {
                    fld.setAccessible(true);
                    Object v = fld.get(gen);
                    if (v instanceof List) return new ArrayList<>((List<ChunkPos>) v);
                }
            }
        } catch (ReflectiveOperationException | RuntimeException e) {
            ModInfo.LOG.warn("[rsg-practice] cannot read stronghold positions ({}); falling back to the nearest only", e.toString());
        }
        BlockPos p = gen.locateStructure(world, StructureFeature.STRONGHOLD, BlockPos.ORIGIN, 100, false);
        return p == null ? Collections.emptyList() : Collections.singletonList(new ChunkPos(p));
    }

    /**
     * Vanilla eye-of-ender target from {@code from}: {@code ChunkGenerator#locateStructure(world,
     * STRONGHOLD, from, 100, false)} on the given (overworld) world, or null when there is none.
     */
    public static BlockPos eyeTarget(ServerWorld world, BlockPos from) {
        return world.getChunkManager().getChunkGenerator().locateStructure(world, StructureFeature.STRONGHOLD, from, 100, false);
    }

    static double horiz(BlockPos from, double x, double z) {
        double dx = x - (from.getX() + 0.5);
        double dz = z - (from.getZ() + 0.5);
        return Math.sqrt(dx * dx + dz * dz);
    }
}
