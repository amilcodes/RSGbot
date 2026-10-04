package com.rsgagent.practice.scenario;

/**
 * Java part of a scenario: everything the static definition cannot express (structure location,
 * building a booth or bunker, spawning piglins, forcing a dragon perch). Runs on the server
 * thread inside {@link ScenarioRunner#start}. Owner: scenario.
 */
@FunctionalInterface
public interface ScenarioProcedure {
    /**
     * Set up the situation for {@code run}: choose and record anchors (run.anchors), teleport the
     * player, place blocks, spawn entities. Kit, effects, difficulty, time and weather are applied
     * by the runner from the definition before this call. Throw to abort with a message.
     */
    void setup(ScenarioRun run) throws Exception;
}
