package com.rsgagent.practice.scenario;

import com.rsgagent.practice.scenario.procedures.EndProcedures;
import com.rsgagent.practice.scenario.procedures.NetherProcedures;
import com.rsgagent.practice.scenario.procedures.OverworldProcedures;
import com.rsgagent.practice.scenario.procedures.Place;
import com.rsgagent.practice.scenario.procedures.StrongholdProcedures;
import net.minecraft.server.world.ServerWorld;
import net.minecraft.util.math.BlockPos;
import net.minecraft.util.math.Vec3d;
import net.minecraft.world.World;

import java.util.Map;
import java.util.TreeMap;

/**
 * Name -> {@link ScenarioProcedure}. Names are referenced by {@code "procedure"} in scenario
 * definitions; DESIGN.md "Scenario catalogue" lists them. Owner: scenario.
 *
 * <table>
 *   <tr><th>Name</th><th>Implementation</th></tr>
 *   <tr><td>static</td><td>generic setup only; moves the player to the definition's dimension when needed</td></tr>
 *   <tr><td>spawn_variant</td><td>{@link OverworldProcedures#spawnVariant} (structureless, village + golem, shipwreck (+ buried treasure), ruined portal)</td></tr>
 *   <tr><td>lava_pool</td><td>{@link OverworldProcedures#lavaPool}</td></tr>
 *   <tr><td>nether_arrival</td><td>{@link OverworldProcedures#netherArrival}</td></tr>
 *   <tr><td>bastion_approach</td><td>{@link NetherProcedures#bastionApproach}</td></tr>
 *   <tr><td>barter_booth</td><td>{@link NetherProcedures#barterBooth}</td></tr>
 *   <tr><td>warped_forest</td><td>{@link NetherProcedures#warpedForest}</td></tr>
 *   <tr><td>fortress_spawner</td><td>{@link NetherProcedures#fortressSpawner}</td></tr>
 *   <tr><td>eye_start</td><td>{@link StrongholdProcedures#eyeStart}</td></tr>
 *   <tr><td>stronghold_entry</td><td>{@link StrongholdProcedures#strongholdEntry}</td></tr>
 *   <tr><td>stronghold_portal_room</td><td>{@link StrongholdProcedures#portalRoom}</td></tr>
 *   <tr><td>end_arrival</td><td>{@link EndProcedures#endArrival}</td></tr>
 *   <tr><td>end_fight</td><td>{@link EndProcedures#endFight}</td></tr>
 *   <tr><td>death_recovery</td><td>{@link OverworldProcedures#deathRecovery}</td></tr>
 *   <tr><td>night</td><td>{@link OverworldProcedures#night}</td></tr>
 *   <tr><td>creeper_ambush</td><td>{@link OverworldProcedures#creeperAmbush}</td></tr>
 * </table>
 */
public final class Procedures {
    private static final Map<String, ScenarioProcedure> PROCS = new TreeMap<>();

    static {
        register("static", Procedures::staticSetup);
        register("spawn_variant", OverworldProcedures::spawnVariant);
        register("lava_pool", OverworldProcedures::lavaPool);
        register("nether_arrival", OverworldProcedures::netherArrival);
        register("bastion_approach", NetherProcedures::bastionApproach);
        register("barter_booth", NetherProcedures::barterBooth);
        register("warped_forest", NetherProcedures::warpedForest);
        register("fortress_spawner", NetherProcedures::fortressSpawner);
        register("eye_start", StrongholdProcedures::eyeStart);
        register("stronghold_entry", StrongholdProcedures::strongholdEntry);
        register("stronghold_portal_room", StrongholdProcedures::portalRoom);
        register("end_arrival", EndProcedures::endArrival);
        register("end_fight", EndProcedures::endFight);
        register("death_recovery", OverworldProcedures::deathRecovery);
        register("night", OverworldProcedures::night);
        register("creeper_ambush", OverworldProcedures::creeperAmbush);
    }

    private Procedures() {}

    public static void register(String name, ScenarioProcedure p) {
        PROCS.put(name, p);
    }

    public static ScenarioProcedure get(String name) {
        return PROCS.get(name);
    }

    public static Iterable<String> names() {
        return PROCS.keySet();
    }

    /** Generic setup: only move the player when the definition names another dimension. */
    static void staticSetup(ScenarioRun run) {
        ServerWorld target = ScenarioUtil.world(run.server, run.definition.dimension);
        if (run.player().world == target) return;
        if (target.getRegistryKey() == World.END) {
            ServerWorld.createEndSpawnPlatform(target);
            Place.at(run, target, new Vec3d(100.5, 49.0, 0.5), 90f, 0f);
            return;
        }
        BlockPos home = target.getRegistryKey() == World.NETHER ? Place.netherHome(run) : target.getSpawnPos();
        BlockPos spot = ScenarioUtil.nearbySpot(target, home.getX(), home.getZ(), 16, ScenarioUtil.isNether(target) ? 64 : -1);
        if (spot == null) throw ScenarioException.notFound("no standing spot near " + home.toShortString() + " in " + ScenarioUtil.dimId(target));
        Place.at(run, target, spot, null);
    }
}
