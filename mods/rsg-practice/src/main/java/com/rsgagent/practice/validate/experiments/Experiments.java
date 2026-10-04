package com.rsgagent.practice.validate.experiments;

import com.rsgagent.practice.validate.ExperimentRegistry;

/**
 * Registers every experiment procedure named in {@code rsg_practice/experiments.json}
 * (procedure name -> class). Owner: validate.
 */
public final class Experiments {
    private Experiments() {}

    public static void registerAll() {
        ExperimentRegistry.register("blast_damage", BlastDamageExperiment::new);
        ExperimentRegistry.register("projectile_damage", ProjectileDamageExperiment::new);
        ExperimentRegistry.register("fire_res_blaze", FireResBlazeExperiment::new);
        ExperimentRegistry.register("crystal_melee", CrystalMeleeExperiment::new);
        ExperimentRegistry.register("boat_fall", BoatFallExperiment::new);
        ExperimentRegistry.register("golem_pillar", GolemPillarExperiment::new);
        ExperimentRegistry.register("corner_hits", CornerHitsExperiment::new);
        ExperimentRegistry.register("snowball_blaze", SnowballBlazeExperiment::new);
        ExperimentRegistry.register("stronghold_rings", StrongholdRingsExperiment::new);
        ExperimentRegistry.register("eye_target", EyeTargetExperiment::new);
        ExperimentRegistry.register("guide_statements", GuideStatementsExperiment::new);
        ExperimentRegistry.register("bed_spawn_dusk", BedSpawnDuskExperiment::new);
        ExperimentRegistry.register("dragon_breath", DragonBreathExperiment::new);
        ExperimentRegistry.register("portal_cast_observer", PortalCastObserverExperiment::new);
        ExperimentRegistry.register("bed_vs_dragon", BedVsDragonExperiment::new);
        ExperimentRegistry.register("entity_counter_observer", EntityCounterObserverExperiment::new);
        ExperimentRegistry.register("spawner_ground_truth", SpawnerGroundTruthExperiment::new);
        ExperimentRegistry.register("barter_observer", BarterObserverExperiment::new);
        ExperimentRegistry.register("dragon_observer", DragonObserverExperiment::new);
        ExperimentRegistry.register("pause_freeze", PauseFreezeExperiment::new);
        ExperimentRegistry.register("loot_tables", LootTablesExperiment::new);
    }
}
