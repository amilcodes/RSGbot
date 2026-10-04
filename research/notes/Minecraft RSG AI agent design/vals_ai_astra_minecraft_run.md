# Vals AI's 141-hour GPT-6 Astra Minecraft run (Sept 2026): harness, timeline, failure, cost, comparisons, and the Manifold RSG criteria

Source-quality legend used below: **[PRIMARY]** = Vals AI's own X posts, the Vals "Minecraft Research Note" chart image attached to its Sep 15 post, or vals.ai pages. **[PRESS]** = secondary coverage. **[EST]** = my own estimate/derivation, not a published number.

Access notes: X pages were read through the fxtwitter JSON mirror (api.fxtwitter.com), which returns the full tweet text; the Vals chart image and the Nether-fortress screenshot were downloaded from pbs.twimg.com and read directly. Reddit was not accessible to the search/fetch tools. The Twitch VOD page returned no metadata.

---

## 1. What is the benchmark called, when was it published, and where is the primary write-up?

### Takeaway
There are two related but distinct things: (a) an ad-hoc, livestreamed "long-horizon Minecraft computer use eval" (the 141-hour run, Sept ~8 to ~15, 2026), documented only in Vals AI X posts, a Twitch stream, and a one-image "Minecraft Research Note"; and (b) **CUA-bench**, the formal benchmark launched Sept 18, 2026 (six games, 3 hours each, Minecraft ladder ends at "enter the Nether"). No paper, blog post, GitHub repo, transcript, or log dump for the 141-hour run was found.

