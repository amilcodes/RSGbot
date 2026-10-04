package com.rsgagent.practice.validate;

import com.google.gson.JsonObject;
import com.google.gson.annotations.SerializedName;

import java.util.ArrayList;
import java.util.List;

/**
 * One validation experiment (resources {@code rsg_practice/experiments.json}). Keyed to
 * rsg/core/data/validation_facts.yaml by {@link #validationId} (V01..V21) and {@link #factIds}.
 * Owner: validate.
 */
public final class ExperimentDefinition {
    public String id;
    @SerializedName("validation_id")
    public String validationId;
    @SerializedName("fact_ids")
    public List<String> factIds = new ArrayList<>();
    public String title;
    /** automatic | semi_automatic | observe_only | not_applicable. */
    public String mode = "automatic";
    /** Who must act in semi_automatic mode: agent | human | either | none. */
    public String operator = "none";
    /** Scenario used for setup (optional). */
    public String scenario;
    /** Java procedure in ExperimentRegistry. */
    public String procedure;
    public JsonObject params = new JsonObject();
    @SerializedName("sample_size")
    public int sampleSize = 1;
    public String measures;
    public String notes;
}
