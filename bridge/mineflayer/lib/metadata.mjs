// Entity-metadata layouts of the 1.16.1 protocol used for detection tags and player HUD values.
//
// UNTESTED against a live server: these indices follow the 1.16.1 entity data-tracker layout
// (Entity 0-6, LivingEntity 7-13, MobEntity 14, then per-class fields) and must be confirmed in
// the validation world before any tag is relied on. A wrong index can only drop or add a hint tag;
// it never changes positions, counts or visibility.

export const FLAGS_INDEX = 0 // Entity shared flags byte: 0x01 on fire
export const AIR_INDEX = 1 // Entity air supply (ticks)
export const ABSORPTION_INDEX = 14 // PlayerEntity absorption amount (float)

/** tag -> [metadata index, predicate] per entity name. */
export const TAG_TABLE = {
  creeper: { charging: [15, (v) => v === 1] },
  ghast: { charging: [15, (v) => v === true] },
  zombie: { baby: [15, (v) => v === true] },
  husk: { baby: [15, (v) => v === true] },
  drowned: { baby: [15, (v) => v === true] },
  zombified_piglin: { baby: [15, (v) => v === true] },
  piglin: { baby: [15, (v) => v === true] },
  hoglin: { baby: [15, (v) => v === true] },
  enderman: { aggro: [16, (v) => v === true] }
}

/** Hint tags for an entity from its metadata array (empty when unknown). */
export function entityTags (name, metadata) {
  const table = TAG_TABLE[name]
  if (!table || !metadata) return []
  const tags = []
  for (const [tag, [idx, pred]] of Object.entries(table)) {
    if (metadata[idx] !== undefined && pred(metadata[idx])) tags.push(tag)
  }
  return tags
}