### Cited Findings
- [PRIMARY] Sep 8, 2026 (22:11 UTC) precursor post: "Astra began to saturate a computer-use eval we haven't even released yet. Astra was not only able to kill several hostile mobs in Minecraft, but it made it all the way to building a Nether portal in less than three hours. We believe that if we ran it longer, it would beat the game. ... Here is the full 3 hour play through. All of this was without any specialized harness: pure computer use." (attached video is ~10,865 s long) — [Vals AI on X](https://x.com/ValsAI/status/2097447789630542024)
- [PRIMARY] Sep 10, 2026 (23:33 UTC): "Astra has officially made it to the nether fortress in our long-horizon Minecraft computer use eval. Something no AI has done in history. It is now in the final stretches of beating the game in real time." — [Vals AI on X](https://x.com/ValsAI/status/2098193079178322196)
- [PRIMARY] Sep 11, 2026: "Watch GPT 6 Astra attempt to beat Minecraft here: https://www.twitch.tv/vals_ai" — [Vals AI on X](https://x.com/ValsAI/status/2098216895292010554)
- [PRIMARY] Sep 15, 2026 (21:35 UTC) wrap-up thread, post 1: "GPT-6 Astra had gotten further than any AI system had ever gone in Minecraft. It was able to set up a semi-automatic blaze farm, allowing it to collect 6 blaze rods. It then located a warped forest, where it killed 6+ endermen and collected 3 pearls. As thousands of viewers watched the stream, Astra put all of its valuable items in a chest. Then a creeper showed up and blew up both the chest and Astra's bed, wiping out all of its progress. Astra seemed to get extremely frustrated after this happened. Astra said to itself, 'ALWAYS CARRY CRITICALITEMS withkeepInventory; don'tstoreinunguardedchesteveragain.'" (980k views) — [Vals AI on X](https://x.com/ValsAI/status/2099975438886207798)
- [PRIMARY] The image attached to that post is headed "VALS — MINECRAFT · RESEARCH NOTE · SEPTEMBER 2026 — How far does one agent get in Minecraft in 141 hours? — Minecraft tech-tree progress". Footnotes: "One Astra run · Normal Survival · keepInventory ON. Different interfaces and training; not a speed ranking." and "VPT: success rates within 10 game-min; after specialized pretraining + BC + RL. Full methods in companion notes." — [image in Vals AI post](https://x.com/ValsAI/status/2099975438886207798) (direct: https://pbs.twimg.com/media/HSSb6X0aIAAug1l.jpg?name=orig)
- [PRIMARY] Sep 18, 2026 CUA-bench launch: "We're launching CUA-Bench, a benchmark testing how well AI can use a keyboard and mouse across 6 games (3 kept private) in real time. To saturate it, models will need to output real-time actions and learn continuously from video, not just text." — [Vals AI on X](https://x.com/ValsAI/status/2101014465781318072)
- [PRIMARY] "The 3 public games are Minecraft, SUPERHOT and eFootball... For each game, models are evaluated on a series of tasks that a human can complete within 3 hours. To score 100% on Minecraft a model has to kill a hostile mob and reach the Nether" — [Vals AI on X](https://x.com/ValsAI/status/2101014468633428255)
- [PRIMARY] The benchmark page (labelled "Proprietary", "Updated 9/29/2026"); the vals.ai news index lists "Introducing CUA-bench: can an agent play commercial video games?" dated 09/18/2026 and linking to the same page — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- The URL given in the Tech Insider article as the Vals source (vals.ai/models/openai_gpt-6_astra) returned HTTP 404 when fetched on 2026-10-03 — [Tech Insider](https://tech-insider.org/ai-minecraft-rsg-speedrun-manifold-odds/)
- Hacker News: one submission of the Nether-fortress tweet (Sep 11, 2026), 4 points, 0 comments — [HN item 49653389](https://news.ycombinator.com/item?id=49653389)

### Inferences
- The 141-hour run is not a CUA-bench cell. CUA-bench caps each game at 3 hours and its Minecraft ladder tops out at entering the Nether; the 141-hour stream was a separate, single, open-ended "beat the game" attempt that Vals ran after the 3-hour precursor run convinced them Astra "would beat the game" if run longer.
- The "companion notes" referenced in the chart footnote were not located on vals.ai (blog, news, and benchmarks index pages contain no Minecraft write-up as of 2026-10-03); the X thread plus chart is effectively the whole primary record.

### Gaps
- No public transcript, action log, notes file, replay data, or repo for the 141-hour run was found. The Twitch VOD(s) (channel https://www.twitch.tv/vals_ai; one VOD cited by press: https://www.twitch.tv/videos/2874249329) could not be read by the fetch tool.
- "Companion notes" with "full methods" are mentioned by Vals but not found.

---

## 2. Harness: what the model could see and do; version, difficulty, seed

### Takeaway
Pixels in, keyboard/mouse out, real time, no game API: Vals describes it as "without any specialized harness: pure computer use." The world was Minecraft Java 1.21.11, Normal difficulty Survival with keepInventory ON, with the F3 debug overlay visible on screen (so coordinates were readable as on-screen text). For CUA-bench, the stated plumbing is the vendor CLI agent (Codex for OpenAI) on a CPU sandbox driving a GPU game desktop over MCP, with shell/Python allowed as scratch tools; Vals has not published the exact tool list or screenshot cadence for the 141-hour run.

### Cited Findings
- [PRIMARY] "All of this was without any specialized harness: pure computer use." — [Vals AI on X, Sep 8](https://x.com/ValsAI/status/2097447789630542024)
- [PRIMARY] Chart footnote: "One Astra run · Normal Survival · keepInventory ON." — [Vals research-note image](https://x.com/ValsAI/status/2099975438886207798)
- [PRIMARY] The screenshot attached to the Nether-fortress post shows the F3 debug overlay: "Minecraft 1.21.11", "'vanilla' server", "60 fps T: 60 vsync", "CPU: 192x AMD EPYC 9654 96-Core", "Display: 1280x720", "NVIDIA GeForce RTX 5090", XYZ coordinates and facing in "minecraft:the_nether", a blaze in view, and a hotbar with diamond sword, shield, bow, pickaxe, axe, food and a bucket — [image in Vals AI post](https://x.com/ValsAI/status/2098193079178322196) (direct: https://pbs.twimg.com/media/HR5HfIBbIAAzRVd.jpg?name=orig)
- [PRIMARY, CUA-bench] "The agent sees the screen and nothing else: no game console, no save files, no memory inspection, no network calls to the game. Every verifier lives on the harness side, where the agent cannot reach it. Most agent evaluations hand the model a text interface, an API, a DOM or a game state; here it gets what a person gets, pixels in and keystrokes out" — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY, CUA-bench] "Each model plays through the command-line harness its own vendor ships — Codex for OpenAI models, Claude Code for Anthropic models, Muse Code for Meta's Muse Spark, Google's computer-use agent and Antigravity CLI for Gemini — running on a separate CPU sandbox that drives one GPU game desktop over MCP. The agent may use its own shell and Python for scratch work on what it saw on screen. That work shares the same three-hour clock." — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY, CUA-bench] Page data lists harness = "codex" for openai/gpt-6-astra — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY] Vals's stated model settings for its Astra evaluations generally: "Astra has a 1M context window and 128k max output tokens. It was run on OpenAI's default settings: default temperature, default top-p and top-k, and max reasoning effort. It's priced at $10 / $1 / $50 per million tokens (input / cached / output)." — [Vals AI on X, Sep 4](https://x.com/ValsAI/status/2095957032683938302)
- [PRIMARY] A self-quote from Astra relayed by Vals hints at the action interface: "our last tool stupidly ended Slabsselected/rightUP and 15sec thinking killed us" (i.e., actions are issued as tool calls that end in some key/mouse state, and ~15 s of thinking between actions was enough to die) — [Vals AI on X](https://x.com/ValsAI/status/2099975441218162908)
- [PRESS] The stream showed a "public commentary panel" beside the game with Astra's running narration, e.g. "The loading delay varies, so fixed timing has been starting some actions before the Nether finishes loading." — [OpsMavix](https://opsmavix.com/blog/gpt6-astra-plays-minecraft/)
- [PRESS, unverified aggregator] "using only standard computer use, no specialized tools, hooks, or pauses ... running on a 96-core CPU and RTX 5090 setup, playing at roughly 1 frame per second." — [AGTP on X](https://x.com/AGTPinsights/status/2098263287565615134)
- [PRESS, unverified] "Astra switched on Minecraft's keep-inventory setting, which let it progress faster after dying." — [mixed-news.com](https://mixed-news.com/en/gpt-6-astra-pokemon-firered-18-hours-minecraft-creeper-run/)
- [PRESS] Contrast drawn with Voyager (2023): "Voyager never saw the game. It got structured data and controlled the game through the Mineflayer programming interface. Vals AI's Minecraft run, by contrast, runs through general computer use, meaning screen, mouse, and keyboard, with no specialized game hookup, according to the company." — [The Decoder](https://the-decoder.com/gpt-6-astra-pokemon-champion-in-18-hours-potato-farmer-after-one-creeper-mishap/)

### Inferences
- No pathfinding help, no "mine block"/"goto"/"craft" tools, no Mineflayer: the model had to do camera control, mining, crafting-grid UI, combat and navigation through raw input events. The only structured aid was the F3 overlay, which exposes XYZ/facing/dimension as readable text in the screenshot.
- The hardware line in the F3 overlay confirms the "96-core / RTX 5090" claim; "1 FPS" in the AGTP post refers to the agent's effective perception/decision rate, not the game's render rate (the overlay shows 60 fps). That is consistent in order of magnitude with CUA-bench's logged action rates but the exact figure is unverified.
- keepInventory being ON is confirmed by Vals's own chart. Whether Vals pre-set it or Astra enabled it itself (which would imply cheats/commands were available to the agent) rests only on one press outlet; treat as unverified.
- It is likely, but not confirmed, that the 141-hour run used the same Codex-over-MCP desktop-driving setup described for CUA-bench (Vals called the precursor "a computer-use eval we haven't even released yet", i.e., the CUA-bench Minecraft environment).

### Gaps
- Not published: the exact tool schema (screenshot / key / mouse-move / click primitives, hold durations, macros), screenshot resolution and cadence given to the model, whether the model could issue multi-step input sequences per call, system prompt/goal text, and whether any hints about Minecraft were given.
- Seed policy for the 141-hour world (random vs fixed) is not stated anywhere I found. World was a "vanilla" server; no seed disclosed.
- Whether chat/commands (e.g., /gamerule) were available to the agent is not stated by Vals.

---

## 3. Long-horizon context handling, tokens, steps, and cost

### Takeaway
Vals has not published token counts, step counts, or cost for the 141-hour run, nor how context was managed. What is documented: Astra visibly kept self-addressed notes (quoted by Vals), Codex with Astra has a notes-plus-searchable-history context feature, and CUA-bench gives a cost and latency anchor for Astra playing Minecraft (about $162 and one action per 42 s for a 3-hour trial).

### Cited Findings
- [PRIMARY] Astra's self-notes quoted by Vals: "ALWAYS CARRY CRITICALITEMS withkeepInventory; don'tstoreinunguardedchesteveragain."; "GREEN tall thing ahead was SUGARCANE, NOT creeper!"; "you can screw up and drop things"; "do NOT waste another night chasing dark pink pixels" (pigs); "our last tool stupidly ended Slabsselected/rightUP and 15sec thinking killed us". — [Vals AI on X](https://x.com/ValsAI/status/2099975438886207798), [thread post 2](https://x.com/ValsAI/status/2099975441218162908)
- [PRIMARY, CUA-bench] Page data for the Minecraft cell: GPT-6 Astra est. API cost $162.30 and 42.02 s per action for its 3-hour trial (vs. Claude Opus 5.5 $31.08 / 14.56 s; Claude Fable 5.1 $33.95 / 51.37 s; Claude Opus 5 $32.80 / 35.95 s; GPT-5.6 Sol $40.18 / 14.61 s; Gemini 4 Argon $19.35 / 77.14 s; Gemini 3.8 Flash $51.83 / 40.28 s; Muse Spark 1.3 Max $30.16 / 35.83 s). Token averages are null in the page data. — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY, CUA-bench] Whole-benchmark cost for Astra: $1,821.37 (six 3-hour games), by far the highest; "Costs are registry-priced estimates from the signed request ledgers ... 406 request attempts never returned usage and are excluded, so each figure is a floor, not an invoice." — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY, CUA-bench] Resume semantics: "A trial that is interrupted by infrastructure resumes from its own saved game, its own model conversation, and only the unused remainder of its original three hours." — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRESS] Codex CLI with Astra: 1,050,000-token context; instead of summarizing when context fills, Astra "keeps running notes across context windows" with "searchable access to earlier context windows"; CLI auto-compaction remains available. — [Codex blog (Daniel Vaughan)](https://codex.danielvaughan.com/2026/09/03/gpt-6-astra-codex-cli-configuration-context-notes-safety/)
- [PRESS] Reference point for cost of long Astra game runs: Astra completed Portal autonomously "in just 24 hours at a cost of just $571 in tokens". — [Tom's Hardware](https://www.tomshardware.com/tech-industry/artificial-intelligence/defeated-gpt-6-astra-model-spent-several-hours-just-farming-potatoes-after-being-blown-up-by-a-creeper-in-minecraft-openai-offering-gets-further-than-any-other-ai-system-in-141-hour-test)

### Inferences
- [EST] Cost of the 141-hour run, if it burned tokens at the CUA-bench Minecraft rate ($162.30 per 3 h, about $54/h): roughly $7,600. If it burned at the Portal-run rate ($571 per 24 h, about $24/h): roughly $3,400. So a plausible range is about $3k to $8k at list prices. This is an extrapolation, not a published figure.
- [EST] Number of decision cycles, if the CUA-bench Minecraft latency (42.02 s/action) held: 141 h x 3600 / 42.02 = about 12,000 actions. Not published.
- The quoted notes read like a persistent, self-authored rules list (imperatives, capitals), consistent with the Codex/Astra "running notes" mechanism rather than an externally designed memory module. The compressed, space-less text ("CRITICALITEMS withkeepInventory") suggests terse note-taking under token pressure.
- The memory mechanism cut both ways: it preserved the lesson ("never store in unguarded chest"), but the same notes hard-coded an over-cautious policy that persisted for hours (see section 5).

### Gaps
- Not published for the 141-hour run: total input/output/cached tokens, number of tool calls, number of context windows/compactions, cost, sub-agent use, checkpoints. No evidence of sub-agents was found.

---

## 4. Full timeline of the run

### Takeaway
Vals's chart gives milestone times on a log-scale wall-clock axis. Read off that chart, the early game was fast (iron pickaxe at about 1.7 h, diamonds at about 4.6 h, Nether portal at about 5.8 h), and then almost all the time was spent in the Nether-and-endgame-materials phase: about 45 hours from portal to first blaze rod, and another roughly 55 hours to reach 6 rods and 3 pearls. Eye of Ender and The End were never reached.

### Cited Findings
- [PRIMARY] Chart rungs (15): Logs, Crafting table, Wooden pickaxe, Cobblestone, Stone pickaxe, Iron ingot, Iron pickaxe, Diamond, Diamond pickaxe, Obsidian, Nether portal, Blaze rod, Ender pearl, Eye of Ender, The End. Astra reached rung 13 (Ender pearl); rungs 14 and 15 are marked "NOT REACHED". X-axis is "share of each system's own budget" (log scale), with the Astra axis labelled "ELAPSED WALL-CLOCK" and ticks at 1m, 5m, 30m, 2h, 10h, 50h, 141h ("Budget end"). "Hollow markers = intervals. Arrows = upper bounds. Crosses = not reached." — [Vals research-note image](https://x.com/ValsAI/status/2099975438886207798)
- [PRIMARY] Run totals printed on the chart: 34,573 blocks mined; 5,691 items crafted; 135.1 km distance moved; 548 deaths; 116 sleep events; 175 item types evidenced; 43 iron ingots crafted; 10 diamonds picked up; 134 obsidian mined; 6 blaze rods; 3 Ender pearls; 0 Eyes of Ender. — [Vals research-note image](https://x.com/ValsAI/status/2099975438886207798)
- [EST, read from the chart by pixel-measuring marker positions against the log axis; treat as approximate, about ±5%] Elapsed wall-clock at each Astra milestone:
  - Logs: about 1 to 2.6 min (interval marker)
  - Crafting table: about 2.6 min
  - Wooden pickaxe: about 3 min (interval, between 2.6 and 4 min)
  - Cobblestone: about 4.0 min
  - Stone pickaxe: about 6.5 min
  - Iron ingot: about 1.6 h
  - Iron pickaxe: about 1.7 h
  - Diamond: about 4.6 h
  - Diamond pickaxe: about 5 h (interval marker)
  - Obsidian: about 5.5 h
  - Nether portal: about 5.8 h
  - Blaze rod (first): about 51 h
  - Ender pearl: at or before about 107 h (marker carries an upper-bound arrow)
  - Eye of Ender, The End: not reached by 141 h
  — [Vals research-note image](https://x.com/ValsAI/status/2099975438886207798)
- [PRIMARY] Calendar anchors: 3-hour precursor run posted Sep 8 22:11 UTC; Nether fortress reached, posted Sep 10 23:33 UTC; wrap-up posted Sep 15 21:35 UTC. — [Sep 8](https://x.com/ValsAI/status/2097447789630542024), [Sep 10](https://x.com/ValsAI/status/2098193079178322196), [Sep 15](https://x.com/ValsAI/status/2099975438886207798)
- [PRIMARY] In the separate 3-hour precursor run, Astra built a Nether portal "in less than three hours" and could "tower up to kill a horde of zombies, trap a skeleton inside a hole to dodge its arrows, craft a boat, and navigate back to its base." — [Vals AI on X](https://x.com/ValsAI/status/2097447789630542024)
- [PRESS, unverified aggregator] Mid-run behaviour: "it can ladder-clutch, find diamonds, and stack blocks to avoid zombies, but it has also died repeatedly in the Nether, walked into fire, and once spent 30 minutes attacking an iron golem for no clear reason." — [AGTP on X](https://x.com/AGTPinsights/status/2098263287565615134)
- [PRIMARY] Order of late events: blaze farm and 6 rods, then warped forest and 6+ endermen for 3 pearls, then everything stored in a chest, then the creeper. — [Vals AI on X](https://x.com/ValsAI/status/2099975438886207798)
- Conflict on duration: several outlets say the run lasted "roughly 21 hours" ([OpsMavix](https://opsmavix.com/blog/gpt6-astra-plays-minecraft/), [Yahoo-syndicated article](https://www.yahoo.com/entertainment/articles/gpt-6-astra-plays-minecraft-224156819.html), [SSBCrack](https://news.ssbcrack.com/openais-gpt-6-astra-faces-existential-crisis-after-minecraft-creeper-encounter/)); Vals's own chart, [Tom's Hardware](https://www.tomshardware.com/tech-industry/artificial-intelligence/defeated-gpt-6-astra-model-spent-several-hours-just-farming-potatoes-after-being-blown-up-by-a-creeper-in-minecraft-openai-offering-gets-further-than-any-other-ai-system-in-141-hour-test) and [The Decoder](https://the-decoder.com/gpt-6-astra-pokemon-champion-in-18-hours-potato-farmer-after-one-creeper-mishap/) say 141 hours. The primary source (141 h elapsed wall-clock) should be preferred.
- Conflict on Eyes of Ender: [Gigazine](https://gigazine.net/gsc_news/en/20260917-gpt-6-astra-plays-minecraft/) (as summarized) lists crafted Ender Eyes among milestones; Vals's chart shows "0 Eyes of Ender" and marks that rung not reached.

### Inferences
- Where time went [EST from the chart]: overworld tech tree to Nether portal took about 4% of the run (5.8 h). Portal to first blaze rod took about 45 h (32%). First blaze rod to having 6 rods and 3 pearls took up to about 56 h (40%). The final 34+ hours (24%) produced no rung: this window contains the chest stash, the creeper, the potato phase and the stop.
- The early game is not the bottleneck for a frontier model on pixels: stone pickaxe in about 6.5 minutes and iron in about 1.6 hours of wall-clock. The Nether is: fortress finding, blaze combat, and lava/fire hazards with one action per roughly 40 seconds (548 deaths in total, about one every 15 minutes averaged over the run).
- Astra never converted its 6 rods and 3 pearls into Eyes of Ender (0 crafted). It was stockpiling toward the roughly 12 eyes needed and chose to bank the materials in a chest rather than carry them, despite keepInventory making carried items death-proof.
- If the first blaze rod (about 51 h) came shortly after the fortress arrival announced Sep 10 23:33 UTC, the run began around the evening of Sep 8 UTC and the 141-hour mark fell around Sep 14, a day before the wrap-up thread. This is a consistency check, not a published start/stop time. The "21 hours" figure in some press may reflect one VOD's length or an early-run snapshot; unverified.
- 116 sleep events over 141 real hours (about 423 in-game days if nights were never skipped) means the agent slept through a minority of nights; the note about wasting "another night chasing dark pink pixels" suggests night-time activity was a recurring cost.

### Gaps
- No per-milestone timestamps were published in text; all times above are my chart readings. Time of the creeper explosion, time of discovery, duration of the potato phase ("several hours"), and time to locate the fortress vs. time to first blaze kill are not published.
- No stronghold search occurred, so there is no data on eye-throwing/triangulation or End-fight performance from this harness.

---

## 5. The failure: sequence, losses, non-recovery, potatoes, and how the run ended

### Takeaway
Astra consolidated all endgame materials (6 blaze rods, 3 ender pearls and other valuables) in one unguarded chest next to its bed; a creeper destroyed both. It discovered the loss only later, wrote itself a never-again rule, became creeper-averse, and spent "the next several hours doing essentially nothing but farming potatoes." Vals stopped the run at 141 hours (labelled "Budget end"); the model did not declare that it was giving up, and Vals did not say why 141 hours was the cutoff.

### Cited Findings
- [PRIMARY] "As thousands of viewers watched the stream, Astra put all of its valuable items in a chest. Then a creeper showed up and blew up both the chest and Astra's bed, wiping out all of its progress. Astra seemed to get extremely frustrated after this happened." — [Vals AI on X](https://x.com/ValsAI/status/2099975438886207798)
- [PRIMARY] "The model appeared defeated, spending the next several hours doing essentially nothing but farming potatoes. Stream viewers noticed and complained that Astra needed to 'pick up the pace.' Astra also seemed to become paranoid about creepers: 'GREEN tall thing ahead was SUGARCANE, NOT creeper!' At times it was hard on itself: 'you can screw up and drop things'; 'do NOT waste another night chasing dark pink pixels' (its own disparaging wording for pigs); 'our last tool stupidly ended Slabsselected/rightUP and 15sec thinking killed us'." (3.66M views) — [Vals AI on X](https://x.com/ValsAI/status/2099975441218162908)
- [PRESS quoting Vals material] "Here, the most expensive creeper explosion occurred. Later, on a coincidentally rainy day, Astra discovers it lost everything. It all went downhill from here," attributed to Vals. — [Tom's Hardware](https://www.tomshardware.com/tech-industry/artificial-intelligence/defeated-gpt-6-astra-model-spent-several-hours-just-farming-potatoes-after-being-blown-up-by-a-creeper-in-minecraft-openai-offering-gets-further-than-any-other-ai-system-in-141-hour-test)
- [PRESS] "placed most of those valuable items inside a single chest next to its in-game bed" — [MakeUseOf](https://www.makeuseof.com/chatgpt-astra-got-further-in-minecraft-than-any-ai/)
- [PRESS] The bed's destruction "wiped the spawn point out". — [Tom's Hardware](https://www.tomshardware.com/tech-industry/artificial-intelligence/defeated-gpt-6-astra-model-spent-several-hours-just-farming-potatoes-after-being-blown-up-by-a-creeper-in-minecraft-openai-offering-gets-further-than-any-other-ai-system-in-141-hour-test)
- [PRESS] "Before that, GPT-6 Astra had spent well over 100 hours in the game. Vals AI finally called off the run after 141 hours." — [The Decoder](https://the-decoder.com/gpt-6-astra-pokemon-champion-in-18-hours-potato-farmer-after-one-creeper-mishap/)
- [PRIMARY] The chart marks 141 h as "Budget end", with 0 Eyes of Ender. — [Vals research-note image](https://x.com/ValsAI/status/2099975438886207798)
- [PRESS analysis] "So a bad experience becomes a permanent rule, and the rule sticks even when it no longer helps... In an open world with random events, it can clearly lead the model to overcorrect and lose sight of its actual goal." and "The only safe thing was the potato field, and according to Vals AI, that's where it stayed for several hours." — [The Decoder](https://the-decoder.com/gpt-6-astra-pokemon-champion-in-18-hours-potato-farmer-after-one-creeper-mishap/)
- [PRESS] In its Fallout 3 run the same model showed the milder version of this pattern: after deaths it began to save, re-check and vet "each short move against the visible geometry", which "slowed the run down a lot, but it didn't grind it to a halt." — [The Decoder](https://the-decoder.com/gpt-6-astra-pokemon-champion-in-18-hours-potato-farmer-after-one-creeper-mishap/)

### Inferences
- Root cause was a risk-management error, not a skill ceiling: with keepInventory ON, the player's inventory was the one storage location immune to death (548 deaths did not cost items), while a wooden chest beside a bed in the open is exposed to the game's best-known explosion hazard. Astra moved its irreplaceable items from the safe store to the unsafe one. Its own post-mortem note says exactly this.
- The agent was not present/attentive at the explosion: Vals's caption says it "later... discovers it lost everything", implying no monitoring of base state and no verification after the event. With about 40 s between actions and a narrow field of view, a creeper approach is effectively invisible to this agent.
- Non-recovery had three components visible in the notes: (1) a new absolute rule and hyper-vigilance (false-positive creeper checks on sugarcane) that raised the perceived cost of every outing; (2) self-blame notes that reframed exploration as wasteful ("do NOT waste another night..."); (3) retreat to the one activity with guaranteed, safe, measurable progress (food farming). None of the quoted notes restates the top-level goal or a re-acquisition plan (return to blaze farm, re-farm endermen), although the semi-automatic blaze farm still existed.
- The loss was recoverable in principle: about 55 hours of rods-and-pearls work, with the farm infrastructure and knowledge of the fortress and warped forest intact, versus at most about 34 hours left before the stop. The harness had no external supervisor/watchdog to detect "no rung progress for N hours" and force a re-plan; stream chat complaints did not (as far as reported) reach the model.
- The end was operator termination at a budget boundary, after a long stall. It should be described as "stalled and was stopped", not "gave up" or "was defeated by the dragon".

### Gaps
- Exact timestamps for the stash, explosion, discovery, and the length of the potato phase are not published; "several hours" is Vals's wording.
- Whether Astra attempted any re-acquisition trips after the explosion, and whether it lost other gear (armor, tools) in the chest, is not documented.
- Vals has not stated what determined the 141-hour cutoff (cost cap, schedule, or judgment that the run was stuck).

---

## 6. What Vals AI itself concluded about model weaknesses

### Takeaway
Vals published little explicit diagnosis of the 141-hour run beyond narrative ("appeared defeated", "paranoid about creepers", "hard on itself"). Its general conclusions come from CUA-bench: models are far too slow for real-time play, spatial reasoning is the separator, and continuous learning from video (not text notes) is the missing capability.

### Cited Findings
- [PRIMARY] "No model plays at human speed. Across every trial a model acted once every 13 to 117 seconds, 34 at the median, and sent 2 to 26 inputs a minute where a person sends several a second." — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY] "Spatial reasoning is where the models separate... The points come where the world holds still long enough to be read." — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY] "Latency is a deliberate part of the test... These games run in real time whether or not the agent is ready... To score at all, a model has to act at something like the speed a person would." — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY] "football demands real-time decisions and continuous control, Minecraft demands navigating a 3D world and remembering where things are." — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY] On learning: in the KSP benchmark "what a model learns compresses neatly into text, so it can write the lesson down and carry it into the next attempt. Video does not compress that way... Those wins are reflexes and timing, not an equation it can restate in a sentence. We expect this to be much harder for models". — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY] "To saturate it, models will need to output real-time actions and learn continuously from video, not just text." — [Vals AI on X](https://x.com/ValsAI/status/2101014465781318072)
- [PRIMARY] Before the long run, Vals's expectation was "We believe that if we ran it longer, it would beat the game." — [Vals AI on X](https://x.com/ValsAI/status/2097447789630542024)

### Inferences
- Vals's framing attributes the gap to latency, spatial reasoning/3D memory, and lack of non-textual continuous learning. It does not explicitly name risk management, inventory safety, or goal drift, even though its own narrative of the 141-hour run is a textbook case of those three.
- Vals's pre-run prediction (would beat the game if run longer) was falsified by the single trial: more wall-clock alone did not close the last three rungs.

### Gaps
- No formal post-mortem from Vals on the 141-hour run (planning quality, combat stats, navigation errors, death causes) was found.

---

## 7. Other models on the same harness; leaderboard

### Takeaway
Only GPT-6 Astra was run in the open-ended 141-hour format. On CUA-bench (3 hours per game, vendor harness, one trial per cell), Astra leads overall at 19.17%, but on the Minecraft cell it ties Claude Opus 5 and Claude Opus 5.5 at 30/100; per Vals, every model in the scored Minecraft trials stalled before iron. That contrasts sharply with Astra's showcased precursor run (Nether portal in under 3 hours), indicating large run-to-run variance.

### Cited Findings
- [PRIMARY] CUA-bench overall (updated 9/29/2026): GPT-6 Astra 19.17% ($1,821.37, 32.09 s/action); Claude Opus 5.5 14.00% ($188.04, 14.71 s); Claude Fable 5.1 13.17% ($323.78, 37.44 s); Claude Opus 5 9.00% ($232.23, 25.29 s); GPT-5.6 Sol 8.33% ($206.99, 18.80 s); Muse Spark 1.3 Max 5.83% ($143.48, 36.39 s); Gemini 4 Argon 4.83% ($193.78, 70.51 s); Gemini 3.8 Flash 4.17% ($280.03, 36.55 s). — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY, page data] Minecraft cell scores (out of 100): GPT-6 Astra 30; Claude Opus 5 30; Claude Opus 5.5 30; Claude Fable 5.1 25; GPT-5.6 Sol 20; Muse Spark 1.3 Max 15; Gemini 4 Argon 15; Gemini 3.8 Flash 5. Hidden sandbox game: Opus 5.5 20, Astra 15, all others 0. — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY] Minecraft ladder: "13 rungs: log, crafting table, wooden pickaxe, cobblestone, stone pickaxe, furnace, iron ore, iron ingot, kill a hostile mob, flint and steel, obsidian, portal, enter the Nether"; "Milestones are credited in order: a later rung never pays before the rungs under it." — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY] Example trial: "Claude Opus 5, an hour in. It has already punched out logs and built a crafting table and a wooden pickaxe from recipes it knew, and it picked up cobblestone at minute 50; here it is back among the birches for more wood before the stone pickaxe it crafts at minute 97. It acted once every 36 seconds, so these five minutes hold about eight decisions. It went on to build a furnace and, like every model, never found iron." — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY] Public vs held-out: "With one trial per cell this is an observed difference, not a measured effect of training on the named titles". — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRESS] Public/held-out means: Astra 26.7 / 11.7; Fable 5.1 22.3 / 4.0; Opus 5 11.3 / 6.7; GPT-5.6 Sol 9.3 / 7.3; Gemini 3.8 Flash 1.7 / 6.7. — [AlphaSignal](https://alphasignal.ai/news/vals-ai-s-cua-bench-humbles-every-frontier-agent-below-20-points)
- [PRIMARY] The research-note chart compares the Astra run with prior systems on a normalized-budget axis: DreamerV3 (env steps, up to 100M; reaches Diamond), Voyager ("API-based", iterations up to 160; reaches Diamond pickaxe), and VPT ("keyboard/mouse", 10 game-minutes: iron pickaxe >80%, diamond ~20%, diamond pickaxe 2.5%), with the caveat "Different interfaces and training; not a speed ranking." — [Vals research-note image](https://x.com/ValsAI/status/2099975438886207798)
- [PRESS] Separate hybrid result one week later: Ronak Malde's "Jev + Astra beats the Ender Dragon in Minecraft in 8 minutes 43 seconds... Cost less than $1 ($0.01 Jev, $0.96 Astra)". The repo README describes structured state rather than screenshots ("The models can see blocks in loaded chunks. Known seed coordinates are supplied."), actions via Mineflayer, Java 1.16.5, fixed seed 8398967436125155523 with an active End portal, precomputed route config, 131 Jev decisions and 35 Astra calls. An X community note says the run used Peaceful difficulty and a pre-selected common speedrunning seed. — [Ronak Malde on X](https://x.com/rronak_/status/2101544156757950697), [GitHub rmalde/minecraft-agent](https://github.com/rmalde/minecraft-agent), [MakeUseOf](https://www.makeuseof.com/astra-and-jev-kill-ender-dragon-in-minecraft/)

### Inferences
- The scored CUA-bench Minecraft trial for Astra (30 points, the same score as the Opus 5 trial that got as far as a furnace and no iron) is far below Astra's precursor run (portal in under 3 h) and the 141-hour run (iron pickaxe at about 1.7 h, portal at about 5.8 h). Vals does not reconcile these; the simplest reading is high single-trial variance (seed/spawn luck, early mistakes) under a one-trial-per-cell design. Do not treat any single pixel-harness run as a capability point estimate.
- On pixels with a 3-hour budget, Anthropic models matched Astra on Minecraft at roughly one fifth of the cost and (for Opus 5.5) about three times the action rate; nobody else was given the 141-hour budget, so "further than any AI system" is a statement about one long run by one model, per Vals's own harness.
- The same underlying model went from "cannot finish in 141 h on pixels" to "8:43 for under $1" when given structured state, Mineflayer actions, a fast constrained controller, a known fixed seed and Peaceful difficulty. The gap between those two results is almost entirely harness and task framing, which is the main engineering signal for agent design.

### Gaps
- No long-horizon (beyond 3 h) Minecraft runs for Claude, Gemini, Grok or other models on the Vals harness were found. No Grok model appears on the CUA-bench leaderboard as fetched.
- Vals does not publish per-rung timings for the CUA-bench Minecraft trials, nor the point value of each rung.

---

## 8. Wall-clock vs. game time vs. thinking time; effective action rate

### Takeaway
The game ran in real time with no pausing, so the 141 hours are simultaneously wall-clock and (non-sleeping) game time; the model's thinking happened while the world kept running. Vals publishes no thinking/acting breakdown for the 141-hour run; the CUA-bench anchor is one action per about 42 seconds for Astra in Minecraft.

### Cited Findings
- [PRIMARY] The Astra axis on the chart is "ELAPSED WALL-CLOCK", ending at 141h. — [Vals research-note image](https://x.com/ValsAI/status/2099975438886207798)
- [PRIMARY] "It is now in the final stretches of beating the game in real time." — [Vals AI on X](https://x.com/ValsAI/status/2098193079178322196)
- [PRIMARY, CUA-bench] Astra time per action: 32.09 s overall, 42.02 s in Minecraft; across all models and trials, 13 to 117 s per action (median 34) and 2 to 26 inputs per minute. — [vals.ai CUA-bench](https://www.vals.ai/benchmarks/cua_bench)
- [PRIMARY] Astra's own note: "15sec thinking killed us". — [Vals AI on X](https://x.com/ValsAI/status/2099975441218162908)
- [PRIMARY] Run totals over 141 h: 548 deaths, 34,573 blocks mined, 5,691 items crafted, 135.1 km moved, 116 sleep events. — [Vals research-note image](https://x.com/ValsAI/status/2099975438886207798)
- [PRESS, unverified] "no specialized tools, hooks, or pauses ... playing at roughly 1 frame per second". — [AGTP on X](https://x.com/AGTPinsights/status/2098263287565615134)

### Inferences
- [EST] Averages over the run: about 245 blocks mined per hour (one every ~15 s), about 0.96 km moved per hour, one death every ~15.4 minutes, about 40 crafts per hour. These rates imply each "action" bundles multiple low-level inputs (e.g., hold-to-mine for many blocks), since a 42 s decision cycle cannot yield a block every 15 s one input at a time.
- Because the world never paused, deliberation time was directly paid in exposure to hazards. This is the opposite of Astra's successful Fallout 3 and SUPERHOT settings, where the game pauses or time only advances with movement. Any pixel harness for real-time Minecraft either needs a pause mechanism (which RSG-style rules and the Manifold market forbid as slowing game time) or a fast reactive layer.

### Gaps
- No published split of model latency vs. action execution vs. idle time for the 141-hour run; no published total action count.

---

## 9. Public reaction and critique of the harness

### Takeaway
Reaction was overwhelmingly memetic (the "depressed potato farmer" framing); substantive critique was thin. The most analytical press take (The Decoder) attributed the stall to rule overcorrection. I found no comment from OpenAI staff or Minecraft-agent researchers on the harness design, and essentially no Hacker News discussion.

### Cited Findings
- [PRIMARY] Viewers "complained that Astra needed to 'pick up the pace.'" — [Vals AI on X](https://x.com/ValsAI/status/2099975441218162908)
- [PRESS/X] "> GPT-6-Astra plays minecraft > a creeper blows up Astra's chests and bed > it gets depressed and farms potatoes for several hours" — [Lisan al Gaib on X](https://x.com/scaling01/status/2099979707940839564)
- [PRESS] Skepticism of the "first AI" claim: "Treat that as the evaluator's claim about their own benchmark rather than a formal record". — [OpsMavix](https://opsmavix.com/blog/gpt6-astra-plays-minecraft/)
- [PRESS] Overcorrection analysis ("a bad experience becomes a permanent rule..."). — [The Decoder](https://the-decoder.com/gpt-6-astra-pokemon-champion-in-18-hours-potato-farmer-after-one-creeper-mishap/)
- [PRESS] Framing of the stall as an agent stuck in an unproductive loop that keeps consuming tokens, contrasted with the sub-$1 Jev+Astra run. — [Beebom](https://beebom.com/gpt-6-astra-spent-hours-farming-potatoes-in-minecraft-after-blown-up-by-creeper/)
- Hacker News: one submission, 4 points, 0 comments. — [HN item 49653389](https://news.ycombinator.com/item?id=49653389)
- Manifold commenters reacted to the Jev+Astra speedrun rather than the Vals run; see section 10. — [Manifold](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL)

### Inferences
- Vals's "further than any AI system had ever gone" holds only for general pixel/computer-use agents in its own tests. Scripted or API-driven bots have beaten the game before (Manifold commenters cite a hard-coded bot that did so in about 3 hours with full block visibility), so the claim is harness-relative.
- keepInventory ON plus Normal difficulty makes the run easier than standard survival and non-comparable to speedrun rules; this caveat appears on Vals's chart but was mostly dropped in press coverage.

### Gaps
- Reddit threads could not be accessed with the available tools; reactions there are not captured. No statements from OpenAI staff about this run were found.

---

## 10. Manifold "AI beats Minecraft (RSG) in under 10 minutes" markets: exact resolution criteria

### Takeaway
The Bayesian markets require a Java-edition, random-seed, glitchless, real-time run under 10 minutes with no human help. Scaffolds, hard-coded/rule-based bots, Ninjabrain, and mods exposing FOV-limited block/entity info or F3-equivalent data are explicitly allowed; slowing game time, x-ray, and script-based seed reverse-engineering are not. The Vals run is irrelevant to resolution (141 h, not finished); the Jev+Astra 8:43 run moved the price but used a fixed known seed and so does not qualify.

### Cited Findings
- Market "AI beats Minecraft (RSG) in under 10 minutes before 2028?" by Bayesian, created 2025-08-26, closes 2027-12-31; about 71.8% with 182 traders when fetched via the Manifold API on 2026-10-03. Sister market "...before 2029?" (same creator and description, closes 2028-12-31) at about 87.9% with 61 traders. — [Manifold 2028](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL), [Manifold 2029](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10)
- Description, verbatim: "RSG = Random Seed Glitchless. Must be Java version. CAN: Can use scaffolds or similar. CAN'T: Cannot slow down game time or stuff like that. Can't get human help. Can't reverse engineer (by running scripts) what seed it is in from world features to know where structures will be before seeing them (eg blind travelling to the stronghold)". — [Manifold 2028](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL)
- "Traders may want to look at the official rulebook for Minecraft RSG: https://www.minecraftspeedrunning.com/public-resources/rules. Important: For the purpose of this market, the run must generally follow the Minecraft RSG rules insofar as the rules are not related at all to the fact that the participant is human. For example: If the rulebook says you can't write stuff down, and instead need to keep things to memory, but the AI keeps things to memory by writing information into its memory bank, that is allowed. If the rulebook says snapshots can't be used to set Minecraft RSG runs, the AI must not use snapshots to resolve this market positively, as this rule is not related to the fact that it is an AI. However, uninvolved persons may determine, at time of resolution, whether a rule ought to be allowed or ignored on a case-by-case basis, in case of ambiguity." — [Manifold 2028](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL)
- Description updates (AI summaries of creator comments, 2028 market): "Update 2025-08-26: Allowed tools/info: AI may use Ninjabrain. Mods that expose in-game information directly to the AI are allowed, such as blocks/entities in the current FOV and data equivalent to the F3 screen." and "Update 2025-09-29: Methodology: Hardcoded or rule-based bots are allowed; machine learning is not required." — [Manifold 2028](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL)
- Creator comments: on inputs, "It's definitely not just video streams, as audio streams are definitely also allowed. But I don't want to definitely say there isn't more than those two"; "humans having access to ninjabrain is a sufficient condition for the AI having access to it. I don't see an issue with mods that provide block in-view block information or similar."; "The AI system can use scaffolds that make use of information accessible to it (but it can't xray or something like that) to eg navigate an environment"; "hardcoded is allowed, so is not using ML, yeah". Completion is per RSG rules (a commenter quotes the rulebook: "The run is considered completed once the credits sequence of the game begin after entering the exit end portal."). — [Manifold 2028 comments](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL)
- Commenter calour on a prior hard-coded bot that beat the game: it had "being able to see all blocks in render distance, including anything hidden. (not allowed for this market)", "took ~3hrs iirc (also not allowed)", and its framework "can do things like place blocks in midair (also not allowed)". Disagreement: Ben S and Isaac King argued "AI" should imply a neural network / not a 95% hard-coded bot; the creator overruled ("I don't see why we would exclude non-learning methods"). — [Manifold 2028 comments](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL)
- Sept 2026 comments: "Why did this suddenly spike to 80%?" (Sep 20); reply linking Ronak Malde's Jev+Astra post (Sep 21); Ben S: "very much not a random seed lol" (Sep 21). No comment in either market mentions the Vals run. — [Manifold 2028 comments](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL)
- 2029 market comment for scale: "a 10-minute time would make it number 268 on the speedrun leaderboard today. That's out of 799 active runners, or 8870 total runners." (Aug 2025) — [Manifold 2029](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10)
- Related markets listed by commenters: before-2026 (calour), before-2027 (Bayesian), and Isaac King's harder "under 7 minutes" variant. — [Manifold 2028 comments](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL)

### Inferences
- A qualifying system may be far more structured than the Vals harness: a Mineflayer-style or mod-fed agent with FOV-limited block/entity data, F3 data, Ninjabrain, hard-coded routines and no ML requirement is allowed, provided there is no x-ray (hidden blocks), no out-of-FOV world knowledge, no game-time slowing, no physically illegal actions (e.g., mid-air placement), a truly random unseen seed, and standard RSG settings.
- The Jev+Astra 8:43 run fails on at least the seed requirement (fixed seed with supplied coordinates) and, per its README, on visibility ("can see blocks in loaded chunks" goes beyond FOV) and, per the community note, on difficulty (Peaceful). It demonstrates the control-speed half of the problem, not the unseen-world half.
- The Vals run shows the opposite half: unseen world, honest pixels, but two to three orders of magnitude too slow. Meeting the market needs the hybrid architecture's speed with the Vals run's generality about the world, plus explicit safeguards against the stall failure (which matters less in a 10-minute run than in a 141-hour one, but resets are free only if the pipeline can run many seeds).

### Gaps
- The exact RSG version/category the creator would accept (e.g., 1.16.1 vs any version) is not pinned beyond "Must be Java version" and "generally follow the Minecraft RSG rules"; ambiguous rules are left to "uninvolved persons" at resolution.
- Whether a mod exposing all blocks in loaded chunks within FOV but occluded (behind walls) counts as "x-ray" is not explicitly settled; the creator's wording ("blocks/entities in the current FOV", "can't xray") suggests occluded blocks are disallowed.
