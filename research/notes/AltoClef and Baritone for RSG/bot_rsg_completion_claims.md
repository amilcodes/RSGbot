# Claims that a bot, script, TAS or AI has beaten Minecraft: Java Edition on a random seed (2019 to 2026-10-06)

Research date: 2026-10-06. This file catalogues claims, not prior design notes. It builds on `../Minecraft RSG AI agent design/scripted_bots_and_harness_tooling.md` (altoclef task tree, Baritone internals), `../Minecraft RSG AI agent design/jev_astra_and_claude_mcp_harness_teardown.md` (Jev+Astra and Mine AI MCP teardowns) and `../Minecraft RSG AI agent design/vals_ai_astra_minecraft_run.md` (Vals run). It does not repeat their detail.

**Three tests, applied to every claim:**
- **(a) Random seed, any means**: a fresh world with a seed the operator did not choose or scout, finished (dragon killed / credits) by software with no human gameplay help after the start. Privileged state, mods and API control are allowed.
- **(b) RSG Glitchless rules**: (a), plus the speedrun.com / MCSR Random Seed Glitchless rules: vanilla client with only whitelisted mods, no macros (rule A.10.4), no console commands (A.3.5), no information about the world "in any way other than exploration", non-Peaceful, no cheats such as keepInventory.
- **(c) Pixels + keyboard/mouse**: (a), with the agent seeing only rendered frames (plus at most what F3 shows) and acting only through keyboard/mouse events, including the GUI cursor.

**Evidence grades:** **V** = video of the full run plus logs or data; **v** = video only, from the claimant; **D** = claimant's text only (README, video description, tweet); **S** = secondary or aggregator summary only; **?** = outcome not documented.

YouTube metadata (titles, publish dates, lengths, descriptions, comments) was read directly from the YouTube watch-page JSON on 2026-10-06. Manifold data came from the Manifold public API. Speedrun.com categories came from its v1 API.

---

## 1. What claims exist, 2019 to 2026-10-06? (catalogue)

### Takeaway
I found about 30 relevant claims. They fall into five families:
1. Scripted AltoClef/Baritone runs on random seeds (2021-2025). These are the only completions with zero human input that are clearly on random seeds.
2. LLM-plus-protocol-bot completions (Aug-Oct 2026). Every documented one is on a set seed, had human help, or does not disclose its seed.
3. Human-in-the-loop or staged LLM videos (2024-2025).
4. Human-authored TASes, one of them on a random seed.
5. Parodies and simulations.

No claim in any family is a completion from pixels with keyboard and mouse.

### Cited Findings

**Family A: scripted AltoClef/Baritone runs (state-reading Fabric client mod, Baritone pathing)**

