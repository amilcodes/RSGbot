package com.rsgagent.practice.scenario;

import com.google.gson.JsonObject;
import com.google.gson.annotations.SerializedName;

import java.util.ArrayList;
import java.util.List;

/**
 * One scenario definition (resources {@code rsg_practice/scenarios/*.json} or
 * {@code config/rsg-practice/scenarios/*.json}). Schema: DESIGN.md "Scenario definitions".
 * Owner: scenario.
 */
public final class ScenarioDefinition {
    public String id;
    /** phases.yaml phase id (overworld_kit, portal, nether_search, pearls, fortress, exit_locate, stronghold, end_arrival, dragon) or "survival". */
    public String phase;
    public String title;
    /** Java procedure name registered in {@link Procedures} ("static" = only the generic setup below). */
    public String procedure = "static";
    /** minecraft:overworld | minecraft:the_nether | minecraft:the_end. */
    public String dimension = "minecraft:overworld";
    public String difficulty = "easy";
    /** Day time (0..23999) to set, or null to leave the clock alone. */
    @SerializedName("day_time")
    public Integer dayTime = 1000;
    /** clear | rain | thunder | null. */
    public String weather = "clear";
    /** Kit preset id (kits.json), overridable with --kit. */
    public String kit = "none";
    public List<Effect> effects = new ArrayList<>();
    public PlayerSetup player = new PlayerSetup();
    /** Procedure parameters with defaults; overridable with --param k=v. */
    public JsonObject params = new JsonObject();
    /** Number of distinct seed variants the procedure can produce (variant index 0..n-1). */
    public int variants = 1;
    /** Scoring: all success predicates true -> success; any fail predicate -> failure. */
    public List<JsonObject> success = new ArrayList<>();
    public List<JsonObject> fail = new ArrayList<>();
    @SerializedName("time_limit_s")
    public int timeLimitS = 600;
    /** Linked validation fact / set-piece ids (validation_facts.yaml, MODULES.md M12-M15). */
    @SerializedName("fact_ids")
    public List<String> factIds = new ArrayList<>();
    @SerializedName("set_piece")
    public boolean setPiece = false;
    public String notes;

    public static final class Effect {
        public String id;
        public int seconds = 60;
        public int amplifier = 0;
    }

    public static final class PlayerSetup {
        public float health = 20f;
        public int food = 20;
        public float saturation = 5f;
        public String gamemode = "survival";
        /** Clear the inventory before applying the kit. */
        @SerializedName("clear_inventory")
        public boolean clearInventory = true;
        /** Reset the respawn point to the scenario anchor (false keeps the world spawn). */
        @SerializedName("set_spawn")
        public boolean setSpawn = false;
    }
}
