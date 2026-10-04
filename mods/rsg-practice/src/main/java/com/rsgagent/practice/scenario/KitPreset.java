package com.rsgagent.practice.scenario;

import java.util.ArrayList;
import java.util.List;

/**
 * Kit preset (resources {@code rsg_practice/kits.json}). Slots: "hotbar.0".."hotbar.8",
 * "main.0".."main.26", "armor.head|chest|legs|feet", "offhand", or "any" (first free slot).
 * Owner: scenario.
 */
public final class KitPreset {
    public String id;
    public String description;
    public List<Entry> items = new ArrayList<>();

    public static final class Entry {
        public String slot = "any";
        public String item;
        public int count = 1;
        /** Optional SNBT tag, e.g. potion type: {Potion:"minecraft:fire_resistance"}. */
        public String nbt;
    }
}
