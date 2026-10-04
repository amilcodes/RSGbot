package com.rsgagent.practice.label;

/**
 * Label categories (PROTOCOL.md "Label stream"). A category is switched on by listing its wire
 * name in {@code labels.categories} (config) or in {@code labels.configure {"categories": [...]}}.
 *
 * <p>The wire class string ({@code cls}) of a box is {@code entity:<entity type id>} for
 * {@link #ENTITY} boxes and the category's wire name for every other category. Each box also
 * carries {@code det_cls}, the matching {@code rsg.core.observation.Detection.cls} name of the
 * Python detector (from {@code rsg_practice/label_classes.json}, see {@link LabelClassMap}).
 *
 * <p>Entity-derived categories ({@link #EYE_OF_ENDER}, {@link #END_CRYSTAL},
 * {@link #DRAGON_BREATH}) replace the generic {@code entity:} box of that entity when enabled,
 * so one entity never yields two boxes. Dragon parts ({@link #DRAGON_HEAD}, {@link #DRAGON_PART})
 * are emitted in addition to the dragon's own {@code entity:minecraft:ender_dragon} box.
 *
 * <p>Owner: label.
 */
public enum LabelCategory {
    /** Any entity within labels.max_entity_distance (cls = "entity:minecraft:blaze"). */
    ENTITY("entity", Kind.ENTITY),
    /** Lava blocks (source or flowing) with at least one exposed face; box height = fluid height. */
    LAVA("lava", Kind.BLOCK),
    /** Fire and soul fire (full-block box: the flames are drawn over the whole block). */
    FIRE("fire", Kind.BLOCK),
    NETHER_PORTAL("nether_portal", Kind.BLOCK),
    END_PORTAL("end_portal", Kind.BLOCK),
    /** chest, trapped_chest, barrel, ender_chest (attrs.kind). */
    CHEST("chest", Kind.BLOCK),
    SPAWNER("spawner", Kind.BLOCK),
    /**
     * Obsidian or crying obsidian that belongs to a portal frame: adjacent to a nether portal
     * block, or part of a connected obsidian group that is thin (1 block) in one horizontal axis,
     * at least 3 tall and at least 2 wide (lit, unlit, partial and ruined frames).
     */
    OBSIDIAN_FRAME("obsidian_frame", Kind.BLOCK),
    /** End portal frame blocks (attrs.eye, attrs.facing). */
    END_PORTAL_FRAME("end_portal_frame", Kind.BLOCK),
    /** Beds (attrs.part head|foot, attrs.color). */
    BED("bed", Kind.BLOCK),
    /** Magma blocks (hazard). Not in the default config list. */
    MAGMA("magma", Kind.BLOCK),
    /** Thrown eye of ender entity (replaces entity:minecraft:eye_of_ender when enabled). */
    EYE_OF_ENDER("eye_of_ender", Kind.ENTITY_DERIVED),
    /** End crystal entity (replaces entity:minecraft:end_crystal when enabled; attrs.caged). */
    END_CRYSTAL("end_crystal", Kind.ENTITY_DERIVED),
    /** Area effect cloud with dragon-breath particles (replaces entity:minecraft:area_effect_cloud). Not in the default config list. */
    DRAGON_BREATH("dragon_breath", Kind.ENTITY_DERIVED),
    /** The ender dragon's "head" part hitbox. */
    DRAGON_HEAD("dragon_head", Kind.ENTITY_DERIVED),
    /** The other dragon part hitboxes (neck, body, tail1-3, wing1-2; attrs.part). Not in the default config list. */
    DRAGON_PART("dragon_part", Kind.ENTITY_DERIVED);

    public enum Kind { ENTITY, ENTITY_DERIVED, BLOCK }

    public final String wire;
    public final Kind kind;

    LabelCategory(String wire, Kind kind) {
        this.wire = wire;
        this.kind = kind;
    }

    public boolean isBlock() {
        return kind == Kind.BLOCK;
    }

    public static LabelCategory fromWire(String s) {
        for (LabelCategory c : values()) if (c.wire.equals(s)) return c;
        return null;
    }
}
