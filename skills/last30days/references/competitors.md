# Competitor research

Read when competitor mode is selected. The root also requires `comparison.md`; retain each entity's own targeting and plan.

Competitor mode uses the local engine only. Follow the research runbook's backend diagnosis before discovering peers. If it selects the hosted API, ask whether to run locally and wait for the user's choice before searching or planning.

### Competitor mode (`--competitors`)

`--competitors` is a SKILL.md-level shortcut for vs-mode with auto-discovery. When host web search is available, YOU (the hosting reasoning model) do the discovery and Step 0.55, then invoke the web-search vs-topic path in `comparison.md`.

**With host web search, use the four-step protocol:**
1. **Discover peers** via WebSearch, inside the pre-engine isolated web search dispatch from the research runbook: `"{topic} competitors"` / `"{topic} alternatives"`. Pick N=2 by default (match the flag's default), N=argument value if the user passed `--competitors=N`.
   Count each product once. If two discovered names might be a former name and a current name, use the product's official announcement or documentation to verify the relationship before choosing peers. Use the name in effect for the requested period. A shared vendor, a similar name, or the same website can describe distinct products. Use a clearly repeated long name to resolve a shorthand within that article.
2. **Run Step 0.55 for the main topic AND each peer** — same protocol you use for a single-entity topic, just N times. X handle, subreddits, GitHub, news context, per entity.
3. **Build the vs-topic string**: `"{main} vs {peer1} vs {peer2}"`.
4. **Invoke the engine** with the vs-topic and a JSON-encoded `--competitors-plan` file covering both peers, plus outer `--x-handle`/`--subreddits`/`--github-*` values captured and passed as quoted shell data for the main topic. Main-topic plan entries do not override those outer targeting flags. A per-entity `x_posts` envelope entry is the explicit exception, including for the main entity. A peer's entry may carry its own `polymarket_hints` (research runbook Step 0.75); the main topic's hints stay in `--plan`, and neither its hints nor `--polymarket-keywords` reach a peer.

**Without host web search:** if the user named peers, use the no-web-search comparison command in `comparison.md`. For a bare `--competitors` request, use the research runbook's quoted `RESEARCH_TOPIC` heredoc and append `--competitors=N --auto-resolve` to its engine command, so the engine discovers peers through a configured search backend. Use `N=2` when the user did not specify a count. If the engine reports that peer discovery is unavailable, ask the user to name peers; do not invent them or claim that the keyless general-web floor discovered competitors. Apply the root's no-web-search rule: skip host Steps 0.55 and 0.75 and do not pass a host `--plan`.

**Flag surface (engine):**
- `--competitors` (bare) - signals the hosting model to discover 2 peers (3-way total).
- `--competitors=N` - N peers (1..6; out-of-range clamps with stderr warning).
- `--competitors-list="A,B,C"` - minimum escape hatch; names only, no per-entity targeting. Peer sub-runs fall back to planner defaults (visibly thinner data).
- `--competitors-plan <JSON file path>` - full per-entity targeting; implies vs-mode; preferred when host web search is available. Use the quoted-heredoc file recipe in `comparison.md`.
- `--polymarket-keywords "kw1,kw2"` - disambiguate Polymarket for ambiguous single-token topics ("Warriors" → `nba,gsw,golden-state`).
- `--hiring-signals` - deep-dive into public jobs/careers evidence for company focus signals. Use signal language only: leaning into, investing in, increasing focus, priority shift. Do NOT claim exact roadmap predictions from job postings.

**Why --competitors-plan over --competitors-list on web-search hosts:** without per-entity handles/subs, peer sub-runs can produce visibly thinner evidence than the main topic. The Resolved Entities block in stdout makes the gap visible. Dashes on a host with web search mean Step 0.55 needs another pass; dashes on a host without it may mean no resolver was configured.

**Engine-internal auto-resolve:** if the engine detects BRAVE_API_KEY / EXA_API_KEY / SERPER_API_KEY / PARALLEL_API_KEY, it runs its own per-entity `resolve.auto_resolve()` before each sub-run. A hosting model with web search does not need those keys for its own Step 0.55; hosts without web search and headless cron/CI runs use this engine fallback. When `EXA_API_KEY` is set and the topic resolved as a company, competitor discovery queries Exa's `company` category first (even if Brave is the general web backend) and fills any remaining slots from keyword SERPs. Person, artist, programming-language, and operating-system topics skip that index even if Exa filled their official site. A product company named after its app (or a food/occupation homonym) does not.

The keyword fallback prioritizes names in comparison headlines when another host also compares a participant or names two of them together. For a named topic it follows comparisons linked by shared participants. Excerpts can supply additional choices when independent hosts suggest them. The engine can return fewer peers than requested. With sparse results it keeps its frequency ranking and breaks ties in query order.

Automatic discovery can count two established names as one when a returned title or excerpt explicitly identifies a rename. It uses the existing search responses and keeps separate labels when the evidence is missing or contradictory.

For a past `--as-of` date, the engine searches the requested keyword window. Exa's company index describes companies today. A historical rename needs a dated search result in that window.

OpenRouter and Perplexity credentials do not enable engine auto-resolve or peer discovery. Their paid Perplexity source remains a separate opt-in. Without a supported search API key, use host web search or supply named peers; the engine's keyless general-web floor does not enable automatic peer discovery.

**Output:** for Markdown/compact runs, one `{slug}-raw.md` per entity in `--save-dir` plus the merged comparison on stdout. For HTML runs, the main saved artifact is merged comparison HTML and peer artifacts remain per-entity. Always use the `[last30days] Comparison artifact set: main=...; peers=...` log line as the source of truth. Synthesis contract identical to the vs-mode protocol in `comparison.md`.