| # | Date (published) | Who / software | Version | Seed | Difficulty / settings | Human input | Time | Evidence |
|---|---|---|---|---|---|---|---|---|
| A0 | 2020-06-19 | Lingua, Baritone plus human | n/s | n/s | n/s | **Yes**: "Baritone did most of the work, however, it wasn't used for killing blazes and other mobs" | n/s ("took upwards of 40 mins to record") | v — [YouTube rXSVLg44kcs](https://www.youtube.com/watch?v=rXSVLg44kcs) |
| A1 | Run 2021-05-24; video 2021-05-31 | TacoTechnica, original altoclef | n/s in description | **Random** ("Random Seed") | n/s | None after one fixed start command; a spectator account on a separate PC (author calls it "a gray area") | Video 3:35:02; "ninth attempt streamed live", "24 total hours of streaming" | v — [YouTube baAa6s8tahA](https://www.youtube.com/watch?v=baAa6s8tahA); repo: "first bot to beat Minecraft fully autonomously on May 24, 2021" — [gaucho-matrero/altoclef](https://github.com/gaucho-matrero/altoclef) |
| A2 | 2021-12-14 | K0shachiya, altoclef | 1.17.1 | n/s | n/s | n/s | Video 2:56:22, titled "My best bot% 1.17.1 attempt so far" (completion not stated) | v? — [YouTube 6hEiIyXInk8](https://www.youtube.com/watch?v=6hEiIyXInk8) |
| A3 | 2022-01-07 | badpiggies007, altoclef | n/s | **Random** ("the seed was random") | **Easy, keepInventory ON** | n/s | **2h 25m 56s** | v — [YouTube rxOMSFnfAEU](https://www.youtube.com/watch?v=rxOMSFnfAEU) |
| A4 | 2022-01-22 | badpiggies007, altoclef | n/s | Random | Easy, keepInventory ON | n/s | 2h 35m 48s | v — [YouTube D4pRiR248AM](https://www.youtube.com/watch?v=D4pRiR248AM) |
| A5 | 2022-04-03 | MarvionKirito, own altoclef edits (smoker, iron gear before diamond) | n/s | n/s | n/s | Title says "with no deaths and human interaction" (ambiguous wording) | Video 1:53:08 | v — [YouTube -1q7fzfLZog](https://www.youtube.com/watch?v=-1q7fzfLZog) |
| A6 | 2022-11-27 | K0shachiya, Marvion branch | 1.19.2 | n/s | n/s | n/s | **1:35:42** | v — [YouTube xbKYsB8l73A](https://www.youtube.com/watch?v=xbKYsB8l73A) |
| A7 | 2023-03-07 | MCBYT, altoclef with the "gamer" task modified "to skip some things" | n/s | "Decent seeds" per an aggregator transcript summary | n/s | Race video, not a single-take run | 2:06:07 per the aggregator | S/v — [YouTube 70gs0E4yb8g](https://www.youtube.com/watch?v=70gs0E4yb8g) (pinned creator comment); [sdxlturbo transcript summary](https://sdxlturbo.ai/blog-i-taught-an-ai-to-speedrun-minecraft-it-made-history-53223) |
| A8 | 2023-03-30 | K0shachiya, Marvion branch | 1.19.2 | n/s | n/s | "*almost* by itself", i.e. some human input implied | Video 1:41:14 | v — [YouTube sJboJQJU-qI](https://www.youtube.com/watch?v=sJboJQJU-qI) |
| A9 | 2023-05-27 | xercer (cylvin), Marvion fork | 1.19.2 | **RSG** per title "(RSG) Bot%" | n/s | None claimed | **1:09:14**, plus a "1hr 3min" follow-up whose video (dxbuIJAGlAg) is no longer retrievable | v — [YouTube 7kAmOTcxDnk](https://www.youtube.com/watch?v=7kAmOTcxDnk) |
| A10 | 2023-12-11 | xercer, AltoClef/Baritone plus "only ... the allowed mods for speedrunning" | Fork links for 1.20.1 / 1.19.4 / 1.18.2 | **Random** ("on a random seed") | n/s | "without ANY human interaction or intervention" | **Under 1 hour** (video 59:00). "One of eight other runs that were completed somewhat quickly, the next fastest being a 1h 4m run" | v — [YouTube l7LzfHnyiUM](https://www.youtube.com/watch?v=l7LzfHnyiUM) |
| A11 | 2024-06-22 | "Video Maker", JustaSqu1d gist | 1.20.6 | n/s | n/s | n/s | **54:27** | v — [YouTube lHXIN3AWwJk](https://www.youtube.com/watch?v=lHXIN3AWwJk) |
| A12 | 2024-07-20 | jlillas, original altoclef | 1.18.2 | Random (title "Random Seed Any%"; description copies TacoTechnica's Bot% rules) | n/s | Bot% rules claimed | Stream 5:35:35 | v — [YouTube 0I1oYiQXbf0](https://www.youtube.com/watch?v=0I1oYiQXbf0) |
| **A13** | **2024-07-29** | **xercer, MiranCZ altoclef fork** | **1.17.1**, mods from mods.tildejustin.dev (the MCSR legal-mod site) | Not stated in the description. Title says "Bot% WR", and Bot% is a random-seed category by its author's definition. A commenter asked "seed?" and got no answer | n/s | None claimed | **31:04**. Also "I got a 44m run not long before this as well. It all depends on luck" | v — [YouTube AQcNnlkcB5Y](https://www.youtube.com/watch?v=AQcNnlkcB5Y) |
| A14 | 2025-02-26 | Jaro Gaming, altoclef "gamer mode" | n/s | n/s | n/s | n/s | Video 1:03:17 | v — [YouTube S_YJukn0il8](https://www.youtube.com/watch?v=S_YJukn0il8) |
| A15 | 2025-04-17 | Villylily, "Minecraft Ai speed run (random seed)" | n/s | Random (title) | n/s | n/s | 2:12:49 stream; **outcome not stated** (description "UwU") | ? — [YouTube UmJ51jVcBHk](https://www.youtube.com/watch?v=UmJ51jVcBHk) |
| A16 | 2025-04-19 | Virtual Ventures, "AltoClef mod BEATS the game!" | n/s | n/s | n/s | n/s | Stream 1:06:45 | v — [YouTube 9Zs2PP0UEp4](https://www.youtube.com/watch?v=9Zs2PP0UEp4) |
| A17 | 2025-06-06 | xXiloveemblemsXx, MiranCZ fork | n/s | n/s | n/s | n/s | "under 2 HOURS" (video 1:38:56) | v — [YouTube tEWcipIQuUM](https://www.youtube.com/watch?v=tEWcipIQuUM) |
| A18 | 2026-07-12 | ReallyDiamond, "Bot/AI Beats Minecraft \| Random Seed \| Day 1" | n/s | Random (title) | n/s | n/s | 40:55 "Day 1" stream; **no completion shown** | ? — [YouTube BLxgINT1lKA](https://www.youtube.com/watch?v=BLxgINT1lKA) |

- The informal "Bot%" ruleset all of these runs point to is the one TacoTechnica wrote in 2021. It is "Mostly the same as Any% Random Seed Glitchless". Its main terms:
  - Zero human input after world load, except ONE fixed command (the same across all runs) that starts the timer.
  - Any later human input is an automatic reset.
  - Time ends at the credits screen.
  - Human input includes "controller, networking sockets, webcam, whatever".
  - "The bot should be able to connect to an unmodified vanilla server and complete a run on said server."
  
  He also wrote that it is "AI in the sense that skyrim NPCs are AI", not machine learning — [TacoTechnica video description](https://www.youtube.com/watch?v=baAa6s8tahA). jlillas reused the same rules text in 2024 — [YouTube 0I1oYiQXbf0](https://www.youtube.com/watch?v=0I1oYiQXbf0).
- Before his run, TacoTechnica wrote: "This bot can beat Minecraft completely on its own from a fresh survival world ... As far as I know, nobody has ever programmed a bot that can do this yet" (2021-05-21) — [YouTube q5OmcinQ2ck](https://www.youtube.com/watch?v=q5OmcinQ2ck). I found no earlier full-game bot completion from 2019-2020. The only earlier Baritone "speedrun" video (A0) had a human doing the mob kills.
- xercer on the sub-1-hour run: "There is a LOT of time to save ... I believe sub 50 is easily possible with the right seed and *maybe* sub 40. Getting a sub 30 would need A LOT of coding ... like navigating and using a bastion or not needing to get armor". Its chapters show the casual route: beds first, hay bales for food, shield, diamonds and gold for gear, lava-pool portal, Enderman hunting for pearls (28:25 to 41:30), fortress, triangulation, then a Nether trip to build a second portal at the stronghold — [YouTube l7LzfHnyiUM](https://www.youtube.com/watch?v=l7LzfHnyiUM).
- A commenter on the sub-1-hour run advised turning off "render distance manipulation" (the run used a setting that changes render distance). Another wrote "would be interesting if it wasn't able to find ore through walls" — [YouTube l7LzfHnyiUM comments](https://www.youtube.com/watch?v=l7LzfHnyiUM).
- The original altoclef author endorsed the MCBYT video's bot modifications in a comment ("you've also gone out of your way to modify the bot's code to make it run faster") — [YouTube 70gs0E4yb8g comments](https://www.youtube.com/watch?v=70gs0E4yb8g).

**Family B: LLM or learned agents (2024-2026)**

| # | Date | Who / system | Version / server | Seed | Difficulty / settings | Interface | Human input | Time | Evidence |
|---|---|---|---|---|---|---|---|---|---|
| B1 | 2024-09-30 | Wifies with Emergent Garden's Mindcraft bots (GPT, Claude, Gemini racing) | n/s | n/s | n/s | LLM issues Mindcraft commands; Mineflayer plays | **Yes**: the bots were steered through chat (Emergent Garden: "you don't have to /msg them all the time"); a commenter calls the video "partially staged" | n/s | v — [YouTube 1Sf437NKUPs](https://www.youtube.com/watch?v=1Sf437NKUPs) |
| B2 | 2025-09-21 | Emergent Garden, "Can AI (actually) beat Minecraft?" (Mindcraft update) | n/s | n/s | n/s | Mineflayer | n/a | **No completion**. Chapter "Building Nether Portals" | v — [YouTube Wh4abvcUj8Q](https://www.youtube.com/watch?v=Wh4abvcUj8Q) |
| B3 | 2025-12 (article 2025-12-09) | Neuro-sama (Vedal) with humans Vedal, Filian and Crelly | n/s | n/s | **Hardcore**, co-op | LLM VTuber; commenters suspect Mineflayer | **Yes**: four-player co-op. "Vedal and Filian were able to land enough hits on the Ender Dragon that it died" | ~7-hour final stream | S — [Yahoo/GameSpot](https://tech.yahoo.com/gaming/articles/ai-vtuber-neuro-sama-finally-133700251.html); Mineflayer suspicion — [comment on Wh4abvcUj8Q](https://www.youtube.com/watch?v=Wh4abvcUj8Q) |
| B4 | 2026-08-31 | "Long Live Lumina", a local LLM fine-tuned as a VTuber | n/s | n/s | **Hardcore** | **n/s** ("how my AI makes decisions" video promised) | "no human interaction" claimed | ~50-hour stream; only a 1:46:15 VoD survives ("youtube doesn't save VoD for a stream more than 12 hours") | v (partial) — [YouTube Xp9Yzxl0ZqU](https://www.youtube.com/watch?v=Xp9Yzxl0ZqU) |
| B5 | 2026-09-15 | AI Bengineering, Claude Opus 5 via Mine AI MCP (forked Mineflayer) | 1.21.4 vanilla server | **97996358**, a developer-pinned default. How it was picked is undocumented | **Normal**. keepInventory OFF (death dropped items, recovered by a tool) | MCP tools over Mineflayer; whole-loaded-chunk block scans | None after the prompt; an operator-level spectator was present | **3:56:51** wall clock | **V** — [HF dataset](https://huggingface.co/datasets/aibengineering/beat-the-game-minecraft); stream "Third day of attempting" — [YouTube ZjtwWEfFVFY](https://www.youtube.com/watch?v=ZjtwWEfFVFY) |
| B6 | 2026-09-20 | Ronak Malde, Jev + Astra | 1.16.5 vanilla server + Mineflayer | **Fixed, pre-surveyed seed** 8398967436125155523 (village, 21 obsidian in chests, naturally active End portal) | **Peaceful** | Structured state; "Known seed coordinates are supplied" | None at run time; the route was written offline | **8:43.3** | D/V (self-verified) — [rmalde/minecraft-agent](https://github.com/rmalde/minecraft-agent) |
| B7 | 2026-09-08 to 15 | Vals AI, GPT-6 Astra | n/s | n/s | Normal Survival, **keepInventory ON** | **Pixels + keyboard/mouse** ("pure computer use") | n/s | **Failed** after 141 h: 6 blaze rods and 3 pearls lost to a creeper | D — [Vals AI on X](https://x.com/ValsAI/status/2099975438886207798) |
| B8 | 2026-09-19 | Long Live Lumina, second run | n/s | n/s | Hardcore | n/s | "no human interaction" (implied) | Video 2:28:17 | v — [YouTube cDX6a6VaAKE](https://www.youtube.com/watch?v=cDX6a6VaAKE) |
| B9 | Run 2026-09-27 to 10-03; video 2026-10-04 | "Nixi" AI VTuber (24/7 Twitch bot) | **1.21.4 Paper server** | **Random** | **Easy, keepInventory ON** | "Software plays the game"; interface not stated | **Yes, logged**: "her operator crafted one stone pickaxe while fixing a bug. Twice the operator reset the dragon's flight when it got stuck circling". Code also changed mid-run ("the bow-aim fix just before the final fight") | **150 h 56 min**, 179 deaths | v/D — [YouTube 0J25M6Q22ks](https://www.youtube.com/watch?v=0J25M6Q22ks) |

- Mine AI MCP details are in the earlier teardown and are not repeated here. One point matters for classification: the seed is a default value in the compose file, and there is no evidence that it was drawn at random for this run — [teardown notes](../Minecraft%20RSG%20AI%20agent%20design/jev_astra_and_claude_mcp_harness_teardown.md), [HF dataset](https://huggingface.co/datasets/aibengineering/beat-the-game-minecraft).
- Jev+Astra's own README calls it "structured-state control, not control from screenshots or individual key presses", and a verified human run on the same seed took 2m54.545s — [rmalde/minecraft-agent](https://github.com/rmalde/minecraft-agent). A Manifold commenter: "very much not a random seed lol" — [Manifold](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL).
- The repository has a single commit (2026-09-20) and no later random-seed or Easy-difficulty success — [GitHub commits API](https://api.github.com/repos/rmalde/minecraft-agent/commits).

**Family C: partial or staged dragon kills and in-progress projects (not completions)**
- Yanniway (Reddit, date not retrieved) posted a 47-second video of a bot fighting the dragon in the End with "live commands" and beds. It shows the End fight only, not a full game — [Sportskeeda (via search summary)](https://sportskeeda.com/minecraft/news-minecraft-redditor-uses-bot-kill-ender-dragon).
- Parallelized Planning-Acting (arXiv 2503.03505, 2025), multi-agent Mineflayer: agents "were equipped with standardized combat resources, including a full set of diamond armor ... bow and arrows", were "teleported to designated combat locations", and the dragon was spawned. 20 agents: 100% success in 2.9 min; 3 agents: 0%. The paper calls the dragon "unachievable with current methods to the best of our knowledge" and does not mention altoclef — [arXiv 2503.03505](https://arxiv.org/html/2503.03505v2).
- furrywall/mindcraft PR #1 (2026-10-04, Claude Opus 5.5 co-authored): "Fresh-End runs end to end with the final code killed the dragon with no deaths in 12.1 minutes". The test starts in the End with pre-positioned gear on a 1.21.6 server and is triggered by `!fightEnderDragon` — [furrywall/mindcraft PR #1](https://github.com/furrywall/mindcraft/pull/1).
- MC Autopilot (Plrlr, created 2026-09-26): a Fabric mod + Baritone in `legitMine` mode with a learned re-ranker; "No language model plays the game" in the self-play loop; random seeds, Easy. In 160 full natural runs (gens 158-177, 2026-10-04): iron tools 81%, diamond pickaxe 10%, Nether entered 4%. "Furthest so far: a blaze rod". "No run has reached milestone 9 (ender pearls) or later" — [Plrlr/mc-autopilot](https://github.com/Plrlr/mc-autopilot).
- SeekerCraft's tagline is "An LLM-driven Minecraft bot that beats the Ender Dragon", but its own progress table (v1.6.3, 2026-09-25) lists the dragon tier as "pending" and the Nether tier as "in progress" — [XJungit/seeker-craft](https://github.com/XJungit/seeker-craft).
- Cloudflare's Clef decision models (released 2026-10-01) were pitched as a "Better Open Source Jev". I found no Minecraft run with Clef — [CoderOne video](https://www.youtube.com/watch?v=5Dk3QDvy_WY), [madewithjev.com X-post index (only the 8:43 Jev+Astra Minecraft post)](https://madewithjev.com/x-posts).
- Dedalus Minecraft MCP (60+ tools): "no claims" of a dragon kill — [glama.ai listing](https://glama.ai/mcp/servers/jpi76jooxr).

**Family D: TAS (human-authored with tools; not autonomous)**
- **DefaultBTW, "Minecraft's first ever random seed TAS"** (2023-06-27), 1.16.1, **7:23**. Rules he set: "a normal RSG any% run, but you can use the tickrate changer and RNG manipulation"; "Loadstates and savestates aren't allowed because I think that takes away the point from it being a random seed"; no commands. Seed 6819347644110169224. LoTAS was used for slowdown, and RNG-manipulation datapacks for flint, blaze rods and barters. The description also says, in its generic TAS explainer, "I play the run in about 15 to 25 sections". That contradicts the no-savestates rule, so the cut structure is unclear — [YouTube 0MDHZ_KujZM](https://www.youtube.com/watch?v=0MDHZ_KujZM).
- HanabiYaki, "Minecraft RSG World Record Seed Beaten in 88 Seconds [TAS]" (2025-06-13): lowkey's WR seed replayed as a set-seed TAS, 1:29.917, 29 savestates, about 21 hours of work, LoTAS tickrate changes — [YouTube _c0aVjjDnAU](https://www.youtube.com/watch?v=_c0aVjjDnAU). Set seed (the seed was known), so not random.
- TAS tools are input aids for humans: LoTAS has a tickrate changer, savestates and RNG manipulation, and TASmod records and replays inputs — [TASmod](https://github.com/MinecraftTAS/TASmod), [LoTAS](https://github.com/MinecraftTAS/LoTAS).

**Family E: parodies, simulations, clickbait (no evidence of an automated completion)**
- RedLogic, "Running Minecraft Until It Beats Itself" (2026-09-06, 7.2M views): "I built a custom simulation ... I simulated billions of years" of mob chain reactions. This is a simulation thought experiment, not a bot run — [YouTube 9t2fV52jMA8](https://www.youtube.com/watch?v=9t2fV52jMA8).
- TheApocalypseAttack, "Minecraft's FIRST AI speedrun | MC AI WR! 5:52.52" (2026-03-04): the description is only hashtags, including #GamingParody and #SatiricalGaming. No method or evidence — [YouTube h0X6MZ6gh5E](https://www.youtube.com/watch?v=h0X6MZ6gh5E).
- Braden Boyko, "AI Minecraft Speedrun World Record" (2024-11-12, 2:06 long, 688k views): no method or evidence — [YouTube eFAswyUJGkw](https://www.youtube.com/watch?v=eFAswyUJGkw).

### Inferences
- The 2021-2025 AltoClef runs are numerous, independent (at least eight uploaders) and consistent. That makes "a scripted bot has finished random seeds with zero human input" well established, even though each video is self-published.
- The 2026 "WORLD FIRST" framing (AI Bengineering's stream title, Vals's "further than any AI system", the Parallelized Planning-Acting paper's "unachievable") ignores altoclef. It is only defensible if "AI" means a learned or LLM decision-maker.
- Among LLM-driven completions, every candidate random-seed one fails another condition:
  - Nixi: logged human help, keepInventory, live code fixes.
  - Lumina: seed, interface and full footage undisclosed.
  - Mine AI MCP: developer-pinned seed.
  - Jev+Astra: pre-scouted Peaceful seed.
- Ordered by date, the self-reported AltoClef records are 3:35 video (2021) → 2:25:56 (2022) → 1:35:42 (2022) → 1:09:14 (2023-05) → <59:00 (2023-12) → 54:27 (2024-06) → 31:04 (2024-07). After that, I found no faster bot run through 2026-10-06.

### Gaps
- None of the AltoClef videos publishes logs or a seed number. Their "random seed" status rests on the uploader's word, and for A13 (31:04) only on the "Bot%" label.
- The 2021 run's bot-recorded in-game time is not in text. The description says "the title is the actual time, recorded by the bot itself", but the current title has no time.
- The exact time of the December 2023 sub-1-hour run is not in its description. The video runs 59:00.
- Lumina's and Nixi's interfaces (Mineflayer, AltoClef, mod or pixels) could not be checked. nixivt.com was blocked by the network filter here; Lumina promised an explanation video that I did not find.
- I could not retrieve Reddit threads directly. The Yanniway post date and details come from a Sportskeeda search summary only.
- I found no Metaculus question on Minecraft dragon kills or speedruns.

---

## 2. How does each claim classify against (a) random seed by any means, (b) RSG Glitchless rules, (c) pixels + keyboard/mouse?

### Takeaway
A handful of AltoClef runs meet (a), of which only xercer's two runs (1:09:14 and the December 2023 sub-1-hour) and TacoTechnica's 2021 run are also on default settings. Nixi meets everything in (a) except "no human help". No claim meets (b) or (c). (b) fails for every bot by definition, because macros, unlisted mods and non-exploration information are banned. (c) fails because every completion read structured game state, and the only pixel-and-keyboard agent with a full-game attempt (GPT-6 Astra) did not finish.

### Cited Findings

**Rules used for (b)**
- MCSR rules v7:
  - "Macros are not allowed to be triggered during a run", except window-resize and toggle-sprint macros (A.10.4).
  - "You must not use console commands during the run" (A.3.5).
  - Only Fabric mods in the legal-mods repository are allowed (A.8.5) — [MCSR rules](https://www.minecraftspeedrunning.com/public-resources/rules).
- Speedrun.com RSG: no mod or software that can "obtain information about the world in any way other than exploration in the created world" — [speedrun.com mc categories (API)](https://www.speedrun.com/api/v1/games/mc?embed=categories).
- Speedrun.com has no bot, AI or TAS category for Minecraft Java. On 2026-10-06 the main board (`mc`) listed 13 categories, Category Extensions (`mcce`) 24 and Unofficial Category Extensions (`mc_juice`) 23, with no bot/AI/TAS category name or rule. The only macro allowance found was in mcce "Scout and Route Glitchless", for scouting commands only — [mc](https://www.speedrun.com/api/v1/games/j1npme6p/categories), [mcce](https://www.speedrun.com/api/v1/games/nd2e9erd/categories), [mc_juice](https://www.speedrun.com/api/v1/games/m1mnjexd/categories).
- Altoclef finds structures and ores by scanning loaded-chunk data, not line of sight (e.g. `getBlockScanner().distanceToClosest(Blocks.NETHER_BRICKS)`). Baritone mines with "X-Ray" unless `legitMine` is set — [scripted bots notes](../Minecraft%20RSG%20AI%20agent%20design/scripted_bots_and_harness_tooling.md), [Baritone Settings.java](https://github.com/cabaletta/baritone/blob/master/src/api/java/baritone/api/Settings.java).

**Classification table** (Y = meets, N = fails, ? = undetermined)

| Claim | (a) random seed, any means | (b) RSG rules | (c) pixels + KB/M | Main reasons |
|---|---|---|---|---|
| A1 TacoTechnica 2021 (~3.5 h) | **Y** (random; spectator "gray area") | N | N | Bot = macro; chunk-scan perception; mod not whitelisted |
| A3/A4 badpiggies 2022 (2:25:56 / 2:35:48) | **Y, with caveats** (random, but keepInventory ON, Easy) | N | N | keepInventory is a cheat setting under RSG; plus bot reasons |
| A6, A11, A14, A16, A17 (1:35:42; 54:27; 1:03:17; 1:06:45; <2 h) | ? (seed not stated) | N | N | Same as A1 |
| A9 xercer 1:09:14 (2023) | **Y** (labelled RSG) | N | N | Same as A1 |
| A10 xercer <59:00 (2023) | **Y** (labelled random seed; "only ... allowed mods for speedrunning, and the AltoClef/Baritone mods") | N | N | AltoClef/Baritone are unlisted mods and macros; X-ray-equivalent info |
| A13 xercer 31:04 (2024) | **Probably Y** (labelled Bot%; seed provenance undocumented) | N | N | Same as A10 |
| A0, A5, A8, A12 | A0 N (human killed mobs); A5 ?; A8 N? ("almost by itself"); A12 Y (stream, random) | N | N | |
| A7 MCBYT 2:06:07 | ? ("decent seeds", modified task) | N | N | |
| B1 Wifies Mindcraft race | N (human chat steering, "partially staged") | N | N | Mineflayer |
| B3 Neuro-sama | N (humans killed the dragon) | N | N | Co-op |
| B4/B8 Lumina | ? (seed undisclosed) | N | ? (interface undisclosed; Hardcore) | Unverifiable |
| B5 Mine AI MCP / Opus 5 (3:56:51) | **N** (developer-pinned seed 97996358; otherwise no human input, Normal, no keepInventory) | N | N | Mineflayer protocol bot; loaded-chunk scans |
| B6 Jev+Astra (8:43.3) | **N** (pre-surveyed fixed seed, Peaceful, coordinates supplied) | N | N | Peaceful is excluded from RSG; set seed |
| B7 Vals GPT-6 Astra | N (did not finish) | N | **N, but only because it did not finish**: interface was pixels + KB/M | keepInventory ON |
| B9 Nixi (150 h 56 m) | **N, near miss**: random seed but three logged human assists and mid-run code fixes; keepInventory ON, Easy | N | ? | |
| D1 DefaultBTW random-seed TAS (7:23) | N (human-played TAS) | N (tickrate slowdown, RNG manipulation) | n/a | Not automated |
| D2 HanabiYaki 1:29.917 TAS | N (set seed, human TAS) | N | n/a | |

**How prediction markets classify these runs**
- AdamK's "Will an AI Minecraft Agent defeat the Ender Dragon before 2024?" requires a "fully autonomous AI system" winning in under 150 in-game minutes in at least 1% of runs, using "only observational data ... a human player would be able to see ... (including the debug screen)". It resolved NO.
  - Commenter kenakofer pointed out that the Baritone/altoclef bot "beat the Ender dragon in 2021 in over 3 hours, not within your 150 minute time limit" and "uses chunk data as an input ... similar to a human using x-ray textures" — [Manifold 2024 market](https://manifold.markets/AdamK/will-an-ai-minecraft-agent-defeat-t).
- The 2025 version resolved NO. Its creator confirmed "Random seed" and said that "observation/action spaces roughly as low-level as Voyager" (Mineflayer) are acceptable — [Manifold 2025 market](https://manifold.markets/AdamK/will-an-ai-minecraft-agent-defeat-t-a3b3eb99c337).
- The 2026 version resolved NO on 2026-01-04. It added: "A deep learning system must be the primary decision-making entity" — [Manifold 2026 market](https://manifold.markets/AdamK/will-an-ai-minecraft-agent-defeat-t-CPpOcyROzc).
- The 2027 version (72.9% on 2026-10-06) added "evaluation runs must be performed using random seeds" (2026-09-08) and "Using the keepInventory game rule is disqualifying" (2026-09-12).
  - Commenter Terminator2 (2026-09-18) on Mine AI MCP: "It does not resolve this market. 00:43:30 → 04:40:21 UTC is 236 minutes against the 150-minute bar, and seed 97996358 is set, not random" — [Manifold 2027 market](https://manifold.markets/AdamK/will-an-ai-minecraft-agent-defeat-t-609shENQnu).
- Bayesian's "AI beats Minecraft (RSG) in under 10 minutes" markets allow scaffolds, Ninjabrain and mods that expose "blocks/entities in the current FOV and data equivalent to the F3 screen". They forbid slowing game time, human help and seed reverse-engineering. Prices on 2026-10-06:
  - before 2027: 11.3%
  - before 2028: 71.8%
  - before 2029: 87.9%
  - "before 2026" (calour's market) resolved NO on 2026-01-02
  - Isaac King's "under 7 minutes before 2028": 20.3%
  - "RSG no-reset average below 25 min (50 games) before EOY 2028": 21.8% — [2027](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-qQucd9UICy), [2028](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-z56AZNtIyL), [2029](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10), [2026](https://manifold.markets/calour/ai-beats-minecraft-rsg-in-under-10-UCNSznn0UP), [7 min](https://manifold.markets/IsaacKing/ai-beats-minecraft-rsg-in-under-7-m), [no-reset](https://manifold.markets/Bayesian/minecraft-rsg-noreset-average-time)
- A commenter on the 2028 market said the earlier hard-coded bot could see "all blocks in render distance, including anything hidden (not allowed for this market)" and "took ~3hrs" — [vals notes citing Manifold](../Minecraft%20RSG%20AI%20agent%20design/vals_ai_astra_minecraft_run.md).
- A March 2026 comment on the 2027 RSG market asks whether a scaffold may hold "a hard-coded macro that plays out a bastion route?". No resolution was posted — [Manifold 2027](https://manifold.markets/Bayesian/ai-beats-minecraft-rsg-in-under-10-qQucd9UICy).

**Press framing**
- Tech Insider (2026-09) wrote that "real AI agents still cannot beat Minecraft at all" — [Tech Insider (via search summary)](https://tech-insider.org/ai-minecraft-rsg-speedrun-manifold-odds/). This is true only if "AI agent" excludes scripted bots and the 2026 set-seed runs.
- MakeUseOf described Jev as controlling "WASD, space, click, mouse", which is contradicted by the repo's "structured-state control" — [MakeUseOf](https://www.makeuseof.com/astra-and-jev-kill-ender-dragon-in-minecraft/), [rmalde/minecraft-agent](https://github.com/rmalde/minecraft-agent).

### Inferences
- (b) cannot be met by any automated system under the human ruleset as written: the macro and unlisted-mod bans apply whatever the perception channel. Any "AI RSG" claim has to state its own adapted ruleset. The community precedents are TacoTechnica's Bot% (zero human input, any client-side information) and Bayesian's Manifold rules (FOV and F3-equivalent information only, no seed tricks, no slowdown). Under Bayesian's adapted rules, no existing completion qualifies either: AltoClef reads hidden blocks, and all completions are slower than 10 minutes.
- The cleanest (a) completions are scripted, not learned. A learned or LLM decision-maker has not yet produced a documented zero-help completion on a seed nobody chose (Nixi had help; Lumina is undisclosed). This is exactly the gap the AdamK 2027 market and the RSG markets are pricing.
- keepInventory appears in three otherwise notable runs (badpiggies, Vals, Nixi). It is an easy thing to check, and a frequent disqualifier for (a)-strict and (b).

### Gaps
- No moderator or community-leader statement from speedrun.com or MCSR about AI or bot runs was found. Searches for speedrun-moderator reactions to Jev+Astra returned only press and the claimants' own pages.
- Whether the Mine AI MCP seed had been played or inspected before the run is undocumented. The stream is labelled "Third day of attempting".

---

## 3. Conclusions: has any automated system beaten Minecraft on a random seed, under RSG rules, or from pixels? What is the fastest automated random-seed completion?

### Takeaway
- **Random seed, any means: yes, since 24 May 2021.** AltoClef beat a random seed with zero human input after one start command. Several independent AltoClef users have repeated this through 2025.
- **Under RSG Glitchless rules: no.** No automated run has done it, and as the rules are written none can, because automation is a banned macro and the bots use non-whitelisted mods and non-exploration information.
- **From pixels with keyboard/mouse: no.** The furthest pixel-and-keyboard agent, GPT-6 Astra, reached a Nether fortress and collected 6 blaze rods and 3 pearls in 141 hours with keepInventory on, then failed.
- **Fastest automated random-seed completion on record:** 31:04 by xercer's MiranCZ-fork AltoClef (2024-07-29, 1.17.1), self-published video, with the seed's randomness implied by the "Bot%" label only. The fastest run explicitly described as "on a random seed" is xercer's sub-1-hour run (2023-12-11, video 59:00).
- **Fastest LLM-driven completion:** 3:56:51 (Claude Opus 5 via Mine AI MCP, developer-pinned seed). The 8:43.3 Jev+Astra run is set-seed, pre-scouted and Peaceful, so it does not count as random seed.

### Cited Findings
- The first autonomous random-seed completion is dated 2021-05-24, with the video "Random Seed", "ninth attempt", zero-human-input rules — [gaucho-matrero/altoclef](https://github.com/gaucho-matrero/altoclef), [TacoTechnica video](https://www.youtube.com/watch?v=baAa6s8tahA).
- Independent repeats with random seeds stated:
  - 2h25m56s (Easy, keepInventory) — [badpiggies007](https://www.youtube.com/watch?v=rxOMSFnfAEU)
  - 1:09:14 RSG — [xercer](https://www.youtube.com/watch?v=7kAmOTcxDnk)
  - under 1 hour, "on a random seed, without ANY human interaction" — [xercer](https://www.youtube.com/watch?v=l7LzfHnyiUM)
  - 1.18.2 Random Seed Any% stream — [jlillas](https://www.youtube.com/watch?v=0I1oYiQXbf0)
- Fastest bot time: "Unbelievable Minecraft Bot Speedrun in 31:04 [Bot% WR]", MiranCZ altoclef, mods from the 1.17.1 legal-mods site, "I got a 44m run not long before this as well. It all depends on luck" — [xercer](https://www.youtube.com/watch?v=AQcNnlkcB5Y).
- Human reference: the Any% RSG 1.16-1.19 record is 6:39 (Skycrab, 2026-07-27) — [Wikipedia](https://en.wikipedia.org/wiki/Minecraft_speedrunning). Couriway's no-reset average over about 10k games is 24m48s — [Manifold no-reset market](https://manifold.markets/Bayesian/minecraft-rsg-noreset-average-time).
- Pixel agents: Vals GPT-6 Astra got further than any other pixel agent and did not finish — [Vals AI on X](https://x.com/ValsAI/status/2099975438886207798). Published research pixel agents top out at the diamond tier, and none reports Nether entry — [learned pixel agents notes](../Minecraft%20RSG%20AI%20agent%20design/learned_pixel_agents_prior_art.md).
- The only TAS on a random seed (7:23, 2023) was human-played with slowdown and RNG manipulation — [DefaultBTW](https://www.youtube.com/watch?v=0MDHZ_KujZM).
- The newest claims (late Sept to 6 Oct 2026) are all non-qualifying:
  - Nixi: random seed, with operator help and keepInventory — [Nixi](https://www.youtube.com/watch?v=0J25M6Q22ks)
  - Lumina: seed and interface undisclosed — [Lumina](https://www.youtube.com/watch?v=cDX6a6VaAKE)
  - furrywall's Mindcraft dragon kill: staged End start — [PR #1](https://github.com/furrywall/mindcraft/pull/1)
  - MC Autopilot: best is one blaze rod — [mc-autopilot](https://github.com/Plrlr/mc-autopilot)
  - SeekerCraft: dragon tier pending — [seeker-craft](https://github.com/XJungit/seeker-craft)

### Inferences
- Time ratios to the 6:39 human record: 31:04 is about 4.7x, the sub-1-hour run about 8.9x, and the Opus 5 run about 35.6x. On its own seed, Jev+Astra took 523.3 s against a human 174.5 s, about 3.0x. The scripted bot is the closest automated system to human RSG times on random seeds. It got there with chunk-scan "X-ray" perception and a casual route: full diamond gear, Enderman hunting, no bastion.
- **For the AltoClef/Baritone plug-in question:**
  - The record shows these tools are the most proven random-seed finishers available: a 31-minute best and dozens of completions.
  - The record also shows that their wins depend on privileged perception. MC Autopilot is the one project that restricts Baritone to `legitMine` (seen blocks only) and plays fresh random seeds. Its best result is one blaze rod: Nether entered in 4% of 40-minute runs, nothing past milestone 8. That is consistent with the hypothesis that taking away through-wall knowledge removes most of AltoClef's edge. It is not a controlled ablation, since the decision layer differs from AltoClef's.
  - A legitimacy-restricted AltoClef fork with line-of-sight interaction and smooth rotation exists (altoclef-legit, Minecraft 26.3), but it reports no completions — [23william90/altoclef-legit](https://github.com/23william90/altoclef-legit).
  - An LLM-to-AltoClef command bridge also exists (burtcraft, Minecraft 26.1.2), aimed at VTubers, not completions — [yuruko/burtcraft](https://github.com/yuruko/burtcraft).
- **What rsg-agent could claim that no system has:**
  - (i) the first RSG completion under a stated "human-equivalent channels" ruleset, meaning pixels plus at most F3, keyboard/mouse, no X-ray, no seed tricks and no slowdown;
  - (ii) the first pixel-based completion on any seed.
  
  It cannot claim a "first random-seed bot completion" or a "first AI to beat Minecraft" in the broad sense.

### Gaps
- No public logs exist for any AltoClef run, so "fastest" is a self-reported video record with no independent verification or leaderboard. No Bot% leaderboard exists on speedrun.com, and the AltoClef Discord, where informal records may be kept, was not accessible.
- Distributions are unknown: success rate per random seed, median time. xercer's "one of eight ... runs" and the 2021 "ninth attempt" are the only hints.
- I could not verify whether any run after 2026-10-04 (for example a Mine AI MCP rerun on a new random seed, or Jev+Astra on Easy) has been completed. The repos show no such result as of 2026-10-06.
