/**
 * One class per experiment procedure named in {@code rsg_practice/experiments.json}, registered
 * in {@link com.rsgagent.practice.validate.experiments.Experiments#registerAll()}. Owner: validate.
 *
 * <table>
 *   <caption>Procedures</caption>
 *   <tr><th>V</th><th>procedure</th><th>class</th><th>mode</th><th>notes</th></tr>
 *   <tr><td>V01</td><td>portal_cast_observer</td><td>PortalCastObserverExperiment</td><td>semi (agent)</td><td>block-volume diff around the pool; marks cast_start, done</td></tr>
 *   <tr><td>V02</td><td>blast_damage</td><td>BlastDamageExperiment</td><td>automatic</td><td>real player unshielded; proxy husk for shield samples</td></tr>
 *   <tr><td>V03</td><td>projectile_damage</td><td>ProjectileDamageExperiment</td><td>automatic</td><td>vanilla shooting code per mob ({@code Shooters})</td></tr>
 *   <tr><td>V04</td><td>fire_res_blaze</td><td>FireResBlazeExperiment</td><td>automatic</td><td>volleys + tryAttack melee, with control</td></tr>
 *   <tr><td>V05</td><td>dragon_breath</td><td>DragonBreathExperiment</td><td>automatic</td><td>perch (live dragon) or synthetic vanilla clouds</td></tr>
 *   <tr><td>V06</td><td>bed_vs_dragon</td><td>BedVsDragonExperiment</td><td>semi (either)</td><td>auto bed under a sitting dragon's head</td></tr>
 *   <tr><td>V07</td><td>crystal_melee</td><td>CrystalMeleeExperiment</td><td>automatic</td><td>PlayerEntity#attack on a crystal</td></tr>
 *   <tr><td>V08</td><td>bed_spawn_dusk</td><td>BedSpawnDuskExperiment</td><td>automatic</td><td>kills the player once (doImmediateRespawn on for the run)</td></tr>
 *   <tr><td>V09</td><td>entity_counter_observer</td><td>EntityCounterObserverExperiment</td><td>observe</td><td>bastion ground truth vs F3 (Python)</td></tr>
 *   <tr><td>V10</td><td>spawner_ground_truth</td><td>SpawnerGroundTruthExperiment</td><td>observe</td><td>spawners within view distance</td></tr>
 *   <tr><td>V11</td><td>eye_target</td><td>EyeTargetExperiment</td><td>automatic</td><td>EnderEyeItem#use reproduced at chosen distances</td></tr>
 *   <tr><td>V12</td><td>barter_observer</td><td>BarterObserverExperiment</td><td>semi (either)</td><td>PiglinBrain hooks; gold fate tracking</td></tr>
 *   <tr><td>V13</td><td>golem_pillar</td><td>GolemPillarExperiment</td><td>automatic</td><td>angry golem vs pillar 3/4; reach geometry</td></tr>
 *   <tr><td>V14</td><td>boat_fall</td><td>BoatFallExperiment</td><td>automatic</td><td>5..60 blocks; rider player (client-driven) or mob</td></tr>
 *   <tr><td>V15</td><td>corner_hits</td><td>CornerHitsExperiment</td><td>automatic</td><td>sealed cells vs husks, 5 min each by default</td></tr>
 *   <tr><td>V16</td><td>guide_statements</td><td>GuideStatementsExperiment</td><td>automatic</td><td>stronghold depth, fortress bearings, optional perch log</td></tr>
 *   <tr><td>V17</td><td>snowball_blaze</td><td>SnowballBlazeExperiment</td><td>automatic</td><td>player-owned snowballs; rods per kill</td></tr>
 *   <tr><td>V18</td><td>dragon_observer</td><td>DragonObserverExperiment</td><td>observe (human)</td><td>marks caught / not_caught</td></tr>
 *   <tr><td>V19</td><td>stronghold_rings</td><td>StrongholdRingsExperiment</td><td>automatic</td><td>generator positions; no player needed</td></tr>
 *   <tr><td>V20</td><td>pause_freeze</td><td>PauseFreezeExperiment</td><td>semi (agent)</td><td>wall-clock sampler thread; marks pause_esc / pause_f3esc</td></tr>
 *   <tr><td>V21</td><td>(none)</td><td>-</td><td>not applicable</td><td>offline in Python; a run writes a not_applicable result</td></tr>
 * </table>
 *
 * <p>Common parameters: {@code extra_hp} (Health Boost on the subject, default 60),
 * {@code difficulty} (default easy), {@code arena} ([x, y, z] override of the test platform),
 * {@code time_limit_s}, {@code interval_ticks} / {@code max_samples} (observers),
 * {@code use_scenario} / {@code variant} / {@code scenario_params} (semi-automatic setup).
 */
package com.rsgagent.practice.validate.experiments;
