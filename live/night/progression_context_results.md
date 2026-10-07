RESEARCH C: GENERAL RULES THE PLANNER MUST ALWAYS RESPECT (Minecraft Java 1.16.1, Easy), AND FRONTIER-MODEL FAILURE MODES

Scope and sources. The rules are condensed from material already in the repo: research_notes/Minecraft safe completion strategies/survival_mechanics_and_safety_rules.md (abbreviated SM below), reports/Minecraft safe completion strategies.md (SCS), research_notes/.../knowledge_heavy_harness_evidence.md (KH), research_notes/.../vals_ai_astra_minecraft_run.md (VA) and research_notes/.../jev_astra_and_claude_mcp_harness_teardown.md (JT). Game facts come from those notes' minecraft.wiki citations. Two web sources were checked again today (Gemini panic, Claude Pokemon). Evidence from our own run is cited as RUN, which is attempts/FULL_to_nether/20261007-063525-direct/decisions.md.

Conventions:
- **Trigger** is written as a predicate over fields the shared packet already has, or could have: IGT, day_tick, vitals, inventory, F3 (light, Y, biome, targeted block), spotter targets, last actions.
- **Owner** says where each rule should live. CODE means a reflex, validator or supervisor. PACKET means a derived line in the shared packet. PROMPT means a short prose rule. KH found that prose alone does not fix execution: "More detailed model instructions alone would not fix the stale movement target or missing crafting choices" (JT, rmalde optimization/NOTES.md), and IFScale shows rule-following falls to 68% at 500 instructions (KH). So each packet should show only the rules whose triggers fired that turn, at most 5, rather than all 36.

Harness note on telling the time. The 1.16.1 F3 screen has no clock. day_tick has to be derived as IGT ticks since world creation, with each successful sleep jumping it to the next 0 (+24000). The "(Day N)" on the Local Difficulty line can be used as a cross-check. The key ticks (minecraft.wiki Daylight cycle and Bed, via SM §5/§6):
- A bed can be used from tick 12542, about 10:27 into a fresh world.
- The first outdoor monsters spawn at tick 13188, about 10:59.
- Sunrise is tick 24000/0.
- Two figures conflict: the Bed page gives 12523 against 12542, and SCS lists both under facts still to validate.

═══ A. RULES (36) ═══

**A1. Night and time of day**

**R1. Dusk prep**
- Trigger: day_tick ≥ 10800 (about 9:00 of IGT-of-day) and not sheltered.
- Action:
  - Stop exploring and structure searches.
  - With a bed: place it next to the current work and sleep at tick ≥ 12542. This also sets spawn.
  - Without a bed: start staircase_down now, so the night becomes mining time.
- Owner: CODE (supervisor) and PACKET (show "NIGHT IN mm:ss").
- Source: SM §6 (minecraft.wiki Bed, Daylight cycle). SCS phase table: "Dusk: sleep or seal in underground".

**R2. Caught at night without a bed**
- Trigger: 13188 ≤ day_tick < 23000 and on the surface.
- Action:
  - Go underground or into a 1-wide, 2-high tunnel with the entrance blocked.
  - Walls 2 blocks thick, or a 3×3 interior, never a snug 1×1.
  - Do not surface until day.
- Owner: CODE.
- Source: SM §5/§6. In 1.16.1 melee mobs hit through block corners (Mojira MC-2310, fixed only in 1.20.2).

**R3. Sleep refused**
- Trigger: chat shows "You may not rest now, there are monsters nearby".
- Action: block line of sight and pathing within 8 blocks horizontally and 5 vertically (walls), or move the bed, then retry. Do not retry blindly.
- Owner: CODE.
- Source: SM §6 (Bed: refused if a monster is within 8 horizontal / 5 vertical).

**A2. Hunger and eating**

**R4. Keep regeneration on**
- Trigger: hunger ≤ 17 and health < 20, with no hostile within 6 blocks.
- Action: eat. If a hostile is near, retreat or seal first, then eat. Eating takes 1.6 s.
- Owner: CODE (survival.eat).
- Source: SM §3 (Food: regeneration needs ≥ 18). SCS cross-cutting rule.

**R5. Arm the fast heal before risk**
- Trigger: about to fight, enter the Nether, a bastion, a blaze spawner, or work next to lava.
- Action: top hunger up to exactly 20 with high-saturation food. Steak or porkchop gives 12.8 saturation, which is about 8.5 HP of fast heal at 1 HP per 0.5 s.
- Owner: PROMPT, and a validator on the phase entry.
- Source: SM §3.

**R6. Food budget and food choice**
- Trigger: food points (hunger plus saturation of the held food) fall below the phase gate. About 245 points (≈12 steaks or 22 bread) covers an hour with 25 minutes of sprinting.
- Action:
  - Get food on the way: hay bales make bread, and animals killed while burning drop cooked meat.
  - Eat rotten flesh or raw chicken only at hunger ≤ 6 with nothing else.
  - At hunger ≤ 6, walk instead of sprinting.
  - On Easy, starvation stops at 10 HP, so low food is slow, not fatal.
- Owner: PACKET (food-points line against the gate).
- Source: SM §1/§3 (Food).

**A3. Mob responses**

All of these work on geometry rather than reflexes (SM §5, SCS killer table).

**R7. Creeper**
- Trigger: spotter reports a creeper within 7 blocks, or a hiss.
- Action: raise the shield facing it, or put one block at foot level between you and it, or walk ≥ 7 blocks away. Never melee it at under 3 blocks without the shield.
- Damage on Easy: 22.5 HP at point blank, 17.5 HP at 1 block. The fuse is 1.5 s and needs line of sight within 3 blocks.
- Owner: CODE reflex.

**R8. Skeleton**
- Trigger: skeleton with line of sight within 16 blocks.
- Action: break line of sight with 2 stacked blocks, or advance with the shield raised. Never stand on a ledge or near lava while it shoots, because of knockback.
- Note: a shield blocks arrows completely.
- Owner: CODE and PROMPT.

**R9. Zombie (including babies and drowned)**
- Trigger: zombie within 16 blocks. Zombies pursue from 35 blocks.
- Action:
  - Fight at full hunger or leave. Daylight burns them.
  - A closed door holds on Easy.
  - Baby zombies fit through 1×1 gaps.
  - Drowned ignore players on land or in boats during the day, so cross water by boat.
- Owner: PROMPT.

**R10. Spider**
- Trigger: spider at night or in the dark, within 16 blocks. Spiders see through walls and climb.
- Action: stay in light above 11, where they are neutral. Use a 1-wide corridor, since their body is 1.4 wide, or a roof overhang. Spiders are neutral in daylight unless hit.
- Owner: PROMPT.

**R11. Enderman**
- Trigger: enderman within 64 blocks.
- Action:
  - Pitch the camera down and never put the crosshair on its head.
  - If one is angered: get under a 2-high roof (it is 2.9 tall), or stand in or next to water (Overworld).
  - Never fight one in the open without these.
- Owner: CODE (camera pitch gate) and PROMPT.

**R12. Piglin**
- Trigger: entering the Nether.
- Action:
  - At least one gold armour piece must already be worn.
  - Never open a chest or barrel, or break gold blocks, nether gold ore or gilded blackstone, within 16 blocks of piglins unless walled in.
  - Barter from a 1×1 cell.
- Owner: CODE validator (block portal entry without gold worn).

**R13. Zombified piglin**
- Trigger: one within 16 blocks.
- Action: never hit one. Use an axe or pickaxe (no sweep), never a sword, near them. Never deflect a ghast fireball toward them.
- If angered: seal in and wait about 60 s. The whole pack angers, and they forgive on death.
- Owner: CODE (weapon gate) and PROMPT.

**R14. Hoglin**
- Trigger: hoglin within 16 blocks, or the biome is crimson_forest.
- Action: leave crimson forests. Use 1-wide gaps or a 2+ block pillar. Stand within 7 blocks of a portal or warped fungus, which hoglins avoid. Hoglins knock you upward even through a shield, so never fight one near lava.
- Owner: PROMPT.

**R15. Ghast**
- Trigger: ghast visible, within 64 blocks horizontally and ±4 vertically.
- Action: break line of sight with any block. Travel in tunnels. Build walls, roofs and bridges from cobblestone, never netherrack, because cobblestone survives fireballs (blast resistance ≥ 3.5). No open bridges without side walls.
- Owner: PROMPT, and a route validator for the bridge material.

**R16. Blaze**
- Trigger: within 48 blocks of a blaze or spawner.
- Action:
  - Drink Fire Resistance before engaging if you have it.
  - Fight from a 1-wide, 2-high doorway.
  - Shield up between volleys (3 s charge, 3 fireballs, 5 s pause).
  - If two are charging and there is no potion, break line of sight.
  - At health < 10, seal and eat.
- Owner: CODE (fortress card deadline_ids fortress.two_blazes_charging and fortress.low_health already exist).

**R17. Wither skeleton**
- Trigger: one in a fortress within 16 blocks.
- Action: avoid; the route does not need them. Retreat behind a 2-high opening (they are 2.4 tall) and use the shield. One hit applies Wither, which can kill.
- Owner: PROMPT.

**R18. Silverfish**
- Trigger: a stone or stone-brick block breaks unusually fast (infested), or silverfish appear, especially in the stronghold portal room.
- Action: kill each in one hit (8 HP; a stone axe one-shots it). A weak hit wakes all infested blocks within 21×11×21. Or step onto a 2-block pillar, or break the spawner first.
- Owner: PROMPT.

**R19. Outnumbered or low health**
- Trigger: health < 10, or ≥ 2 hostiles targeting you, or any fight with lava or a drop behind you.
- Action:
  - Disengage, seal in 2-thick, eat, then resume.
  - "Never get into anything even approximating a fair fight" (minecraftforum hardcore thread, via SM §6).
- Owner: CODE (reflex.retreat_seal).

**A4. Falls**

**R20. Edges and digging**
- Trigger: within 2 blocks of a drop > 3 or of a lava edge, or bridging.
- Action:
  - Hold sneak. Sneak stops walk-offs, not knockback.
  - Never break the block under your feet or directly overhead.
  - Descend by a 2-wide alternating staircase. Put a torch on the floor under any gravel or sand above you.
- Owner: CODE (motor guard).
- Source: SM §6 (Sneaking; Tutorial:Hardcore mode).

**R21. Descents**
- Trigger: a drop > 3 blocks is needed.
- Action:
  - Do not jump. Go down by water column (Overworld), by staircase, or by a pillar dug from the top.
  - In a boat, avoid drops of exactly 12, 13, 49 or 51 blocks; this 1.16.1 bug destroys the boat.
  - Damage is floor(h − 3), and 23.5 blocks kills.
- Owner: CODE.
- Source: SM §6 (Damage, Boat).

**A5. Lava and fire**

**R22. Lava nearby**
- Trigger: lava within 5 blocks (spotter or F3 targeted block), or lava drip particles under a block.
- Action:
  - No sprinting, sneak at the edge, never fight with lava behind you.
  - Never mine the block between you and the lava.
  - In the Overworld, pour water on a block beside the pool to cap it, and do not stand between that spot and the lava.
- A lava death also deletes the items, so treat it as the end of the run.
- Owner: CODE (reflex) and PROMPT.
- Source: SM §7, SCS.

**R23. On fire or in lava**
- Trigger: the burning flag, or the player is in lava.
- Action:
  - Leave by the direction you came in.
  - Overworld: place water at your feet.
  - Nether: drink Fire Resistance if held, otherwise get out and eat to arm the fast heal. Burning after leaving lava does up to 14 HP that armour does not reduce.
- Owner: CODE reflex.
- Source: SM §7 (Lava, Fire Resistance).

**R24. Lava-adjacent Nether work**
- Trigger: bastion, fortress bridge, basalt delta, a lava-lake portal, or Y ≤ 31 open areas in the Nether.
- Action:
  - Fire Resistance active before entering, if held.
  - 2-wide trenched tunnels, never 1×2.
  - Cobblestone bridges with side walls, never a pearl across lava.
  - Skip basalt deltas.
- Owner: PROMPT and route validator.
- Source: SM §7 (Tutorial:Nether survival).

**A6. Water and drowning**

**R25. Drowning**
- Trigger: underwater and air bubbles ≤ 4. In Java the player has about 15 s of air, then takes about 2 HP/s. These figures are from memory and should be checked against minecraft.wiki Damage before being coded.
- Action: swim straight up, or place a door or block to make an air pocket. Never mine underwater. Cross water by boat, which is faster and drowned-safe by day.
- Owner: CODE reflex. Our run fired reflex.breath_avoidance at 436 s.

**A7. Caves and darkness**

**R26. Do not rely on caves for ore**
- Trigger: the plan needs stone, coal or iron.
- Action:
  - Dig down 2–5 blocks wherever you stand. Stone lies under dirt almost everywhere.
  - For iron, staircase to Y 40–50 and strip-mine. Iron is uniform over Y 0–63 (fact ore.iron_y_range).
  - Enter an open cave only by day and only if ore is visible within about 10 blocks.
  - Record the entrance coordinates.
- Owner: PACKET (NEXT step) and PROMPT.
- Source: SCS overworld card, docs/DECISIONS.md (iron band). RUN: it wandered for "exposed stone" in a birch forest at 405 s.

**R27. Staying in the dark**
- Trigger: block light ≤ 7 (F3 light) and you expect to stay more than 10 s (crafting, smelting, waiting), or night underground.
- Action:
  - Place a torch, or seal a 2-thick cell first.
  - Along tunnels, place torches no more than 12 blocks apart; each keeps light ≥ 8 within 6 blocks.
  - Block side openings behind you.
