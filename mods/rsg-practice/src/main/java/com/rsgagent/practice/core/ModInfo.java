package com.rsgagent.practice.core;

import net.fabricmc.loader.api.FabricLoader;
import net.fabricmc.loader.api.ModContainer;
import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;

/**
 * Constants shared by every component. DEV / TRAINING / VALIDATION / EVALUATION ONLY.
 *
 * <p>Owner: core. Changing a schema id or {@link #PROTOCOL_VERSION} is a protocol change and
 * must be mirrored in PROTOCOL.md and in the Python client.
 */
public final class ModInfo {
    public static final String MOD_ID = "rsg-practice";
    /** Classpath resource root for scenario/kit/experiment definitions. */
    public static final String RESOURCE_ROOT = "/rsg_practice/";
    public static final String GAME_VERSION = "1.16.1";
    /** Oracle wire protocol major version (PROTOCOL.md). */
    public static final int PROTOCOL_VERSION = 1;

    public static final String SCHEMA_MARKER = "rsg-practice/marker@1";
    public static final String SCHEMA_WORLD_MARKER = "rsg-practice/world-marker@1";
    public static final String SCHEMA_CONFIG = "rsg-practice/config@1";
    public static final String SCHEMA_EVENT = "rsg-practice/event@1";
    public static final String SCHEMA_LABELS = "rsg-practice/labels@1";
    public static final String SCHEMA_SCENARIO_RECORD = "rsg-practice/scenario-record@1";
    public static final String SCHEMA_VALIDATION_RESULT = "rsg-practice/validation-result@1";

    /** Text that must appear in the F3 left column and the window title whenever the mod is loaded. */
    public static final String ANNOUNCE_TAG = "RSG PRACTICE";

    public static final Logger LOG = LogManager.getLogger("rsg-practice");

    private ModInfo() {}

    public static String version() {
        return FabricLoader.getInstance()
                .getModContainer(MOD_ID)
                .map(ModContainer::getMetadata)
                .map(m -> m.getVersion().getFriendlyString())
                .orElse("unknown");
    }
}
