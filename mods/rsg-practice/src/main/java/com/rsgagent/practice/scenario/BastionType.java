package com.rsgagent.practice.scenario;

/**
 * Bastion remnant types in 1.16.1, identified from the start piece's template id
 * (the pool element location of the first child of the structure start). Owner: scenario.
 */
public enum BastionType {
    BRIDGE("bastion/bridge/"),
    HOUSING("bastion/units/"),
    STABLES("bastion/hoglin_stable/"),
    TREASURE("bastion/treasure/"),
    UNKNOWN("");

    /** Template path prefix (namespace "minecraft" omitted). */
    public final String templatePrefix;

    BastionType(String templatePrefix) {
        this.templatePrefix = templatePrefix;
    }

    /** @param templateId e.g. "minecraft:bastion/units/air_base" */
    public static BastionType fromTemplateId(String templateId) {
        if (templateId == null) return UNKNOWN;
        String path = templateId.indexOf(':') >= 0 ? templateId.substring(templateId.indexOf(':') + 1) : templateId;
        for (BastionType t : values()) {
            if (t != UNKNOWN && path.startsWith(t.templatePrefix)) return t;
        }
        return UNKNOWN;
    }

    public String wire() {
        return name().toLowerCase(java.util.Locale.ROOT);
    }
}