- In 1.16.1, Overworld monsters spawn at block light ≤ 7.
- Owner: CODE (pre-station check).
- Source: SM §5 (Mob spawning, VERSION FLAG). RUN: it crafted for about 15 min at "night, light 0" in a 1-wide stair hole (decisions #61–#125).

**A8. Inventory hygiene**

**R28. What to keep and what to drop**
- Keep:
  - food
  - 64–128 cobblestone, for shelters, bridges and ghasts
  - 1 stack of logs or planks
  - all iron, gold, flint, coal, obsidian
  - bed(s), water bucket, boat, tools
  - every blaze rod, ender pearl and eye of ender
- Drop:
  - granite, diorite, andesite, gravel beyond what flint needs, seeds, saplings
  - dirt beyond 16
  - rotten flesh, unless there is no other food
- Trigger: free slots ≤ 4, or a GUI or craft read fails while junk stacks are present.
- Action: drop the junk, looking away from lava or water.
- Owner: CODE (inventory_hygiene skill) and PACKET (free slots).
- RUN: decisions #123–#125. Crafting failed with an unreadable slot; the model then tried to drop dirt and andesite stacks, and the drop was refused.

**R29. Fixed hotbar layout**
- Trigger: after any craft or loot.
- Action: keep fixed slots, for example 1 weapon/axe, 2 pickaxe, 3 blocks, 4 food, 5 water bucket, 8 bed, 9 shield/flint and steel. Reflexes and perception can then rely on slot positions.
- Owner: CODE.

**R30. Bank irreplaceables**
- Trigger: holding any rods, pearls or eyes, or about to store items.
- Action:
  - Carry irreplaceables. Never consolidate them into one unguarded chest.
  - Chests near the portal bed hold duplicates only.
  - On reaching the portal room, place the eyes immediately.
- Owner: CODE validator (refuse "store rods/pearls/eyes").
- Source: VA §5. Astra lost 6 rods and 3 pearls to one creeper and stalled for the rest of the 141 h run. SM §8.

**A9. Death recovery**

**R31. Make every phase recoverable**
- Trigger: before leaving the Overworld, before entering a structure, or before the End.
- Action:
  - Click a bed next to the portal or stronghold. This sets spawn by day as well (since 1.15; should be validated on 1.16.1).
  - Leave a chest of spare kit there (food, pickaxe, blocks).
  - Note the coordinates as a station.
- Owner: CODE (portal and stronghold exit gates) and PACKET (STATIONS).
- Source: SM §8, SCS phase table.

**R32. After a death**
- Trigger: death message, or the respawn screen.
- Action:
  - Record the death coordinates and cause as a station.
  - If the death was not in lava or the void, and the spot is reachable within about 4 min, recover the items. They wait 5 min of loaded time, and Nether time is frozen while you are in the Overworld.
  - Re-equip, then re-plan from the current inventory.
  - Write one specific lesson (trigger → cause). Never write a blanket avoidance rule.
- Owner: CODE (survival.death_recovery) and PROMPT.
- Source: SM §8. VA §5: Astra's "never again" note led to hours of farming potatoes. JT B2: Mine AI MCP's recovery tool got 39 stacks back in under 5 min.

**A10. Time-budget discipline**

**R33. Phase clock**
- Trigger: IGT spent in the phase is greater than the budget's upper bound.
- Budgets (in-game, from SCS):

  | Phase | Budget |
  |---|---|
  | Overworld kit | 8–14 min |
  | Portal | 2–6 min |
  | Nether search | 3–6 min |
  | Pearls | 6–12 min bartering, or 10–20 min endermen |
  | Fortress | 3–6 min travel, plus 5–10 min blazes |
  | Exit and locate | 3–6 min return, 6–10 min overland, plus 3–5 throws |
  | Stronghold | 3–6 min |
  | End arrival | 1–2 min |
  | Dragon | 5–10 min |

- Inside the Overworld phase there are also milestone deadlines: structure box 2 min, iron by minute 8, kit by minute 12.
- Action: run the card's fallback, not more of the same.
- Owner: PACKET (CLOCK line: elapsed / budget / next deadline) and CODE (supervisor forced replan).
- Source: SCS phase table; data/cards/*.yaml deadline_ids.

**R34. Skill reliability**
- Trigger: the same skill fails 2 times with the same reason in the same context, or the result is "no rule / not supported".
- Action:
  - Mark it unreliable for this context. The next step must use a different skill or route, for example hand-mining with mine_target instead of gather.
  - After 3 decisions with no change in inventory or position, declare stuck and pick from the card's fallbacks.
- Owner: CODE (extend memory.avoid_lines into a per-skill reliability table) and PACKET.
- Source: RUN. "gather … no gather rule for minecraft:birch_log" at 152 s, then craft_kit stone_pickaxe failed at least 6 times (#77–#125), and coded fallbacks fired about 6 times. KH (MineEvolve): typed failure feedback 37.1% against free-text reflection 30.0%.

**R35. Search versus dig**
- Trigger: the needed resource is underground (stone, coal, iron), or a surface search has run more than 60 s without a hit.
- Action: dig where you stand (R26). For structures, use the 2-min travel box, then go structureless.
- Owner: PACKET (NEXT step).
- Source: SCS overworld card.

**R36. Think only when safe**
- Trigger: a long deliberation is due (escalation or reflect) while a hostile is within 16 blocks, or the player is airborne or in lava or water.
- Action: run the reflex or seal first, then think. If the harness may pause (singleplayer Esc freezes the world, and pauses do not count toward IGT under rule A.5.4), think while paused.
- Owner: CODE.
- Source: VA §3 (Astra's note "15sec thinking killed us"); SM §6 (Game Menu; MCSR rules v7). Vals CUA-bench: models act once every 13–117 s, 34 s median.

═══ B. WHAT FRONTIER MODELS GET WRONG FROM SCREENSHOTS, AND THE CONTEXT FIX ═══

**F1. Misreading the screen**
- Evidence:
  - Astra's notes: "GREEN tall thing ahead was SUGARCANE, NOT creeper!" and "do NOT waste another night chasing dark pink pixels", about pigs (VA §3, x.com/ValsAI/status/2099975441218162908).
  - Claude in Pokemon: "Claude's still not particularly good at understanding what's on the screen at all. You will see it attempt to walk into walls all the time" (David Hershey, via [Futurism](https://futurism.com/advanced-ai-stuck-pokemon)).
  - Orak: image-only input dropped Gemini 2.5 Pro on Stardew from 59.2 to 7.6 (KH §2).
  - VistaWise's vision-only row scored 0/3 after the first milestone, even with a knowledge graph (KH §1).
- Fix: give text perception precedence. Use the F3 targeted block, light and biome, plus spotter targets with distance and bearing, and say in the packet "trust F3/spotter over your reading of the image". Hazards come from the detector, not the model.

**F2. No spatial memory ("remembering where things are")**
- Evidence:
  - Vals names this as the separator: "Minecraft demands navigating a 3D world and remembering where things are" (VA §6, vals.ai/benchmarks/cua_bench).
  - Claude spent about 80 h in Mt. Moon (Futurism; [LessWrong](https://www.lesswrong.com/posts/HyD3khBjnBhvsp8Gb)).
  - MrSteve added what-where-when memory because STEVE-1 "frequently fails due to lacking episodic memory" (KH §1).
  - RUN: the crafting table location lived only in the model's notes.
- Fix: a STATIONS/RESOURCES block written by the harness from events, not by the model. Entries: placed table, furnace, bed and chest, portal, lava pools, ore seen, death spot, each with coordinates, distance and bearing from the player.

**F3. Retrying failures, tunnel vision**
- Evidence:
  - Claude in Mt. Moon decided it had to faint its whole party to escape, and used DIG over and over (LessWrong / Futurism).
  - Claude Opus 4.5 spent 9,000 of 13,000 steps on one spinner puzzle (KH §2).
  - RUN: the craft retries (R34).
- Fix: a SKILL_RELIABILITY table (successes/failures and last reason per skill and context) and a hard rule that a step failed 2 times needs a different approach (R34).

**F4. Context poisoning by wrong notes or hallucinated state**
- Evidence:
  - Gemini 2.5 Pro chased the TEA item, which exists only in the remakes, for "many, many hours", with "goals, summary … poisoned with misinformation" ([dbreunig](https://www.dbreunig.com/2025/06/17/an-agentic-case-study-playing-pok%C3%A9mon-with-gemini.html)).
  - "One incorrect assumption or hallucination embedded into a note can crater progress for days" (Claude; KH §7).
  - Game-TARS: "the agent incorrectly assumes that certain goals have already been achieved" (learned_pixel_agents_prior_art.md).
  - Models "are clearly incapable of considering their internal knowledge … more credible than random text in their context" (KH §2).
- Fix:
  - Harness-verified state (inventory, F3, stations) is placed above the model's notes and labelled authoritative.
  - Notes carry their evidence and an expiry.
  - Goal completion is checked against the verified inventory, never asserted by the model.

**F5. Over-learning from a setback, risk-averse stall**
- Evidence: after its chest loss, Astra spent "several hours doing essentially nothing but farming potatoes". "A bad experience becomes a permanent rule, and the rule sticks even when it no longer helps" ([The Decoder](https://the-decoder.com/gpt-6-astra-pokemon-champion-in-18-hours-potato-farmer-after-one-creeper-mishap/); VA §5).
- Fix:
  - Lessons must be specific (trigger, cause, fix) and are kept or dropped by code; ACE and XENON show algorithmic curation beats self-reflection (KH §4/§7).
  - A progress watchdog restates the top goal, the next milestone and the phase clock (R33) every turn.

**F6. Reasoning gets worse under threat ("panic")**
- Evidence: the Gemini 2.5 report describes "agent panic" when the party is low on HP. This "correlates with a qualitatively observable degradation in the model's reasoning capability", for example forgetting to use the pathfinder tool ([arXiv 2507.06261](https://arxiv.org/pdf/2507.06261); [TechCrunch](https://techcrunch.com/2025/06/17/googles-gemini-panicked-when-playing-pokemon)).
- Fix: low health and hostile contact are handled by CODE reflexes (R19, R23, R36). The packet then shows a short EMERGENCY card with one prescribed action. The offered skills stay stable so the model does not forget tools.

**F7. Strategic single points of failure**
- Evidence: Astra put all its endgame items in one chest beside its bed, and one creeper destroyed both (VA §5).
- Fix: the R30 validator and the R31 recoverability gates.

**F8. Wrong recipes, quantities or version**
- Evidence:
  - Voyager's GPT-4 asked for a "copper sword" and used cobblestone as fuel (KH §6).
  - DECKARD: exact recipe match 55%, with many errors in quantities.
  - XENON: models "stubbornly adhere to their erroneous parametric knowledge", and self-correction plateaued.
  - BugCraft: 48% "Wrong Command" from outdated syntax.
- Fix: the ordered NEXT step comes from rsg/knowledge goal_graph/knowledge_plan over the current inventory, using version-pinned facts. A validator rejects crafts that the 1.16.1 recipe data cannot make.

**F9. Too slow for real time**
- Evidence: CUA-bench measured one action per 13–117 s and "Latency is a deliberate part of the test" (VA §6). JT: both completed runs (Jev and Mine AI MCP) put timing-critical survival in code reflexes.
- Fix: R36. Prefer long verified macros with postconditions over single primitives.

**F10. Goal drift with no deadline**
- Evidence: the Astra stall had no watchdog for "no rung progress for N hours" (VA §5 inference). RUN: the wander for exposed stone.
- Fix: the CLOCK line (R33) and one ordered NEXT step instead of the whole exit gate. The exit gate stays as a checklist with ✓/✗ marks.

**F11. Long or overloaded context**
- Evidence:
  - Gemini repeats history beyond about 100K tokens (KH §4).
  - Chroma "Context Rot": even one distractor lowers performance.
  - IFScale: 68% at 500 instructions, with bias toward earlier instructions.
  - AgenticSTS doubled wins (3/10 → 6/10, p ≈ 0.37) with a fresh, typed packet of about 5K tokens per decision and no raw transcript (KH §3/§4).
  - Anthropic's context-engineering post: "the minimal set of information that fully outlines your expected behavior".
- Fix: keep one fresh packet per call. Include only the rules whose triggers fired. Keep the phase card plus at most 3 tactic snippets for the current milestone.

**F12. Advice that is not enforced does not change behaviour**
- Evidence:
  - Jev's developer: prompts were not the fix. Offering only valid, useful options cut decisions from 785 to 161 and failed actions from 54 to 10 (JT A3, A4).
  - The Pokemon harnesses were fixed by tools, not advice (KH §5).
- Fix: each rule above names an owner. CODE rules are gates the model cannot override. The packet only explains why the gate fired.

═══ C. SUGGESTED PACKET ADDITIONS ═══

These all extend the shared rsg/commander/packet.py and prompts. They should go behind the flag commander.progression_context, off until the A/B.

1. **NEXT**
   - One ordered step from knowledge_plan over the inventory, with a how-to of at most 3 lines from the card.
   - Example: "dig down 3 blocks here (stone under dirt) → 3 cobblestone → stone pickaxe at table @(-1984,51,123), 4 m N".
2. **CLOCK**
   - The phase IGT against its budget, the next deadline and its fallback, and time to dusk.
3. **STATIONS / RESOURCES**
   - Harness-recorded coordinates, distance and bearing, as in F2.
4. **SKILL_RELIABILITY**
   - Per-skill successes and failures with the last reason, plus a "do not retry" mark. This builds on memory.avoid_lines.
5. **RULES_FIRED**
   - At most 5 rules from section A whose triggers are true, as one line each.
   - The 36 rules would live as data, for example data/rules.yaml with id, trigger predicate over packet fields, action, owner and source. Lint them like data/cards.

Gaps:
- The drowning numbers, daytime bed-click spawn on 1.16.1, the 12523/12542 conflict and corner reach (MC-2310) still need checking in the 1.16.1 validation world (SCS "Twenty-one facts" list).
- The 5-rule cap and the torch spacing are design choices, not measured values.
- No published study measures how well rules shown only when their trigger fires work for a pixel Minecraft agent.

Relevant paths:
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/research_notes/Minecraft safe completion strategies/survival_mechanics_and_safety_rules.md
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/reports/Minecraft safe completion strategies.md
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/research_notes/Minecraft safe completion strategies/knowledge_heavy_harness_evidence.md
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/research_notes/Minecraft RSG AI agent design/vals_ai_astra_minecraft_run.md
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/research_notes/Minecraft RSG AI agent design/jev_astra_and_claude_mcp_harness_teardown.md
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/data/cards/overworld_kit.yaml
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/rsg/commander/memory.py (avoid_lines, line 221)
- /private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/live/night/attempts/FULL_to_nether/20261007-063525-direct/decisions.md

Sources:
- [Gemini 2.5 technical report (arXiv 2507.06261)](https://arxiv.org/pdf/2507.06261)
- [TechCrunch: Gemini panicked when playing Pokemon](https://techcrunch.com/2025/06/17/googles-gemini-panicked-when-playing-pokemon)
- [Futurism: advanced AI stuck in Pokemon](https://futurism.com/advanced-ai-stuck-pokemon)
- [LessWrong: Claude Plays Pokemon post](https://www.lesswrong.com/posts/HyD3khBjnBhvsp8Gb)
- [LessWrong: Claude Plays Pokemon Opus 4.5 follow-up](https://www.lesswrong.com/posts/gogZyeistdaDFuhbG/claude-plays-pokemon-opus-4-5-follow-up)
- [Breunig: Gemini Pokemon case study](https://www.dbreunig.com/2025/06/17/an-agentic-case-study-playing-pok%C3%A9mon-with-gemini.html)
- [The Decoder: Astra potato farming](https://the-decoder.com/gpt-6-astra-pokemon-champion-in-18-hours-potato-farmer-after-one-creeper-mishap/)
- [Vals AI CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [Vals AI on X](https://x.com/ValsAI/status/2099975441218162908)
- minecraft.wiki pages cited via SM: Food, Mob spawning, Creeper, Skeleton, Zombie, Spider, Enderman, Piglin, Zombified Piglin, Hoglin, Ghast, Blaze, Wither Skeleton, Silverfish, Lava, Fire Resistance, Bed, Daylight cycle, Damage, Boat, Death, Item (entity), Tutorial:Hardcore mode, Tutorial:Nether survival
- [Mojira MC-2310](https://mojira.dev/MC-2310)

---

ladder_research:
  id: research_a_overworld_ladder
  scope: "1.16.1 RSG on Easy, from a fresh spawn to standing in the Nether. Safety comes first. Built for the shared packet used by both the Commander and the Direct policy."
  author_notes: |
    - I did no game input and edited no files. I read the repo, the reports and research notes, the best run, and five web pages.
    - Where a "how it is done" claim has no citation, it is my own synthesis and is labelled [SYNTH]. Numbers I worked out from cited formulas are labelled [CALC].
    - Each milestone maps to the existing ids in rsg/core/data/phases.yaml (ow.*, portal.*). New sub-rungs are proposed as ow.<x> with "(new)".

  headline_findings:
    - "The packet has a gate but no ladder. The overworld_kit exit gate (phases.yaml:23-37) is a flat set of 8 items plus 245 food points. The goal graph can already order these, via GoalGraph.plan_for_exit_gate(inventory) at rsg/knowledge/goal_graph.py:405, which returns ordered gather/craft/smelt PlanSteps. The packet should send the first step that is not yet satisfied as NEXT, together with the tactic card of the rung it belongs to (below). The ladder text can be generated from the existing cards and facts, so nothing new needs hand-writing in prompts."
    - "Confirmed bug that wasted model calls in the best run. The DSL group '#logs' resolves in rsg/commander/compile.py:645 `_group_gather_item`, which picks the member already held (birch_log). rsg/skills/overworld/kit.py:329 `gather_item` then calls goal_graph.primary_acquisition('minecraft:birch_log'), and that returns None because data/facts/acquisition.yaml only has acquire.oak_log. The result is 'no gather rule for minecraft:birch_log' (run decisions.md ACT #5 at 152 s). The model then spent about 20 decisions (ACT #6-#24) mining logs by hand with primitives. Fix options: (a) in gather_item, when item is in LOG_IDS and gather_any_wood is set, use the acquire.oak_log rule; or (b) add acquire.<wood>_log facts for all 6 woods. Option (a) is one line and matches what source_ids already does."
    - "Confirmed failure in the stone step. 'gather item=cobblestone' is cancelled by the DSL default guard no_progress(20s,1b) in count mode (dsl.py gather default_guards). The run aborted twice this way (ACT #25 at 362 s, ACT #34 at 548 s). The first 2-5 blocks of a staircase from grass are grass and dirt, which do not count as cobblestone, so the guard fires before stone is reached. The model then went looking for 'exposed stone' (dig_for_stone falls back to explore_leg with purpose 'exposed stone (hillsides, cliffs, caves)', kit.py:378). Suggested fix: make gather(cobblestone)'s progress count any block broken or any drop in Y, or use a 45 s window for the stone step."
    - "Missing skill (gap). No skill carries out the goal graph's 'kill' acquisition rules (raw meat, wool). gather_item accepts only chop/mine/harvest (kit.py:333), and the only fight skill is survival.fight_threat for hostile mobs. On a structureless seed, ow.food_hour (245 food points) and ow.bed are therefore not reachable, and the flat gate keeps listing them. Until a hunt skill exists, the ladder should mark food and bed as 'opportunistic, not blocking the portal' (see rung OW-F and the gate_policy note)."
    - "Other observed failure modes. mine_down stopped at Y 65 with motor.aim_not_converged twice (ACT #32, #33). The crafting table placed in a dark 1-wide stair hole at Y 50 gave motor.screen_unreadable or screen_not_open for about 15 minutes of wall time (ACT #50-#90), and the model kept retrying. The tactic card should say: place the table on open, lit ground at the top of the stair; if a craft fails twice with screen_* errors, step back and re-place the table or craft before descending. The packet needs skill-reliability rows so the model stops retrying a failing skill (counts per skill and reason, for example 'craft@table screen_unreadable x9')."
    - "Time reference. The best run reached ow.logs at 52 s wall and a wooden pickaxe at about 147 s. Its first cobblestone came at about 710 s, and it had no stone pickaxe by 2240 s. Vals' Opus 5 trial had cobblestone at minute 50 and a stone pickaxe at minute 97 and never found iron [VALS]. A structureless human plan is 6-12 min to the full kit [RN-OW §2]. The agent is losing time at the stone rung, not at iron."

  version_traps_1_16_1:
    - "Iron ore generates only at Y 0-63: 20 attempts per chunk, veins of 1-14, most common at Y 5-54, rare at 62-63, none at or above 64. Mountain faces above sea level never show iron. [IRON20][ORE116]"
    - "Coal generates at Y 0-127 and is commonly exposed on cliffs and hillsides. [ORE116]"
    - "Caves and ravines are flooded with lava at Y 1-10. Ravines run at Y 10-72 and can floor out in lava at Y 10. [LAVA20][CANYON20]"
    - "Diamond is Y 1-15, which is irrelevant here. [RN-OW §4]"
    - "Iron ore drops the ore block, not raw iron (raw iron is 1.17+). It must be smelted. [IRON20]"
    - "Before 1.18, hostile mobs spawn at block light 7 or below, not only at 0. [RN-OW §5 'Mob spawning']"
    - "F3 'Chunk:' row shows the in-chunk position (moved to the Block row in 1.18.2). The pie chart is Shift+F3. [DEBUG]"
    - "Recipe-book unlocks. Planks unlock on obtaining a log. Table and sticks unlock on planks. Wooden pickaxe unlocks on sticks. Stone tools and furnace unlock on cobblestone. Bucket, iron pickaxe and shield unlock on an iron ingot. Flint and steel unlocks on flint or obsidian. Boat unlocks on entering water. Bed unlocks on wool. Manual grid placement always works. [RADV]"

  dependency_order: |
    (structure branches S1-S4 can replace or shorten the iron, food and lava rungs; see below)
    OW-1 logs(any kind) -> OW-2 table + sticks -> OW-3 wooden pickaxe -> OW-4 first 3 cobblestone (staircase down)
      -> OW-5 stone pickaxe + stone axe (+ stone shovel optional) -> OW-6 cobblestone 20+ and coal 1-2 (same staircase)
      -> OW-7 furnace -> OW-8 iron ore 8 (Y<=60) -> OW-9 smelt 8 ingots (overlaps OW-10..12)
      -> OW-10 bucket(3) -> OW-11 gravel->flint -> OW-12 flint and steel(1) -> OW-13 iron pickaxe(3) -> OW-14 shield(1+6 planks)
      -> OW-15 boat(5 planks, needs water contact for the recipe-book unlock) -> OW-F food (parallel, opportunistic)
      -> OW-W water source in bucket -> PT-1 lava found -> PT-2 site prepared -> PT-3 frame cast -> PT-4 lit
      -> PT-5 base (bed/spawn optional, spare chest) -> PT-6 entered
    Notes:
      - Lighting (LT) is a cross-cutting rung, active when F3 light <= 7 underground or at dusk.
      - The night rule (NT) is a cross-cutting deadline at IGT about 10:27.
      - "64 cobblestone" in the gate is a side effect of OW-6, OW-8 and the staircase. It should never be a separate target before PT-6.

  milestones:

    - id: OW-1
      phase_milestone: ow.logs
      name: "Logs (any wood kind)"
      preconditions: "None."
      target_qty: "4 logs before the table (3 logs make table + 8 sticks + pickaxe planks [MET]; the 4th covers a stone-axe handle and spare planks). Return later for 8+ more logs for the boat, shield, bowls and furnace fuel [MET]."
      steps:
        - "Pick the nearest trunk you can reach on foot. Prefer trees on flat ground: oak, birch or spruce near the edge of a forest. Avoid 2x2 jungle and dark-oak trunks and trees on cliffs. [SYNTH]"
        - "Break the bottom log first, then work up the trunk without moving. Reach is 4.5 blocks, so about 3 logs of one trunk can be broken from the ground. The drops fall to the ground. (gather_item already does this: trunk_base and the column probe, kit.py.)"
        - "Any of the 6 log kinds counts. Do not switch wood kinds just to match a plan item; planks from any wood are interchangeable for every tool, table and boat recipe. [RECIPES116]"
        - "Pick up the drops by walking over them within about 1 block before moving to the next tree."
      implements:
        dsl: "gather item=#logs count=4  (blocked by the birch bug until fixed; until then use item=oak_log, which the gather_any_wood code counts as any wood)"
        skill: overworld.gather
        prims_fallback: "approach target=spot:tN stop_within=2; mine_target expect=#logs; look dpitch=-25; mine_target expect=#logs"
      time:
        human: "About 3.0 s per log by hand (hardness 2 x 1.5) [BREAK][CALC]; 3 logs in about 10 s plus walking. Structureless runners have table and sticks within the first 20-30 s [MET, not timed]."
        agent_target_igt: "Cumulative <= 1:30 for 4 logs. The best run took about 104 s wall for 4 logs."
      failure_modes:
        - "'no gather rule for minecraft:birch_log' is the bug above. Fallback: gather item=oak_log, or fix the code."
        - "A log floating under the canopy, out of reach (best run ACT #8 'out_of_reach 5.82'). Fallback: break the bottom log of a different trunk. Do not pillar for logs."
        - "gather core.timeout at 1200 ticks with 3 of 4 logs (ACT #2). Accept 3 and continue: 3 logs is enough for table + sticks + wooden pickaxe."
      perception_cues: "F3 'Targeted Block: minecraft:<wood>_log'. On screen: vertical bark column under leaves. Birch is white with black marks, spruce is dark brown, oak is grey-brown. The hotbar count rises."

    - id: OW-2
      phase_milestone: "ow.table (new)"
      name: "Planks, crafting table, sticks"
      preconditions: "3+ logs."
      steps:
        - "In the 2x2 inventory grid: 3 logs -> 12 planks; 4 planks -> table; 2 planks -> 4 sticks, twice, for 8 sticks [MET][RECIPES116]."
        - "Place the table on open, flat, lit ground at the surface, beside where you will dig. Remember its XYZ as a station landmark."
        - "Keep 2+ planks and 1 log in hand for the stone-axe and pickaxe handles."
      implements:
        dsl: "craft items=crafting_table:1,stick:8"
        skill: "overworld.craft_kit (plans planks/sticks/table from the goal graph)"
        prims_fallback: "craft_item item=birch_planks n=4; craft_item item=crafting_table n=1; craft_item item=stick n=4"
      time: {human: "<10 s [MET 'table + 8 sticks from 3 logs in 8 clicks']", agent_target_igt: "cumulative <= 2:00"}
      failure_modes:
        - "craft_kit timed out at 800 ticks after it had already crafted (best run ACT #4: table placed and pickaxe made, but reported FAILED). Fallback: reread inventory before retrying, and treat has_item as the truth, not the skill status."
      perception_cues: "Inventory GUI: the 2x2 grid at top right of the player panel. The recipe-book icon is a green book left of the grid."

    - id: OW-3
      phase_milestone: "ow.wooden_pickaxe (new)"
      name: "Wooden pickaxe"
      preconditions: "Table placed or adjacent; 3 planks + 2 sticks."
      steps:
        - "Open the table (use while targeting it). Craft the wooden pickaxe through the recipe book."
        - "Do not make a wooden axe or sword. The stone versions come seconds later [MET]."
        - "Pick up the table only if the stone will be more than about 8 blocks away. Otherwise leave it and remember its position."
      implements: {dsl: "craft items=wooden_pickaxe:1", skill: overworld.craft_kit}
      time: {human: "about 5 s", agent_target_igt: "cumulative <= 2:30"}
      failure_modes: ["Craft reported as a timeout but the item is present (see OW-2)."]
      perception_cues: "Hotbar shows the pickaxe icon; F3 is unchanged."

    - id: OW-4
      phase_milestone: "ow.first_stone (new)"
      name: "First 3 cobblestone: dig down where you stand, do not wander"
      preconditions: "Wooden pickaxe."
      key_fact: "In most grass biomes, stone lies under the grass block plus about 2-5 blocks of dirt. Mining down about 2 blocks with the wooden pickaxe is the beginner rule [WBG]. 1.16 default surface depth is about 3-4 [SYNTH from the 1.16 DefaultSurfaceBuilder, verify in-game]. Evidence from the best run: surface at Y 67-69 in a birch forest, stone targeted at Y 62-64 (ACT #36-#46), so 3-5 blocks down."
      steps:
        - "Stand on flat grass beside the table. Face one cardinal direction (F3 yaw near 0/90/180/-90)."
        - "Dig a 1-wide, 2-high staircase forward and down: break the two blocks in front (head and feet level), then the block under the front cell, then step down. Repeat. Never dig the block you stand on. [WMIN 'staircase'][WBG 'never dig straight down']"
        - "Grass and dirt come out first; that is expected and counts as progress (see the guard bug). Stone usually shows by step 2-5. The pickaxe breaks dirt slowly: dirt by hand is about 0.75 s, the same with the pickaxe [BREAK][CALC]."
        - "Take 3 cobblestone, plus 3 more if they are right there, then climb back to the table. Or carry the table down and place it on the step."
        - "Use exposed stone only if it is already within about 10 blocks: a cliff, a cave mouth, a river bank or a ravine edge. Otherwise digging is faster than looking. [SYNTH]"
      exceptions_by_biome:
        desert: "Sand, then sandstone (about 3-4 sand then sandstone). Sandstone mined with a pickaxe drops sandstone, which does not count as cobblestone for stone tools. Keep digging under the sandstone, or go to a cave or ravine. Get wood before entering a desert. [WB-VIL] [SYNTH]"
        beach_ocean_river: "Sand or gravel at the surface. Dig inland or under the sand. Gravel falls: never dig gravel directly overhead. [GRAVEL]"
        swamp: "Shallow water and clay. Dig on a dry hump, or leave."
        mountains_gravelly_hills: "Stone is exposed (fast cobblestone and coal) but there is no iron above Y 63 [IRON20]. Gravelly hills are a gravel and flint source [GRAVEL]."
        badlands: "Terracotta layers, little stone at the surface, no passive mobs, and exposed mineshafts. [RN-OW §7]"
        snowy: "A snow layer over dirt, otherwise the same as plains."
      implements:
        dsl: "gather item=cobblestone count=3  (gather_item -> dig_for_stone: a 1-wide staircase, kit.py:581). Alternative: mine_down target_y_min=<surface-6> target_y_max=<surface-3> mine_ores=true"
        skill: "overworld.gather (stone path) / overworld.staircase_down"
        prims_fallback: "look_at bearing:<yaw>; look dpitch=35; mine_target expect=minecraft:dirt|grass_block; move keys=forward ticks=8; ... until targeting minecraft:stone"
      time:
        human: "About 10-15 s (3-4 dirt blocks plus 3 stone at about 1.15 s each with a wooden pickaxe). [BREAK][CALC]"
        agent_target_igt: "cumulative <= 3:30. The best run took about 560 s wall from wooden pickaxe to first cobblestone. This is the largest single loss."
      failure_modes:
        - "no_progress(20s,1b) count-mode guard aborts while digging dirt (best run ACT #25, #34). Fix the guard. Interim fallback: one staircase step with mine_down, which uses Y progress."
        - "aim_not_converged on the staircase (ACT #32/#33 at Y 65). Fallback: change heading by 90 degrees and retry once, then dig with primitives (mine_target stepwise)."
        - "Opening into a cave or water: dig_for_stone turns right on motor.opening_found. Accept the cave if it is dry and lit; it is a free stone and ore wall."
        - "Wandering for 'exposed stone' (the explore_leg fallback). This should be the last resort, not the first."
      perception_cues: "F3 Targeted Block changes from grass_block to dirt to stone; Y drops by 1 per step. On screen, stone is a uniform light grey with a faint dark speckle; cobblestone is the item. Andesite, granite and diorite blobs look like stone but drop themselves and do not count for tools (best run ACT #52-#54 picked up andesite and granite)."

    - id: OW-5
      phase_milestone: ow.stone_pickaxe
      name: "Stone pickaxe and stone axe (stone shovel optional)"
      preconditions: "3 cobblestone (pickaxe) + 3 more (axe) + sticks; table within reach."
      steps:
        - "Craft at the table on the surface or on a wide stair step. Do not craft in a 1-wide dark hole (see the best-run evidence)."
        - "Order: stone pickaxe, then stone axe (it is the weapon and the gate item [phases.yaml]), then stone shovel (gravel goes from about 0.9 s by hand to 0.25 s [BREAK][CALC])."
        - "Put the stone pickaxe on the hotbar slot that motor.best_tool will select."
      implements: {dsl: "craft items=stone_pickaxe:1,stone_axe:1,stone_shovel:1 gather=true", skill: overworld.craft_kit}
      time: {human: "<10 s", agent_target_igt: "cumulative <= 4:30"}
      failure_modes:
        - "motor.screen_unreadable or screen_not_open at a table placed in the dark at Y 50: about 40 consecutive failed attempts in the best run (ACT #50-#90). Fallback: after 2 screen_* failures, close all screens, climb or step to open ground, place the table in front at eye level on a full block, and retry. A further fallback is to craft at the surface table remembered as a station."
        - "Table placement out_of_reach because the target cell resolved to Y=0 (ACT #49, #55). Fallback: target a cell adjacent to the feet on the floor."
      perception_cues: "The 3x3 crafting GUI title is 'Crafting'. Craftable items in the recipe book have no red background."

    - id: OW-6
      phase_milestone: "ow.cobble_20 (new) + ow.coal (new)"
      name: "20+ cobblestone and 1-2 coal (fuel), on the same staircase"
      preconditions: "Stone pickaxe."
      steps:
        - "Keep the same staircase going down. Every step yields about 2-3 stone. 20 cobblestone means about 8 steps, which also gets you closer to iron. [SYNTH]"
        - "Mine any coal ore seen in a wall within reach. Take the whole vein [WBG]. 2 coal smelts 16 items [FURN]."
        - "No coal by the time the furnace is placed: use planks or logs as fuel. Each plank smelts 1.5 items [MET]; 6 planks for 8 ore (common knowledge, not re-verified [RN-OW §2]). Or make charcoal from 1 log [WB-D1]."
        - "Keep 64 cobblestone in mind only as a by-product. Do not stop for it."
      implements: {dsl: "mine_down target_y_min=50 target_y_max=58 mine_ores=true  (staircase_down strip_mine=true picks up ores)", skill: overworld.staircase_down}
      time: {human: "Stone at about 0.6 s each with a stone pickaxe [CALC]; 20 cobblestone in about 15-20 s", agent_target_igt: "cumulative <= 6:00"}
      failure_modes: ["The mob count rises in the dark (light <= 7 spawns mobs before 1.18). See LT.", "Gravel overhead: never mine a block whose upper neighbour is gravel or sand while standing under it."]
      perception_cues: "Coal ore is stone with black specks. Hotbar coal count. F3 Y."

    - id: OW-7
      phase_milestone: "ow.furnace (new)"
      name: "Furnace"
      preconditions: "8 cobblestone, table."
      steps:
        - "Craft the furnace and place it on the surface next to trees, so the 10 s per item of smelting overlaps with chopping logs [MET]. Or place it on a stair step if the iron work continues down."
        - "Remember the furnace XYZ as a station. Fuel goes in the bottom slot, ore in the top, output on the right."
      implements: {dsl: "craft items=furnace:1", skill: overworld.craft_kit}
      time: {agent_target_igt: "cumulative <= 6:30"}
      perception_cues: "The furnace GUI shows a flame icon (fuel burning) and an arrow (progress)."

    - id: OW-8
      phase_milestone: ow.iron_8
      name: "8 iron ore"
      preconditions: "Stone pickaxe (iron ore needs stone or better [IRON20]); 1-2 torches recommended."
      key_facts:
        - "Iron is at Y 0-63 only, most common at 5-54 [ORE116]. Sea level is 62-63 [RN-OW §2]. From a typical surface around Y 65-75, iron is 5-25 blocks down."
        - "20 vein attempts per chunk [IRON20]. A tunnel exposing 2-3 chunks of wall normally crosses iron [RN-OW §2, estimate]."
        - "Iron ore has beige to pinkish-tan specks on stone. Coal has black specks. Copper does not exist in 1.16."
      steps:
        - "First choice, if seen in the first 2 minutes: a cave mouth, ravine or exposed wall below Y 63. Ore faces are visible from a distance. [MET 'Find a nearby Cave -> Descend']"
        - "Default: continue the staircase from OW-4/6 to a Y band of 40-50 (ow.staircase_y40_50 fallback in phases.yaml), then strip-mine a 1x2 tunnel horizontally. Look at both walls, floor and ceiling at every step. [RN-OW §2]"
        - "When an ore face is visible, mine the whole vein (veins are 1-14). Leave ore above Y 63; it does not exist."
        - "Stop at 8 ore. With 7, skip the shield. With 4, take bucket + flint and steel only and skip the iron pickaxe [MET triage]."
        - "Hard deadline: no iron by IGT 8:00 -> staircase to Y 40-50 and strip-mine (ow.iron_deadline)."
      implements: {dsl: "mine_down target_y_min=40 target_y_max=50 mine_ores=true ; tunnel heading=<yaw> n=24", skill: "overworld.staircase_down (mine_ores, strip_mine) / overworld.gather item=iron_ore count=8"}
      time:
        human: "Iron ore with a stone pickaxe: about 1.15 s each, 7 ore about 10 s [CALC]. Search time dominates: runners' structureless overworld is several minutes [MET][RN-OW §2]."
        agent_target_igt: "cumulative <= 8:00 (existing deadline)."
      failure_modes:
        - "The 'iron_above_range' SkillFailure: ore seen only on mountain faces above Y 63. Fallback: go down."
        - "Dark cave with mobs: leave and staircase instead [RN-OW §2]. Do not descend into caves without light."
        - "A ravine fall: never walk forward while looking at the inventory. Fall damage is (distance - 3) HP [RN-OW §5]."
        - "Lava at Y <= 10: the staircase target band never goes below about 12 in this rung."
      perception_cues: "F3 Y. Targeted Block minecraft:iron_ore. Ore specks visible on the screen. Spotter target 'ore faces on walls'. Sounds: cave ambience. 'Lava pops' subtitle means lava within 16 blocks [LAVA]."

    - id: OW-9
      phase_milestone: "ow.iron_smelted (new)"
      name: "Smelt the iron (overlap with other work)"
      preconditions: "Furnace, fuel, iron ore."
      steps:
        - "Put 8 ore and the fuel in the furnace. Each item takes 10 s, so 8 take 80 s; one coal covers 8 items [SMELT][FURN]."
        - "While it smelts: chop 8+ logs, dig gravel for flint, go to water. Do not stand and wait [MET][WB-STRL]."
        - "The first ingot goes to flint and steel or the bucket (the recipes unlock on the first ingot [RADV])."
        - "Come back and take the output. Pick up the furnace if you still need it."
      implements: {dsl: "smelt item=iron_ingot n=8", skill: "overworld.craft_kit (smelting path, _fuel_choice)"}
      time: {human: "80 s of passive time [SMELT]", agent_target_igt: "cumulative <= 10:00 for ingots in hand"}
      failure_modes: ["The furnace position is lost because it lived only in the model's notes. Fallback: a station landmark in the packet (see the packet recommendations)."]

    - id: OW-10
      phase_milestone: ow.bucket
      name: "Bucket (3 iron)"
      steps: ["Craft at the table. This is the highest-value iron item [RN-OW §1]."]
      implements: {dsl: "craft items=bucket:1", skill: overworld.craft_kit}

    - id: OW-11
      phase_milestone: "ow.flint (new)"
      name: "Gravel -> flint"
      preconditions: "Shovel optional."
      steps:
        - "Where gravel is: river beds and shallow water in grassy biomes, beaches and stony shores, gravelly mountains, and underground blobs (14 per chunk, at any Y). It is often exposed in staircase and cave walls. [GRAVEL]"
        - "Break gravel repeatedly. Flint drops 10% of the time, so expect about 10 breaks; P(no flint in 20) is 12%, in 30 it is 4% [GRAVEL][CALC]."
        - "Runner trick: put gravel in the offhand and dig and place in turn on the same cell [MET]. For the agent [SYNTH]: place the gravel back, break it again, repeat."
        - "Never mine gravel directly above your head."
      implements: {dsl: "gather item=flint count=1  (acquire.flint has chance_fact gravel.flint_chance)", skill: "overworld.gather (mine rule) - verify that gather supports chance drops live"}
      time: {human: "About 10 breaks at 0.25-0.9 s, about 10-15 s plus finding gravel", agent_target_igt: "cumulative <= 10:30"}
      perception_cues: "Gravel is grey with mixed pebble texture and falls when unsupported. Targeted Block minecraft:gravel."

    - id: OW-12
      phase_milestone: ow.flint_and_steel
      name: "Flint and steel (1 iron + 1 flint; shapeless)"
      implements: {dsl: "craft items=flint_and_steel:1", skill: overworld.craft_kit}
      fallback: "Ruined-portal chest: a lighter 73% of the time (flint and steel or fire charge) [LOOT116 sim]. Flintless lighting by fire spread is unbounded; last resort only [RN-OW §4]."

    - id: OW-13
      phase_milestone: ow.iron_pickaxe
      name: "Iron pickaxe (3 iron)"
      notes: "Optional with 4-6 iron [MET]. Needed later for gold blocks and ore."

    - id: OW-14
      phase_milestone: ow.shield
      name: "Shield (1 iron + 6 planks)"
      notes: "It blocks all frontal melee, arrows and creeper damage after a 0.25 s raise [RN-OW §1, Shield 2020]. It is the cheapest safety item."

    - id: OW-15
      phase_milestone: ow.boat
      name: "Boat (5 planks)"
      notes: "The recipe-book entry unlocks only after entering water [RADV]. Before that, use the manual grid or go into water first. Boat speed is 8 blocks/s on water and there is no fall damage while riding [BOAT]."

    - id: OW-W
      phase_milestone: "ow.water_bucket (new)"
      name: "Water in the bucket"
      steps:
        - "Any water source block works: a river, lake, ocean or puddle. Fill on the source, not on flowing water. A 'fill' that yields nothing means flowing water."
        - "A river or lake is also where gravel (OW-11) and sometimes lava under water lakes (PT-1) are found [MET]."
      implements: {dsl: "bucket action=fill fluid=water", skill: "commander.select + commander.use"}
      perception_cues: "Blue water surface. F3 'Targeted Fluid: minecraft:water' (in 1.16 the F3 shows the targeted fluid on the right side). The item changes to water_bucket."

    - id: OW-F
      phase_milestone: ow.food_hour
      name: "Food (parallel and opportunistic; must not block the portal in the current build)"
      facts:
        - "Easy: starvation stops at 10 HP [DIFF]. Natural regeneration needs 18+ hunger; sprinting needs 7+ [FOOD]."
        - "Cooked meat: steak and porkchop 8, mutton 6, chicken 6; bread 5. Animals killed while burning drop cooked meat [FOOD][WSPD]."
        - "The flint and steel can set animals on fire; the fire alone kills chickens [MET]."
      steps:
        - "Kill cows, pigs, sheep or chickens seen within about 10 blocks during the OW-1..OW-9 work. With flint and steel in hand, ignite them first."
        - "Raw meat can be smelted in the iron furnace after the iron."
        - "Village: hay bales give 9 wheat each, which makes 3 bread [HAY]."
      implements: "No skill. gather does not do 'kill' rules (kit.py:333) and fight_threat is for hostile mobs. Prims fallback: approach target=spot:<animal> stop_within=2; attack ticks=5 (repeat). A new overworld.hunt skill is the debt item."
      gate_policy: "Recommendation: until hunting exists, the ladder shows food and bed as 'opportunistic' and lets PT-* start once hunger is above 12 and the 8 iron items are done. Put this behind a flag; it changes the gate semantics."

    - id: LT
      phase_milestone: "cross-cutting (new)"
      name: "Lighting and darkness"
      facts:
        - "Before 1.18, hostile mobs spawn at block light 7 or below [RN-OW §5]."
        - "Torch recipe: 1 coal or charcoal + 1 stick makes 4 torches [WB-D1]."
        - "F3 shows the light level line in 1.16."
        - "The practice profile sets gamma 5.0 (rsg/live/profile.py), which helps vision but not mob spawning."
      steps:
        - "Before descending below about Y 55 in a staircase, carry 4-8 torches once coal has been found."
        - "Place a torch on the staircase wall every about 8 steps and at any cave junction. Placing torches only on the left wall on the way down marks the route back [WMIN]."
        - "Never craft or use GUIs in a 1-wide dark hole: step to a lit step or the surface."
      implements: "No skill. place block=torch target=<wall cell> face=<dir> (the DSL place op). Torch crafting goes through craft items=torch:4."
      perception_cues: "F3 light value. The screen frame is dark. Hostile entity count in the F3 E line."

    - id: NT
      phase_milestone: ow.dusk
      name: "Night rule"
      facts: ["Beds become usable at about IGT 10:27. Monsters spawn outside from about 10:50. Night ends about 19:10-19:35 [DAY][BED][RN-OW §5]."]
      steps: ["If below ground: keep working in the staircase, light it, and seal the entrance with 1 block. If on the surface with no bed: seal in (survival.sleep_or_seal_in). Creeper rule: raise the shield, put a block between, or walk 7 blocks away [phase card]."]

    # ---------- Portal (from portal.yaml; detailed) ----------
    - id: PT-1
      phase_milestone: portal.lava_found
      name: "Find 10+ lava source blocks"
      preconditions: "Bucket (water filled), flint and steel."
      steps:
        - "Surface lava pools: in any biome, an orange area in a stone-ringed basin that can burn nearby trees. Much easier to see at dusk or from high ground. Subtitle 'Lava pops' within 16 blocks. [LAVALAKE][WSPD][LAVA]"
        - "Lava lakes tend to generate under small surface water lakes; dig near them [MET]."
        - "Ravines open to the surface often floor out in lava at Y 10 [CANYON20]."
        - "Universal fallback: staircase to Y 11-12 and look for flooded cave air at Y 1-10 [LAVA20] (portal.cave_lava route; staircase_down cave_lava=true)."
        - "Deadline: no surface lava within 3 minutes -> cave lava (portal.surface_lava deadline)."
      implements: {dsl: "find_lava cave=false|true", skill: "portal.find_lava (+ overworld.staircase_down cave_lava=true)"}
      time: {human: "Highly variable. Runners on filtered seeds enter the Nether at 1:46-4:02 median total [RN-RSG MCSR].", agent_target_igt: "lava found <= 15:00 cumulative"}
      perception_cues: "Orange glow, embers or smoke particles, dripping-lava particles from ceilings [WMIN]. F3 'Targeted Fluid: minecraft:lava'. Count source blocks: flowing lava is a sloped surface."

    - id: PT-2..PT-4
      phase_milestone: [portal.frame_cast, portal.lit]
      name: "Cast the 10-obsidian frame and light it"
      rules: "A lava SOURCE touched by water on its top or sides becomes obsidian. Flowing lava touching water becomes cobblestone. Lava flowing down into water becomes stone [FLUID]. The corners are optional, so 10 obsidian is enough. Fire must be placed last [NPORTAL]."
      steps:
        - "Clear flammables (leaves, logs, grass) within 2-3 blocks. Scaffold with dirt or cobblestone, never wood [RN-OW §4]."
        - "Water goes in or beside each frame cell before the lava goes in. Never put water only underneath a lava cell."
        - "Order [SYNTH, untested V01]: the two bottom cells in a trench, then each column bottom-up under falling water, then the top 2 cells. That is 10 lava trips and 4 water placements."
        - "Don't move the cursor while scooping lava [MET]."
        - "Pick the water back up, clear the 2x3 interior, then use flint and steel on the bottom obsidian inside the frame."
      implements: {dsl: "build_portal ; light_portal", skills: [portal.prepare_pool, portal.cast, portal.light]}
      time: {human: "'well under 30 seconds' (informal) [TNP-astro]", agent_target_igt: "60-120 s careful [RN-OW §4]; lit <= 18:00 cumulative"}
      failure_modes: ["A cobblestone or stone result: mine it and recast [FLUID].", "The bucket picks up water instead of lava. Re-place the water.", "Fire spreads to trees."]
      perception_cues: "Obsidian is black-purple. When lit, the interior turns purple with a swirl and the portal hum plays."

    - id: PT-5
      phase_milestone: [portal.respawn_set, portal.spare_kit_chest]
      name: "Base (only if a bed and chest are available)"
      steps: ["Place a bed beside the portal, click it, and read 'Respawn point set'. Place a chest with a spare pickaxe, food and blocks [portal.yaml]."]
      note: "On a structureless seed with no wool, skip the bed and keep the chest optional."

    - id: PT-6
      phase_milestone: portal.entered_nether
      name: "Enter"
      steps: ["Swap the water bucket's contents for lava, since water cannot be placed in the Nether [MET]. Walk in and wait for the dimension change (F3 dimension line)."]
      implements: {dsl: "enter_portal", skill: commander.enter_portal}
      time: {agent_target_igt: "<= 20:00 cumulative; segment budget 1800 s IGT"}

  structure_branches:
    - id: S1_village
      when: "Village roofs, bell or hay visible within about 2 minutes of travel (plains, desert, savanna, taiga, snowy) [RN-OW §3, §7]."
      gives: "Golem 3-5 iron; weaponsmith (grindstone) chest; beds; hay (bread); plains and desert blacksmiths hold 2 lava sources (not enough for casting). 7+ iron only about 31% of the time with weaponsmith + golem [LOOT116 sim]."
      order: "OW-1..OW-5 first (stone axe), then the blacksmith chest, beds, golem from a pillar exactly 3 high built before the first hit (golems cannot hit 2.75+ above), then 7-10 hay [MET][Iron Golem wiki]. Mine the remaining iron."
      skills: "loot structure=village ; golem   (overworld.loot_village, overworld.golem_pillar/kill_golem)"
    - id: S2_shipwreck_and_treasure
      when: "Coast or ocean spawn with a visible mast or hull."
      gives: "Treasure chest 7+ iron 61%; with the buried treasure, 97% [LOOT116 sim]. Treasure: always 4-8 cooked fish."
      order: "Logs, then doors, boat and table. Boat to the wreck, loot the upper stern chest, take the map. Buried treasure is at chunk-relative 9,9 (F3 Chunk line) [Buried Treasure wiki][MET]."
      skills: "loot structure=shipwreck ; loot structure=buried_treasure"
      risk: "Drowning and drowned (trident 5 per hit on Easy). By day only."
    - id: S3_ruined_portal
      when: "Obsidian or netherrack ruins in view."
      gives: "Chest: lighter 73%, gold armour piece 61%, golden apple 21%, obsidian 46% [LOOT116 sim]. Variants 2, 7, 8, 10 and the giants carry 19-33 lava sources (cast the missing cells) [Ruined Portal wiki]."
      order: "Look at the chest, count the missing frame cells, and check for crying obsidian in the outline (it cannot be part of the frame)."
      skills: "loot structure=ruined_portal (overworld.ruined_portal_look)"
    - id: S4_desert_temple
      when: "Within about 200 blocks only."
      gives: "Golden apples (69% at least one), gold, string, TNT; rarely enough iron [RN-OW §3]."
      safety: "Dig down beside the centre column and break the pressure plate first [Tutorial:Looting temples]."
      skills: "No dedicated skill. Skip unless a skill is added."
    - decision_rule: "Look once from high ground (spawn_survey). If a structure is inside the 2-minute travel box, take it; otherwise go structureless immediately (ow.structure_box). Mapless or pie-chart treasure is expert-only; skip it [RN-OW §7]."

  agent_time_ladder_igt_recommended:   # [SYNTH] built to fit existing deadlines (ow.iron_deadline 8 min, ow.kit_deadline 12, portal.surface_lava 3, segment 1800 s)
    - {rung: OW-1 logs4, by: "1:30"}
    - {rung: OW-3 wooden_pickaxe, by: "2:30"}
    - {rung: OW-4 first_stone3, by: "3:30", note: "Biggest loss in the best run (about 9 min wall)"}
    - {rung: OW-5 stone_pickaxe+axe, by: "4:30"}
    - {rung: OW-6 cobble20+coal, by: "6:00"}
    - {rung: OW-8 iron_ore8, by: "8:00", deadline: ow.iron_deadline}
    - {rung: OW-9..12 ingots+bucket+flint_and_steel, by: "10:30"}
    - {rung: OW-13..15 pick+shield+boat, by: "12:00", deadline: ow.kit_deadline}
    - {rung: PT-1 lava_found, by: "15:00"}
    - {rung: PT-4 lit, by: "18:00"}
    - {rung: PT-6 entered, by: "20:00"}
    human_reference: "MCSR Ranked winners, overworld to Nether entry on filtered seeds: 1:46 (2100+ Elo) to 4:02 (<600) median [RN-RSG]. Planning figure for a structureless unfiltered start: 6-12 min to kit [RN-OW §2]."
    agent_reference: "Vals Opus 5: cobblestone at minute 50, stone pickaxe at 97, never found iron [VALS]. Best run: ow.logs at 52 s wall, no stone pickaxe by 37 min wall."

  next_step_rules_from_inventory:   # [SYNTH] first matching row wins; feeds a 'NEXT' packet line; behind commander.progression_context
    - {if: "logs+planks/4 < 3 and no wooden_pickaxe", next: "OW-1: gather 4 logs of ANY kind from the nearest trunk", dsl: "gather item=#logs count=4"}
    - {if: "no crafting_table placed within 8 blocks and none held, and wooden_pickaxe missing", next: "OW-2", dsl: "craft items=crafting_table:1,stick:8"}
    - {if: "no pickaxe", next: "OW-3", dsl: "craft items=wooden_pickaxe:1"}
    - {if: "cobblestone < 3 and no stone_pickaxe", next: "OW-4: staircase down HERE; stone is 2-5 blocks under the grass; dirt first is normal", dsl: "gather item=cobblestone count=3"}
    - {if: "no stone_pickaxe or no stone_axe", next: "OW-5 at a table on open, lit ground", dsl: "craft items=stone_pickaxe:1,stone_axe:1,stone_shovel:1"}
    - {if: "cobblestone < 20 or no fuel", next: "OW-6: continue the same staircase, mine coal seen", dsl: "mine_down target_y_min=50 target_y_max=58 mine_ores=true"}
    - {if: "iron_ore + iron_ingot < 8 (7 if no shield)", next: "OW-8: below Y 60, strip-mine; ore only at Y <= 63", dsl: "mine_down target_y_min=40 target_y_max=50 mine_ores=true"}
    - {if: "no furnace and iron_ore > 0", next: "OW-7", dsl: "craft items=furnace:1"}
    - {if: "iron_ore > 0", next: "OW-9 (start smelting, then do OW-11/OW-W/logs while it runs)", dsl: "smelt item=iron_ingot n=<ore>"}
    - {if: "no bucket", next: "OW-10"}
    - {if: "no flint and no flint_and_steel", next: "OW-11: nearest gravel (river bed, beach, staircase wall)"}
    - {if: "no flint_and_steel", next: "OW-12"}
    - {if: "no iron_pickaxe and ingots >= 3", next: "OW-13"}
    - {if: "no shield and ingots >= 1", next: "OW-14"}
    - {if: "no boat", next: "OW-15"}
    - {if: "bucket not water_bucket", next: "OW-W"}
    - {if: "else", next: "PT-1 lava"}
    always_overrides: ["NT at dusk", "survival reflexes", "eat when hunger <= 17 and health not full (phase card)"]

  packet_recommendations_for_parent:   # what the run lacked, mapped to the shared packet (rsg/commander/packet.py) — behind commander.progression_context
    - "NEXT line: rung id, one-line instruction and DSL hint, from next_step_rules (or GoalGraph.plan_for_exit_gate's first unsatisfied PlanStep)."
    - "Rung tactic card: only the current rung's 3-6 steps, biome exceptions and fallbacks (from this file, to be stored as data/cards/overworld_ladder.yaml with facts referenced by id). Do not send the whole phase card each call."
    - "Milestone clock: rung, IGT target, elapsed time, and over/under (supervisor milestones already exist for ow.*)."
    - "Stations and resources memory: crafting_table, furnace, water, gravel, lava, cave mouth with XYZ, written by skills (OverworldMemory/station_memory at kit.py:104-118 already track placed stations; surface them as landmarks)."
    - "Skill reliability: per skill or op, recent counts of ok and failed by reason (for example 'gather #logs: no_source x1 -> use oak_log', 'craft@table: screen_unreadable x9'), plus a rule to switch method after 2 identical failures."

  sources:
    REP-SAFE: "reports/Minecraft safe completion strategies.md (Overworld and Portal sections)"
    RN-OW: "research_notes/Minecraft safe completion strategies/overworld_and_nether_entry.md (§1-8)"
    RN-RSG: "research_notes/Minecraft RSG AI agent design/rsg_speedrun_structure_and_requirements.md (MCSR Ranked segment medians, PaceMan)"
    VALS: "research_notes/Minecraft RSG AI agent design/vals_ai_astra_minecraft_run.md -> https://www.vals.ai/benchmarks/cua_bench"
    RUN: "/private/tmp/claude-501/.../scratchpad/live/night/attempts/FULL_to_nether/20261007-063525-direct/decisions.md"
    CODE: "rsg-agent/rsg/commander/dsl.py:454-515 (OPS), rsg/commander/compile.py:645 (_group_gather_item), rsg/skills/overworld/kit.py:323-430,581 (gather_item, dig_for_stone), data/facts/acquisition.yaml:12, rsg/core/data/phases.yaml:23-41, data/cards/overworld_kit.yaml, data/cards/portal.yaml, rsg/knowledge/goal_graph.py:405"
    MET: "https://github.com/Metacor/Minecraft-Speedrun-Guide"
    WSPD: "https://minecraft.wiki/w/Tutorial:Speedrun"
    WBG: "https://minecraft.wiki/w/Tutorial:Beginner%27s_guide"
    WMIN: "https://minecraft.wiki/w/Tutorial:Mining"
    WB-D1: "https://en.wikibooks.org/wiki/How_to_Survive_in_Minecraft/Day_1"
    WB-STRL: "https://en.wikibooks.org/wiki/Minecraft_Speedrunning/Structureless"
    WB-VIL: "https://en.wikibooks.org/wiki/Minecraft_Speedrunning/Villages"
    IRON20: "https://minecraft.wiki/w/Iron_Ore?oldid=1768048"
    ORE116: "https://minecraft.wiki/w/Ore/Pre-1.17_distribution"
    LAVA20: "https://minecraft.wiki/w/Lava?oldid=1770765"
    LAVA: "https://minecraft.wiki/w/Lava"
    CANYON20: "https://minecraft.wiki/w/Canyon?oldid=1771653"
    LAVALAKE: "https://minecraft.wiki/w/Lava_Lake"
    GRAVEL: "https://minecraft.wiki/w/Gravel"
    BREAK: "https://minecraft.wiki/w/Breaking"
    SMELT: "https://minecraft.wiki/w/Smelting"
    FURN: "https://minecraft.wiki/w/Furnace"
    FOOD: "https://minecraft.wiki/w/Food"
    HAY: "https://minecraft.wiki/w/Hay_Bale"
    FLUID: "https://minecraft.wiki/w/Fluid#Mixing"
    NPORTAL: "https://minecraft.wiki/w/Nether_Portal"
    TNP-astro: "https://speedrun.astroworldmc.com/tutorials/portal-construction (low authority)"
    RECIPES116: "https://github.com/InventivetalentDev/minecraft-assets/tree/1.16.1/data/minecraft/recipes"
    RADV: "https://github.com/InventivetalentDev/minecraft-assets/tree/1.16.1/data/minecraft/advancements/recipes"
    LOOT116: "https://github.com/InventivetalentDev/minecraft-assets/tree/1.16.1/data/minecraft/loot_tables/chests (simulations in RN-OW §3)"
    DAY: "https://minecraft.wiki/w/Daylight_cycle"
    BED: "https://minecraft.wiki/w/Bed"
    DIFF: "https://minecraft.wiki/w/Difficulty"
    DEBUG: "https://minecraft.wiki/w/Debug_screen"
    BOAT: "https://minecraft.wiki/w/Boat"
  unverified_or_gaps:
    - "Dirt depth of about 3-4 (2-5 range) comes from the 1.16 surface-builder formula, not a citable page. The best run's 3-5 blocks is consistent with it. Verify with 5 spawns in a practice world."
    - "Whether overworld.gather handles chance drops (flint from gravel) live is untested."
    - "Planks as fuel at 1.5 items each is not re-verified [RN-OW §2]."
    - "The portal cast order is untested (validation fact V01)."
    - "I could not fetch MCSR wiki or speedrun.com forum pages (403, per the earlier notes and this session). The StrategyWiki first-night page also returned 403."

---

LATER LADDER RESEARCH (B): Nether arrival to dragon kill, Minecraft Java 1.16.1, pause tier, Easy. This is research only. No repo files were edited and no game input was sent.

=== SOURCE KEY ===
- [NBF§n]: research_notes/Minecraft safe completion strategies/nether_bastion_fortress_pearls.md, section n
- [SDF§n]: research_notes/Minecraft safe completion strategies/stronghold_and_dragon_fight.md, section n
- [RPT:<heading>]: reports/Minecraft safe completion strategies.md
- [RSR]: research_notes/Minecraft RSG AI agent design/rsg_speedrun_structure_and_requirements.md (PaceMan and MCSR Ranked API splits)
- REPO: paths under rsg-agent/. The skill names, DSL ops and fact ids below were checked against rsg/skills/{nether,endgame,survival}/__init__.py, rsg/commander/dsl.py (OPS, lines 454-514), data/cards/*.yaml and rsg/core/data/phases.yaml.
- Primary URLs are given inline where a number is load-bearing. No new web sources were needed. The repo's two research notes already cover every topic in the brief. The remaining gaps are untested mechanics, not missing sources; they are listed in Part 4.

==================================================================
PART 0. LADDER AT A GLANCE (time targets)
==================================================================
Agent budgets come from rsg/core/data/phases.yaml (`budget_minutes`). Cumulative in-game time assumes Nether entry at 10-20 min (Overworld 8-14 plus portal 2-6).

| # | Milestone (phases.yaml milestone id) | Phase budget | Cumulative in-game time | Human reference: Ranked winners <600 Elo / 900-1199 [RSR] |
|---|---|---|---|---|
| 1 | nether.portal_walled, nether.gold_boots_on | part of 3-6 | 12-22 | |
| 2 | nether.bastion_bearing / nether.fortress_bearing | 3-6 total | 13-26 | Nether entry to bastion: 1:07 / 0:33 |
| 3 | pearls.bastion_type_known, pearls.booth_built | | | |
| 4 | pearls.pearls_14 (+ pearls.fire_resistance) | barter 6-12, endermen 10-20 | 19-46 | bastion to fortress, including barter: 6:39 / 3:53 |
| 5 | fortress.objectives_banked, fortress.bunker_built | travel 3-6 | | |
| 6 | fortress.rods_7 | blazes 5-10 | 27-62 | fortress to leaving the Nether: 2:54 / 2:11 |
| 7 | exit.overworld_return, exit.eyes_crafted | return 3-6 | | |
| 8 | exit.throw_1/2, exit.estimate, exit.eye_sank | overland 6-10 | 36-78 | Overworld to stronghold: 4:57 / 2:32 |
| 9 | stronghold.entered, stronghold.portal_room | 3-6 | | |
| 10 | stronghold.frames_filled_but_one, stronghold.respawn_set, stronghold.chest_placed | | 39-84 | stronghold to End: 2:10 / 0:59 |
| 11 | end.arrived, end.inside_ring | 1-2 | 40-86 | |
| 12 | dragon.crystals_cleared, dragon.first_perch, dragon.killed | 5-10 | | End to dragon death: 2:57 / 1:38 |
| 13 | dragon.exit_portal_entered | +10-20 s | 45-96 | dragon death to credits about 10 s in every band |

Whole run: 45-90 min, median near an hour [RPT:The playbook]. No phase has been timed on an agent yet. These are planning numbers, and measured segment times should replace them [NBF§9 Gaps].

==================================================================
PART 1. MILESTONE CARDS
==================================================================
Every card uses the same fields: PRE (preconditions), STEPS (in order), IMPL (skills and DSL ops), TIME, FAIL (failure modes), FALLBACK, CUES (perception), CITE.

--- B0. Route choice on arrival: bastion first or fortress first ---
PRE: In the Nether, portal walled, gold boots on.
STEPS:
1. Read the entity counter and the pie chart (see B2).
2. If a bastion is within about 300-400 blocks, go there first. Bartering gives fire resistance (about 21 ingots mean, 90% within 48), and that potion makes the blaze fight low-risk.
3. If the fortress is nearer and no bastion is in range, do the fortress first using a shield bunker with no potion. Then decide between a bastion and a warped forest for pearls.
4. If Stables is the only bastion, skip it.
Reliability arithmetic:
- A bastion within 400 blocks: 84%.
- A Bridge within 400 blocks: about 1 seed in 4-5.
- No fortress in the four inner regions: 13% of seeds. That is a time risk, not a death risk.
IMPL: There is no single skill. The supervisor route and the card entry decide (fortress card entry: "pearls held or the pearl route chosen for later"). Calculators: rsg/calculators/structures.py (nether_structures_monte_carlo, nether_quadrant_search_order).
CITE: [NBF§9 Inferences], [NBF§2 Inferences], [NBF§6 Inferences], [RPT:Pearls].

--- B1. Arrival and gold armour first ---
PRE: Through the home portal. Respawn bed clicked beside the Overworld portal and spare-kit chest placed (portal.set_base).
STEPS:
1. Stand in the portal until the terrain loads.
2. Wall the portal in cobblestone, leaving one doorway. Ghast blasts break netherrack but not cobblestone.
3. Get gold armour before any piglin is in view. The cheapest option is boots (4 ingots = 36 nuggets, about 9 nether gold ore). Mine ore only when at least 16 blocks from every piglin, because mining it angers piglins within 16 blocks even when you wear gold.
4. Craft and wear the boots.
5. If a Bridge chalice is reached first, use the first gold block instead: 9 ingots, enough for boots or a helmet.
Hard rules:
- Piglins are neutral only while one gold piece is worn.
- There are no piglin brutes in 1.16.1.
- Never swing a sword near zombified piglins (sweep hits count). Use the axe.
IMPL: nether.arrival, nether.gold_boots. DSL: nether_arrival, gold_boots (expects milestone(nether.gold_boots_on)). Gate: gate.piglin.gold_before_view.
TIME: arrival 30-60 s; boots 1-3 min (ore must be found).
FAIL: lava beside the portal; a ghast fireball putting the portal out (keep flint and steel); mining gold ore near piglins.
FALLBACK: no ore in sight → tunnel or travel per B2 and mine ore seen on the way. Gold from Overworld chests counts.
CUES: F3 biome line; nether gold ore texture; piglins in the detector; subtitles "Ghast cries" (audible about 80 blocks) and "Piglin snorts"; the HUD armour slot.
CITE: [NBF§1], [NBF§3 Piglin behavior rules], https://minecraft.wiki/w/Piglin, https://minecraft.wiki/w/Piglin_Brute.

--- B2. Locating structures: bastion by entity counter, fortress by pie chart ---
PRE: B1 done. Standing still in a safe pocket.
STEPS:
1. Bastion check. Read "E: a/b" and the M and C counts. If b - (M + C) >= about 25, a bastion is loaded; 10-25 means partial or false, so re-test after 3-4 chunks. To get the bearing, set FOV 30, sweep yaw in 10-15 degree steps, and take the yaw with the highest a.
2. Fortress check. Open Shift+F3 and drill to blockEntities. Raise render distance until a mob-spawner entry appears, then use the Metacor drop-by-4, raise-by-3 procedure with F3+G chunk borders to find the bearing. A Treasure bastion's magma-cube spawner is a false positive.
3. Search order: the +x+z region first (its structure is 0-368 blocks out on each axis, against 64-432 in negative quadrants), then the other inner quadrants. Since 1.16, structure placement favours no direction.
4. Travel at one Y above the lava sea (about 31) in a 2-wide tunnel with a trench on one side. Cross open space on cobblestone bridges with side walls, sneaking. Avoid basalt deltas. Record any warped forest coordinates (needed for B7).
TIME: 3-6 min.
Distances from Nether 0,0 (Monte Carlo, [NBF§2]):

| Target | Median | 90th percentile |
|---|---|---|
| Nearest bastion | 275 | 445 |
| Nearest fortress | 305 | 535 |
| Bastion to its nearest fortress | 380 | 555 |
| Best path origin → bastion → fortress | 635 | 830 |

IMPL: nether.structure_search, nether.travel, nether.search_step_out. DSL: find_structure want=bastion|fortress (expects landmark_recorded), use_skill nether.search_step_out. Calculator: rsg/calculators/pie_ray.py. Deadline: nether.quadrants_exhausted → nether.step_out_432.
FAIL: OCR misreads of E, M or C; dense biomes inflating counts; lava from a 1x2 tunnel face; ghast knockback on an open bridge.
FALLBACK: all four inner quadrants empty → one 432-block region outward along one axis, re-checking every 8-10 chunks.
CUES: F3 "E: a/b", M and C; pie legend text; visuals (blackstone means bastion, dark-red brick bridges on arches mean fortress, teal fog and nylium mean warped forest); lava drip particles on the tunnel face.
CITE: [NBF§2], https://github.com/Metacor/Minecraft-Speedrun-Guide, https://github.com/Cubitect/cubiomes/blob/master/finders.c.

--- B3. Identifying the bastion type ---
PRE: Bastion bearing known; at least 20 blocks from the structure; gold worn.
STEPS: classify from outside, never from inside.
- Stables: 3 ramparts.
- Bridge: 2 separated ramparts joined by a long double-deck bridge through a "piglin face" mouth, ending in a quartz-and-gold chalice on a tall pillar; a short stub on the other side.
- Housing or Treasure: 2 adjacent ramparts. Housing has a courtyard with nether wart. Treasure has a big rampart on buttresses with a bridge to a separate lava-floored room.
- Tie-break on a triple-chest rampart top: 2 blocks between the double and single chest means Stables; 3 blocks means Housing or Bridge. A polished-brick lower section means Stables.
IMPL: nether.bastion_classify. DSL: classify_bastion. Deadline pearls.stables → pearls.leave_bastion.
TIME: 30-120 s.
FAIL: misreading a partly loaded bastion; walking into a Stables.
FALLBACK: type unknown (nether.bastion_type_unknown) → treat it as Housing/Treasure (reachable gold only) and never descend.
CUES: rampart count and spacing; gold-block glints; hoglins near the lower stables (they mean Stables or a Bridge entrance).
CITE: [NBF§3 Identification], https://mcsr.miraheze.org/wiki/Bastion_routing.

--- B4. Bridge chalice: the only single source that gets pearls above 95% ---
PRE: Classified Bridge; iron pickaxe (gold blocks need iron tier); 30+ solid blocks; gold worn or craftable.
STEPS:
1. Approach along the outside to the chalice end, not through the mouth.
2. Pillar or bridge onto the chalice from below or the side, not along the broken deck.
3. Stand on a 3-high pillar or on the chalice top.
4. Mine all 16 gold blocks (about 1.05 s each). The chalice piece has no gold-decay rule, so all 16 are always there.
5. Craft a table, turn 1 block into ingots, and make boots or a helmet if not yet worn.
6. Retreat 20+ blocks before anything else if a piglin was within 16 blocks.
Yield: 144 ingots, which gives about 98% for 12 pearls and 97% for 14.
IMPL: nether.bridge_chalice (refuses an unclassified bastion). DSL: bastion_gold route=bridge (expects has_item(gold_ingot,1)). Calculator: rsg/calculators/barter.py (barter_success_probability with gold_blocks=16).
TIME: 1.5-3 min including the climb.
FAIL: falling off the bridge (no water clutch in the Nether, so sneak); hoglins from the entrance (a 4-block pillar is out of their reach; 3 is not); ghasts if the bastion sits in nether wastes or soul sand valley.
FALLBACK: leave with whatever gold is held, then top up with B7.
CUES: chalice silhouette (white quartz with gold); block under the crosshair; piglin distance (the 16-block rule); the gold count in the inventory.
CITE: [NBF§3 Inferences "Bridge chalice"], [NBF§4 OWN CALC], https://minecraft.wiki/w/Tutorial:Looting_a_bastion_remnant.

--- B5. Housing, Treasure and Stables ---
- Housing: 9-12 dependable gold blocks inside the rampart walls. Treasure ramparts: about 12 on average, each spot present about 70% of the time, 2 on the entrance bridge, plus 1 staircase block that is always there.
- Take only gold reachable without dropping among piglins. Never enter the Treasure lava room. Never use the memorised pit routes (Risk medium-high, Execution high), and never use routes that need Hard difficulty.
- Odds from that gold: 9-12 blocks gives roughly 84-93% for 12 pearls. A Stables single-triple (4 blocks) gives about 40%, so leave Stables.
- Loot chests without aggro: dig 2 down beside the chest and cover your head first. Piglins react to an opened chest only with line of sight, but breaking a chest or a gold block angers all within 16 blocks with no sight needed.
IMPL: nether.reachable_gold. DSL: bastion_gold route=reachable. Reason codes: nether.no_reachable_gold, nether.gold_exhausted.
CITE: [NBF§3 Written routes, Which type is safest, Inferences ranking], [NBF§4 OWN CALC].

--- B6. Barter booth (pearls, fire resistance, string, obsidian) ---
PRE: Gold worn; 20+ building blocks (cobblestone, not netherrack); gold in inventory, mined at least 17 blocks from piglins or after a 30 s aggro cool-off; 3+ adult piglins visible within about 10 blocks; no hoglin path.
STEPS:
1. Build a 1x1 roofed cell, 2 high inside, on solid floor with no ledges or lava within the item scatter zone, and one head-height window facing the piglins.
2. Convert blocks to ingots in the 2x2 grid.
3. Drop small batches through the window so several piglins each take one. A barter takes 6 s per ingot per piglin, so with k piglins n ingots take about 6.05*n/k s (100 ingots: 2 min with 5 piglins, 10 min with 1).
4. When trading stops, step out (gold still worn) and collect. Never open a chest or break gold while outside.
5. Count after every batch. Stop when the gate is met, or switch when the budget ends.
Targets:
- Exit gate: 14 pearls, 16 if eyes will be followed.
- Keep 3+ string for a bow, about 12 string per bed (4 string = 1 wool, 3 wool per bed), and at least 1 fire resistance.
- Median ingots: 52 for 14 pearls; 90th percentile 107. 100 ingots average about 75 string and about 19 crying obsidian.
- 10 obsidian from barters alone is a median of 102 ingots, so do not plan a second portal on barters.
IMPL: nether.booth_barter. DSL: barter target_pearls=N (see GAP G1: default 12). Calculators: barter_ingots_for_target, barter_time, pearls_combined_probability in rsg/calculators/barter.py. Milestones: pearls.booth_built, pearls.pearls_12/14/16, pearls.fire_resistance. Deadline pearls.barter_budget: route_minutes threshold 12 (bounds 10-16), then pearls.warped_forest.
TIME: setup 2-4 min plus trading. Phase budget 6-12 min.
FAIL: baby piglins eat ingots (20%; over-supply gold); items thrown into lava or over edges; a zombified piglin scattering the group; an accidental left-click (heavy aggro: that piglin never barters again); ghasts in open-air bastions.
FALLBACK: piglins hostile → seal the window and wait 30+ s. Fewer than 3 piglins → move to another rampart. Gold gone short of the target → B7 (deadline pearls.gold_gone).
CUES: piglin "admiring" pose, subtitle "Piglin admires item"; item entities on the floor; hotbar counts; the potion icon after drinking.
UNTESTED: whether thrown items pass a 1-block window; booth throughput; losses to babies (validation list, [RPT:Twenty-one facts] "Booth bartering").
CITE: [NBF§4], https://minecraft.wiki/w/Bartering/Outdated_loot_tables, https://minecraft.wiki/w/Bartering.

--- B7. Pearl fallback: warped forest endermen cell ---
PRE: Warped forest located (F3 biome line, teal fog). Axe, 20 netherrack or cobblestone, food. Fortress-first plans may come here after the rods.
STEPS:
1. On open nylium, build a cell with a solid roof exactly 2 above the floor (1x1 or 1x2 inside) with 1-2 open sides, or dig a 2-high alcove into netherrack. Never build it from nylium or dirt: endermen can pick those up, but not netherrack or cobblestone.
2. From inside, look at enderman heads (the 1/4 s look within 64 blocks provokes them).
3. Keep the crosshair at leg height and use full-cooldown axe swings at the opening. Endermen are 2.9 tall and cannot enter a space under 3 high.
4. Collect pearls only when no angry enderman is at the opening.
Kills needed (50% drop chance): 14 pearls takes 28 kills expected, 36 for 93%, 40 for 98%. Each pearl trade from bartering (mean 6) removes about 12 kills.
IMPL: nether.enderman_cell_hunt (gate exception for provoking); overworld.enderman_cell_hunt as the Overworld fallback. DSL: pearls_endermen target_pearls=N. Calculator: rsg/calculators/kills.py (kills_for_drops, kills_for_confidence). Deadline pearls.endermen_budget: threshold 20 min (bounds 15-30), then pearls.overworld_endermen.
TIME: 10-20 min budget. The wiki's 3-6 min is for skilled humans; no spawn-rate data exists.
FAIL: stepping out while one is angry (7 per hit on Normal, 4.5 on Easy; 40 HP); a forest edge on a lava sea; few spawns because shroomlights keep light above 7.
FALLBACK: walk to a darker part of the forest; lower render distance; or barter. In the Overworld: night, roofed cell.
CUES: enderman open-mouth or shaking state; pearl item entities; F3 biome line.
CITE: [NBF§5], https://minecraft.wiki/w/Enderman, https://minecraft.wiki/w/Tutorial:Hardcore_mode.

--- B8. Banking, then finding the fortress spawner ---
PRE: Fortress bearing known. Pearls held or the pearl route deferred.
STEPS:
1. Bank first: pearls and spare potions go into a chest inside a cobblestone shell at the Nether-side portal. Carry one fire resistance.
2. Travel per B2.
3. Find the spawner. Spawners sit only on the open bridge part. The bad (inside) section has a nether-brick roof; the good (outside) section is unroofed or has a netherrack or soul sand roof. Inside: stairs with nether wart at the bottom mean go down; stairs without wart mean go up; from a balcony room, go the opposite way. The lava-well room links the two sections, and spawners tend to be near the crossing beside it. The pie chart points at spawner block entities directly.
4. Approach under 2-high cover so no blaze holds line of sight for 3 continuous seconds. Make every doorway 2 high: wither skeletons are 2.4 tall and cannot pass.
IMPL: nether.bank_at_portal (or survival.bank_objectives), nether.fortress_approach. DSL: bank, then blaze_rods (compiles to fortress_approach plus spawner_bunker).
TIME: travel 3-6 min.
FAIL: wandering the corridor section (wither skeletons, packs of 5); knockback off a bridge; hitting a zombified piglin.
CUES: roof material overhead; wart at stair bottoms; the lava-well room; subtitles "Blaze breathes" and "Blaze shoots"; the spawner cage with a spinning blaze.
GAP: the fortress interior navigation rules are not in data/cards/fortress.yaml or rsg/skills/nether/fortress.py. A grep for corridor, wart or roof-section logic finds only bunker-site selection. See G4.
CITE: [NBF§6 Layout], https://mcsr.miraheze.org/wiki/Nether_fortress, https://github.com/Metacor/Minecraft-Speedrun-Guide, [NBF§8 Inferences banking].

--- B9. Blaze bunker, fire resistance and rods ---
PRE: Spawner located; 30+ blocks (cobblestone or nether brick); axe; food; fire resistance (3:00) or a shield.
STEPS:
1. Build a cell 1 wide and 2 high whose only opening faces the spawner at 1-2 blocks. Add a lid 2 above the spawner if blocks allow; it stops blazes rising and keeps rods on the floor.
2. Drink fire resistance when the first blazes appear.
3. Attack any blaze in reach, charging (burning) ones first, with full-cooldown axe swings. About 3 kill one; Metacor's figure is 2 crit hits.
4. Without the potion: shield raised toward the spawner. If 2+ blazes are charging, step behind the wall for 1 s; a volley pauses when line of sight breaks.
5. Count rods after every kill. Stop at 7 (8 if following eyes, or if blazes are still spawning).
6. Leave by the covered route and seal it.
Mechanics:
- The spawner is active only within 16 blocks. Each cycle tries 4 spawns, then waits 10-40 s; it skips the cycle if 6 or more blazes are near.
- A blaze charges 3 s, fires 3 shots, then rests 5 s. That rest is the window to advance or place blocks.
- Blaze melee (4 on Easy) is not fire damage, so the potion does not stop it. Keep blazes out of the doorway.
Rods (50% drop chance): 7 rods take 14 kills expected, 20 for 94%, 22 for 97%. Spawner time is at least 2-3 min, realistically 4-8.
IMPL: nether.spawner_bunker (with drink_fire_resistance at rsg/skills/nether/fortress.py:161). DSL: blaze_rods target_rods=7. Deadlines: fortress.two_blazes_charging → survival.break_line_of_sight; fortress.low_health (<10 HP) → survival.seal_and_eat.
TIME: 5-10 min.
FAIL: blaze melee in the doorway; potion running out mid-fight; wither skeletons along the bridge; rods burning or falling off the platform.
FALLBACK: seal the cell, eat, resume. Or light up the spawner faces to stop spawns and re-plan.
CUES: blaze burning (charging) state; fire overlay; the potion timer; the rod count; subtitles.
CONFLICT: blaze fireball damage is 3.5 or 5 depending on the page; V03/V04 are pending ([RPT:Twenty-one facts]).
CITE: [NBF§6], https://minecraft.wiki/w/Blaze, https://minecraft.wiki/w/Monster_Spawner.

--- B10. Return and exit ---
PRE: 7 rods and 14 pearls held or banked.
STEPS:
1. Retrieve the bank (survival.bank_or_retrieve).
2. Walk the logged path back to the home portal.
3. Exit, and wait in the portal until terrain loads.
Default is the home portal. Second-portal options:
- Educated second portal: only when 10 obsidian and a lighter came free. Throw one eye at the home portal, go back, travel along that bearing in the Nether, and build the portal at Y 48 or higher (Overworld Y 35-45 when aimed at the stronghold). It cuts the remaining walk to a median of about 320 blocks.
- Never build a blind portal with no bearing. It saves a median of about 600 Overworld blocks (under 2 min of sprinting) but costs about 220 blocks of unexplored Nether and risks a cave or underwater exit.
- 1.16.1 quirk: an Overworld portal links to any Nether portal within 128 Nether blocks of its scaled position (the radius dropped to 16 only in 1.16.2).
IMPL: nether.exit_home_portal. DSL: exit_nether (expects dimension(overworld)). Calculator: rsg/calculators/strongholds.py (stronghold_distance_monte_carlo).
TIME: 3-6 min.
FAIL: getting lost (log coordinates; leave a cobblestone trail); a ghast having put the portal out (relight with flint and steel).
CITE: [NBF§7], [SDF§2], https://minecraft.wiki/w/Nether_Portal.

--- B11. Overworld chores before throwing: eyes, water, bow, beds ---
These form an ordered list, and none of them has an exit gate today (see G2).
1. Fill the bucket with water at the first water source. It is needed for the dig-down, caged crystals, End endermen and falls.
2. Craft eyes: 1 rod makes 2 powder; 1 pearl plus 1 powder makes 1 eye. Target 14, or 16 when following eyes.
   - Eyes needed for the portal: 12 minus Binomial(12, 0.1). 28% of portals need all 12.
   - With 14 eyes, enough remain after 4 throws 99.2% of the time; after 6 throws 96.5%. 16 eyes cover 8 throws at 99.7%.
3. Bow plus 32 arrows, or 32 snowballs.
   - Bow: 3 sticks and 3 string.
   - Arrows: 1 flint, 1 stick and 1 feather make 4, so 8 of each for 32. Flint comes from gravel (10% per block; barter gravel 8-16 per trade). Feathers come only from Overworld chickens (0-2 each).
   - Snowballs: a snowy biome, shovel on snow.
   - This is "the least specified dependency of this playbook" [RPT:Pearls].
4. Beds: at least 1 for the stronghold respawn, plus 2-4 more if perch_bed is planned. One obsidian is needed as the blast shield.
IMPL: endgame.craft_eyes (DSL craft_eyes target=14; see G1, default 12); overworld.craft_kit and knowledge_plan for bow, arrows and beds; DSL bucket action=fill fluid=water. Facts: recipe.ender_eye, recipe.blaze_powder, recipe.bow, recipe.arrow, recipe.white_wool_from_string, recipe.white_bed, eyes.budget. Calculator: rsg/calculators/eyes.py (eyes_budget, budget_probability).
TIME: 1-3 min if materials are held. Feathers or snow are an unbudgeted detour.
CITE: [SDF§1], [SDF§5], [RPT:Exit and stronghold], data/cards/exit_locate.yaml step 3.

--- B12. Triangulation ---
PRE: 14+ eyes; standing still in the open.
STEPS:
1. Throw. Align the crosshair on the hovering eye at FOV 30 with minimum sensitivity, using move-pause(F3+Esc)-check. Record x, z and yaw from F3.
2. Walk about 300 blocks across the bearing and throw again.
3. Solve the two rays in code, then snap to a chunk point (16i+8, 16j+8). In 1.16.1 the eye targets the 8,8 point of the starter chunk; 1.19 changed this to 0,0.
4. Throw a third time within about 150 blocks of the estimate.
5. Dig only after an eye sinks (it sinks within 12 blocks of 8,8). Total 3-5 throws.
Precision:
- Range error is about D²·√2·σ/b.
  - Speedrun baseline: at σ = 0.3° with b = 17.5 the fix is useless (about 420 blocks at D = 1000).
  - Long baseline: b = 300 gives about 25 blocks at D = 1000.
- On-screen F3 yaw is quantised to about ±0.05°.
- Calibrate the agent's real σ; it is likely 0.1-0.5°, not the 0.03° that human bot users set.
IMPL: endgame.throw_and_align, endgame.triangulate (Bayesian plus two-ray, suggests the next throw), endgame.follow_eye as fallback. DSL: triangulate (expects landmark_recorded(stronghold_estimate)). Calculators: rsg/calculators/triangulation.py (two_ray, triangulate_stronghold, suggest_next_throw, range_error), yaw_ledger.py, f3c.py.
TIME: about 4 s per throw plus baseline walks. Overland 6-10 min (median remaining walk from a home portal about 1,670 blocks, 90th percentile 2,090).
FAIL: moving while throwing (desync); an eye shattering (20%); measuring far apart so the eye flips to a different stronghold; σ set too low (overconfident solver).
FALLBACK: follow the eye, one throw per 200-300 blocks (5-9 throws, so craft 16).
CUES: purple eye particles; eye rising or sinking; the F3 Facing and Block lines.
CITE: [SDF§1-3], https://github.com/Ninjabrain1/Ninjabrain-Bot/blob/main/triangulation.pdf, https://minecraft.wiki/w/Eye_of_Ender.

--- B13. Digging to the stronghold ---
PRE: A sinking eye confirmed the chunk; water bucket on the hotbar.
STEPS:
1. Go to chunk-relative 3,3 (F3 Chunk line). This is 1 block off the staircase centre at 4,4, so you avoid dropping into the stairwell.
2. Dig a two-column staircase, never straight down. Stop at any opening into air and look before stepping. Pour water on lava.
3. Continue to bedrock if needed: strongholds can sit at any depth.
IMPL: endgame.dig_to_stronghold (moves the water bucket to the hotbar; dig.py:112). DSL: dig_to_stronghold x=.. z=.. Deadline exit.bedrock_no_bricks → endgame.remeasure_stronghold.
TIME: 1-2 min.
FAIL: a cave or ravine drop (falls over 24 blocks kill even with a block placed); lava.
CUES: stone bricks, mossy or cracked bricks; F3 Y; dripping water particles (ocean stronghold).
CITE: [SDF§4 Digging in], https://minecraft.wiki/w/Tutorial:Breaking_a_fall.

--- B14. Stronghold navigation ---
PRE: Inside, at the starter staircase or five-way crossing.
STEPS:
1. Search depth-first from the five-way, depth limit 10. The portal room is never within 5 rooms, is the 6th room 38.7% of the time, and is within 10 rooms more than 90% of the time.
2. Order exits: five-way > large room > stairs or prison > corridor > chest corridor or small turn. Turn back at libraries.
3. Mark every explored exit with a placed block.
4. Orientation rules:
   - A door flush with the wall leads away from the start; a recessed one leads toward it.
   - Staircases only lead downward from the start.
   - A five-way is entered from the side opposite its arch.
5. Hidden rooms: only at a five-way entered facing north or west (-x or -z). A flush wall hides a room exactly when there is an indentation on the same side.
6. Silverfish or lava subtitles mean the portal room is near. The pie-chart spawner signal is only a tie-breaker (dungeon and mineshaft spawners give false positives).
7. A perfectly box-shaped room seen in a cave is very likely the portal room; caves essentially never cut it.
IMPL: endgame.stronghold_dfs, endgame.stronghold_backtrack. DSL: stronghold_search. Deadline stronghold.branch_depth (>10 rooms) → stronghold.back_to_five_way.
TIME: 3-6 min including the portal room.
FAIL: treating it as a maze instead of a tree; entering from a cave and losing the start; going too deep down one branch.
CUES: door type (iron bars mean the portal room); subtitles "Silverfish hisses" and "Lava pops"; room shape; open wooden doors (already explored).
CITE: [SDF§4], https://minecraft.wiki/w/Stronghold, https://www.youtube.com/watch?v=vztJNmUdyBY.

--- B15. Portal room procedure (order matters) ---
STEPS:
1. Break the silverfish spawner first. Silverfish have 8 HP, so one axe swing kills one. Hitting one can wake nearby infested blocks.
2. Place a block in the lava under the frame and stand on it.
3. Fill every frame but one at once (INV-B). The arrival rate is 1.2 pre-filled frames on average.
4. Place a bed beside the room, click it, and read "Respawn point set". If the bed is missing or obstructed at respawn, you go to world spawn.
5. Place a chest with spare blocks, food, a tool, beds, and spare bow, arrows or snowballs if held.
6. Optional: a death reset in a 2-deep hole to arrive at the End with 20 HP and full hunger (runners use this).
7. Only then place the last eye. Standing in the frame teleports at once.
IMPL: endgame.portal_room, endgame.fill_frames_but_one, survival.set_respawn, survival.place_spare_kit. DSL: portal_room enter=true.
TIME: 2-3 min.
CUES: frame eye count; the "Respawn point set" message; spawner particles.
CITE: [SDF§4 Hazards], [SDF§5], https://minecraft.wiki/w/End_portal, https://minecraft.wiki/w/Bed.

--- B16. End arrival ---
PRE: The last eye placed.
STEPS:
1. Read F3: you are on the 5x5 obsidian platform at (100, 49, 0) facing west. Turn hitboxes on (F3+B) and pitch the camera down; looking at an enderman's head is the trigger.
2. Five layouts occur roughly equally often:
   - open and connected: walk west;
   - a void gap (often 20-30 blocks): sneak-bridge due west along Z = 0, never pearl;
   - an overhang: bridge sideways, then west;
   - lightly or heavily buried: staircase up the west side, placing blocks below.
3. The platform (feet at Y 49) usually sits below the island surface (about Y 58-61). Staircase up through end stone on contact instead of building a bridge that climbs over the void.
4. Get inside the pillar ring (radius about 42).
The dragon spends its first 20-30 s flying to its first node.
IMPL: endgame.end_arrival, endgame.end_bridge_west, endgame.end_staircase_west. DSL: end_arrival (expects milestone(end.inside_ring)). Deadlines end.gap and end.buried.
TIME: 1-2 min.
FAIL: void (player and items gone; totems do not help); a provoked enderman (water at your feet or a 2-high roof).
CITE: [SDF§6], https://minecraft.wiki/w/The_End.

--- B17. Crystals ---
PRE: Bow with 32+ arrows or 32+ snowballs; blocks; water bucket.
STEPS:
1. Shoot the 8 open crystals from the ground, more than 20 blocks from the fountain. Aim just above the crystal; with F3+B the hitbox is larger than the model.
2. After each kill the dragon strafes the player who destroyed it. Let the fireball land, then step up or away. Do not jump early: the cloud snaps to your feet.
3. Caged crystals are on the pillars topping at Y 79 and 82 (iron bars, which the dragon cannot break). Place water at the base first, pillar beside the tower, open one bar, and shoot from 4-5 blocks back.
4. Never punch a crystal: explosion power 6, and the sources conflict on whether it is lethal.
Why clear all ten: once crystals are gone, damage dealt to the dragon is kept, and the perch chance per path end rises from 1/13 to 1/3.
IMPL: endgame.shoot_crystals, endgame.caged_crystal (crystals.py; ballistics v2 behind a flag, default OFF). DSL: crystals (expects milestone(dragon.crystals_cleared)).
TIME: 2-5 min; the caged pair dominate. Skilled humans take about 45 s grounded.
FAIL: knockback off a pillar (water at the base); provoking endermen while aiming upward; standing in breath or fireball clouds (3-6 magic damage per second, armour ignored).
CUES: crystal beams to the dragon; hitbox outlines; the "dragon fireball" entity and purple cloud.
CITE: [SDF§10 Destroying crystals], [SDF§7 Crystals and pillars], https://minecraft.wiki/w/End_Spike.

--- B18. Perch damage ---
PRE: Zero crystals alive. Axe in hand. The agent must be standing in the open within 20 blocks of the fountain, visible, during the first perch.
STEPS:
1. Watch the first perch from the open. The dragon's first vision check is reused for every later one; if you are hidden then, later perches can end after 5 s.
2. Recognise the perch: the dragon flies to the middle-ring node opposite you, "snaps" toward the fountain, and descends at about 3 blocks/s.
3. Enter the bowl from the side opposite the breath cloud. The cloud is created 2.5 blocks in front of the head, radius 5, lasting 10 s per cycle.
4. Land about 5 full-cooldown axe swings on the head (about 9 each, about 45). More than 50 damage while sitting makes it take off, so the biggest hit (a bed) should come last.
5. Do not jump: crits do nothing to the dragon, and jumping risks contact with the perched hitbox.
6. Step out of the take-off path.
Arithmetic:
- About 2 perches with beds, about 4 with the axe alone.
- A perch lasts at most about 53 s.
- With zero crystals, 90% of perches come within 6 path-ends.
IMPL: endgame.first_perch_watch, endgame.perch_melee. DSL: dragon mode=melee. Calculators: rsg/calculators/dragon.py (perch_probability, dragon_perch_odds, perch_plan, dragon_perches_needed, melee_hits_until_takeoff).
TIME: 5-10 min for the dragon phase.
FAIL: launched by contact and then a fall (Easy contact damage: head 6, wings 3.5); breath; a dying dragon still has a live hitbox.
FALLBACK: death → respawn at the stronghold bed, restock from the chest, re-enter. Island state is kept (dead crystals stay dead; damage persists once crystals are gone).
CUES: the "snap"; the head hitbox (F3+B); purple particles; the boss bar.
CITE: [SDF§7], [SDF§10], https://mcsr.miraheze.org/wiki/Dragon_fight_mechanics.

--- B19. Bed safety ---
- A bed in the End explodes with power 5, centred on the pillow.
- Damage to an unshielded player on Easy: 36.5 at the pillow, 26.7 at 2 blocks, 18.3 at 4 blocks. Fully blocked: 1.
- The shield item does not block bed blasts until 1.19.3.
- The protection must be obsidian or crying obsidian between player and pillow. The standard stance is obsidian placed on the north or south side of the fountain pillar, with the player in the bowl below it. A weaker block is destroyed by the first blast.
- Damage to the dragon's head: 45-60 when well timed; 22 when about 170 ms late on a flying dragon. Beds on a sitting dragon remove the timing problem.
- Never use a bed in the Nether or End except inside the dragon skill after cover is verified.
- Start a bed sequence above 10 HP. Fire is left on nearby blocks.
- Refused methods: flying one-cycle (±100 ms windows), zero-cycle, and the ianxofour water trap at Y 145 (67-80 arrows, long builds at lethal height).
IMPL: endgame.perch_bed (refuses unless EXTRA_BED_COVER is verified). DSL: dragon mode=bed. Facts: bed.blast_shield_block, shield.blocks_bed_explosion, bed.damage_easy_unshielded. Calculator: rsg/calculators/explosion.py (explosion_damage, explosion_safe_distance, explosion_table).
CITE: [SDF§8], [SDF§9], [SDF§12], [RPT:The End], https://minecraft.wiki/w/Explosion, https://minecraft.wiki/w/Shield.

--- B20. Exit ---
After the killing blow the dragon dies in place if sitting. The 200-tick (10 s) animation plays, then the portal appears. If it was killed in flight, add its flight time back to the fountain. Stay out of its path. Enter any portal block; the credits are the evidence.
IMPL: endgame.exit_portal; DSL exit_end. CITE: [SDF§11].

==================================================================
PART 2. NEXT-STEP DERIVATION FOR THE LATER LADDER
==================================================================
This is a candidate for commander.progression_context, flag OFF until an A/B. It is a pure function of ledger, signals, landmarks and the phase clock. It is evaluated top to bottom; the first match is NEXT. Each rule names the skill or op, a how-to line taken from the card above, and the time target. It reuses phases.yaml deadlines and does not invent new ones.

NETHER (dimension the_nether)
1. Portal not walled → nether_arrival.
2. No gold worn → gold_boots. How-to: ore at least 16 blocks from any piglin; 36 nuggets.
3. No bastion or fortress landmark → find_structure. Want bastion if pearls < gate, else fortress; +x+z first.
4. At a bastion with type unknown → classify_bastion. If Stables → leave (pearls.next_source).
5. Bridge, chalice not mined → bastion_gold route=bridge. Housing or Treasure → route=reachable.
6. Gold in inventory and pearls < 14 → barter target_pearls=14. Show the calculator's P(14 | gold held) and the clock against 6-12 min.
7. Gold gone or barter budget exceeded, pearls < 14 → pearls_endermen at a recorded warped forest. If none is recorded, find one.
8. Pearls >= 14 (or deferred) and objectives not banked → bank.
9. Rods < 7 and fortress known → blaze_rods target_rods=7. Precondition shown: fire resistance held, else shield.
10. Rods and pearls met → retrieve the bank, then exit_nether.

OVERWORLD AFTER THE NETHER (exit.overworld_return)
11. Bucket empty → bucket fill water.
12. Eyes < 14 and rods and pearls held → craft_eyes target=14.
13. No (bow and 32 arrows) and no 32 snowballs → craft (plan via knowledge_plan) or gather. Show the shortfall: flint, feathers, string.
14. Beds < 1 (plus 1 obsidian if beds planned) → craft.
15. No stronghold estimate → triangulate. Show throws used, eyes left, P(enough eyes) from eyes_budget.
16. Eye sank, not underground → dig_to_stronghold x z (chunk-relative 3,3).

STRONGHOLD
17. Portal room not found → stronghold_search. Show rooms deep and the depth limit of 10.
18. Portal room found → portal_room, in this order: spawner, block in lava, frames but one, bed clicked, chest, last eye.

END
19. Not inside the ring → end_arrival.
20. crystals_alive > 0 → crystals. Caged pair last, water at the base first.
21. First perch not yet watched in the open → wait in view within 20 blocks.
22. Perched → dragon mode=melee (bed only with obsidian cover verified).
23. Dragon killed → exit_end.

Survival overrides in any phase come before rule 1: low HP → seal_and_eat; death → death_recovery or respawn_and_reenter. These already exist as deadlines and fallbacks.

==================================================================
PART 3. HARNESS GAPS FOUND IN THE REPO (later ladder only)
==================================================================
G1. Target mismatches that steer the model toward under-collecting:
- rsg/commander/prompts.py:132 (ROUTE) says "until >= 12 pearls", but the pearls exit gate is 14.
- rsg/commander/dsl.py:494 `barter` and :495 `pearls_endermen` default target_pearls=12.
- rsg/commander/dsl.py:499 `craft_eyes` defaults target=12.
- The card and phases.yaml say 14 (16 when following eyes). Twelve eyes survive 4 throws only 75.9% of the time, against 99.2% with 14 [SDF§1].
- Fix: derive these defaults from the phase gate (min / min_if_following_eyes) instead of literals.

G2. Kit dependencies for the End are checked only when it is too late:
- Bow and arrows are checked only inside endgame.shoot_crystals (crystals.py:498-504, failure endgame.no_projectiles), that is, already in the End.
- The exit_locate and dragon exit gates (phases.yaml) have no items.
- No gate checks a filled water bucket after the Nether, the bed count, 1 obsidian, or 3+ string before leaving the bastion.
- Fix: add soft "carry" items (string >= 3 plus about 12 per bed; obsidian >= 1 if beds; fire resistance >= 1) to the pearls and fortress objective, and an exit_locate pre-throw checklist (water bucket, bow + 32 arrows or 32 snowballs, bed >= 1, eyes >= 14) surfaced as NEXT rules 11-14.

G3. data/facts/acquisition.yaml has no rules for:
- obsidian (barter weight 40/423; bastion chests; ruined portal chests),
- fire resistance potions (barter 10/423 each, splash and drinkable),
- crying obsidian,
- gravel by barter (40/423, 8-16),
- snowballs,
- ender_eye as an acquisition (the recipe exists).
So knowledge_plan cannot explain how to obtain these. Only oak_log is covered among logs; that is the Research A finding behind the birch failure.

G4. Fortress interior navigation (the roof-type good and bad sections, the wart-stairs rule, the lava-well link) is absent from data/cards/fortress.yaml and rsg/skills/nether/fortress.py. Add it as card steps with facts sourced from MCSR wiki and Metacor.

G5. Time targets: phases.yaml has `budget_minutes` per phase and sub-route. The commander packet shows only "segment IGT left" (packet.py:385) and meter cost (meter.py:105), not "phase clock X of A-B min", the deadline thresholds (for example barter switching at 12 min), or the cumulative target (Part 0). The strategist context reads budget_minutes (rsg/strategist/context.py:321); the shared packet does not.

G6. Remembered stations and resources for this ladder: the landmark kinds that matter later are home portal (Nether side), bank chest, bastion and type, fortress spawner, warped forest, throw points, stronghold estimate, portal room bed and chest. They should be ledger-backed landmarks shown every call, not left only in model notes. This is the same failure Research A saw with the crafting table.

G7. Skill reliability: show per-skill success/fail counts with the last reason code (for example nether.no_reachable_gold, endgame.no_sinking_eye) in OFFERED skills, and suppress a skill after N identical failures. The reason codes already exist in rsg/skills/*/reasons.py.

==================================================================
PART 4. OPEN VALIDATION ITEMS (untested; do not let gates rely on them yet)
==================================================================
- Booth throughput; whether thrown items pass a 1-block window; losses to baby piglins.
- Entity-counter threshold of about 25 per bastion: rests on the Metacor guide and k4yfour's video description only.
- Pie-chart thresholds: hardware-dependent.
- Warped forest enderman spawn rate: no data. The 10-20 min budget is a guess.
- Blaze fireball damage on Easy: 3.5 or 5 (V03/V04).
- Dragon breath: 3 or 6 per second.
- Which fountain blocks lie outside the breath cloud.
- Exposure of the standard obsidian stance (only the runner's "half a heart" observation).
- Daytime bed click setting spawn, confirmed for 1.16.1 specifically.
- 1.16.1 stronghold radial distribution (simulations used the wiki's 1,280-2,816 band).

---

FACT-CHECK: OVERWORLD LADDER (A), LATER LADDER (B) AND RULES (C), Minecraft Java 1.16.1

Method:
- Data was read from /Users/AmilAgrawal/Library/Application Support/minecraft/versions/1.16.1/1.16.1.jar: the piglin_bartering loot table, the recipe-unlock advancements, the item and block tags, the gravel and nether_gold_ore loot tables, the en_us lang file, and the debug-HUD format strings in the class constant pool.
- The day-cycle thresholds were computed from the 1.16 sky-angle and ambient-darkness formula. The pearl odds were Monte Carlo simulated from the jar weights.
- No game input was sent and no repo files were edited.
- 1.16.1 world generation is hardcoded (data-driven worldgen arrived in 1.16.2), so ore and carver claims rest on code recollection and are tagged that way.

Tags:
- [JAR] verified from the 1.16.1 jar.
- [CALC] derived here from a formula.
- [CODE?] from 1.16 source recollection, not decompiled.
- [UNCERTAIN] not settled.
- [CORRECTED] the original text was wrong or imprecise.
- [OK] checked and holds.

==================================================================
ERRATA SUMMARY (most load-bearing first)
==================================================================
1. [CORRECTED] Bed tick. In clear weather a bed is usable from tick 12541, so "≥12542" is a safe trigger, until 23459. In rain it is usable from 12009 [CALC]. The 12523 figure does not fit 1.16.1, so drop it.
2. [OK][CALC] Surface monsters. Surface light falls to 7 or below from tick 13188 to 22812 in clear weather. Spawning stops at 22812, not 23000. Undead start burning only at about tick 23460, and creepers and spiders stay after dawn.
3. [CORRECTED] Mob-spawn light rule. The rule is not "block light ≤7". In 1.16.1, spawning first fails if sky light > rand(32). It then needs the combined light ≤ rand(0..7), where combined light = max(block light, sky light minus darkening). So the chance falls off from light 0 to 7, and light 8 or more is safe. The F3 "Client Light" total is the number to gate on [CODE?].
4. [CORRECTED] Iron vein top. Vein centres are at Y 0-63 (count 20, range 0-64, size 9) [CODE?]. The vein ellipsoid can poke one block above its centre, so an isolated ore block at Y 64 is possible. Say "practically none above 64", not "none at or above 64". "Veins of 1-14" is [UNCERTAIN]; the size parameter is 9 and typical veins are about 4-10 blocks.
5. [CORRECTED] The F3 targeted-block format is `Targeted Block: X, Y, Z` with the block id (for example `minecraft:birch_log`) on the next line. It is not `Targeted Block: minecraft:<wood>_log` [JAR].
6. [CORRECTED] Sprinting. You cannot sprint at hunger 6 or below; the game blocks it. It is not a choice to walk.
7. [CORRECTED] Ghast-proof material threshold. A power-1 explosion has initial intensity up to 1.3, so a block survives point-blank only with blast resistance ≥ about 4.0 [CALC], not ≥3.5. Cobblestone (6) and blackstone (6) are safe, basalt (4.2) is marginal, and netherrack (0.4) breaks.
8. [CORRECTED] Negative-quadrant structure range. A structure in a negative region starts about 80-432 blocks out (chunk offsets -27 to -5), not 64-432. The positive region is 0-368 [CALC].
9. [JAR] Every barter number in B checks out exactly against the 1.16.1 table:
   - Ender pearl: weight 20/423, 4-8 per trade.
   - Fire resistance: 10/423 drinkable plus 10/423 splash.
   - Mean ingots to the first fire-resistance potion: 21.15. P(within 48 ingots) = 90.2%.
   - Odds of reaching 12 and 14 pearls: 36 ingots 40% / 30%; 81 ingots 84% / 78%; 108 ingots 94% / 91%; 144 ingots 98.4% / 97.3% [CALC Monte Carlo].
   Warning: 1.16.2+ guides cut pearls to 10/459 at 2-4 each. Never import later-version barter odds.
10. [JAR] There are no piglin brutes in 1.16.1: the en_us lang has zero piglin_brute entries.
11. [UNCERTAIN, likely false] "Spiders see through walls." The 1.16 spider target goal uses a visibility check [CODE?]. Treat this as folklore unless it is seen in-game.
12. [UNCERTAIN] Hoglin pillar height. By the 1.16 melee-reach formula (2 × width = 2.79, squared, plus target width 0.6, giving about 2.9 blocks feet-to-feet) [CALC], a 3-high pillar is just out of reach. Keep 4 for margin, but "3 is not" is not established.

==================================================================
=== OVERWORLD (research_a_overworld_ladder), corrected ===
==================================================================
version_traps_1_16_1:
- [CORRECTED] Iron ore:
  - Vein centres at Y 0-63: 20 attempts per chunk, size parameter 9 [CODE?].
  - The blob can extend about one block above its centre, so iron above Y 64 is practically absent; a lone block at 64 is possible.
  - It is most common at about Y 1-62 and thins at the very top.
  - Mountain faces above about Y 65 show no iron.
  - Vein block count is [UNCERTAIN]; it is typically 4-10, and "1-14" is unverified.
- [OK] Coal: Y 0-127, 20 attempts, size 17. It is commonly exposed on cliffs [CODE?].
- [CORRECTED, extended] Lava:
  - Cave-carver air at Y 10 and below becomes lava [OK].
  - Lava lakes are a separate feature. They can generate underground at any height and occasionally on the surface, so "lava only at Y ≤10" is a trap.
  - Ravine centres start at Y 20-67 and ravines extend several blocks up and down. Ravines that cut to Y 10 or below have lava floors [CODE?]. "Y 10-72" is approximately right.
- [OK] Diamond is at Y 1-15 and does not matter here.
- [OK] Iron ore drops the ore block, so it must be smelted. Raw iron arrived in 1.17.
- [CORRECTED] Hostile spawning: see errata 3. Combined light ≤ rand(0..7). On the surface, about 50% of attempts also fail the sky-light check.
- [JAR] F3:
  - The row "Chunk: a b c in X Y Z" gives in-chunk x y z first, then the chunk coordinates.
  - "Block: x y z" is a separate row.
  - The Facing format is "Facing: dir (Towards ...) (yaw / pitch)".
  - Local Difficulty shows "(Day N)".
  - The pie chart is opened by pressing F3 with Shift held [OK].
  - The claim that the Chunk row moved in 1.18.2 is [UNVERIFIED] and does not matter for 1.16.1.
- [JAR] Recipe-book unlocks, verified from the advancements:
  - Each plank type unlocks on its own log tag; birch_planks needs birch_logs.
  - Crafting table and sticks unlock on any planks.
  - Wooden pickaxe unlocks on a stick.
  - Stone tools unlock on the stone_tool_materials tag, which is cobblestone or blackstone.
  - Furnace unlocks on the furnace_materials tag, which is cobblestone or blackstone.
  - Bucket, iron pickaxe and shield unlock on an iron ingot.
  - Flint and steel unlocks on flint or obsidian.
  - The boat unlocks on the criterion `in_water` (entering water).
  - Each bed colour unlocks on its own wool colour; white_bed needs white wool.
  - Golden boots unlock on a gold ingot.
  - Manual grid placement always works.
- [JAR] Sandstone is in neither stone tag, so it never substitutes for cobblestone.

dependency_order: [OK] Unchanged. The arithmetic checks out:
- 8 iron = bucket 3 + pickaxe 3 + flint and steel 1 + shield 1.
- 3 logs = 12 planks, enough for table 4 + 8 sticks (4 planks) + pickaxe 3, leaving 1 spare.

OW-1 Logs:
- [OK] A log takes 3.0 s by hand (hardness 2 × 1.5), plus a 0.25 s (5-tick) survival block-break cooldown, so about 3.25 s each [CALC].
- [OK] Block reach is 4.5 in survival.
- [CORRECTED] Perception cue: F3 right side shows "Targeted Block: X, Y, Z" with "minecraft:<wood>_log" on the next line, then the tag lines (for example #minecraft:logs).
- The other content is unchanged. The birch-gather bug analysis is a repo claim and is consistent with the jar: birch_planks needs birch_logs, but the gather rule is keyed per item.

OW-2 Table: [OK] The recipes and counts are correct.

OW-3 Wooden pickaxe: [OK]

OW-4 First cobblestone:
- [OK, refined] Topsoil depth comes from the 1.16 default surface builder: depth ≈ noise/3 + 3 + rand(0..0.25). It is typically 3 and can range from about 1 to 6 [CODE?]. The best-run evidence of 3-5 blocks down is consistent.
- [ADDED][CALC] Break times:
  - Grass block: 0.9 s.
  - Dirt: 0.75 s by hand. A wooden pickaxe is not the right tool for dirt, so it is the same speed.
  - Stone with a wooden pickaxe: about 1.15 s (23 ticks).
  - Add 0.25 s cooldown per block.
- Desert, [CORRECTED, refined]:
  - The sand layer is the topsoil depth (about 3).
  - The sandstone layer below is 0-3 blocks plus (Y − 63) when above sea level, so high dunes have thick sandstone [CODE?, UNCERTAIN].
  - Sandstone never counts as stone material [JAR].
- [CORRECTED] Biome names, as F3 shows them in 1.16.1:
  - minecraft:mountains, wooded_mountains, gravelly_mountains and modified_gravelly_mountains.
  - "Windswept hills" and "gravelly hills" are 1.18 names.
- [ADDED] Mountains also have infested stone (silverfish) and emerald ore, both below about Y 64 [CODE?, UNCERTAIN]. A broken "stone" that spawns a silverfish is a cue.
- Badlands: [OK] there are exposed mineshafts and extra gold at Y 32-79 [CODE?]. "No passive mobs" is [UNCERTAIN, believed correct].
- Swamp, beach and snowy entries: [OK]

The truncated remainder of OW-4 onward (OW-5 to PT-6) was not supplied, so it is not checked here.

==================================================================
=== LATER (research B), corrected ===
==================================================================
PART 0 table: the planning numbers and the human splits are repo-sourced and were not re-verified [UNCHECKED].

B0 Route choice:
- [JAR][CALC] Fire resistance: the mean is 21.15 ingots and 90.2% arrive within 48. Half of the fire-resistance results are splash potions, which also work when thrown at your own feet.
- [OK, consistent] "No fortress in the four inner regions: 13%" equals (3/5)^4 = 12.96%, which matches a 2-in-5 fortress roll per region [CODE?, UNCERTAIN for 1.16.1 specifically].
- [ADDED] Bastions do not generate in basalt deltas, so a region rolled as a bastion can be empty. That lowers the bastion odds but not the fortress odds.
- The figures "84% within 400" and "Bridge about 1 in 4-5" are repo Monte Carlo and were not re-verified [UNCHECKED].

B1 Arrival and gold:
- [JAR] Nether gold ore drops 2-6 nuggets with fortune bonus, mean 4. So 36 nuggets ≈ 9 ores. Any pickaxe tier mines it.
- [JAR] The guarded_by_piglins tag contains:
  - gold_block, gilded_blackstone and #gold_ores (gold_ore and nether_gold_ore)
  - chest, trapped_chest, ender_chest, barrel and #shulker_boxes
- [CODE?] Opening a guarded container angers only piglins that can see you; breaking a guarded block angers piglins within 16 blocks regardless of sight.
- [JAR] There are no piglin brutes in 1.16.1.
- [JAR] Subtitle strings are "Ghast cries", "Piglin snorts", "Piglin snorts angrily" and "Zombified Piglin grunts angrily".
- [UNCERTAIN] Ghast audible "about 80 blocks". This depends on the ghast sound volume, which is not verified.

B2 Locating structures:
- [CORRECTED] Negative-quadrant extent is 80-432 blocks, not 64-432. The +x+z region is 0-368 [CALC].
- [OK] A Treasure bastion has magma-cube spawners, which are false positives for a fortress.
- [JAR] The "SC:" spawn-category row exists in the 1.16.1 F3. The exact category letters (M, C) were not checked [UNCERTAIN].
- The Monte Carlo distances are repo-sourced [UNCHECKED].

B3 Bastion type identification: repo-sourced and visual. Not verifiable from the jar [UNCHECKED].

B4 Bridge chalice:
- [CALC] A gold block (hardness 3) with an iron pickaxe (speed 6) takes 15 ticks = 0.75 s, plus 0.25 s cooldown, so about 1.0 s each. "About 1.05 s" is fine.
- Breaking is ×5 slower while airborne or in water.
- [JAR] An iron-tier pickaxe or better is required.
- [JAR][CALC] 144 ingots give 98.4% for 12 pearls and 97.3% for 14, matching the claim.
- [CORRECTED, softened] Hoglin pillar: see errata 12. Keep 4 for margin; 3 is borderline, not established to fail.
- "All 16 gold blocks always present" is a repo claim [UNCHECKED].

B5 Housing, Treasure and Stables:
- [JAR][CALC] 81 ingots (9 blocks) gives 84% and 108 ingots (12 blocks) gives 94% for 12 pearls. A 4-block Stables (36 ingots) gives 40%. All match.
- [CODE?] Piglins react to an opened chest only with line of sight, but to a broken chest or gold block without it. This is consistent.

Sections B6 onward were truncated in the input and are not checked.

==================================================================
=== RULES (research C), corrected ===
==================================================================
Harness note on time:
- [JAR] The 1.16.1 F3 has no clock. "Local Difficulty: x // y (Day N)" exists.
- [OK] A new world starts at dayTime 0. Each sleep advances dayTime to the next multiple of 24000.
- [ADDED] Singleplayer pause stops world ticks, so day_tick must come from game ticks, not wall time. Overworld time keeps running while the player is in the Nether or End.
- [CORRECTED, CALC] Key ticks:
  - Bed usable 12541-23459 in clear weather; use ≥12542 as the trigger. In rain the bed is usable from 12009.
  - Surface monsters: 13188-22812.
  - Undead start burning at about 23460.
  - Drop the 12523 figure.

R1 Dusk prep:
- [OK] The trigger is 10800 = 9:00.
- [ADDED, UNCERTAIN] In the 1.16 sleep code the spawn point is set before the day and monster checks, so a click sets spawn ("Respawn point set" [JAR string]) even when sleep is refused. Verify in-game.

R2 Night without a bed:
- [CORRECTED] Trigger: 13188 ≤ day_tick < 22812 for new spawns. Stay sealed until about 23460, when undead burn. Creepers and spiders persist after dawn.
- The melee-through-corners mechanism, fixed when 1.20.2 moved mob reach to hitboxes, is [OK]. The bug id MC-2310 is [UNCERTAIN].

R3 Sleep refused:
- [JAR] The exact text is "You may not rest now; there are monsters nearby", with a semicolon. Match the substring "monsters nearby".
- Other refusal strings to match:
  - "You can sleep only at night or during thunderstorms"
  - "You may not rest now; the bed is too far away"
  - "This bed is obstructed"
- [OK] The monster check box is ±8 horizontal and ±5 vertical.
- [ADDED] Never place or use a bed in the Nether or End, because it explodes there.

R4 Keep regeneration on: [OK] Regeneration needs hunger ≥18. Eating takes 1.6 s (32 ticks).

R5 Arm the fast heal before risk:
- [OK][CALC] Steak and cooked porkchop give 8 hunger and 12.8 saturation.
- The fast heal at hunger 20 heals 1 HP every 0.5 s at 1.5 saturation per HP, so 12.8 saturation ≈ 8.5 HP.

R6 Food budget:
- [CORRECTED] At hunger ≤6, sprinting is impossible; it is not a choice.
- [OK] The 245 points ≈ 12 steaks (20.8 each) or 22 bread (11 each).
- [OK] On Easy, starvation stops at 10 HP.
- [ADDED] Rotten flesh has an 80% Hunger-effect chance and raw chicken 30%.

R7 Creeper:
- [OK][CALC] Easy damage is 22.5 at point blank and 17.5 at 1 block (power 3, Easy = Normal/2 + 1). The fuse is 1.5 s.
- [CODE?] Swelling starts at under 3 blocks and cancels beyond 7 blocks or when line of sight is lost.
- [JAR] The subtitle is "Creeper hisses".

R8 Skeleton:
- [REFINED] Skeletons fire within 15 blocks; their follow range is 16 [CODE?].
- [OK] A front-facing shield blocks arrows.

R9 Zombie:
- [OK] Follow range is 35. Only wooden doors break, and only on Hard.
- [ADDED] Baby zombies burn in daylight too; a helmet prevents burning.
- [CODE?] Drowned ignore targets that are not touching water during the day.

R10 Spider:
- [OK][CALC] Spiders are neutral at light ≥12 (brightness ≥0.5).
- [OK] The body is 1.4 wide and 0.9 tall: it cannot use 1-wide corridors but can use 1-high gaps.
- [CORRECTED] "Spiders see through walls" is [UNCERTAIN, likely false]. Remove it from the packet text.

R11 Enderman:
- [OK] The stare range is 64 blocks and the enderman is 2.9 tall.
- [JAR] The subtitle is "Enderman cries out".

R12 Piglin:
- [JAR] Extend the block list to the full tag in B1, including ender chests, shulker boxes and gold ore.

R13 Zombified piglin:
- [REFINED] The 1.16 anger timer is about 20-39 s and is refreshed while they can see you, so "about 60 s sealed" is a safe conservative figure.
- [OK] forgiveDeadPlayers is on by default (new gamerule in 1.16). universalAnger is off by default.

R14 Hoglin:
- [REFINED][CODE?, UNCERTAIN] Repellents are warped fungus, nether portals and respawn anchors. They are sensed within about 8 blocks horizontally and 4 vertically, so "within 7 blocks" is fine.
- [OK] The hoglin is about 1.4 wide and cannot pass 1-wide gaps.

R15 Ghast:
- [CORRECTED] Blast resistance must be ≥ about 4.0, not 3.5 (see errata 7). Blackstone is also immune.
- [CODE?] The ±4 vertical limit applies to target acquisition. Once targeted, a ghast fires out to 64 blocks with line of sight.

R16 Blaze: [OK] Follow range is 48.

R16 onward was truncated in the input and is not checked.

UNRESOLVED (needs in-game check, no game input was sent):
- The spawn point being set on a refused sleep.
- Spider visibility.
- The hoglin 3-high pillar.
- Desert sandstone thickness.
- Iron vein size.
- Infested stone in 1.16.1 mountains.
- The exact letters of the F3 "SC:" row.

Supporting extracts are in /private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad/j/:
- data/minecraft/loot_tables/gameplay/piglin_bartering.json
- data/minecraft/advancements/recipes/
- data/minecraft/tags/
- assets/minecraft/lang/en_us.json

---

Every live attempt now records a `video.mp4` by default. Last night's 20 attempts each have a 6 fps timelapse video in their own folder. The 14 new tests pass, and the existing director suites still pass (29 tests). Nothing was committed and no game input was sent.

**Live recording** (new module `rsg/live/video.py`, wired into `rsg/live/director.py`)
- **Sampling:** a background thread takes the latest frame about 4 times a second, shrinks it to 960x540 and adds a caption strip (segment, IGT, decision number, current skill). It never blocks the agent: late frames are dropped, it slows to 1 fps when the machine is very busy, and any error is counted, never raised.
- **Encoding:** about once a minute, a second thread encodes the saved JPEGs to H.264 (crf 26, at lower priority than the agent) and then deletes them. At the end the pieces are joined into `video.mp4`, with a record in `video.json` and `summary.json`. JPEGs are only deleted after a successful encode.
- **Disk rules:** it doesn't record below 5 GB free, and checks again every minute. Each attempt is capped at 150 MB. The capture rate adjusts to fit the attempt's time budget, and recording stops at the cap.
- **Off switch:** recording is on by default. `RSG_LIVE_VIDEO=0`, or `--no-video` on `python -m rsg.live run` and `rsg segment run`, turns it off. Tests have it off by default via `tests/conftest.py`.
- **Caption limit:** the current step shown is the last skill started. For Commander and Direct runs it doesn't show the finer sub-step in progress.

**The day1-p0 run will start recording.** Python already loaded the old code in the running process, but every attempt it launches from now on will record video.

**Clean-up**
- **Command:** `python -m rsg.live.video prune [roots] [--days 3] [--dry-run] [--no-make-video]`
- **Automatic rule:** after every attempt, the director runs it in the background on its own output folder. For attempts older than 3 days it deletes `frames/` and any leftover JPEGs, and keeps `video.mp4`, logs and summaries. An attempt without a video gets one made from its PNGs first. If that fails, its frames are kept and reported.
- **What gets lost:** the deleted PNGs include the full-size frames used for offline perception replays. Copy out any attempt you want to replay within 3 days.
- **Older folders:** the automatic rule only covers the current run's output folder. The older folders (`live/segments`, `bench`, `overnight`, `tour`, `cmdr_tour`) need the command run by hand.

**Disk impact**
- **Space used now:** the 20 videos total 40.7 MB, made from 2,576 PNGs (about 1.9 GB). Free space is about 11 GB (98% full).
- **Freed now:** 0 MB. No attempt is older than 3 days yet, so the clean-up has nothing to delete.
- **Freed later:** last night's 1.9 GB of PNGs will be deleted around 2026-10-10. In total, 164 attempt folders hold 3.8 GB of PNGs. A dry run with `--days 1` would delete 626 MB from 13 attempts.

The decision is logged in `docs/DECISIONS.md` and follow-ups in `docs/DEBT.md`.

Videos made, in `<scratchpad>/live/night/attempts/<segment>/<attempt>/video.mp4`, where scratchpad is `/private/tmp/claude-501/-Users-AmilAgrawal-Library-Application-Support-Claude-scratch-workspaces-d9080dc0-6400-4a71-ba8b-e896651c820d-d48e81fa-2e2e-421b-9196-f7a0199ec441-scratch-2026-10-02-00aea5/f0df9d3a-d9e0-413e-82ea-690fc0c1405f/scratchpad`:

| Segment | Attempt | Size |
|---|---|---|
| FULL_to_nether | 20261007-060220-commander | 2.0 MB |
| FULL_to_nether | 20261007-063525-direct | 5.0 MB |
| S1_wood_to_stone | 20261007-011546-commander | 0.4 MB |
| S1_wood_to_stone | 20261007-012044-commander | 2.3 MB |
| S1_wood_to_stone | 20261007-015230-commander | 1.5 MB |
| S1_wood_to_stone | 20261007-021002-commander | 2.7 MB |
| S1_wood_to_stone | 20261007-022931-commander | 3.3 MB |
| S1_wood_to_stone | 20261007-034826-direct | 2.7 MB |
| S1_wood_to_stone | 20261007-040335-commander | 1.9 MB |
| S1_wood_to_stone | 20261007-043851-commander | 1.8 MB |
| S1b_iron_kit | 20261007-025031-commander | 1.4 MB |
| S1b_iron_kit | 20261007-030623-commander | 2.0 MB |
| S1b_iron_kit | 20261007-032631-commander | 1.2 MB |
| S1b_iron_kit | 20261007-041752-direct | 2.8 MB |
| S2_portal | 20261007-050036-commander | 0.4 MB |
| S2_portal | 20261007-050818-commander | 1.8 MB |
| S2_portal | 20261007-051827-commander | 1.0 MB |
| S2_portal | 20261007-052402-commander | 2.0 MB |
| S2_portal | 20261007-053300-commander | 2.1 MB |
| S2_portal | 20261007-054323-commander | 2.3 MB |

Files changed, in `/Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/`:
- `rsg/live/video.py` (new)
- `tests/live/test_video.py` (new)
- `rsg/live/director.py`
- `rsg/live/evidence.py` (docstring only)
- `rsg/live/__main__.py`
- `rsg/cli.py`
- `tests/conftest.py`
- `docs/DECISIONS.md`
- `docs/DEBT.md`

---

I built all five pieces behind `commander.progression_context`, which is off by default. Nothing is committed and no game input was sent. The targeted tests pass, but the feature has only run in tests and the sim, never in a live game. It needs the single-flag A/B before anyone relies on it.

**What the run had from our system before this:**
- **Time:** IGT, the day tick, and an "IGT left" figure for the segment. It never saw milestone targets or the supervisor's deadlines (iron by minute 8, kit by minute 12).
- **Memory:** its own notes, the last 8 actions with their effects, the AVOID lines and the objective stack. Landmarks held only world spawn.
- **Context:** the whole overworld phase card and the full exit gate listed at once.
- **Skills:** the OFFERED list, with no record of what had worked or failed.

**What I added:**
- **Progression ladder:** a data file, `rsg/knowledge/data/progression.yaml`, plus an engine, `rsg/knowledge/progression.py`. It has 37 milestones: 19 overworld kit, 6 portal, 12 from the Nether to the dragon. Each has preconditions, done conditions, a time target from world start, how-to lines chosen from the situation, fallbacks for running late, and the actions that serve it. It also has 8 general rules (creeper, low health, dusk, night on the surface, deep lava, hunger, eating, no bed in the Nether). The numbers follow the 1.16.1 fact-check you supplied.
- **NEXT block:** it sits right after MEMORY in the shared packet, so both the Commander and Direct get it, and stays under about 250 tokens. For the best run's state at decision #76 it says:
  - "now: stone pickaxe … behind by 11:21", with the table at (-1984 51 123, 2b away). The 22 cobblestone did not count as having a stone pickaxe.
  - With no stone visible, it says to dig a staircase down right there and not wander. If the crosshair is on andesite, it says that is not a tool material.
- **Auto-landmarks:** when F3 names a crafting table, furnace, chest, bed, portal, iron ore, gravel, lava or water, it goes into the existing landmarks at the exact cell. Spotter sightings of lava, iron, gravel or water are added as unverified estimates. A table or furnace is removed once it is picked back up, or when F3 reads its cell as another block.
- **Skill record:** every action's successes and failures are counted. NEXT shows lines like "craft 0/3 ok … do not retry it unchanged", and an action that keeps failing switches the advice to a hands-on alternative.
- **Trimmed phase card:** the card shows only the current milestone's steps and fallbacks. It changes only when the milestone changes, so the prompt cache stays warm, and the system prompts are byte-identical with the flag on or off.

**The birch bug is fixed at its root, and that fix is on (it is a bug fix, not new behaviour).** `GoalGraph.gather_rule` now covers every log kind through the logs tag, and `overworld.gather` uses it. A birch-log gather that used to fail with "no gather rule for minecraft:birch_log" now succeeds in the sim.

**Two calls you might not expect:**
- Finished milestones stay counted for the attempt (ore in a furnace leaves the inventory) and are cleared by a death.
- If the inventory hasn't been read in the first 60 seconds of a fresh world, it is treated as empty and the block says so.

**Tests:** 18 for the ladder, 9 for the packet side (including the sim end-to-end for both policies, and flag-off showing nothing), and 7 for the gather fix. The commander and knowledge suites gave 274 passed. The live, arbiter and overworld gather/kit suites gave 375 passed. The import-boundary test gave 3 passed.

**Judging it:** you can try it offline first with `replay_direct` and the flag on. The live test is S1 then FULL, flag on vs off, at least 3 runs per arm. It should reach cobblestone and the stone pickaxe sooner and repeat failing actions less, with no rise in deaths or cost.

**Not done (each logged in `docs/DEBT.md`):**
- Structure starts (village, shipwreck, ruined portal) have no tactics of their own yet.
- The per-milestone time targets are my estimates fitted to the supervisor deadlines, not measured.
- Two places still carry wording the fact-check corrected, and I left them to their owners: the frozen core dusk deadline (12523) and the card's "mountain faces never show iron".

I also added `docs/DECISIONS.md` (09:45 [progression]) and a flag row in `docs/ARCHITECTURE.md`.

New files:
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/rsg/knowledge/data/progression.yaml
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/rsg/knowledge/progression.py
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/rsg/commander/progression.py
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/tests/knowledge/test_progression.py
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/tests/commander/test_progression_context.py
- /Users/AmilAgrawal/Library/Application Support/Claude/scratch-workspaces/d9080dc0-6400-4a71-ba8b-e896651c820d/d48e81fa-2e2e-421b-9196-f7a0199ec441/scratch-2026-10-02-00aea5/rsg-agent/tests/skills_overworld/test_gather_any_log.py

Edited files (all under the same `rsg-agent` folder):
- rsg/commander/config.py
- rsg/commander/memory.py
- rsg/commander/packet.py
- rsg/commander/planner.py
- rsg/commander/direct.py
- rsg/commander/direct_replay.py
- rsg/knowledge/goal_graph.py
- rsg/skills/overworld/kit.py
- docs/DECISIONS.md
- docs/DEBT.md
- docs/ARCHITECTURE.md

---

I replayed 20 saved decision points from last night with the progression context on and off. With it on, the model went for the right next milestone every time and picked a sensible way to get there far more often. I then fixed four wording problems in the NEXT block that the replay exposed, which improved it a little more. The feature flag is still off by default, nothing is committed, and no game input was sent.

**How I ran it.** The 20 points come from the four Direct and Commander runs (point names below: F = best FULL run, B = S1b iron kit, A = S1 wood-to-stone, C = S2 portal). They are moments where the agent wandered, retried a failing action or ignored the next milestone. The "off" arm is the saved request exactly as it was sent. The "on" arm adds the NEXT block, the trimmed phase card and the auto-landmarks, rebuilt call by call from the run's own logs. Each arm was asked twice, with Sonnet for routine calls and Opus for escalations, using the same system prompts as live. Opus graded the answers blind against a rubric I wrote before seeing any answers, with the word NEXT removed so it could not tell the arms apart.

| | off | on, as built | on, after fixes |
|---|---|---|---|
| Aimed at the right next milestone | 35/40 | 40/40 | 40/40 |
| Sensible way to get there (score 0–2 per answer) | 37/80 (46%) | 64/80 (80%) | 68/80 (85%) |
| Repeats a failing action unchanged | 17/40 | 5/40 | 2/40 |
| Walks away when it should work in place | 7/40 | 0/40 | 1/40 |
| Average input tokens per call | 10,980 | 11,249 | 10,896 |

The trimmed phase card roughly pays for the NEXT block, so input tokens stay about the same, and no call errored. Out of 4 per point (two answers each scored 0–2):

| Point | off | on, as built | on, after fixes |
|---|---|---|---|
| F5, F22, F27, F28 (find stone) | 0 each | 4 each | 4 each |
| B18 | 1 | 4 | 4 |
| B41 | 0 | 4 | 2 |
| B82 | 0 | 0 | 4 |
| B104 | 2 | 4 | 3 |
| F94 | 0 | 1 | 3 |
| C32 | 0 | 0 | 3 |
| A6 | 0 | 0 | 0 |

The other points tied or moved by about one point. With two answers per point, swings of 1–2 are noise; only the totals and the large gaps mean much.

**Examples:**
- **F28 (stuck, no stone in sight, 4:00 in-game):** with it off, it retried `spawn_survey`, which had already failed, and in the other sample turned in place to look around. With it on, it dug straight down (`mine_down target_y_min=61 target_y_max=64`).
- **F22:** with it off, it walked to yet another birch tree. With it on, it dug down for stone.
- **B82 (Y 79, stair-digging skill had failed 7 times):** with it off, it ran the same skill again. With the first version on, it levelled its view and dug sideways, because "look dpitch=60" is a relative turn. After the fix it turns by `dpitch=66` (about 35° down) and digs a staircase.
- **F94 (more than 15 failed stone-pickaxe crafts):** with it off, it called the craft skill again. After the fix it changed the setup first: open the table and check the screen before crafting.
- **C32 (portal build blocked by the supervisor's loop cooldown):** with it off, and with the first version, it ran `build_portal` again. After the fix: walk to the lava landmark within 3 blocks, then build.

**What I changed:**
1. **Craft loop.** The hint for the craft skill pointed to `craft_item`, and the hint for `craft_item` pointed back to the craft skill, while both were failing. A tactic can now be conditioned on several actions all failing. When both crafting routes fail, NEXT says not to switch between them and to change the setup once:
   - if the table is still in the inventory: place it on open floor, open it, then craft once;
   - otherwise: close screens, move or drop the odd item, reread the inventory, craft once;
   - if that still fails: fill the grid by hand with `click_slot`.

   A hint that points at another failing action now says that action fails too.
2. **Hand staircase.** The steps now give target angles: dig ahead looking level, then about 35° down, then about 60° down, then step forward. They also say how to work out the relative turn from the current pitch shown in F3.
3. **Portal.** When `build_portal` keeps failing, the advice depends on why: "no lava" means run `find_lava` first; "gate blocked" means walk to the pool, wait, and try once.
4. **Logs.** The first replay point showed birch trunks on screen while NEXT said "No trees seen: walk 30 blocks". The code's tree detector was off in that run. Forest-type biomes now get "trunks are a few blocks away", and the general fallback says "check the frame yourself". Both arms gathered logs there anyway, so the score can't show this fix.

Tests: 3 new tests in `tests/knowledge/test_progression.py`, plus one assertion updated for the new wording. The commander and knowledge suites give 277 passed and 1 skipped, and the import-boundary and log-gathering tests give 10 passed. The flag stays off until the live S1-then-FULL A/B with at least 3 runs per arm.

**Still open (logged in `docs/DEBT.md`):**
- **B41 (Y 101, mountain slope):** 3 of 4 later answers walked downhill toward a river instead of digging. My rubric counted that as wandering, but walking down a gentle slope loses height fast, so the rubric may be too strict there. I left a mountain-descent tactic as debt rather than tune on one point.
- **A6:** both arms retried the log-gathering skill. Those earlier failures were supervisor interruptions, which the skill record rightly ignores, so NEXT never flagged them.
- **Hand-crafting fallback:** the crafting-table slot numbers it gives (grid 1–9, result 0) haven't been checked against how the agent's `click_slot` numbers the table screen.
- **Interruptions count as failures:** in the skill record, a supervisor interruption counts against the action. That inflates counts such as `craft_item` 2/14.
- **Single grader:** one grader with two answers per point, so per-point differences of 1–2 are noise.

The harness lives in the scratchpad, not the package. Moving it into the repo is also in DEBT.

Files are in `rsg-agent/` (edited) and the session scratchpad's `progeval/` folder (harness):
- rsg/knowledge/progression.py
- rsg/knowledge/data/progression.yaml
- tests/knowledge/test_progression.py
- docs/DECISIONS.md (new entry, 10:10 [progression])
- docs/DEBT.md (new section)
- progeval/ (build.py, run.py, judge.py, rubric.json; results and grades in results_v*.jsonl, grades_v*.jsonl)

---

Both are watching the same log; I'll act on whichever reports first.