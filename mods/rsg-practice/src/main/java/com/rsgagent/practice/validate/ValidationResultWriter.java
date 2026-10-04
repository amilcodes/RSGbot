package com.rsgagent.practice.validate;

import com.google.gson.JsonObject;
import com.rsgagent.practice.core.Json;
import com.rsgagent.practice.core.ModInfo;
import com.rsgagent.practice.core.PracticeContext;
import net.minecraft.server.MinecraftServer;

import java.io.IOException;
import java.nio.file.Path;
import java.time.Instant;

/**
 * Builds and writes {@code rsg-practice/validation-result@1} (PROTOCOL.md "Validation results")
 * to {@code <output>/validation_results/<validation_id>/<run_id>.json}. The Python validation
 * module (VALIDATOR role) converts accepted results into rsg.core.knowledge.ValidationResult
 * overlays; the mod never writes into the Python data/ tree. Owner: validate.
 */
public final class ValidationResultWriter {
    private ValidationResultWriter() {}

    public static JsonObject build(ExperimentRun run) {
        MinecraftServer s = run.server;
        JsonObject world = new JsonObject();
        if (s != null && s.getOverworld() != null) {
            world.addProperty("seed", s.getOverworld().getSeed());
            world.addProperty("difficulty", s.getSaveProperties().getDifficulty().getName());
            world.addProperty("level_name", s.getSaveProperties().getLevelName());
        }
        return Json.obj(
                "schema", ModInfo.SCHEMA_VALIDATION_RESULT,
                "run_id", run.runId,
                "experiment", run.definition.id,
                "validation_id", run.definition.validationId,
                "fact_ids", run.definition.factIds,
                "mode", run.definition.mode,
                "operator", run.operator,
                "minecraft_version", ModInfo.GAME_VERSION,
                "mod_version", ModInfo.version(),
                "world", world,
                "params", run.params,
                "started_at", Instant.ofEpochMilli(run.startWallMs).toString(),
                "finished_at", Instant.now().toString(),
                "start_server_tick", run.startServerTick,
                "samples", run.samples,
                "marks", run.marks,
                "summary", run.summary,
                "measured_values", run.measuredValues,
                "verdict", run.verdict,
                "notes", run.notes);
    }

    public static Path write(PracticeContext ctx, ExperimentRun run) throws IOException {
        JsonObject doc = build(run);
        String vid = run.definition.validationId == null ? "misc" : run.definition.validationId;
        Path p = ctx.output(ctx.config().validate.resultsSubdir).resolve(vid).resolve(run.runId + ".json");
        Json.writeAtomic(p, doc);
        return p;
    }
}
