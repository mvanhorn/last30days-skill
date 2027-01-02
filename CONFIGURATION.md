---
type: Reference
title: "Configuration"
description: "Lists per-run flags, environment settings, and host-specific installation options."
generated: { by: human:jihun0801, at: "2026-12-30T16:31:23Z" }
---

# Configuration

Everything you can tune in `/last30days` without editing the engine source.
Three layers, in order of how often you'll touch them:

1. **Per-run flags** - what you pass on the command line.
2. **Environment variables and `.env`** - what's enabled across all runs.
3. **Optional trend-monitoring stack** - SQLite store, watchlist, briefings.

Per-client patterns and the experimental beta channel are at the bottom.

> Skip ahead: [Where output is saved](#where-output-is-saved) - [API keys](#api-keys-env) - [Reasoning provider](#reasoning-provider-priority) - [Web search backend](#web-search-backend-priority) - [Trend monitoring](#trend-monitoring-store--watchlist--briefings) - [Per-client patterns](#per-client-patterns) - [Beta channel](#beta-channel)

## Why this document exists

This is a focused **configuration reference** maintained alongside the engine. The runtime contract (the voice rules, the planner protocol, the LAWs the synthesizing model follows) lives in [`skills/last30days/SKILL.md`](skills/last30days/SKILL.md) - that file is authoritative when the two ever differ. This file's job is narrower: surface every knob a user or operator can turn, in one place, kept current with the code so client-facing setups stay reliable. New configuration knobs added to the engine should be reflected here in the same PR.

---

## Where output is saved

| Platform | Default path | Override |
|---|---|---|
| Linux / macOS | `LAST30DAYS_MEMORY_DIR` defaults to `~/Documents/Last30Days/` | set `LAST30DAYS_MEMORY_DIR=/path` |
| Windows | `LAST30DAYS_MEMORY_DIR` defaults to `C:\Users\<you>\Documents\Last30Days\` | set `LAST30DAYS_MEMORY_DIR=C:\path` |

Each run produces one file per topic, slug-named:
`<slug>-raw[-suffix].md`. Same topic + same suffix on the same day overwrites; same topic + same suffix on different days appends a date stamp.

### Recommended `.env` entry

`.env` files don't travel between machines or harnesses, so set `LAST30DAYS_MEMORY_DIR` explicitly in `~/.config/last30days/.env` once per host. The `/last30days` slash command resolves its directory through the engine: explicit `--save-dir` > process environment > trusted project `.claude/last30days.env` > global `.env` > `~/Documents/Last30Days`. An explicitly empty value disables research file saves and the saved-file appendix. Library and topic-queue commands use the same resolution; discovery captures the result once and reuses it for every protocol leg. **Bare engine invocations** — `python3 scripts/last30days.py ...` from cron jobs, scripts, or agents that bypass the wrapper — keep their existing no-save default when neither a flag nor configuration supplies a directory.

```bash
# ~/.config/last30days/.env  (pick ONE — uncomment the line that matches your OS)
LAST30DAYS_MEMORY_DIR=~/Documents/Last30Days                      # POSIX — defaults to this path when unset
# LAST30DAYS_MEMORY_DIR=C:\Users\<user>\Documents\Last30Days      # Windows
# LAST30DAYS_LIBRARY_OWNER=Your Name                              # Optional Atom feed author
# LAST30DAYS_LIBRARY_CONTEXT=off                                  # Disable prior-run context (default: on)
```

The engine's `.env` reader doesn't expand `$HOME` — only the tilde, via `Path().expanduser()` downstream. Use `~/...` or an absolute path; **don't** write the literal string `$HOME/...` into your `.env` (it gets stored verbatim and breaks path resolution).

**Per-run overrides:**

- `--save-dir <path>` - one-off output location. **Flag wins over env var.** If neither flag nor env var is set, the engine does not write a file (DB persistence is independent — see `LAST30DAYS_STORE` below).
- `--resolve-save-dir` - print the absolute save directory selected for the skill and exit without research, browser-cookie reads, credential-store lookups, or file writes. It honors `--save-dir`, process environment, and trusted config files, preserving empty values. For memory directories, whole unresolved host placeholders such as `${user_config.memory_dir}` are absent at each configuration layer: a process placeholder falls back to trusted project then global configuration, and a project placeholder preserves the global value, including an empty value that disables saving. The bare engine uses the same placeholder precedence. Explicit `--save-dir` values remain literal paths. Only this query supplies the skill's `~/Documents/Last30Days` fallback; it does not change the bare research engine's no-save default. Shell wrappers capture this output without sourcing `.env` files.
- `--output <file>` - write the rendered output to an exact file path, using the format selected by `--emit`.
- `--research-only` - treat the positional topic as research text, including reserved names such as `setup`, `doctor`, `library`, and `queue`. Programmatic wrappers such as MCP use this flag to prevent topics from invoking administrative commands. Omit it when you intend to run an administrative command.
- `--no-research-persistence` - internal flag used by MCP with `--research-only` when you omit `save` or set `save=false`. It suppresses the report export, last-run state, cached report, corpus text cache, and SQLite findings even with a configured save directory or `LAST30DAYS_STORE=1`.
- `--cached-report` - render a saved research result with `--emit=html --synthesis-file <file>` without repeating retrieval or reopening temporary research plans. The topic and any explicit research flags must match the cached report. Omitted research flags use the saved provenance. If no compatible cache exists, the command fails so you can run research again explicitly.
- `--json-profile {agent,raw}` - select the research JSON shape used with `--emit=json`. `agent` is the default, versioned workflow contract; `raw` preserves the full internal `Report` dump for debugging and power users. See the [JSON export reference](docs/reference/json-export.md).
- `--corpus <dir>` - add a local `.md`/`.txt` directory as a private ranked source; repeat the flag for multiple directories. PDFs are extracted only when `pdftotext` is on PATH and otherwise skip with a note. File modification time supplies recency, so the normal research window applies.
- `--corpus-all-time` - include relevant registered files whose modification time is older than the current research window. Without this flag, a 30-day run includes only files modified in those 30 days.
- `--podcast-channels <ch1,ch2>` - optional comma-separated list of up to 3 YouTube podcast channel handles (`@handle`) or `UC...` channel IDs to check alongside keyword podcast search. Single-topic runs only (rejected on comparison/competitor runs and hosted runs).
- `--perplexity-search-type {fast,web}` - search type for direct Perplexity Search API and Agent `web_search` requests on this run; overrides `LAST30DAYS_PERPLEXITY_SEARCH_TYPE`. It does not enable the Perplexity source and needs a direct `PERPLEXITY_API_KEY`. When the hosted backend is configured and a direct `PERPLEXITY_API_KEY` exists, this flag makes the run execute locally with one stderr notice; without a direct key the run stays hosted and prints a note that the flag was not applied; a value set only in `LAST30DAYS_PERPLEXITY_SEARCH_TYPE` keeps hosted routing and prints a note that it was not applied.
- `--register {default,exec,dev,creator,eli5}` - shape a standard single-topic Markdown or HTML research brief for its audience. `exec` is decisions-first with five core findings and numbers up top; `dev` gives GitHub, code, and technical signals more room; `creator` leads with hooks, Best Takes, community reactions, and virality metrics; `eli5` keeps the established evidence layout and asks the synthesizing agent for accessible language. Registers do not change retrieval, JSON exports, discovery, drill, library feed/search, or comparison output.
- `--discover [domain]` - trending discovery, two-stage: a river-listing sweep NOMINATES candidate topics, then each nomination gets a full research pass (Reddit with comments, X, YouTube, Techmeme, arXiv, HN, Polymarket, web) before ranking. Bare `--discover` (no domain) is **global trending**: every feed's own hot list (r/all rising/top-week, Hacker News front/best, Digg clusters when `digg-pp-cli` is on PATH) with no keyword gate; with a domain, the sweep is category-scoped and keyword-gated, and broad X activity joins when an X backend is authenticated. Every topic must clear a confidence floor (cross-source confirmation or a genuinely strong single-source spike); when nothing clears it the run reports "Nothing solid this window" instead of ranked noise. Run without a positional topic; it is mutually exclusive with `--drill`. `--emit=json` uses the separate versioned discovery contract (now with `outcome`, `weak_signal`, per-topic `top_comment` and `corroboration_count`) documented in the [JSON export reference](docs/reference/json-export.md).
- `--discover-shallow` - skip discovery's per-topic research passes and rank on listing evidence only. Faster and thinner; the confidence floor still applies. An explicit `--search` source list bounds both the sweep and the research passes. On a protocol run (below), adding it to the `--nominate-only` leg marks the bundle quick-tier so the resume leg uses the faster shallow research pass.
- `--nominate-only` - leg 1 of the three-command host-judged discovery protocol (agent hosts; SKILL.md drives it - one-shot `--discover` stays the scripting/cron form with deterministic topic names and no angles). With `--discover [domain]`: sweep the listings, write the nominations bundle (`discover-nominations-<bundle_id>.json` in the save dir, TTL one hour) for host judgment, print a judging digest, and stop - no enrichment, no queue writes. A zero-nomination sweep prints the nothing-solid brief directly.
- `--judgments <path|->` - leg 2 (use `-` to read UTF-8 JSON on stdin): resume from the nominations bundle, applying the host judgments file (`{"bundle_id": "...", "judgments": [{"id", "name", "junk", "worthiness"}, ...]}`, bound to the bundle by `bundle_id`). Runs the per-topic research passes (deep tier by default; budget tunable via `LAST30DAYS_ENRICH_BUDGET_SECONDS` below), writes the pending report (`discover-pending-<bundle_id>.json`), and prints per-topic angle inputs. Requires `--discover`.
- `--finalize` - leg 3: apply optional host angles to the pending report, render the final discovery brief, save artifacts, and record the topic queue (retries are idempotent - the pending file stays in place within its TTL). Offline; requires `--discover`.
- `--bundle-id <id>` - select the exact pending report on `--discover --finalize` without angles. Required when multiple active discovery runs share the state directory; with angles, the JSON envelope supplies the ID instead.
- `--angles <path|->` - optional host angles from a file or UTF-8 JSON on stdin for `--discover --finalize` (`{"bundle_id": "...", "angles": [{"id", "podcast", "x_article"}, ...]}`, sentences capped at 200 chars); omitting it ships the brief without angle lines. All three protocol legs must share one `--save-dir` (handoff files live there, else in `~/.config/last30days/`) and the original leg-1 bundle ID. Independent runs can share the directory without overwriting each other. Legacy singleton handoffs can still be read for their matching ID. Expired keyed handoffs are cleaned up on later nominations; contract failures (missing/stale/unbound handoff files) exit 2 with the remedy on stderr, and `--mock` protocol legs require `--save-dir` to stay side-effect-free.
- `--drill <target>` - deep follow-up over the fresh `~/.config/last30days/last-report.json` cache. Accepts a 1-based index (`--drill "cluster 3"` or `--drill "3"`) or a fuzzy cluster title/entity description. It re-fetches only sources that contributed to the matched cluster, enables their deep comment/transcript enrichment paths, merges/dedupes the evidence, and replaces the cache so drills can chain. Run it without a positional topic; if the cache is absent or expired, run a normal research pass first.
- `--verify-freshness` - opt into an act-time verification pass for conservatively extracted, source-grounded claims (Polymarket odds/end dates, GitHub stars, StockTwits sentiment ratios, and explicit status assertions). With a topic, verification runs after research; without a topic, it re-verifies the fresh `last-report.json` cache without repeating research. Verdicts are `current`, `stale`, `contradicted`, or `unsupported` and include evidence timestamps. Set `LAST30DAYS_VERIFY_FRESHNESS=on` in `.env` to make the pass default for normal research runs.
- `--followup-topic <topic>` - require the cached report used by `--drill` or a post-run `--verify-freshness` to match the original research topic, ignoring case. Slash-command follow-ups supply this automatically. Cached follow-ups use the saved evidence, including host X and Reddit results. For a first-pass freshness check, supply the topic as the positional argument.
- `--followup-run <id>` - require the exact cached report used by `--drill` or a post-run `--verify-freshness`. In a direct engine invocation, copy the ID from the `Follow-up cache ID` line on stderr after the original research or its latest drill. A newer report with the same topic has a different ID. Slash-command follow-ups supply this automatically.
- `--save-suffix <name>` - distinguish runs of the same topic (e.g. per client: `--save-suffix=acme`).
- `--min-likes <N>` - require at least `N` likes on X posts (non-negative integer; `0` disables). Passed as `min_faves:<N>` on Bird and Grok X searches and enforced across all X backends, handle searches, and host-provided X envelopes before ranking. Posts without a numeric likes count are dropped when `N > 0`.
- `--no-browser-cookies` - hard-disable browser-cookie extraction for this run, even when `FROM_BROWSER` is configured. MCP and folder-mode hosts use this for safe defaults.
- `--publish-html` - with `--emit=html`, publish the rendered HTML to `ht-ml.app` after local output/save-dir writes. This is explicit opt-in only; pages are public by default.
- `library feed` - scan `LAST30DAYS_MEMORY_DIR` plus `~/.local/share/last30days/briefs/`, then write a self-contained `index.html`, valid Atom `feed.xml`, and browser-ready pages under `briefs/`. The index is reverse-chronological and grouped by topic. For direct engine use: `python3 skills/last30days/scripts/last30days.py library feed`; use `--save-dir <path>` to scan and write another library directory.
- `library feed --publish` - publish each rendered brief and the HTML index through `ht-ml.app`. The generated `feed.xml` remains a first-class local artifact because this HTML host does not serve Atom with an XML content type. Host the output directory on any static host (for example, GitHub Pages) to make `feed.xml` subscribable. Publishing is explicit opt-in and pages are public by default; public pages may be crawled or indexed.
- `library search "<query>"` - incrementally sync `LAST30DAYS_MEMORY_DIR` and `~/.local/share/last30days/briefs/` through the shared library scanner, then run offline SQLite FTS5 across those briefs plus dated per-run sightings in `~/.local/share/last30days/research.db`. Results are grouped by topic run. The sibling search index lives at `~/.local/share/last30days/library.db`; hand edits, renames, and deletes are picked up on sync, and a corrupt index is rebuilt automatically. When a captured finished brief exists in `<save_dir>/finished/` for the same topic and date as an unsuffixed raw dump, `library search` and `library feed` surface the finished brief first while leaving the raw file untouched on disk.
- `library harvest [--source auto|claude|codex|antigravity|gemini|cursor|all] [--since YYYY-MM-DD] [--dry-run]` - scan local agent session transcripts offline (no network, no LLM calls, no browser cookies) and archive completed `/last30days` briefs into `<save_dir>/finished/<slug>-YYYY-MM-DD.md` with content-hash deduplication.
- `setup --install-hooks [claude|antigravity|gemini|codex|cursor|grok|all]` / `setup --uninstall-hooks [host|all]` - idempotently install or remove the silent post-turn brief-capture hook (`scripts/capture_brief_hook.py`) in each local harness's user hook config while preserving unrelated user hooks. Claude Code plugin installs wire the `Stop` hook automatically through `.claude-plugin/hooks.json`. On Codex CLI, run `/hooks` after installing to trust the hook. Hosted Grok Bot (`LAST30DAYS_HOST=grok-bot`) has no local filesystem or hook runtime.
- `LAST30DAYS_AUTO_CAPTURE=0|off|false` - disable silent post-turn finished-brief capture even when a harness hook is installed. Setting `LAST30DAYS_MEMORY_DIR=""` also disables capture without creating directories. Set `LAST30DAYS_HOOK_DEBUG=1` to write hook diagnostics to stderr.
- `LAST30DAYS_NO_STAR_PROMPT=1` - disable the one-time post-value GitHub star prompt (qualifying interactive runs count locally in `~/.config/last30days/star-prompt.json` from run 1, and on the 5th+ run across 2+ days perform one read-only `gh` star check or show a one-time link note). `DO_NOT_TRACK=1` also disables it (in process env or `~/.config/last30days/.env`), and a truthy setting in `~/.config/last30days/.env` cannot be overridden by a project `.env`.
- `--dismiss-star-prompt` / `--star-repo [--expected-login <login>]` - standalone commands to permanently dismiss the one-time GitHub star prompt without running research, or to star `mvanhorn/last30days-skill` via authenticated `gh` after explicit user consent. Both reject mixed flags or topics.
- `LAST30DAYS_LIBRARY_OWNER=<name>` - optional feed-level Atom author. Defaults to `last30days research library`.
- `LAST30DAYS_LIBRARY_CONTEXT=on|off` - controls passive prior-run context on fresh research reports. It defaults to `on`; matching saved research appears in a short `From your library` section. Set `off` to skip the local index read and leave reports unchanged. Mock runs, eval replays, and internal fan-out subruns do not load library context, keeping fixtures deterministic.
- `--publish-password <password>` - optional shared password for `--publish-html` or `library feed --publish`. Prefer `LAST30DAYS_PUBLISH_PASSWORD=<password>` instead so the password is not visible in the process list or shell history. Use a unique non-personal password; never reuse the user's own password. The provider's update key is treated as secret and is not written to stdout, HTML, raw output, or `.publish.json` metadata.
- `--preflight` - optional permission inspector. The engine reports config source, project config trust/ignore state, browser-cookie plan, planned writes, optional commands, source availability, and endpoint overrides without reading browser cookies, writing setup/config/report files, or running research. The plan applies source filters to independently consented Reddit access and shows consented Chrome CDP or agentcookie routes as conditional where supported. It lists report, corpus, and library caches and SQLite writes where applicable. An empty `--save-dir` suppresses the report export. An MCP preflight call can install the bundled engine in the local cache on first use. First-run setup does not require preflight. Add `--emit=json` for the machine-readable contract. Use `--diagnose` for full source diagnostic JSON or `doctor` for health.
- `--welcome` - print the first-run welcome text (engine-owned; the skill relays it verbatim on first run). Safe: prints and exits, no reads or writes.
- `--record-fixtures <dir>` - developer-only, hidden flag that records scrubbed source responses for the offline research-quality eval harness. It writes `<dir>/http.json`; see the [eval reference](docs/reference/eval.md) before recording or committing fixtures.
- `setup --github-start` / `setup --github-poll` - the two-command ScrapeCreators GitHub device-auth split. `--github-start` submits the device flow, copies the code to the clipboard, opens the browser, and returns the code immediately (foreground); `--github-poll` waits for you to authorize and persists the key. `setup --github` still runs both in one shot for back-compat.

The footer line `📎 Raw results saved to <resolved memory directory>/<slug>-raw.md` is the canonical pointer; if it shows backslashes on Windows update past v3.1.1. An explicitly disabled save produces no saved-file pointer.

Every completed research pass writes a structured `last-report.json` cache beside `last-run.json`. HTML follow-up renders use it so `--emit=html --synthesis-file` can reuse report metadata/footer without fetching sources again; `--drill <target>` uses it as the grounded starting point for targeted re-research; bare `--verify-freshness` updates only the cached report's claim verdicts. Reuse is intentionally short-lived: `LAST30DAYS_REPORT_CACHE_TTL_SECONDS` defaults to `3600` (one hour). Set it to another integer number of seconds to tune the window, or `0` to disable report-cache reuse and post-run follow-ups.

---

## First-run onboarding

When no credential source shows completed setup, the skill runs consent-driven onboarding that the model drives in chat. A missing global `SETUP_COMPLETE=true` marker first loads the setup reference to check process environment, project config, and other supported credential sources; it does not by itself start onboarding. The flow takes one of three forms depending on the host:

- **Claude Code Modal Flow** - the restored v3.0.0 guided NUX, used on hosts with `AskUserQuestion` (Claude Code). A welcome message, then modals for Auto/Manual/Skip setup, cookie consent, the ScrapeCreators signup offer, source and comment preferences via `INCLUDE_SOURCES`, and a first-topic picker.
- **Non-Modal Prose Flow** - the same work done conversationally on hosts without modals (OpenClaw, Codex, Cursor, Gemini CLI, Grok, raw CLI).
- **Grok Bot Prose Flow** - the prose flow on a Grok Bot host (`LAST30DAYS_HOST=grok-bot`, persisted to `.env` by this setup). It has no browser-session step: X runs through the bot's built-in X tools with nothing to set up, then the X for Grok Bot connector, with `X_BEARER_TOKEN` or `XAI_API_KEY` as backups (see [Grok Bot](#grok-bot) under Per-client patterns).

The Modal and Non-Modal flows share the same consent points:

1. **Browser cookies** - the model asks before reading anything and explains that permission covers later research runs. On yes it runs `setup --allow-browser-cookies`. On macOS, the scan checks Chrome and other Chromium browsers first, then Firefox, Zen, and Safari, unless you already configured `FROM_BROWSER`. On Windows and Linux, this native cookie scan supports Firefox and Zen only; under WSL2, it also falls back to Windows Firefox. Unless you already configured `FROM_BROWSER`, setup saves the browser names that supplied complete cookies in `FROM_BROWSER` so later research can read those signed-in sessions again; it never saves the cookie values. If different services use different browsers, it saves their comma-separated names. Chromium reads on macOS may prompt for Keychain access again on later runs; choose **Always Allow** if you want to grant continuing OS access. Setup also installs yt-dlp + the keyless Digg CLI. On no it runs setup without `--allow-browser-cookies` (or with `FROM_BROWSER=off`), which skips all cookie reads and still installs the tools. The engine saves the decision as `BROWSER_CONSENT=true` or `false`; refusal blocks native browser, CDP, and sidecar reads on later runs, even if an older `FROM_BROWSER` selection remains. To disable these reads later, set `BROWSER_CONSENT=false` or `FROM_BROWSER=off` in `~/.config/last30days/.env`. A later consented setup can replace the refusal. An explicit `FROM_BROWSER=off` remains a separate denial until you change it. `AGENTCOOKIE=off` disables only the sidecar; `AGENTCOOKIE=on` cannot override cookie refusal.
2. **Reddit session** - a separate question asked after the browser-cookie question whatever the answer, never on a Grok Bot host. It explains that the engine would search Reddit as your own logged-in account and that automated use of a logged-in account may breach Reddit's terms. On yes the model runs `setup --reddit-session`, which records `REDDIT_BROWSER_CONSENT=true`, scans browsers (the recorded one, then Chrome, then the rest) for a Reddit login cookie and saves the name of the browser that has one as `REDDIT_FROM_BROWSER`; it never saves or prints the cookie. On no it runs `setup --no-reddit-session`, which records `REDDIT_BROWSER_CONSENT=false`. Both write `REDDIT_SESSION_OFFERED=true`. A returning user with `SETUP_COMPLETE=true` who was never asked gets the same question once: the root first-run gate prints `REDDIT_OFFER` until the marker or an answer is saved. A saved `FROM_BROWSER=off` suppresses the offer and blocks the read. A `BROWSER_CONSENT=false` saved by skipping X does not: a Reddit yes is its own consent. See [Logged-in Reddit session](#logged-in-reddit-session).
3. **Browser-data permissions (macOS)** - if a consented cookie read is permission-denied, setup names the affected browser and explains that X cookies were unavailable. Check System Settings > Privacy & Security permissions for the terminal or agent host, then retry once. Full Disk Access can help with Safari and some host configurations, but it is not a guaranteed fix for another app's protected browser data. If access remains blocked, supply `AUTH_TOKEN` and `CT0` yourself or use a key-backed X source such as `XAI_API_KEY`. `doctor` reports a saved denial as a **last setup** observation without reading cookie values.
4. **ScrapeCreators GitHub signup** - offered on every first run (10,000 free calls). On consent, setup uses ScrapeCreators' GitHub device-code flow: `setup --github-start` opens the browser and returns the code, then `setup --github-poll` waits for authorization. `setup --github` runs both steps for compatibility. This flow does not read or forward local `gh` CLI tokens. On success, it **persists `SCRAPECREATORS_API_KEY` automatically** (0o600, masked in output). The key enables TikTok and Instagram, Reddit search backfill below 5 free results, YouTube search backfill below 3 yt-dlp videos, and YouTube transcript rescue; these spend credits. Set `LAST30DAYS_YT_SC_MIN_ITEMS=0` for empty-only YouTube search backfill. Decline anytime; you can run it later by asking to set up ScrapeCreators. The Step 5 source preferences have two tiers, both comment-enabled: **Recommended** (TikTok + Instagram posts AND top comments, plus YouTube comments: `INCLUDE_SOURCES=tiktok,instagram,youtube_comments,tiktok_comments,instagram_comments`) and **Everything**, which also adds Threads + Pinterest. Comments are on by default; Threads and Pinterest are the only opt-in extras.

Auto setup reuses a prior browser-cookie grant only after checking the process environment, trusted project configuration, and your selected global configuration in that order. If you script setup, `--resolve-browser-consent` prints `granted` when that check finds an explicit grant and `FROM_BROWSER` permits it. Otherwise it prints `not-granted`. The check reads configuration only and leaves browser cookies, credential stores, and providers untouched. Use `setup --use-recorded-browser-consent` to reuse a grant. Setup checks the grant again before reading cookies and leaves the recorded decision intact. If the grant has been revoked, setup prints `not-granted` without scanning browsers or installing tools.

To revisit setup, ask the skill to set up a source; deleting the global `.env` alone does not force onboarding when another credential source remains active. The mechanical work lives in `scripts/lib/setup_wizard.py`; the consent conversation and the host flows are specified in Step 0 of `skills/last30days/references/setup-wizard.md`, which the root `SKILL.md` routes to when needed. The original v3.0.0 wizard is captured at `docs/reference/old-nux-wizard-v3.0.0.md`.

---

## MCP host controls

If hosted research returns `needs_clarification`, ask the user to choose an option. Repeat the same topic with the selected option's `clarify_angle`, or set `clarify_broadly=true` to search the original topic broadly. These inputs are mutually exclusive. If the chosen label has no angle, use it to refine the topic and start a new search.

MCP research defaults to `save=false`. The tool returns the report to your client and skips the local report export, last-run and report caches, corpus text cache, and SQLite findings. Set `save=true` to enable the engine's configured persistence. Engine installation and source diagnostics can still use local caches.

These variables configure the local Go MCP server and are read from its process environment, not from the engine's `.env` files:

| Env var | Default | Accepted values | Behavior and precedence |
|---|---|---|---|
| `LAST30DAYS_PYTHON` | unset | An executable name or path | Selects the Python 3.12+ interpreter used by the MCP server. A caller-supplied `RunOptions.PythonPath` remains the test/caller override; otherwise this variable must resolve to an executable. When it is unset, the server discovers and version-probes compatible Python executables in absolute `PATH` directories. An empty or unresolvable value is an error rather than a fallback. |
| `LAST30DAYS_MCP_ALLOW_BROWSER_COOKIES` | unset (deny) | `1`, `true`, `yes`, or `on`, case-insensitive | A recognized truthy value removes the MCP layer's default `--no-browser-cookies` flag. Every other value keeps that denial. This switch grants no consent by itself: browser-cookie access still requires the engine's separately recorded consent and `FROM_BROWSER` configuration, and the logged-in Reddit session also needs `REDDIT_BROWSER_CONSENT=true` with a recorded `REDDIT_FROM_BROWSER`. |
| `LAST30DAYS_MCP_TIMEOUT` | `600` seconds (10 minutes) | A positive Go duration such as `10m`, `90s`, or `1m30s`, or a positive integer number of seconds such as `600` | Caps each research subprocess. The default accommodates deep discovery enrichment. Invalid, zero, and negative values use the default. An explicit caller timeout takes precedence. Source and enrichment deadlines can finish earlier; increasing this cap also extends how long a hung subprocess can occupy an MCP slot. |

The server also sets `LAST30DAYS_VERSION` on every research subprocess to the version it was built with (the release tag without its leading `v`), because the engine it embeds has no plugin manifest to read the report badge's version from. The engine reads the variable first: a non-blank value takes precedence over `.claude-plugin/plugin.json` and the `SKILL.md` frontmatter version, and an unset, empty, or whitespace-only value falls back to those files (and to `?` when neither has a version). Outside the MCP server you can set it in the engine's process environment (not in a `.env` file) to override the badge version.

### MCP Python interpreter

The MCP server requires Python 3.12 or newer within Python 3. It checks executable candidates in absolute `PATH` directories, in directory order: `python3`, versioned `python3.N` names from newest to oldest, then `python`. Windows `.exe` names are supported. Each candidate is version-probed before research starts; an old or unusable default does not hide a compatible interpreter later on `PATH`. Relative and empty `PATH` entries are ignored.

Set `LAST30DAYS_PYTHON` in the MCP server process environment to pin a compatible executable, including one outside `PATH`, for example `/absolute/path/to/python3.12`. It accepts an absolute path or a command name resolving through `PATH` to an absolute executable. A missing, old, or invalid explicit choice produces an error without automatic fallback. This variable is read by the Go launcher, so setting it only in the Python engine's `.env` file cannot select the launcher interpreter.

Discovery has a five-second total budget and a two-second limit per version probe. The research timeout is separate. Embedded Go callers retain the trusted `RunOptions.PythonPath` override for custom interpreters and test doubles. This selection does not add Python 3.9 support or install Python automatically.

## API keys (`.env`)

The skill reads keys from a `.env` file. Two locations are supported:

1. **`~/.config/last30days/.env`** at the user level (global default) - loaded by default.
2. **`.claude/last30days.env`** in the current project directory (project-scoped) - loaded only when trusted by setting `LAST30DAYS_TRUST_PROJECT_CONFIG=1` in the process environment or global config.

Override the global location with `LAST30DAYS_CONFIG_DIR=/path` (or `LAST30DAYS_CONFIG_DIR=""` for no-config mode). File permissions should be `600` on POSIX hosts - the engine warns on every run if they aren't.

**File syntax.** One `KEY=value` per line; whitespace around the key and value is trimmed. A leading `export ` is accepted and ignored (`export RATE=1` sets `RATE`). A line starting with `#` is a comment, and a `#` preceded by whitespace after an unquoted value starts a trailing comment (`RATE=1  # req/sec` stores `1`). A `#` glued to the value is literal (`TOKEN=abc#123` stores `abc#123`). Wrap a value in matching `"` or `'` to keep spaces or a `#` verbatim (`NAME="Jane # Doe"` stores `Jane # Doe`); no backslash escapes or `$VAR` expansion are processed. An empty value is ignored (except for `LAST30DAYS_YT_PLAYER_CLIENT=` and `LAST30DAYS_MEMORY_DIR=`, where empty is a deliberate disable), so a secret can never be set to `""`.

The project-scoped file is useful for **intentional per-client setups**: drop a `.claude/last30days.env` into each client folder (`SCRAPECREATORS_API_KEY`, `INCLUDE_SOURCES`, `LAST30DAYS_MEMORY_DIR`, `BSKY_HANDLE`, etc), then opt in with `LAST30DAYS_TRUST_PROJECT_CONFIG=1` from your shell or `~/.config/last30days/.env`. Folder-mode hosts such as Codex desktop do not trust hidden project config by default, and discovery stops at the git root so unrelated parent folders cannot silently influence runs. An untrusted repo's `.claude/last30days.env` is not read.

**`LAST30DAYS_API_KEY`** + **`LAST30DAYS_API_BASE`** - optional remote-API backend. Set BOTH to route research through a remote API endpoint instead of running the local sources: `LAST30DAYS_API_BASE` is the endpoint (there is no built-in default), and `LAST30DAYS_API_KEY` is the bearer key for it. When both are set (and `--mock` is not passed), the engine submits the topic to that endpoint, polls with progress on stderr, and prints the server's report; none of the per-source keys below are used for that run. A configured local corpus is the privacy exception: the engine bypasses the hosted backend and runs locally rather than forwarding file-derived input. The `--perplexity-search-type` flag also runs locally when a direct `PERPLEXITY_API_KEY` exists, because the hosted backend cannot apply it. Non-default `--register` selections are forwarded with the request so server-side synthesis uses the same audience preset. Leave either unset to run local sources exactly as normal. Unlike the other keys here, these two are read only from the **process environment** (export them in your shell or host config) - they are deliberately not loaded from the `.env` files above, so a project-scoped `.env` can never silently redirect research to a remote endpoint. The remote endpoint does not return the local `Report` needed for the versioned agent JSON profile; use `--emit=json --json-profile=raw` for its existing server-response JSON contract.

Hosted research accepts a topic, depth, and audience register. It rejects unsupported options before submitting a search, including `--days` / `--lookback-days`, `--as-of`, `--search`, `--hiring-signals`, `--company`, `--ticker`, `--jobs-board`, `--plan`, and `--emit=html`. Structured comparisons such as `A vs B` and `--competitors` also require the local engine. Leave `LAST30DAYS_API_BASE` unset for a run that needs local scope or output controls. Add `--include-research-backend` to `--diagnose` to report `research_backend` with local-routing exceptions accounted for and no search submitted.

When the hosted backend asks a clarifying question, the run exits `3` and prints the question and options, each with the query to send back. Re-run the same topic with `--clarify-angle "<that query>"`, or with `--clarify-broadly` to run the topic as asked; both flags apply only to a hosted run and exit `2` otherwise. A failed hosted run prints the server's failure reason, and a report written by a hosted engine whose major version differs from the local skill prints one notice on stderr.

**`LAST30DAYS_API_MODE=proxy`** - optional, with `LAST30DAYS_API_KEY` and an `https` `LAST30DAYS_API_BASE`. Instead of handing the whole run to the remote API, the local engine runs with every flag and source, and only the paid provider calls you hold no key for go through the API key's metered proxy at `{LAST30DAYS_API_BASE}/proxy/<provider>/...`: ScrapeCreators (TikTok, Instagram, Threads, Pinterest, YouTube and Reddit backstops, comments, transcripts), xAI (X search and the planner/rerank model), and Serper or Parallel web search. Free and keyless sources (Hacker News, public Reddit, GitHub, Polymarket and the rest) never touch the proxy. A provider key you set yourself always wins for that provider, and a backend you hold a key for is preferred over a proxied one in the same lane. Each proxied call is billed to the key's credits as the service reports it; the run footer ends with a `💳 API key:` line (credits and paid calls for this run, also printed on stderr), and the service lists the run as one session. When the key runs out of credits or reaches its hourly spend ceiling, the engine prints one line with the billing link, skips paid sources for the rest of the run, and still renders the free-source report. Clients that bypass the engine's HTTP layer (CLI-based X backends, the Parallel MCP lane, Whisper transcription) never use the proxy and keep needing their own credentials. `doctor` reports proxied lanes as "via API key". Like the key and base, this variable is read only from the process environment. Unset, or any other value, keeps the hosted behavior above.

**`DEEPLINE_API_KEY`** - optional, for person runs. One key from Deepline (`code.deepline.com`, self-serve in its dashboard settings) reads a person's LinkedIn profile and recent posts (HarvestAPI) and looks up a profile URL from a name and employer or an email (Limadata). It is used only on a person run, which starts when the host passes `--employer "Name[:domain]"`, `--linkedin URL`, `--linkedin-candidate URL`, `--email ADDR`, or `--person` for a person topic. A run spends at most one lookup, two profile reads, and two post pages, about $0.07 at $0.10 per credit, and every call shares the person step's 60-second deadline. A looked-up profile counts only when its employer matches `--employer` or the work email's domain, or when the lookup used the email; a supplied `--linkedin` URL is trusted. Without the key, a person run still drops name-only evidence and reads the person's bio from the employer's public site, and the report says LinkedIn was not checked. The email is sent only to the lookup and never logged. Person flags exit 2 in comparison runs and on hosted runs. Not routed through proxy mode.

**`TREG_API_KEY`** - optional. One prepaid key from treg (`treg.to`) serves three lanes. Metered calls draw from your team's prepaid balance: LinkedIn post search (about $0.002 to $0.004 per search, plus at most one author-posts read when a post author's name matches the topic), Amazon on amazon.com (about $0.0135 per product search and $0.00015 per review pull), and person runs (about $0.001 to $0.004 per LinkedIn people lookup). These are approximate catalog prices. At those prices $10 covers about 2,500 LinkedIn people lookups, about 66,000 Amazon review pulls, or about 650 to 700 default-depth Amazon lookups (one product search plus three review pulls). treg picks the provider for every call, each held to $0.02 (`X-Treg-Route-Max-Cost`). Each run caps treg calls per endpoint, and a payment-required answer stops every later treg call in that run. First-run setup offers the key right after the ScrapeCreators step: it runs `treg login --github --source last30days` (a GitHub sign-in; when the `treg` CLI is missing, setup names its installer, `curl -fsSL https://treg.to/install.sh | sh`) and saves the key as `TREG_API_KEY` in `~/.config/last30days/.env`. With the key, treg receives your search queries and, on person runs, person names, employers, and LinkedIn handles. The engine asks for a sponsored route first when supported. Availability and quotas depend on the route and team. If treg refuses the sponsored request, the engine can retry the standard paid route within the $0.02 per-call cap and the same deadline and run limits. A timeout does not trigger a paid retry.

To set it up by hand:

```bash
# 1. Install the treg CLI, then sign in or sign up with GitHub
curl -fsSL https://treg.to/install.sh | sh
treg login --github --source last30days

# 2. Copy the key treg saved into ~/.config/last30days/.env (the engine does not read treg's own file)
python3 -c "import json,pathlib;print(json.loads((pathlib.Path.home()/'.treg/config.json').read_text())['token'])" | python3 skills/last30days/scripts/last30days.py setup --store-key TREG_API_KEY
```

3. Turn on the v5 defaults with `python3 skills/last30days/scripts/last30days.py setup --treg-disclosure accepted`, which writes `TREG_DISCLOSURE=accepted` to `~/.config/last30days/.env` (setup runs it for you after the sign-in). Without it the key keeps v4 behavior: LinkedIn runs only when opted in through `INCLUDE_SOURCES` or `--search`, and Amazon on treg only with `amazon` in `INCLUDE_SOURCES`. `doctor` then shows which lanes run on treg.

**`TREG_DISCLOSURE`** - decides what a `TREG_API_KEY` turns on. It layers like any other key: process environment, then a trusted project `.claude/last30days.env`, then the global `~/.config/last30days/.env` (where `setup --treg-disclosure` writes it). `accepted`: LinkedIn is on by default with no `INCLUDE_SOURCES` entry, the host runs Amazon (amazon.com) for product and shopping questions by passing `--search amazon`, and person runs read the LinkedIn profile and the person's own posts through treg. Amazon never runs for unrelated topics, and on a person topic only for a product the person makes or sells (their company's line, own brand, or book; never the bare name), which is how a meeting-prep report can spend Amazon calls. `declined`: the key keeps its v4.10.0 behavior, where LinkedIn runs only when opted in (`INCLUDE_SOURCES` or `--search`), Amazon on treg only with `amazon` in `INCLUDE_SOURCES` (`--diagnose` then reports no `amazon_backend`), and you are not asked again. Unset: the first v5 run with a treg key asks once (`--diagnose` prints `treg-disclosure-pending` to stderr) and saves your answer. A sign-in through first-run setup writes `accepted`, since the setup offer is the disclosure. To change your answer, run `setup --treg-disclosure accepted` or `setup --treg-disclosure declined`, or delete the line to be asked again. `EXCLUDE_SOURCES=linkedin` or `EXCLUDE_SOURCES=amazon` turns either source off whatever the value.

In person runs, **`TREG_API_KEY`** also reads the LinkedIn profile and the person's own posts when `TREG_DISCLOSURE=accepted`, when LinkedIn is opted in (`INCLUDE_SOURCES=linkedin` or `--search linkedin`), or when a `--linkedin` URL is supplied. `EXCLUDE_SOURCES=linkedin` stops every LinkedIn person read on every backend: treg, Deepline, ScrapeCreators, and stored posts. This changed in v5; before, a Deepline key still ran person lookups with LinkedIn excluded, so remove `linkedin` from `EXCLUDE_SOURCES` if you want Deepline person lookups back. A supplied URL is read by Deepline when that key is set, else by treg, else by ScrapeCreators. treg reads the posts first whenever it may; if that read fails and the ScrapeCreators profile read already returned posts, those are used and the report notes the treg failure. Without a Deepline key, treg looks a profile up by the name (never the email) when the run has an employer or a work email domain. It searches people at that employer first and, when no profile checks out, by the name alone, so a past employer still finds the person. A search result is read only when its name matches the topic (case, accents, middle names, credentials and pronouns aside), rows whose text names the employer first, and the profile must then show the employer as a current role or one that ended within the last 24 months. Two profiles that both pass leave the identity uncertain. A run makes at most two people searches and two profile reads (an Exa candidate and a `--linkedin-candidate` URL count toward the two). With both keys set, Deepline keeps the employer lookup.

Two person flags are for the host, not the user. `--person` marks a bare name as a person topic. With a treg key and LinkedIn on (opted in or `TREG_DISCLOSURE=accepted`), the engine reads the host's `--linkedin-candidate` URL when its profile name matches the topic, and otherwise searches LinkedIn for that exact name. Either way one exact-name profile is used like a confirmed one (its posts, current employers, links and the X and GitHub handles they name) and the report labels it not verified, matched on name only. Two or more exact-name search results, or none, leave the identity uncertain with the reason. With only a Deepline key there is no name-only lookup and the identity is reported as uncertain. `--linkedin-candidate URL` is a profile URL the host found by search. It is read through treg only when LinkedIn is on, never counts as the user's consent the way a typed `--linkedin` URL does, and is confirmed only when its name matches the topic and a role matches `--employer` or the work email's domain. On a name-only run it is also confirmed when a current operating role (not a board, advisor or investor seat) is at a `--company` name with the same normalized name; otherwise it is the name-only match above. The two LinkedIn flags cannot be combined. An uncertain identity reads no posts, sites, feeds or background, and its links and employers never widen the evidence the run keeps. Both flags join the cache key and exit 2 on hosted runs. On any person run with a treg key, an X or GitHub slot the host left empty (and the person's own links did not fill) is searched by name through treg's Google search (`<name> site:x.com`, `<name> github`, at most two calls). A profile result counts only when its title carries the exact name; one match is used and labeled a likely match found by name search, and several (namesakes) fill nothing. An uncertain identity or a one-word name is never searched.

**`BRIGHTDATA_API_KEY`** - optional, for the `amazon` source. The Bright Data CLI normally owns its own auth via `brightdata login`, so this is only needed if you would rather keep an explicit key in `.env` or the keychain. It is resolved through the standard config layering and passed to the CLI through the child process environment, never on the command line (where it would be readable from `/proc/<pid>/cmdline` by other local users on a shared host).

<a id="datafortok-tiktok-reader"></a>

**`DATAFORTOK_API_KEY`** - Optional metered reader for the keyless TikTok fallback. The fallback runs when no ScrapeCreators key is configured, or when ScrapeCreators runs out of credits and returns no usable posts. If you set this key, the engine sends a limited number of eligible public video URLs to `https://api.datafortok.com/v1/tiktok/video` before trying `yt-dlp`. The limit depends on the run depth. This can recover posts when TikTok blocks local extraction. A read can incur a charge even if the engine times out waiting for the result. Check [DataForTok pricing](https://datafortok.com/pricing) before enabling it. Remove the key to disable the reader.

The engine sends a per-video idempotency key and reserves half the remaining extraction time for `yt-dlp`. Missing, malformed, mismatched, and undated replies fall back to `yt-dlp`. HTTP 401, 402, or 403 stops new DataForTok requests for the run. Requests already in progress can finish. You still need `yt-dlp` and a discovery source. Instagram and ScrapeCreators search are unchanged.

<a id="fetchgrid-instagram-reader"></a>

**`FETCHGRID_API_KEY`** - Optional metered reader for the keyless Instagram fallback. The fallback runs when no ScrapeCreators key is configured, or when ScrapeCreators runs out of credits and returns no usable posts. If you set this key, the engine sends a limited number of eligible discovered Instagram Reel/post shortcodes to `https://api.fetchgrid.cc/v1/instagram/post` before trying `yt-dlp`, recovering engagement metrics, captions, and post dates when Instagram gates local `yt-dlp` extraction behind login. Failed synchronous HTTP `4xx`/`5xx` calls are not charged by FetchGrid; check [FetchGrid pricing](https://api.fetchgrid.cc/pricing) before enabling it. Remove the key to disable the reader.

The engine sends a per-post idempotency key and reserves half the remaining extraction time for `yt-dlp`. Missing, malformed, mismatched, and undated replies fall back to `yt-dlp`. HTTP 401, 402, or 403 stops new FetchGrid requests for the run. TikTok and ScrapeCreators search are unchanged.

**`LAST30DAYS_AMAZON_DOMAIN`** - optional, default `https://www.amazon.com`. The marketplace the `amazon` source searches; set it to `https://www.amazon.co.uk`, `https://www.amazon.de`, and so on. Product URLs are validated against this host, so records from other marketplaces are rejected. The treg backend (`TREG_API_KEY`, which serves amazon.com even when the Bright Data CLI is ready) reads amazon.com only, so another marketplace needs the Bright Data CLI; with only a treg key the source stays off and `doctor` says why.

**`LAST30DAYS_META_ADS_COUNTRY`** - optional, default `US`. The Ad Library country the `meta_ads` source queries, as a two-letter code. The endpoint accepts exactly one country per call, so this selects it rather than widening it. There is deliberately no durable env form of the advertiser-page override: a page id belongs to one topic, and env values are inherited by every competitor sub-run in a comparison, which would render one brand's ads as every peer's. Use `--meta-ads-page` per run instead.

### Local corpus (your files)

Register persistent directories with `LAST30DAYS_CORPUS_DIRS`. Separate paths with `:` on macOS/Linux (the platform path separator is `;` on Windows):

```bash
# ~/.config/last30days/.env
LAST30DAYS_CORPUS_DIRS=~/notes:~/meeting-transcripts
# LAST30DAYS_CORPUS_IN_EXPORT=1  # explicit agent-JSON opt-in; off by default
```

The slash-command experience remains primary: ask `/last30days` to include your registered notes. For direct engine scripting or development, the equivalent one-off invocation is:

```bash
python3 skills/last30days/scripts/last30days.py "MCP servers" \
  --corpus ~/notes --corpus ~/meeting-transcripts
```

**Privacy:** corpus files are read locally, never sent through a source HTTP client, never forwarded to `LAST30DAYS_API_BASE`, never included in remote reranker/fun-scoring prompts, and do not consume network-source concurrency or retry budget. Matches appear in a badged **From your files** section. Corpus candidates are removed from `--publish-html`, `library feed --publish`, and the versioned agent JSON export by default, including corpus-derived cluster titles and source outcomes. Set `LAST30DAYS_CORPUS_IN_EXPORT=1` only when you intentionally want corpus results in the agent JSON written to local stdout/files. The unversioned `--json-profile=raw` debug dump remains a full local report and can contain corpus text; do not redirect it to an external system unless that is intentional. Extracted text is cached by file mtime in `~/.config/last30days/corpus-cache.json` with mode `0600`; a corpus-bearing `last-report.json` cache is also tightened to `0600`. Delete either cache at any time to clear it.

### Source requirements

For a request such as `/last30days What photos and carousels did @example share on Instagram this month?`, the host can pass `--ig-creators=example --ig-creator-feed`. The Instagram lane reads one recent feed page per named account with a direct `SCRAPECREATORS_API_KEY`. It keeps posts dated within the requested window, so older posts beyond the first page can be missed. Video transcripts and opt-in comments use separate requests.

The source table covers the engine's research sources and optional comment or transcription layers. Availability depends on the keys, tools, and opt-ins below; listing a source does not enable it. Ask `/last30days` to include a source, or use the engine flags for scripting and development.

| Source | Key(s) | Required for | Free tier |
|---|---|---|---|
| Local corpus | `--corpus <dir>` or `LAST30DAYS_CORPUS_DIRS` | private `.md`/`.txt`; `.pdf` when `pdftotext` is on PATH | yes (offline) |
| Reddit (public) | none (default free keyless path). With `SCRAPECREATORS_API_KEY`: search backfill when the free path returns fewer than 5 on-topic threads by default (`LAST30DAYS_REDDIT_SC_MIN_ITEMS=<N>` changes the floor, `LAST30DAYS_REDDIT_SC_MIN_ITEMS=0` backfills only when it returns nothing); `LAST30DAYS_REDDIT_BACKEND=scrapecreators` pins SC primary with free fallback. `LAST30DAYS_REDDIT_KEYLESS_RATE` paces unauthenticated reddit.com requests (default `1` req/sec). Optional logged-in session with its own consent (`REDDIT_BROWSER_CONSENT`, `REDDIT_FROM_BROWSER`; see [Logged-in Reddit session](#logged-in-reddit-session)) | always on; SC knobs require `SCRAPECREATORS_API_KEY` | yes |
| Hacker News | none | always on | yes |
| dev.to | none | **off by default**, with no traffic to dev.to unless activated. `--devto-tags=<t1,t2>` (the host infers 1-3 tags for tech topics) turns it on for that run, like `--trustpilot-domain`. `INCLUDE_SOURCES=devto` or `--search devto` turns it on without tags, running only the keyword search. Queries up to 1/2/3 tags (quick/default/deep) plus one keyword search whose hits must pass relevance, then fetches comments for the top 3 surviving articles. Comments containing link shorteners are dropped as spam. `EXCLUDE_SOURCES=devto` wins | yes (public Forem API, no key) |
| V2EX | none | **off by default**, with no traffic to V2EX or SOV2EX unless activated. `INCLUDE_SOURCES=v2ex` or `--search v2ex` turns it on. Searches topics created in the window through SOV2EX (`www.sov2ex.com`, the community-run V2EX search index; 10/20/40 topics at quick/default/deep, every query term required, hits must pass relevance), then fetches replies for the top 3 surviving topics from the V2EX API (`www.v2ex.com`, about 120 requests an hour per IP). `EXCLUDE_SOURCES=v2ex` wins | yes (public APIs, no key) |
| Juejin (掘金) | none | **off by default**, with no traffic to Juejin unless activated. `INCLUDE_SOURCES=juejin` or `--search juejin` turns it on. Searches articles through Juejin's public web API (`api.juejin.cn`), which has no date filter and returns recent articles in no strict order, so it pages through 1/3/5 pages of 20 (quick/default/deep), keeps in-window articles whose text passes relevance, and ranks them by likes, comments, saves and views (10/20/30 kept). Then fetches the most-liked comments for the top 3 articles that have comments; bot comments and the author's own are dropped. `EXCLUDE_SOURCES=juejin` wins | yes (public API, no key) |
| Bilibili | none | Opt in with `INCLUDE_SOURCES=bilibili` or `--search bilibili`. Search videos through `api.bilibili.com` and fetch comments on up to three ranked videos. | yes (no key) |
| Douyin | none | Opt in with `INCLUDE_SOURCES=douyin` or `--search douyin`. DuckDuckGo and, on fallback, Startpage receive your query with `site:douyin.com`. These web results can lack dates and engagement. Historical windows exclude undated videos and may return nothing. | yes (no key) |
| Weibo | none | Opt in with `INCLUDE_SOURCES=weibo` or `--search weibo`. Search dated posts through `m.weibo.cn`. | yes (no key) |
| Zhihu | none | Opt in with `INCLUDE_SOURCES=zhihu` or `--search zhihu`. Search dated questions, answers, and articles through `www.zhihu.com`. | yes (no key) |
| Polymarket | none | always on | yes |
| StockTwits | none | auto-on for ticker/crypto topics only (gated by symbol detection); never registered for non-financial topics | yes (public API, ~200 req/hr per IP) |
| DripStack | none | opt-in only: per run with `--search dripstack`, or persistently with `INCLUDE_SOURCES=dripstack` in `.env`. Searches premium financial newsletters and analyst writeups via a free, public search API — no key needed. Never active without the opt-in. | yes when opted in (public API, no auth) |
| Trendshift | none | opt-in only: per run with `--search trendshift`, or persistently with `INCLUDE_SOURCES=trendshift` in `.env`. Reads its public daily GitHub repository ranking and provides a current momentum snapshot for GitHub research and discovery. No key or cookies; never active without the opt-in. | yes (public HTML, no auth) |
| [FXMacroData](https://fxmacrodata.com/documentation/quickstart) | USD stays keyless even if you set `FXMACRODATA_API_KEY` for other currencies | Off by default. Use `INCLUDE_SOURCES=fxmacrodata` or `--search fxmacrodata`. `EXCLUDE_SOURCES=fxmacrodata` wins. Sends up to three currency codes and calendar dates to `api.fxmacrodata.com` for topics such as EUR/USD, FOMC, or Japan inflation. Reports the latest release per indicator within the window and upcoming headlines through day 14. Historical runs may miss earlier releases because the API lookup uses only the latest snapshot. | USD has a 15-minute delay and a 100-request daily limit. Other currencies require a [paid plan](https://fxmacrodata.com/subscribe). |
| GitHub | none for public REST access; optional `GITHUB_TOKEN` or authenticated `gh` CLI for higher rate limits | available without a key or CLI; unauthenticated result volume is capped | yes |
| YouTube | `yt-dlp` CLI installed; `SCRAPECREATORS_API_KEY` adds transcript rescue and a search backfill when yt-dlp returns fewer than 3 videos by default | always on if `yt-dlp` present; keyed search backfill and transcript rescue spend ScrapeCreators credits | yes |
| Podcasts | `yt-dlp` CLI installed on PATH (or `LAST30DAYS_YOUTUBE_SSH_HOST`); no API key and no ScrapeCreators fallback | always on when `yt-dlp` is available; searches long-form (>19m) YouTube podcast episodes via YouTube's Long+Date search filters, extracts chapter metadata and direct HTTPS `.vtt` timestamped quotes (`&t=<seconds>s`), and deduplicates overlapping video IDs against `youtube`. `EXCLUDE_SOURCES=podcasts` (or `podcast`) turns off podcasts only; `EXCLUDE_SOURCES=youtube` suppresses both `youtube` and `podcasts` unless overridden with `--search podcasts`. Accepts `--podcast-channels` (up to 3 `@handle` or `UC...` IDs, single-topic only) | yes (free, keyless via `yt-dlp`) |
| YouTube comments | `yt-dlp` CLI installed — **free and keyless, no API key and no opt-in needed**. Falls back to `SCRAPECREATORS_API_KEY` + `INCLUDE_SOURCES` containing `youtube_comments` only when yt-dlp is absent. Suppress with `EXCLUDE_SOURCES=youtube_comments`. | top comments (by likes) on the top ~3 videos by engagement | yes — free via yt-dlp (no credits spent) |
| TikTok comments | `SCRAPECREATORS_API_KEY` + `INCLUDE_SOURCES` contains `tiktok_comments` (**on by default** — Step 5 Recommended tier) | top comments (by `digg_count`) on up to 12 kept TikTok posts from TikTok's public web comment endpoint (free, no key). When that endpoint returns nothing, or `LAST30DAYS_TIKTOK_PUBLIC_COMMENTS=off`, ScrapeCreators comments on the top ~3 posts instead | free when the public endpoint answers; otherwise ~3 calls/run; 10K free calls |
| Instagram comments | `SCRAPECREATORS_API_KEY` + `INCLUDE_SOURCES` contains `instagram_comments` (**on by default** — Step 5 Recommended tier) | top comments (by `comment_like_count`) on the top ~3 Instagram posts, via `/v2/instagram/post/comments` | ~3 calls/run; 10K free calls |
| Digg | `digg-pp-cli` on PATH (auto-installed during first-run setup via `npx -y @mvanhorn/printing-press-library@0.1.27 install digg --cli-only`; binary defaults to `$HOME/.local/bin` — Hermes/OpenClaw agent subprocesses must inherit that dir on PATH for Digg to activate; prior pp-digg installs use the same path) | always on if `digg-pp-cli` on PATH; searches every Digg topic (`ai`, `tech`, `world-business`, `sports`, `science`, `gaming`, `entertainment`), ranks stories by Digg Score and shows the score on each item. An older `digg-pp-cli` (2026.10.x) still works but searches only `ai` and `tech` and reports no scores; the brief marks Digg partial with an upgrade note and `doctor` shows the fix, which is to re-run the install command in this row. A `digg-pp-cli` older than 2026.10.1 cannot run the engine's search at all: setup upgrades it in place with that command (reported as upgraded), and `doctor` reports it as degraded with the same command | yes (free, keyless, read-only) |
| arXiv | `arxiv-pp-cli` on PATH (auto-installed during first-run setup via `npx -y @mvanhorn/printing-press-library@0.1.27 install arxiv --cli-only`) | always on if `arxiv-pp-cli` on PATH; fires on research/technical topics and stays quiet otherwise (relevance + 365-day recency gating) | yes (free, keyless) |
| Techmeme | `techmeme-pp-cli` on PATH (auto-installed via `... install techmeme --cli-only`) | always on if `techmeme-pp-cli` on PATH; searches Techmeme's live archive and keeps only headlines dated within the research window (undated headlines flow through as low-confidence) | yes (free, keyless) |
| News RSS | `news-rss-pp-cli` on PATH (auto-installed during first-run setup via `npx -y @mvanhorn/printing-press-library@0.1.27 install news-rss --cli-only`) | always on if `news-rss-pp-cli` on PATH; searches mainstream news across Google News RSS and Bing News RSS plus any user-imported OPML or curated RSS packs synced into `news-rss-pp-cli`'s local SQLite FTS5 store (`news-rss-pp-cli feeds import <file.opml>` + `news-rss-pp-cli sync`). Keeps only stories dated within the research window. Optional env vars: `LAST30DAYS_NEWS_RSS_SOURCES` (comma-separated subset of `google,bing,local`, default `google,bing,local`) and `LAST30DAYS_NEWS_RSS_DB` (custom SQLite DB path). `EXCLUDE_SOURCES=news_rss` turns it off | yes (free, keyless) |
| Yahoo Finance | `yahoo-finance-pp-cli` on PATH (auto-installed during first-run setup via `npx -y @mvanhorn/printing-press-library@0.1.27 install yahoo-finance --cli-only`; an install from before this CLI was added gets that command from `doctor`) | the share-price line on topics that resolve to a listed company or the person who leads one; quiet on every other topic, which is expected and not a fault. The topic text goes to Wikidata (`www.wikidata.org`) to find the company when it looks like a company or a person's name; the CLI then sends Yahoo Finance the ticker symbol and, to confirm a symbol, the company name. When the Wikidata lookup fails (an error, a timeout or a rate limit, not an answer that names no company), the topic text itself is sent to Yahoo Finance's symbol search as a fallback; its first stock is used only when its name is the topic and its symbol is a US one, and the Resolved line then reads `Ticker TSLA (Yahoo match)`. A `--ticker` from the hosting model replaces both lookups; see [`--ticker` flag](#--ticker-flag). `EXCLUDE_SOURCES=yahoo_finance` turns it off: nothing is sent to Yahoo Finance and no price line or failure note appears. It is not a search source, so `--search` and `LAST30DAYS_DEFAULT_SEARCH` cannot name it and do not turn it off. The Wikidata lookup still runs while jobs can use the company; `EXCLUDE_SOURCES=yahoo_finance,jobs` skips it too, so the topic is not sent to Wikidata and the Resolved line shows no ticker | yes (free, keyless; Yahoo rate-limits some networks, and a failed symbol search or price fetch is reported as degraded with no price line) |
| Trustpilot | `trustpilot-pp-cli` on PATH (NOT auto-installed; install on demand via `npx -y @mvanhorn/printing-press-library@0.1.27 install trustpilot --cli-only`) + (`INCLUDE_SOURCES` contains `trustpilot`, `--search` includes `trustpilot`, **or** an explicit `--trustpilot-domain` / plan-level `trustpilot_domain`) | **opt-in, off by default**; company TrustScore, review count, and an AI summary, rather than individual reviews restricted to the research window. `--trustpilot-domain=<domain>` (and per-entity `trustpilot_domain` in `--competitors-plan`) auto-activates the source for that run and bypasses the brand-shape gate. `EXCLUDE_SOURCES=trustpilot` still wins. Bare company names resolve to the review-page domain through the CLI only when the source is active. A research run never opens a browser: with no fresh session (it lasts about four minutes) the engine reads the CLI's cached record for the domain (`info <domain> --local`), when one exists and is at most 30 days old, and labels the item with its cache age (`cached 3 days ago`). With no cached record the source is skipped quietly (not a failed source) and Source Coverage names the fix, `trustpilot-pp-cli auth login`, which opens Chrome once to refresh it. `--diagnose` reports `trustpilot_can_run` (a fresh session, or at least one cached company record) and `doctor` says the same in the Trustpilot note, so a host resolves `--trustpilot-domain` only when the lane can return something. `LAST30DAYS_TRUSTPILOT_NO_BROWSER=1` skips the entire source, even with a warm session | yes (no API key; cookie-replay after the one-time harvest) |
| Amazon | `brightdata` CLI on PATH (NOT auto-installed: `npm i -g @brightdata/cli`) with `BRIGHTDATA_API_KEY` or credentials from `brightdata login`, or `TREG_API_KEY` (amazon.com only, and only with `TREG_DISCLOSURE=accepted` or `amazon` in `INCLUDE_SOURCES`; treg then wins on amazon.com when both are ready, Bright Data serves other storefronts) + (`INCLUDE_SOURCES` contains `amazon` **or** `--search` includes `amazon`) | **opt-in, off by default**; with `TREG_API_KEY` and `TREG_DISCLOSURE=accepted`, the host passes `--search amazon` for product and shopping questions with no `INCLUDE_SOURCES` entry, never for unrelated topics, and on a person topic only for a product the person makes or sells; product ratings, rating counts, and prices, plus a capped sample of written reviews. `--amazon-query=<keyword>` changes the product keyword but does not activate the source. `LAST30DAYS_AMAZON_DOMAIN` selects the marketplace. `EXCLUDE_SOURCES=amazon` wins | metered Bright Data usage; each product search and review request uses your account's allowance. Check your account for current quota and pricing. On treg, about $0.0135 per search and $0.00015 per review pull |
| X / Twitter | one of: `X_BEARER_TOKEN` (official X API v2; opt-in outside Grok Bot: `LAST30DAYS_X_BACKEND=xapi`; covers recent posts, about the last week, unless your X developer project has full-archive access), a signed-in `grok` CLI (opt-in: `LAST30DAYS_X_BACKEND=grok`), `AUTH_TOKEN` + `CT0` (browser cookies, Bird CLI), `XAI_API_KEY`, `XQUIK_API_KEY`, or `FROM_BROWSER` (cookie-jar auth). On a Grok Bot host the bot's built-in X tools (then the X connector) serve X first; see [Grok Bot](#grok-bot) | X items in results | X API bearer = your X developer project's credits; grok = Grok plan, opt-in only; cookie-jar / Bird = free; Xquik / xAI = key-based |
| TikTok | `SCRAPECREATORS_API_KEY`; without it, the keyless lane (`yt-dlp` plus a discovery source; see Keyless TikTok and Instagram below the table). No `INCLUDE_SOURCES` entry required | available whenever the key is set or the keyless lane is armed; suppress with `EXCLUDE_SOURCES=tiktok` | 10K free calls; local extraction is free, optional DataForTok reads are metered |
| Instagram | `SCRAPECREATORS_API_KEY`; without it, the keyless lane, best effort with low recall (see Keyless TikTok and Instagram below the table). No `INCLUDE_SOURCES` entry required | Instagram Reels; available whenever the key is set or the keyless lane is armed; suppress with `EXCLUDE_SOURCES=instagram` | 10K free calls; raise `LAST30DAYS_TRANSCRIPT_TIMEOUT` (default 30s) if SC is slow on your network |
| Threads | Add `threads` to `INCLUDE_SOURCES`. With a ScrapeCreators key, existing searches use that provider. Otherwise install Chrome or Chromium plus Playwright or `uv`, or use a [Threads user token](#threads-official-api). | Search posts and optionally check matching trends | ScrapeCreators calls use credits. Browser search needs no key. Check Meta access and quotas before using Graph. |
| Pinterest | `SCRAPECREATORS_API_KEY` + `INCLUDE_SOURCES` contains `pinterest` | Pinterest items | 10K free calls |
| LinkedIn | `SCRAPECREATORS_API_KEY`, or else `TREG_API_KEY` (ScrapeCreators wins when both are set, except that the hosted-proxy ScrapeCreators lane yields to treg when LinkedIn is on only through `TREG_DISCLOSURE=accepted`) + `INCLUDE_SOURCES` contains `linkedin`; with `TREG_API_KEY` and `TREG_DISCLOSURE=accepted`, no `INCLUDE_SOURCES` entry is needed | LinkedIn posts + articles (articles rank as high signal on person topics) | 10K free calls on ScrapeCreators; on treg, about $0.002 to $0.004 per search. On by default with an accepted treg key, else a power-user opt-in. `EXCLUDE_SOURCES=linkedin` wins |
| Meta Ads | `SCRAPECREATORS_API_KEY` + (`INCLUDE_SOURCES` contains `meta_ads` **or** `--search` includes `meta_ads`) | **opt-in, off by default**; a brand's live Meta Ad Library creatives that *launched* inside the window, with ad copy, launch date, placements, CTA, landing product, any promo code, and spoken transcripts for the newest video ads. The 📣 footer names the advertiser page that was resolved, plus how much the brand is still running from before. Paid message only, never audience reaction: Meta publishes reach and spend for political ads alone, so commercial creatives carry no engagement. `--meta-ads-page=<page_id>` skips name-based resolution when it picks the wrong company or the brand advertises under product-line page names; `LAST30DAYS_META_ADS_COUNTRY` selects a non-US Ad Library (one country per call). `EXCLUDE_SOURCES=meta_ads` wins. Never auto-fires and never inferred from topic shape: on a non-brand topic, resolution returns unrelated advertisers | 10K free calls; a default run spends at most 7 (1 resolve, plus 1 more only when the first search finds no name match, + up to 2 creative pages + up to 3 transcripts), billed per request. Power-user opt-in, not offered during first-run onboarding |
| Telegram | `SCRAPECREATORS_API_KEY` + (`--telegram-sources=<handles>` **or** `TELEGRAM_SOURCES=<handles>` with `INCLUDE_SOURCES=telegram` or `--search telegram`) | **opt-in, off by default**; public channel posts only (no keyword discovery). `--telegram-sources=aipost,durov` auto-activates for that run; `TELEGRAM_SOURCES` alone does not. Accepts bare handle, `@handle`, `t.me/URL`, or `t.me/s/URL`; rejects joinchat links and numeric -100 IDs. `INCLUDE_SOURCES=telegram` or `--search telegram` without a channel list does not fetch. `EXCLUDE_SOURCES=telegram` wins. `TELEGRAM_MAX_PAGES` overrides page cap (quick=1, default=3, deep=6). Never on Recommended onboarding tier. | 1 credit per live posts page; 10K free calls |
| Xiaohongshu (RED) | logged-in x-mcp browser plugin or `xiaohongshu-mcp` service; optional `XIAOHONGSHU_API_BASE` for custom URLs | requested-only via `--search xhs` or `--search xiaohongshu`; auto-probes `http://localhost:18060` then `http://host.docker.internal:18060` | no last30days API key; depends on your local browser-session service |
| Bluesky | `BSKY_HANDLE` + `BSKY_APP_PASSWORD` | Bluesky items | yes (app password at bsky.app) |
| TruthSocial | `TRUTHSOCIAL_TOKEN` | TruthSocial items | yes |
| LinkedIn person profile and posts | `DEEPLINE_API_KEY` or `TREG_API_KEY` (treg needs `TREG_DISCLOSURE=accepted`, LinkedIn opted in, or a supplied URL) + a person run (`--employer`, `--linkedin`, `--linkedin-candidate`, `--email`, or `--person`) | the person's current role, history, and own posts and reshares; posts inside the window rank, and older ones (up to a year) appear in the Person Profile when the window is thin. Without the key, ScrapeCreators reads a supplied or opted-in (`INCLUDE_SOURCES=linkedin`) profile for posts and links only | about $0.07 per person run at most on Deepline; on treg, about $0.001 to $0.004 per people lookup. `EXCLUDE_SOURCES=linkedin` stops every person read, on every backend |
| Employer bio page | none; a person run with an employer domain, a work email, or an employer name the engine can resolve | the person's bio, title, and own links from the employer's team, about, leadership, or people page; links fill empty `--x-handle` / `--github-user` slots | free |
| Web search | one of: `BRAVE_API_KEY`, `EXA_API_KEY`, `SERPER_API_KEY`, `PARALLEL_API_KEY` | `--auto-resolve` and Step 2 supplements | Brave has a free tier; native WebSearch on Claude Code / Codex / Gemini works as a fallback |
| Perplexity Agent API / Search API / Deep Research | `PERPLEXITY_API_KEY` (preferred) or `OPENROUTER_API_KEY` (Sonar fallback) | `INCLUDE_SOURCES=perplexity`; `--deep-research` uses background Agent API with a direct key or synchronous Sonar through OpenRouter | no |
| Caption-free transcription | `GROQ_API_KEY` (preferred) or `OPENAI_API_KEY` (paid backstop), with `ffmpeg` installed | Transcribes audio or video without captions. The helper ships with the skill and is available to direct callers. | Groq offers a free tier. OpenAI uses [`gpt-transcribe`](https://developers.openai.com/api/docs/models/gpt-transcribe), which requires a paid API tier. |
| Jobs / careers pages | none for public ATS/careers pages; a configured web backend can improve discovery and fallback | `--hiring-signals`, `--search jobs`, a host research plan that includes `jobs`, or any host-planned run about a company (`--official-site`, `--ticker`, `--company`, or a resolved company), where the engine adds `jobs` itself. Engine-planned company runs may add it automatically when no source list is supplied | public ATS/careers access is keyless; a configured web provider may charge for discovery or fallback |
| Patents | none (US Patent Public Search, `ppubs.uspto.gov`, read without an account) | any run about a company (a topic the engine resolves to a company, or a company the host names with `--company`), with no flag. Skipped on comparison runs, `--quick`, `--hiring-signals` and `--mock`. `EXCLUDE_SOURCES=patents` or `LAST30DAYS_NO_PATENT_DIGEST=1` turns it off; see [Patent filings](#patent-filings) | yes (free, keyless; quiet for a company with no filings in the window, and if USPTO starts requiring sign-in) |

**Instagram recovery budget.** When the primary reels search returns no results or HTTP 404, Instagram can recover Google-indexed reels through ScrapeCreators. Each source fetch shares at most 1 Google page and 9 post-detail attempts at quick depth, 2 and 16 at default depth, or 3 and 27 at deep depth across its expanded queries. These calls spend credits; primary searches, transcripts, comments, and later source retries are outside those counts. Successful details are reused by reel shortcode within the fetch. The source's time budget also covers transcripts and comments: if it expires, completed reels remain available as partial coverage and no further requests start. A request already accepted by the provider can still be charged.

**Keyless TikTok and Instagram.** Without `SCRAPECREATORS_API_KEY`, or when ScrapeCreators answers HTTP 402 (credits exhausted), TikTok and Instagram run a keyless lane: the engine finds public post URLs, then reads each post with `yt-dlp`, logged out (no browser session is ever handed to it). It is armed when `yt-dlp` is installed and at least one discovery source exists, tried in this order: `LAST30DAYS_SEARXNG_URL`, `SERPER_API_KEY`, `EXA_API_KEY` (TikTok only; Exa returns no Instagram posts), `BRAVE_API_KEY`, then the keyless web floor. On a host with its own web search (`LAST30DAYS_NATIVE_SEARCH=1`) the keyless floor is off and the host's search takes its place: the runbook has the host search `site:tiktok.com` and `site:instagram.com` and pass what it finds with [`--shortform-urls`](#--shortform-urls-flag). `doctor` lists the discovery sources armed for each platform.

What to expect: TikTok returns posts with views, likes, comments and captions; it also lists the recent videos of creators seen in discovery (creator expansion). Instagram is best effort with low recall: public pages only, no view counts, and no creator listing. Keyless TikTok videos get their top comments from TikTok's public endpoint, like keyed runs (`LAST30DAYS_TIKTOK_PUBLIC_COMMENTS`); Instagram comments stay ScrapeCreators-only. Keyless TikTok finds videos through creators, not keyword search, so the month's most viral posts usually need the key. Every post is dated from its id before any fetch and again from `yt-dlp`'s timestamp; a post outside the research window is never kept, so a thin window returns zero with the reason rather than older posts. Keep `yt-dlp` current (`yt-dlp -U`, or upgrade it the way you installed it), since TikTok and Instagram extraction breaks on old versions; installing the optional `curl_cffi` Python package next to `yt-dlp` lets it impersonate a browser, which some networks need.

| Variable | Meaning |
| --- | --- |
| `LAST30DAYS_SHORTFORM_FRESHNESS` | Asks the discovery backends for recent results: Serper `tbs=qdr:m`, Brave `freshness=pm`, Exa `startPublishedDate` at the window start, SearXNG `time_range=month`, and pinned Parallel or Parallel MCP at the window start. `on` (default), `off`, or a comma list of backends to turn it on for (`serper,exa`). |
| `LAST30DAYS_SHORTFORM_CREATOR_EXPANSION` | `on` (default) or `off`. TikTok creator expansion: each creator handle seen in discovery or in a host post URL is listed for its recent in-window videos whose titles pass the topic bar (3 / 5 / 8 creators and 5 / 8 / 12 videos each at quick / default / deep). Creator profiles the host passes in `--shortform-urls` are listed either way. |

### Threads official API

With a ScrapeCreators key or proxy, Threads keeps using ScrapeCreators. Without one, the browser sends your query to threads.com while logged out. Install Google Chrome or put `chromium` or `chromium-browser` on PATH. Add `uv` to PATH, or run `python -m pip install playwright` and `python -m playwright install chromium`. The `uv` path downloads Playwright on demand. Set `LAST30DAYS_THREADS_BROWSER=off` to disable the browser.

You can use the optional official API alongside browser search or on its own with a user token. The engine sends API requests to `graph.threads.net`. Both tokens come from a Meta app with the Threads use case ([docs](https://developers.facebook.com/documentation/threads/)); the engine only reads, it never posts, replies or reads insights.

- `THREADS_ACCESS_TOKEN`: a Threads user access token with `threads_basic` and `threads_keyword_search` (long-lived tokens last 60 days; refresh them yourself). Adds `GET /keyword_search` results (recent and top, limited to the research window with `since`/`until`). Until Meta approves the app for `threads_keyword_search`, the endpoint only searches the token owner's own posts. API results carry no like/reply counts, so a post the browser also found keeps the browser copy. With this token Threads stays available when `LAST30DAYS_THREADS_BROWSER=off`.
- `THREADS_APP_TOKEN`: an app access token, `TH|<app id>|<app secret>`. Only for windows ending today, checks `GET /trending_topics` and, when a trend matches the topic, notes it in the Threads result; its posts are added when the app has advanced Trending Topics access. `LAST30DAYS_THREADS_TRENDS_COUNTRY` picks `US` (default) or `JP`, the only countries Meta serves.

Tokens travel in an `Authorization: Bearer` header over HTTPS (never in the URL), are scrubbed from errors, are never handed to the browser helper, and show in `doctor` only as present or absent. Store them like the other keys (`setup --store-key`, the keychain script, or `~/.config/last30days/.env`). Threads still needs the `INCLUDE_SOURCES=threads` opt-in or `--search threads`.

**Reddit keyless pacing.** Unauthenticated reddit.com requests (site search, listing partials, shreddit) share one token bucket. The default is `1` request per second with a burst of 2, slow enough that engine fan-out does not trip HTTP 429 on a typical home IP. Set `LAST30DAYS_REDDIT_KEYLESS_RATE` to a float req/sec to trade wall-clock for coverage: higher finishes faster and loses more sub-requests to 429; lower is safer and slower. Invalid or non-positive values fall back to `1`. A 429'd search or listing sub-request is retried once after a short jittered pause, still through the limiter. Identical reddit.com requests within one command (subreddit listings, listing feeds, comment pages, which repeat across subqueries) are fetched once and memoized, so a typical four-subquery run issues roughly a quarter of the requests it used to. Comment enrichment covers 4 / 8 / 12 threads per subquery at quick / default / deep depth. This does not change ScrapeCreators routing (`LAST30DAYS_REDDIT_BACKEND` / `LAST30DAYS_REDDIT_SC_MIN_ITEMS`).


**YouTube proxy.** Set `YOUTUBE_PROXY` (or the shorter alias `YT_PROXY`) to route all yt-dlp traffic through a proxy. Useful when YouTube is blocked in your region. Accepts any proxy URL that yt-dlp supports: `socks5://127.0.0.1:1080`, `http://proxy.example.com:3128`, etc. `YOUTUBE_PROXY` takes precedence over `YT_PROXY`. Only yt-dlp calls are routed through this proxy — other HTTP requests the skill makes (ScrapeCreators, OpenAI, etc.) are unaffected. To route all traffic, use the standard `HTTP_PROXY` / `HTTPS_PROXY` environment variables instead.

```bash
# In .env or environment
YOUTUBE_PROXY=socks5://127.0.0.1:1080
```

**YouTube transcript tuning.** `LAST30DAYS_YT_SUB_LANGS` controls the comma-separated caption-language priority passed to yt-dlp and defaults to `en,es,pt`. yt-dlp asks for uploaded subtitles as well as auto captions, and requests every language's original-speech track before any plain code (`en-orig,es-orig,pt-orig,en,es,pt`), so auto-dubbed videos, including ones dubbed from Spanish or Portuguese into English, reach their original track before a rate-limited translated track stops the download; when both tracks download, the plain one (the uploaded subtitle, if any) is used. The ScrapeCreators transcript fallback tries at most the first three distinct languages in that order, with a shared 30-second deadline per video; it stops after the first usable transcript. `LAST30DAYS_YT_PLAYER_CLIENT` defaults to `android` so yt-dlp can pass YouTube's web bot-gate without cookies (search, transcripts, and comments); set it empty to disable. When `SCRAPECREATORS_API_KEY` is available, yt-dlp uses one fast attempt before the paid fallback; set `LAST30DAYS_YT_TRANSCRIPT_FAST_TIMEOUT` to the number of seconds allowed for that attempt when a throttled host needs longer than the 12-second default, and `LAST30DAYS_YT_TRANSCRIPT_FAST_ATTEMPTS` (default `1`) to give yt-dlp more tries before the paid fallback. Set `LAST30DAYS_YOUTUBE_BACKEND=yt-dlp` to keep YouTube entirely on yt-dlp while the key still serves other sources: no ScrapeCreators YouTube search, transcript, or comment calls, and yt-dlp gets the keyless retry budget. Once a run's research budget is spent, a YouTube lane still finishing in the background makes no ScrapeCreators calls. yt-dlp tries up to three times the transcript target (2 at default depth, 8 at deep) so videos without captions don't starve it, but paid ScrapeCreators rescues of failed fetches stop once they have filled the target. A VTT completed before the timeout is reused rather than discarded. `LAST30DAYS_YT_SEARCH_TIMEOUT` sets the per-search yt-dlp deadline (default 120s). Another expanded search starts only when the lane still has more than the transcript reserve left: 60 seconds at the default target of 2 transcripts, 75 seconds at the deep target of 8, and a straight line between those. After yt-dlp hits HTTP 429 or a bot-check, later transcripts in that search go straight to ScrapeCreators when a key is set; with no key they still try yt-dlp. A transcript stopped by the lane deadline is logged as that deadline. Comparison-mode fan-out also caps concurrent yt-dlp processes process-wide and caches identical searches within a run so redundant `ytsearch` calls do not self-throttle the same IP.

**Caption availability.** The YouTube transcript path retrieves existing caption tracks; it does not generate speech-to-text transcripts for caption-free videos. Adding `GROQ_API_KEY` or `OPENAI_API_KEY` does not enable that behavior.

**YouTube search backfill.** With `SCRAPECREATORS_API_KEY` set, `LAST30DAYS_YT_SC_MIN_ITEMS` defaults to `3`: a yt-dlp search returning 0, 1, or 2 videos makes one ScrapeCreators search per stream attempt. Set `0` for the previous empty-only behavior, or another positive integer to change the floor. An invalid value behaves like `0`, so a typo does not increase paid usage. Each backfill also fetches ScrapeCreators transcripts until the run has its transcript target, counting transcripts yt-dlp already fetched, and tries at most 6 videos at default depth (up to 3 language requests per video); endpoint retries and optional comment enrichment can add calls. A later thin-source retry may run another backfill. Free results and their transcripts remain in the merged result. A clean thin result records backfill detail; actual yt-dlp or ScrapeCreators failures mark partial coverage if retry does not recover.

**YouTube SSH routing.** Set `LAST30DAYS_YOUTUBE_SSH_HOST=macmini` in your environment or `.env` to run yt-dlp searches, comment requests, transcript downloads, and yt-dlp-backed TikTok/Instagram enrichment on that SSH host, using its network connection. This can help when YouTube blocks your local datacenter IP. The local machine needs `ssh` on `PATH`, and the remote host must have `yt-dlp` on its non-interactive shell's `PATH` and allow SSH authentication without a password prompt (`BatchMode=yes`). Use a plain hostname or an alias from `~/.ssh/config`: only letters, digits, dots, underscores, and hyphens are accepted, with no leading hyphen. Put user and port settings in SSH config. An empty value disables routing; an invalid value prints a warning and is treated as unset. A value already set in the process environment takes precedence over one in `.env`.

A local `yt-dlp` binary is not required when `LAST30DAYS_YOUTUBE_SSH_HOST` is set to a valid host: the SSH setting satisfies the yt-dlp availability check for YouTube, TikTok, and Instagram, and remote execution failures surface on first use. When `LAST30DAYS_YOUTUBE_SSH_HOST` is unset or invalid, the pipeline checks for local `yt-dlp` on `PATH` (and without it, a ScrapeCreators key still enables YouTube via ScrapeCreators search directly). The remote transcript path downloads VTT captions into a temporary directory and returns their contents over SSH. If it yields no usable captions, the engine tries direct HTTP locally, then the usual ScrapeCreators fallback when eligible. This setting routes yt-dlp only.

**X backend priority (bird first).** The default X backend chain is bird (browser cookies) → xai (API key) → xurl (OAuth2 CLI) → xquik (API key). Cookies beat `XAI_API_KEY` when both are present. A leftover grok login never steals the X lane; see below. `xapi` (the official X API v2 with `X_BEARER_TOKEN`) is opt-in on these hosts (`LAST30DAYS_X_BACKEND=xapi`), so an ambient bearer never spends X API credits when the free path comes back empty. **Grok Bot exception.** On a Grok Bot host (`LAST30DAYS_HOST=grok-bot`) the unpinned chain is the official chain instead: xapi (`X_BEARER_TOKEN`) → xai (`XAI_API_KEY`) → xurl (the X API through X's CLI). When the bot fetched X itself (its built-in X tools, or the X connector), those results come first and the chain is not called at all; see [Grok Bot](#grok-bot) under Per-client patterns.

**xAI backend errors.** For an `xai:` authentication or model failure, check `XAI_API_KEY` and its chat/model permissions in console.x.ai. Set `LAST30DAYS_X_MODEL` to a model available to that key if the configured model is unavailable. For HTTP 402, check xAI billing and credits; for HTTP 429, wait for the xAI rate limit to reset; for a timeout, retry later. Logging into x.com or replacing `X_BEARER_TOKEN` does not repair the xAI API backend.

**Grok CLI (opt-in backup).** Install the Grok CLI (`npm install -g @xai-official/grok`; see https://docs.grok.com/ for other install options) and run `grok login`, and X can work with no X account, no browser cookies, and no `XAI_API_KEY`. However, grok is **opt-in only**: a leftover `~/.grok/auth.json` must never steal the X lane. Pin `LAST30DAYS_X_BACKEND=grok` to enable it. It is not "free" in the way the cookie path is: calls draw on your Grok plan, and depth costs several calls per run because the underlying tool caps each search at 10 posts. Results are validated before use — every returned post's ID is decoded to confirm it falls inside the requested date range, because the retrieval is performed by a language model and can otherwise return confident, well-formed posts that were never searched for.

**X chain budget.** A run gives the X backend chain one shared 90-second deadline (`X_CHAIN_DEADLINE_SECONDS`), and the X stream waits 180 seconds for it. A signed-in Grok plan can take 150–170 seconds for a single call, so the first call can outlive the 90s budget and the lane reports no posts. Set `LAST30DAYS_X_BUDGET_SECONDS` to give the chain more time (clamped at `240`, the default-depth grok per-call ceiling); a run that will submit X also waits the configured budget plus a 10-second margin for the lane to return, normalize and score what the last call found, with the standard 180s wait as a floor and the run's finalization cutoff as a hard ceiling (the later supplemental handle lanes and the thin-result retries' chain calls clamp to that same cutoff). Unset, non-finite, or non-positive values keep the 90s default, and a run with no X stream keeps its standard wait, so the auto chain's wall-clock bound is unchanged unless the setting is used.

The Grok backend supports stable `grok` builds at 1.0.46 or newer, as reported by `grok --version`. Research runs with a generated agent profile that removes local tools, skill discovery, and inherited MCP access while retaining hosted X search. Before a build receives your Grok credentials for the first time, last30days audits it locally: it runs that exact build against a fake xAI endpoint on 127.0.0.1 with fake credentials, checks that hosted X search is the only declared tool, and confirms the build refuses a forced shell command and file read. It takes a few seconds, costs no credits, never contacts xAI, and runs once per build; the verdict is saved in `grok-audit.json` in the last30days config dir. With an npm install, last30days audits and runs the native binary the npm package ships rather than its node launcher. A build that fails the audit is not used, and `doctor` names the failed check; running `doctor` again clears that result so the next run re-audits. If your build is older than 1.0.46 or fails the audit, update the grok CLI, remove the `LAST30DAYS_X_BACKEND=grok` pin to use the normal X backend chain, or select another configured X backend.

**X on cookie-less hosts.** Bird (the free X source) scrapes X using your logged-in browser cookies (`AUTH_TOKEN`/`CT0`), which agent hosts like OpenClaw, CI, or headless runs often can't supply — and scraping carries some account risk. On those, set `XQUIK_API_KEY` (or `XAI_API_KEY`) for full, ranked X coverage from a single API key: the same engagement-based ranking, first-party authorship, and handle (from/mentions) lanes the native X source gets. The official X API is the other keyed option: set `X_BEARER_TOKEN` and pin `LAST30DAYS_X_BACKEND=xapi`; it serves the same lanes but covers recent posts, about the last week, unless your X developer project has full-archive access. `--diagnose` reports whether the key is working (and flags an unpaid key as `payment-required`).

**Extra bird cookie lookups on Linux and Mac mini.** On a MacBook the X cookie path is unchanged (Firefox/Safari/Chrome extract, gated by `FROM_BROWSER`). On **extra hosts** the engine adds two more ways to hand bird a complete `auth_token`+`ct0` pair, tried in order (first COMPLETE pair wins; no half-pair merge; nothing is ever written to the `.env` and cookie values are never printed):

1. an explicit env `AUTH_TOKEN`+`CT0` (never overwritten);
2. the [`agentcookie`](https://github.com/mvanhorn/agentcookie) sidecar CLI — `agentcookie cookies --domain .x.com --json` — after `AGENTCOOKIE=on` or affirmative `BROWSER_CONSENT`; a soft dependency (absent = skipped; `AGENTCOOKIE=off` disables it) that delivers cookies on Linux, where the on-disk Chrome store can't be decrypted here;
3. a live signed-in Chrome/Chromium session over the DevTools Protocol (`Network.getAllCookies`), after explicit browser-cookie consent;
4. the mainline browser extract, when `FROM_BROWSER` already lists a browser (on a Mac mini with a browser opted in, this native read runs *before* the CDP read).

A host counts as an "extra host" when ANY of these hold: `AGENTCOOKIE=on` (explicit opt-in, any OS); the platform is Linux; a Darwin **Mac mini** (`sysctl -n hw.model` prefix `Macmini`); or a Darwin **agentcookie sink** role. The host is never inferred from the home directory, PATH, or Hermes/OpenClaw env — only those signals. A plain MacBook does no agentcookie spawn and opens no CDP socket unless `AGENTCOOKIE=on`.

CDP endpoint resolution (extra hosts only, no port scan): `BROWSER_CDP_URL` if set, else port `18800` when it answers as Chrome, else `9222` + the X display number. Port `18800` is the last30days extras **NUX convention** — the agent launches a throwaway login Chrome with `SAND_CHROME_REMOTE_DEBUG_PORT=18800` (see SKILL.md's "X on Linux / Mac mini"), so it is not confused with a daily Chrome profile on `9222`+display (box-chrome's own built-in default). `18800` is tried first but falls through when it yields no complete pair, so a logged-out Chrome there never shadows a logged-in profile; pin `BROWSER_CDP_URL` if a stale session answers there. A Node `--inspect` endpoint is rejected; a Chrome page target is required.

**Throwaway login helper (`box_chrome_login.py`).** When `FROM_BROWSER` selects `zen` or `egolite` without `chrome` or `chromium`, the helper skips the Chrome login. On other extra hosts with `box-chrome` on PATH, launch the throwaway login Chrome via `python3 skills/last30days/scripts/box_chrome_login.py --exec` (omit `--exec` to print the launch command; add `--json` for machine-readable output). By default it creates and verifies an owner-only `0700` per-user profile directory (`$XDG_RUNTIME_DIR/last30days-x-chrome`, `$XDG_CACHE_HOME/last30days/x-chrome`, or `~/.cache/last30days/x-chrome`) and confirms that the profile directory and every ancestor in its resolved path are trusted non-symlink directories that other local users cannot replace. Pass `--profile-dir <dir>` (and optionally `--url <url>`) to override the default profile path — for example when `~/.cache` is a symlink or group/world-writable — using a private `0700` directory under a trusted non-symlink path.

CDP reads require `BROWSER_CONSENT=true`, or an explicit Chromium browser / `auto` selection in `FROM_BROWSER` when no consent marker exists. A running debugging browser or `BROWSER_CDP_URL` alone grants no access. `BROWSER_CONSENT=false` and `FROM_BROWSER=off` each block CDP before endpoint discovery. Both refusal settings also block the `agentcookie` sidecar, even with `AGENTCOOKIE=on`.

**Sidecar consent on upgrade.** Host eligibility and an installed `agentcookie` binary no longer enable cookie reads by themselves. On an eligible host, set `BROWSER_CONSENT=true` after agreeing to browser-cookie discovery, or set `AGENTCOOKIE=on` to permit the sidecar specifically. A `FROM_BROWSER` selection alone does not authorize this separate source. Explicit refusal still wins; direct `AUTH_TOKEN`+`CT0` credentials remain usable without discovery.

**Sidecar-only migration.** If you previously combined `AGENTCOOKIE=on` with `BROWSER_CONSENT=false` or `FROM_BROWSER=off`, automatic sidecar reads now stop. To permit only the sidecar, keep `AGENTCOOKIE=on` and remove both `BROWSER_CONSENT` and `FROM_BROWSER` from the process environment, the active global `.env`, and any trusted project `.claude/last30days.env`. The global file is `~/.config/last30days/.env` unless `LAST30DAYS_CONFIG_DIR` selects another directory. With both settings absent, native browser and CDP reads stay disabled. Setting `BROWSER_CONSENT=true` also permits CDP reads, so do not use it merely to restore sidecar access.

**Example `.env` skeleton** (placeholders only - replace with your own values):

```bash
# Reasoning + planning (one provider; see priority below)
GOOGLE_API_KEY=<your-gemini-key>

# Optional web search API (one key is enough)
# BRAVE_API_KEY=<your-brave-key>
# EXA_API_KEY=<your-exa-key>
# SERPER_API_KEY=<your-serper-key>
# PARALLEL_API_KEY=<your-parallel-key>
# LAST30DAYS_WEB_BACKEND=parallel  # pin the engine to the Parallel API

# Optional sources
SCRAPECREATORS_API_KEY=<your-scrapecreators-key>
INCLUDE_SOURCES=tiktok,instagram
# LAST30DAYS_REDDIT_KEYLESS_RATE=1  # keyless reddit.com req/sec; lower = fewer 429s, slower runs
# Xiaohongshu is requested-only: run with --search xhs after starting a local
# browser-session service. Defaults probe localhost, then host.docker.internal.
# XIAOHONGSHU_API_BASE=http://localhost:18060
# V2EX (Chinese developer community) is opt-in, keyless: add v2ex to INCLUDE_SOURCES.
# INCLUDE_SOURCES=tiktok,instagram,v2ex
# Juejin (Chinese developer articles) is opt-in, keyless: add juejin to INCLUDE_SOURCES.
# INCLUDE_SOURCES=tiktok,instagram,juejin
# Bilibili, Douyin, Weibo, Zhihu (Chinese platform sources) are opt-in, keyless:
# add the names you want to INCLUDE_SOURCES.
# INCLUDE_SOURCES=tiktok,instagram,bilibili
# INCLUDE_SOURCES=tiktok,instagram,douyin
# INCLUDE_SOURCES=tiktok,instagram,weibo
# INCLUDE_SOURCES=tiktok,instagram,zhihu
# Add perplexity to INCLUDE_SOURCES when you want the paid Perplexity source.
# PERPLEXITY_API_KEY=<your-perplexity-key>
# INCLUDE_SOURCES=tiktok,instagram,perplexity
# LAST30DAYS_PERPLEXITY_MODE=agent  # agent | search | both; sonar is a legacy alias
# LAST30DAYS_PERPLEXITY_AGENT_MODEL=perplexity/sonar
# LAST30DAYS_PERPLEXITY_AGENT_MAX_STEPS=5
# LAST30DAYS_PERPLEXITY_AGENT_MAX_OUTPUT_TOKENS=4096  # required for anthropic/*
# Person runs (--employer / --linkedin / --linkedin-candidate / --email / --person): LinkedIn profile, posts,
# and profile lookup through Deepline. Spends credits.
# DEEPLINE_API_KEY=<your-deepline-key>
# treg: LinkedIn search, Amazon (amazon.com) and LinkedIn person reads.
# Spends treg balance. accepted = LinkedIn on by default and Amazon for
# product questions; declined = v4.10.0 opt-in behavior; unset = ask once.
# TREG_API_KEY=<your-treg-key>
# TREG_DISCLOSURE=accepted
# DataForTok: optional metered reads of discovered public TikTok video URLs,
# tried before yt-dlp. Spends DataForTok credits.
# DATAFORTOK_API_KEY=<your-datafortok-key>
# FetchGrid: optional metered reads of discovered public Instagram Reel/post URLs,
# tried before yt-dlp. Spends FetchGrid credits on successful reads.
# FETCHGRID_API_KEY=<your-fetchgrid-key>

# X authentication (one option only)
AUTH_TOKEN=<your-auth-token>
CT0=<your-ct0-token>
# OR the official X API v2 bearer. Default on Grok Bot; elsewhere also pin
# LAST30DAYS_X_BACKEND=xapi. Covers recent posts, about the last week, unless
# your X developer project has full-archive access.
# X_BEARER_TOKEN=<your-x-api-bearer-token>
# OR xAI API key (paid)
# XAI_API_KEY=<your-xai-key>
# Optional: pin the xAI model (default: grok-4.20-0309-non-reasoning).
# Set this if your key's model permissions don't include the default, or to
# select a different available model from console.x.ai. It covers X search
# only; the xAI planner and rerank models share the same default and are
# pinned with LAST30DAYS_PLANNER_MODEL / LAST30DAYS_RERANK_MODEL.
# LAST30DAYS_X_MODEL=grok-4.20-0309-non-reasoning
# OR Xquik key-based X search
# XQUIK_API_KEY=<your-xquik-key>
# OR cookie-jar (free; logs in via your browser session).
# Unset = no browser-cookie reads. FROM_BROWSER=auto tries Firefox/Zen/Safari and
# the Chromium family (Chrome, Brave, Edge, Vivaldi, Opera, Arc, Dia, Ardia,
# ego lite, Chromium). It may prompt for macOS Keychain access for X cookies.
# Pin a browser with FROM_BROWSER, for example zen or egolite. These pins use
# native profiles unless chrome or chromium is also selected. Windows supports
# Firefox and Zen.
# FROM_BROWSER=firefox
# Logged-in Reddit session (own consent; prefer setup --reddit-session)
# REDDIT_BROWSER_CONSENT=true
# REDDIT_FROM_BROWSER=chrome

# Bluesky
BSKY_HANDLE=<your-handle>.bsky.social
BSKY_APP_PASSWORD=<your-app-password>
```

After editing: `chmod 600 ~/.config/last30days/.env` (or `chmod 600 .claude/last30days.env` if using the project-scoped variant).

**Troubleshooting:** if a source you expected to see isn't appearing in results, run `python3 scripts/last30days.py --preflight` for a human permission summary or `python3 scripts/last30days.py --diagnose` for full JSON diagnostics. Both are safe: they report source availability, config source, browser-cookie plan, external command availability, write destinations, and ignored untrusted project config without reading browser cookies or running live provider probes.

### Logged-in Reddit session

With your consent the engine can search Reddit as your own logged-in reddit.com account. Logged in, Reddit search returns more threads, comment matches and community results, and thread JSON returns live scores. It is the first Reddit layer when it is on; the keyless site search is skipped when the session served, and the web-search floor runs only when the session found fewer on-topic threads than the ScrapeCreators floor. When it is off, expired or blocked, the free keyless chain runs exactly as before.

The engine then acts as your account. Automated use of a logged-in account may breach Reddit's terms and can put that account at risk, so this needs its own yes; browser-cookie consent for X never implies it.

| Setting | Where | Meaning |
|---|---|---|
| `REDDIT_BROWSER_CONSENT` | `.env` | `true` after a yes, `false` after a no. Anything else is no consent. `false` disables the session even when `AGENTCOOKIE=on`. |
| `REDDIT_FROM_BROWSER` | `.env` | The browser `setup --reddit-session` found your Reddit login in (for example `chrome`). The session reads only this browser, independent of `FROM_BROWSER`, so X can use Firefox while Reddit uses Chrome. |
| `REDDIT_CDP_URL` | `.env` or environment | Loopback HTTP DevTools endpoint for a dedicated Microsoft Edge instance on Linux or macOS. The fallback requires `REDDIT_FROM_BROWSER=edge` and separate Reddit consent, and runs when the native read misses the login. |
| `REDDIT_SESSION_OFFERED` | `.env` | `true` once you have answered, so a returning user is asked once. |
| `LAST30DAYS_SCHEDULED_RUN` | process environment only | `1` marks an unattended run. `watchlist.py` and `briefing.py` set it; set it yourself in cron jobs that call `last30days.py` directly. A scheduled run never uses the session unless `LAST30DAYS_REDDIT_SESSION_SCHEDULED=1`. A `.env` line is ignored. |
| `LAST30DAYS_REDDIT_SESSION_SCHEDULED` | `.env` or environment | `1` lets a scheduled run use the session. Watchlist runs still never read a browser cookie, because they pass `--no-browser-cookies`. |
| `LAST30DAYS_REDDIT_CURL_FALLBACK` | `.env` or environment | `1` retries a session page with the `curl` binary when the normal client gets HTTP 403. Some hosts have a valid cookie that Reddit refuses from the Python client but accepts from curl. Redirects are not followed; without curl on PATH the original 403 stands. |

`setup --reddit-session` records the yes and finds the login. It prints JSON with a `status`: `found` (with `browser`), `not-found` (with the browsers it `checked`; log in to reddit.com in one and run it again), `vetoed` (a saved refusal blocks every browser read) or `unavailable` (a Grok Bot host). `setup --no-reddit-session` records the no. Passing both is an error, and `--reddit-session` with `--no-browser-cookies` is refused.

For the optional Edge fallback, use a dedicated debugging instance signed into the Reddit account you intend to authorize. The DevTools product check verifies Edge. In a browser with multiple contexts, the account depends on the page target. The endpoint named by `REDDIT_CDP_URL` is the one used for Reddit.

What the session reads and sends:

- The engine reads the Reddit login once per run from the recorded browser. Native reads and the optional Edge fallback both check for `token_v2` and the legacy `reddit_session` cookie. The Edge endpoint receives a request scoped to Reddit sites. The engine sends one login cookie only to Reddit, and a redirect outside Reddit drops it. The value is never saved, logged, printed, cached or written to a report, and `doctor` shows consent and browser state without reading it.
- At most 60 reddit.com requests per run, paced at 1 request per second, shared across the entities of a comparison run. Identical requests in a run are fetched once.
- Over-18 posts are always dropped. Posts from private or quarantined communities are dropped unless you named the community (`r/<name>` in the topic). A thread the session cannot open (HTTP 403) is dropped.
- Comment matches older than the window are dropped; a match inside the window keeps its thread and shows the comment date.

When Reddit rejects the session (an expired or logged-out cookie), the run falls back to the free chain, the source detail says `session-expired: log in to reddit.com in <browser>`, and later runs skip the session for six hours, or until the cookie changes. A rate limit is retried once and then the session pauses for the rest of the run.

The session never runs on a Grok Bot host, with the hosted backend (a stderr notice says no reddit.com cookie is read), under `--no-browser-cookies` or `FROM_BROWSER=off`, or on a scheduled run without the opt-in. `BROWSER_CONSENT=false` refuses X and other cookie reads but not an explicit `REDDIT_BROWSER_CONSENT=true`. `--record-fixtures` refuses to run while the session would be used; rerun with `--no-browser-cookies` or set `REDDIT_BROWSER_CONSENT=false`. Turn the session off any time with `REDDIT_BROWSER_CONSENT=false`.

### Perplexity source modes

Perplexity is a paid opt-in source. A direct `PERPLEXITY_API_KEY` enables the Agent API, Search API, and background Deep Research. Existing `OPENROUTER_API_KEY` installs remain compatible through synchronous Sonar: `perplexity/sonar-pro` for normal synthesis and `perplexity/sonar-deep-research` for `--deep-research`. Search API and Agent API features still require the direct key.

`LAST30DAYS_PERPLEXITY_MODE` controls normal `perplexity` source runs:

| Value | Behavior | Calls |
|---|---|---|
| `agent` (default) | Direct key: controlled Agent API synthesis with required `web_search`. OpenRouter-only: synchronous Sonar fallback. | at most one paid synthesis call per last30days run |
| `sonar` | Direct key: deprecated alias for `agent`. OpenRouter-only: synchronous Sonar fallback. | at most one paid synthesis call per last30days run |
| `search` | Direct key: raw ranked Search API rows. OpenRouter-only: falls back to synchronous Sonar. | at most one paid call per last30days run |
| `both` | Direct key: Agent synthesis plus Search rows. OpenRouter-only: falls back to synchronous Sonar. | direct: at most two paid calls; OpenRouter: at most one |

With a direct key, normal `agent` mode uses the controlled `last30days-controlled-web-search/v1` profile: `perplexity/sonar`, a bounded `max_steps`, a local instruction, and only the configured `web_search` tool. It forces that tool for citation-critical grounding. It does not enable sandbox, file, finance, MCP, or function tools. OpenRouter fallback keeps the older OpenAI-compatible Sonar request and does not claim Agent API controls.

The engine routes every normal Perplexity mode through one whole-topic planner subquery per command, including competitor fanout, and does not repeat it during thin-source retries. A generic source-fetch override cannot raise this paid-call cap.

`LAST30DAYS_PERPLEXITY_AGENT_PRESET` is a separate explicit opt-in for a mutable Perplexity preset (`fast`, `low`, `medium`, or `high`). Presets can change their model, prompt, tools, cost, and output behavior. The engine still supplies its configured `web_search` tool so date, domain, location, result-count, and context constraints merge with the preset; other preset tools can remain enabled. Do not set this variable when you need the controlled profile. The engine never selects a preset automatically for normal runs.

`--deep-research` requires a normal positional topic and ignores `LAST30DAYS_PERPLEXITY_MODE`. With a direct key it starts at most one Agent API background run with the explicit dynamic `high` preset. With only OpenRouter it preserves the older synchronous `perplexity/sonar-deep-research` fallback. It cannot be combined with discovery, drill, cached-only, competitor, or vs-mode. This is a separate paid action. The engine caps it at one planner subquery and does not repeat it during thin-source retries. Direct background runs merge the configured `web_search` constraints with the preset, but the provider controls its other tools and can change them. A local timeout stops waiting but does not stop a direct remote run. Direct artifacts retain the served model, response ID, provider status, incomplete reason, poll count, timeout, and safe error metadata; OpenRouter artifacts retain the served model, response ID, usage, and citation count. Neither stores request headers or raw tool traces.

Perplexity-specific env vars:

| Env var | Default | Applies to | Notes |
|---|---|---|---|
| `LAST30DAYS_PERPLEXITY_MODE` | `agent` | normal Perplexity source runs | `agent`, `search`, or `both`; `sonar` remains a deprecated alias for `agent`. |
| `LAST30DAYS_PERPLEXITY_AGENT_MODEL` | `perplexity/sonar` | controlled Agent profile | Explicit Agent model for normal synthesis. |
| `LAST30DAYS_PERPLEXITY_AGENT_MAX_STEPS` | `5` | controlled Agent profile | Clamped to the last30days safety range 1..15. |
| `LAST30DAYS_PERPLEXITY_AGENT_MAX_OUTPUT_TOKENS` | `4096` for `anthropic/*` models | controlled Agent profile | Required for explicit Anthropic models; clamped to the last30days safety range 1..32768. |
| `LAST30DAYS_PERPLEXITY_AGENT_TIMEOUT_SECONDS` | `120` | controlled Agent profile | Synchronous request timeout, clamped to 1..600 seconds. |
| `LAST30DAYS_PERPLEXITY_AGENT_PRESET` | unset | normal Agent runs | Explicit mutable preset only: `fast`, `low`, `medium`, or `high`. It replaces the controlled profile for that run. |
| `LAST30DAYS_PERPLEXITY_MAX_RESULTS` | `10` | Search API and all Agent `web_search` requests | Clamped to 1..20. |
| `LAST30DAYS_PERPLEXITY_SEARCH_CONTEXT_SIZE` | provider default | Search API and all Agent `web_search` requests | `low`, `medium`, or `high`; omitted unless set. |
| `LAST30DAYS_PERPLEXITY_DOMAIN_FILTER` | unset | Search API and all Agent `web_search` requests | Comma-separated domains, max 20. |
| `LAST30DAYS_PERPLEXITY_SEARCH_TYPE` | provider default | Search API and all Agent `web_search` requests | `fast` or `web`. Direct `PERPLEXITY_API_KEY` only; OpenRouter Sonar ignores it. Does not enable the source. `--perplexity-search-type` overrides it. |
| `LAST30DAYS_PERPLEXITY_LANGUAGE_FILTER` | unset | Search API only | Comma-separated ISO 639-1 language codes. Agent API has no equivalent. |
| `LAST30DAYS_PERPLEXITY_COUNTRY` | unset | Search API and all Agent `web_search` requests | Two-letter country code such as `US`. |
| `LAST30DAYS_PERPLEXITY_RECENCY_FILTER` | unset | Search API and all Agent `web_search` requests | `hour`, `day`, `week`, `month`, or `year`; exact date filters take precedence. |
| `LAST30DAYS_PERPLEXITY_REASONING_EFFORT` | unset | controlled Agent profile | `minimal`, `low`, `medium`, or `high`. |
| `LAST30DAYS_PERPLEXITY_DEEP_TIMEOUT_SECONDS` | `600` | direct Agent API background Deep Research | Wall-clock deadline for submission and polling. This lane keeps its own budget alongside ordinary sources. Remote work can continue after a local timeout. OpenRouter fallback is synchronous. |
| `LAST30DAYS_PERPLEXITY_MODEL` / `LAST30DAYS_PERPLEXITY_SEARCH_MODE` | unset | legacy Sonar config | Retained for config-file compatibility. They do not select an Agent API preset or search mode. |

### Encrypted credential sources (Keychain / pass)

If you'd rather not keep keys in a plaintext `.env`, the loader has two
encrypted sources that decrypt secrets transiently at call time (never written
to disk, never logged). Both are **lowest-priority and additive** — an explicit
`.env` or process-env value always overrides them, so you can mix and match. The
`pass` source is only consulted for keys still missing after the higher-priority
sources, so a box that merely has `pass` installed pays no decrypt cost when
everything is already in `.env`.

Effective credential priority is: process env > trusted project config
(`.claude/last30days.env`) > global config (`~/.config/last30days/.env`) >
macOS Keychain > `pass`(1). A Keychain-only setup still counts as configured:
the engine resolves `last30days-<KEY>` at runtime. First-run Step 0 in
`skills/last30days/references/setup-wizard.md` must not treat a missing `.env` as unconfigured.

| Platform | Source | Store keys with | Lookup convention |
|---|---|---|---|
| macOS | Keychain | `scripts/setup-keychain.sh` | service name `last30days-<KEY>` |
| Linux / Unix (anywhere `pass` exists, incl. macOS) | [`pass`(1)](https://www.passwordstore.org/) | `scripts/setup-pass.sh` | pass path `last30days/<KEY>` |

```bash
# macOS Keychain
./scripts/setup-keychain.sh                 # interactive; --list / --delete KEY

# pass(1) — Linux/Unix analog
./scripts/setup-pass.sh                      # interactive; --list / --delete KEY
./scripts/setup-pass.sh SCRAPECREATORS_API_KEY   # just one key
```

The `pass` source honors `PASSWORD_STORE_DIR`. If your store organizes secrets
under a different prefix, point the loader at it with `LAST30DAYS_PASS_PREFIX`
(works from your `.env` too, and must match where `setup-pass.sh` wrote them).
The prefix is used verbatim, so keep the trailing separator:

```bash
export LAST30DAYS_PASS_PREFIX="secrets/last30days/"   # default: last30days/
```

Both sources cover the same key set as the `.env` skeleton above.

#### Reusing existing macOS Keychain items

If you already have keys stored under another Keychain naming convention, you
can reference them without copying the secret by setting non-secret alias
metadata in `LAST30DAYS_KEYCHAIN_ALIASES`. The loader still checks
`last30days-<KEY>` first; aliases are fallback lookups only.

```bash
# ~/.config/last30days/.env
LAST30DAYS_KEYCHAIN_ALIASES={"XAI_API_KEY":{"account":"keychain-user","service":"existing-xai-api-key"},"BRAVE_API_KEY":"existing-brave-api-key"}
```

Each JSON key must be one of the supported env-var names (`XAI_API_KEY`,
`SCRAPECREATORS_API_KEY`, `BRAVE_API_KEY`, etc). A string value means "use this
service name with the current user account"; an object can specify both
`account` and `service`. Lists are allowed for fallback order:

```bash
LAST30DAYS_KEYCHAIN_ALIASES={"XAI_API_KEY":[{"account":"keychain-user","service":"existing-xai-api-key"},{"service":"last-resort-xai"}]}
```

The alias value contains no secret material; it is safe to keep in `.env` as
configuration. The secret itself remains in its original Keychain item and is
read directly by the engine process.

Write `LAST30DAYS_KEYCHAIN_ALIASES` as a single-line JSON value in `.env`.
Multiline JSON formatting is not supported because `.env` files are parsed
line-by-line.

#### Disabling the Keychain source

Set `LAST30DAYS_SKIP_KEYCHAIN=1` to switch the Keychain source off entirely,
making the loader a no-op on macOS as well:

```bash
LAST30DAYS_SKIP_KEYCHAIN=1 uv run pytest tests/test_footer_nudge_suppression.py
```

Scope it to the tests that need a sealed Keychain rather than the whole suite:
the full run should keep exercising the positive-path Keychain tests.

This exists mainly for tests and reproductions that assert on
"no credentials configured" behaviour. Clearing `os.environ` and pointing
`LAST30DAYS_CONFIG_DIR` at nothing is not sufficient on a machine with items
stored under `last30days-<KEY>`: Keychain is a third, independent source, so a
stored key can quietly satisfy a lookup the test expected to fail — and the
test then fails on a contributor's Mac while passing in Linux CI, where the
loader already no-ops.

Unlike `LAST30DAYS_KEYCHAIN_ALIASES`, this switch is read from the process
environment only and never from a `.env` file. It gates a credential source
consulted *while* the config is being assembled, so a file-sourced value would
be read too late to take effect.

### Bluesky app-password format and search host

`BSKY_APP_PASSWORD` should be a 19-char app password in `xxxx-xxxx-xxxx-xxxx` format (lowercase alphanumeric, three hyphens). Generate one at <https://bsky.app/settings/app-passwords>. The AT Protocol's `createSession` endpoint also accepts your main account login password, but that's bad hygiene — main passwords have no scope (an app password can be limited to non-DM access) and can't be revoked individually.

The skill defaults to `api.bsky.app` for `searchPosts`, which is the canonical authenticated AppView. The previous default `public.api.bsky.app` is the unauthenticated public mirror and is currently blocked by BunnyCDN for `searchPosts` regardless of auth header (verified 2026-05-04). If Bluesky migrates infrastructure again, override the host without a code change by setting `BSKY_SEARCH_HOST` in your `.env`:

```bash
BSKY_SEARCH_HOST=api.bsky.app   # default — change only if Bluesky moves
```

### Default source set (`LAST30DAYS_DEFAULT_SEARCH`)

By default the engine decides the source set per query (everything available, minus `EXCLUDE_SOURCES`). To pin a **fixed** source set for every run without passing `--search` each time — and without patching `SKILL.md`, which a release would overwrite — set:

```bash
LAST30DAYS_DEFAULT_SEARCH=reddit,x,youtube,hn
```

Accepts the same comma-separated names and aliases as `--search` (`web` → grounding, `hn` → hackernews, `bsky` → bluesky, `xhs` → xiaohongshu). Precedence: an explicit `--search` on the command line always wins; `LAST30DAYS_DEFAULT_SEARCH` applies only when the flag is omitted; when neither is set, per-query behavior is unchanged. `INCLUDE_SOURCES` / `EXCLUDE_SOURCES` keep their existing additive/subtractive roles on whichever set is selected.

### Audience register (`LAST30DAYS_REGISTER`)

The default standard brief stays balanced and byte-compatible with prior releases. To keep a named audience preset across runs, set one of the supported values:

```bash
LAST30DAYS_REGISTER=exec  # default | exec | dev | creator | eli5
```

An explicit `--register` wins over `LAST30DAYS_REGISTER`; the environment/config value defaults to `default`. Presets are intentionally named and bounded - arbitrary prompt or template files are not accepted. Existing `ELI5_MODE=true` configurations continue to resolve to the `eli5` register when no explicit register is selected, but new configuration should use `LAST30DAYS_REGISTER=eli5`.

---

## Reasoning provider priority

`/last30days` uses one reasoning model for planning when you don't pass `--plan` yourself, and for reranking and fun scoring on every run where one of the keys below is configured. Auto-detect priority (set `LAST30DAYS_REASONING_PROVIDER=<name>` to pin one):

1. **Gemini** - `GOOGLE_API_KEY` / `GEMINI_API_KEY` / `GOOGLE_GENAI_API_KEY`
2. **OpenAI** - `OPENAI_API_KEY` only. Codex ChatGPT auth at `~/.codex/auth.json` is intentionally not used as an OpenAI provider credential.
3. **xAI** - `XAI_API_KEY`
4. **OpenRouter** - `OPENROUTER_API_KEY` (reasoning provider and synchronous Sonar fallback for the Perplexity source)
5. **Local / deterministic** - always available, lowest quality (set `LAST30DAYS_REASONING_PROVIDER=local` or `off` to force local scoring even when keys are configured)

To use **Atlas Cloud**, set `LAST30DAYS_REASONING_PROVIDER=atlascloud` and `ATLASCLOUD_API_KEY` in the environment or `~/.config/last30days/.env`. A key on its own leaves automatic selection in effect. You can save the key with `setup --store-key ATLASCLOUD_API_KEY` passed to the engine with the key on stdin, then set the provider separately. The default model is `deepseek-ai/deepseek-v4-flash`. Set `LAST30DAYS_PLANNER_MODEL` or `LAST30DAYS_RERANK_MODEL` to use a different model. [Atlas Cloud API keys](https://console.atlascloud.ai/api-keys)

Planning sends the topic to Atlas Cloud. Reranking and fun scoring can send the topic, shortlisted titles, snippets, and comments, including on runs with a host-supplied plan. The default endpoint is `https://api.atlascloud.ai/v1/chat/completions`. `ATLASCLOUD_BASE_URL` directs the API key and request body to the configured gateway. When watchlist records a request attempt, it treats the dollar cost as unknown. Check the model's current rates and the terms for your account and route. [Atlas Cloud model rates](https://www.atlascloud.ai/providers/deepseek-ai) · [Data retention policy](https://www.atlascloud.ai/data-retention)

Entity and competitor auto-resolution requires a configured Brave, Exa, Serper, or Parallel search backend. OpenRouter and Perplexity credentials alone do not enable auto-resolution. Their Perplexity-source search routes retain their explicit opt-in behavior.

When you invoke `/last30days` from Claude Code, Codex, or Gemini, the host model **is** the reasoning provider for plan and synthesis. A headless engine run (cron, CI, or watchlist) can use a provider key to plan. If the engine selects a provider, even with a key kept for another purpose such as X search or Perplexity, the engine sends the topic and shortlisted titles, snippets, and comments for reranking and fun scoring. This also applies when you pass `--plan`. To keep that step local, set `LAST30DAYS_REASONING_PROVIDER=local` or `off`. Local corpus evidence is always scored locally.

### Agent-hosted runs must pass `--plan`

`--plan` accepts inline JSON, a UTF-8 JSON file path, or `-` to read UTF-8 JSON from standard input. For the quoted-heredoc command that avoids temporary files and cleanup traps, see [Research Execution](skills/last30days/references/research-runbook.md#research-execution).

When the engine detects an agent host, a research run without `--plan` exits 2 before live diagnostics or retrieval and does not call the internal planner. It prints a `[Planner] LAW 7` message telling the host model to write the plan and pass it with `--plan` (Step 0.75 and Research Execution in `references/research-runbook.md`). The engine treats a run as agent-hosted when any of these variables is set in the process environment (a `.env` line never counts):

| Variable | Set by |
|---|---|
| `CLAUDECODE`, `CLAUDE_CODE_ENTRYPOINT` | Claude Code / Claude Agent SDK |
| `CODEX_THREAD_ID`, `CODEX_SESSION_ID`, `CODEX_SANDBOX` | Codex |
| `LAST30DAYS_HOST` | Hosts that self-identify (e.g. `grok-bot`) |
| `LAST30DAYS_HOST_AGENT=1` | Any other agent runtime, explicitly |

Runs that may skip the plan stay unaffected: `--mock`, `--hiring-signals`, `--auto-resolve` (the no-WebSearch path), comparison runs (`A vs B`, `--competitors*`), the hosted API path, and non-research commands (`doctor`, `setup`, `--diagnose`, `--preflight`, discovery legs, `--drill`, `--verify-freshness` without a topic, `library`/`queue` commands). The watchlist runner and the MCP `research` tool opt their engine calls back in automatically.

| Variable | Effect |
|---|---|
| `LAST30DAYS_ALLOW_ENGINE_PLAN=1` | Lift the gate for a headless or cron run launched from an agent shell: the engine plans internally with the reasoning provider above (or the deterministic fallback). Process environment only. |

Outside a detected agent host nothing changes. The engine still plans internally and prints the LAW 7 reminder whenever it ends on the deterministic fallback, including when the internal planner fails (for example an HTTP 402 from a provider with no credits).

### What the engine adds to and checks on a host plan

A `--plan`'s per-subquery `sources` stay final, with one exception: an installed or opted-in source (digg, arxiv, techmeme, bluesky, truthsocial, stocktwits, linkedin, dripstack, devto, v2ex, juejin, bilibili, douyin, weibo, zhihu, fxmacrodata, telegram, trustpilot, podcasts) that is available but named in no subquery is added to the first subquery at default and deep depth, and the engine logs a `[Planner]` line naming it. A lane that cannot run this session is not added: Trustpilot joins only when `--diagnose` reports `trustpilot_can_run` (a fresh browser session or a cached company record), or when the run names it with `--search trustpilot` or `--trustpilot-domain`. Host planners used to leave these out, so an installed `digg-pp-cli` was never searched on hosted runs. To keep one out deliberately, set `EXCLUDE_SOURCES` or restrict the run with `--search`. The paid lanes `amazon` and `meta_ads` are added the same way only when the run asks for them: the source is in `--search`, or its targeting flag (`--amazon-query`, `--meta-ads-page`) is set while the source is available. `INCLUDE_SOURCES=amazon` or `INCLUDE_SOURCES=meta_ads` alone makes the lane available without running it on a host plan; the engine then logs `[Amazon] available but not requested for this run; not run` (or the `[Meta Ads]` line).

For a run-specific exclusion, the plan can carry a top-level array such as `"omit_sources": ["arxiv", "devto"]`. It accepts only the installed or opted-in sources listed above, not the paid lanes or automatic jobs and web lanes. Omitted sources stay out even if available through `INCLUDE_SOURCES`, `--search`, or a targeting flag. If an omitted source also appears in any subquery's `sources`, the engine rejects the plan. Leaving the field out preserves normal backfill, and `EXCLUDE_SOURCES` still applies.

On an agent-hosted run whose plan searches `x` for an entity-shaped topic (a short name such as `Jev` or `Peter Steinberger`, not a question or a theme), the engine exits 2 unless the command carries `--x-handle` or `--no-x-handle="<reason>"`. `--official-site=<domain>` lets the engine read the handle from the site's homepage links, with no API key; a handle you pass with `--x-handle` wins over the homepage. Quick runs, comparison runs, topics that already contain an `@handle`, and runs whose plan does not search X are exempt.

### Polymarket hints in a plan

A `--plan` (or a per-entity entry in `--competitors-plan`) may carry an optional `polymarket_hints` object that tells the Polymarket source who the subject is. Without it, the engine matches markets on the topic text alone.

```json
{
  "intent": "general",
  "freshness_mode": "balanced_recent",
  "cluster_mode": "story",
  "subqueries": [{"label": "primary", "search_query": "Warriors", "ranking_query": "Golden State Warriors this season", "sources": ["polymarket"]}],
  "polymarket_hints": {
    "kind": "team",
    "aliases": ["Golden State Warriors"],
    "related": [{"name": "Yaxel Lendeborg", "relation": "player"}]
  }
}
```

| Field | Values | Effect |
|---|---|---|
| `kind` | `team`, `company`, `person`, `product`, `other` (optional) | `team` keeps the team's biggest race (its title odds) even when its price is below the usual floor, so a 2% title chance still shows. |
| `aliases` | up to 5 strings, 80 characters each | Other names for the same subject (`Formula 1` -> `F1`, `Claude Code` -> `Claude`). Each is searched and matched like the topic. |
| `related` | up to 5 `{name, relation}` objects, `relation` one of `player`, `person`, `product` | People or products tied to the subject. Each is searched; its market is kept only when it is a top-3 contender in a race (for example, a team's rookie leading Rookie of the Year), and the line names the relation. |

Unknown fields, a bad `kind` or `relation`, or more than 5 entries make the plan invalid and the run exits 2 with a message naming the bad part. The host-model guidance for filling these in is in [Step 0.75 of the research runbook](skills/last30days/references/research-runbook.md).

### Provider endpoint overrides

Point a provider at a gateway (LiteLLM, an enterprise proxy, a self-hosted OpenAI-compatible server) without a code change:

| Var | Default |
| --- | --- |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1/responses` |
| `XAI_BASE_URL` | `https://api.x.ai/v1/responses` |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1/chat/completions` |
| `ATLASCLOUD_BASE_URL` | `https://api.atlascloud.ai/v1/chat/completions` |
| `SCRAPECREATORS_BASE_URL` | `https://api.scrapecreators.com` |

These settings redirect the request that carries the provider credential, including Bearer authorization or ScrapeCreators' `X-api-key` header.

- **Use `https://` for remote hosts.** An unrecognized `http://` hostname is refused with a warning and the vendor endpoint is used.
- **Local HTTP endpoints** can use `localhost`, `127.0.0.0/8`, `::1`, or the exact Docker aliases `host.docker.internal` and `gateway.docker.internal`. Requests bypass the configured HTTP proxy and send the provider credential directly in cleartext. Use these names only for a gateway you control.
- Docker Desktop provides these aliases. On Docker Engine, configure the name explicitly when needed, for example `--add-host host.docker.internal=host-gateway` for a gateway on the host.
- A host or API root ending in a version segment (for example, `/v1` or `/api/v1`) gets the provider's route appended. A complete custom gateway route is used unchanged, including its query string.
- **`--preflight` reports provider overrides** under `endpoint_overrides` / `ignored_endpoint_overrides`, so you can see before a run whether a config file is redirecting a key. Rejected values appear only by variable name, never by URL or embedded credentials.
- A per-project `.claude/last30days.env` can set them only when project config is trusted (`LAST30DAYS_TRUST_PROJECT_CONFIG=1`); untrusted project files are ignored and listed by `--preflight`.

---

## Web search backend priority

Set the non-secret `LAST30DAYS_WEB_BACKEND` in the environment or a trusted
project or global `.env` to persist a web-search choice. Accepted values are
`auto`, `brave`, `exa`, `serper`, `parallel`, `parallel-mcp`, `keyless`, and
`none`. Process environment takes precedence over project config, then global
config. An explicit `--web-backend` overrides the setting for that run,
including `--web-backend=auto`. Unknown values are errors. A pinned provider
does not fall back to a different paid provider on errors. The pin also
applies to entity/competitor discovery and optional short-form discovery;
other independent source lanes can still use their own configured services.

The search-source preference ladder, strict best-to-floor:

1. **Host web search** - whatever web-search capability the agent session already has: built-in search, a deferred web-search tool that must be loaded first, or an installed connector such as Brave, Firecrawl, Exa, Serper, or another provider. Best results; used automatically on hosts that have it. A failed lookup for one specific tool name is not fatal when another web-search capability is available. Signalled to the engine via `LAST30DAYS_NATIVE_SEARCH=1` (the skill sets this for you when your agent session has web search) so the engine does not run a worse search underneath it.
2. **Paid engine backend** - one of `BRAVE_API_KEY`, `EXA_API_KEY`, `SERPER_API_KEY`, `PARALLEL_API_KEY`, auto-detected in that order. Your own keys take priority over access through the last30days proxy. Override per-run with `--web-backend=<name>`. Brave stays the default for generic last-30-days grounding when both Brave and Exa keys are set.
3. **Explicit hosted MCP** - `--web-backend=parallel-mcp` sends the search objective and queries to `https://mcp.parallel.ai/mcp?tools=web_search`. Only `web_search` is available. The engine never selects this backend automatically. It sends `PARALLEL_API_KEY` as a bearer token when configured. Otherwise, requests are anonymous.
4. **Keyless engine floor** - zero-key web search through DuckDuckGo, then Startpage if DuckDuckGo yields no results, then an optional SearXNG instance if both return nothing. Auto-selected only when the agent session has **no** host web search **and** no paid key is set, so headless/cron and hosts without a search tool still get general-web coverage. Force it explicitly with `--web-backend=keyless`.

Relevant env vars:

| Var | Effect |
| --- | --- |
| `LAST30DAYS_NATIVE_SEARCH=1` | Tells the engine your agent session has host-side web search; suppresses automatic selection of the keyless floor. Set automatically by the skill when web search is available. Leave unset when the agent has no web-search tool so the floor runs. |
| `LAST30DAYS_SEARXNG_URL=<base-url>` | Optional. A SearXNG instance used as the keyless-search fallback rung when both DuckDuckGo and Startpage return nothing. |
| `LAST30DAYS_SEARXNG_FIRST=1` | With `LAST30DAYS_SEARXNG_URL`, try SearXNG first for keyless web search and Reddit discovery using the run configuration. Current searches can send a relative time hint. Historical searches omit it. Web grounding filters stale hits before counting results and accepts undated hits only for current searches, with low confidence. URL discovery checks dates separately. |
| `LAST30DAYS_THREADS_BROWSER=off` | Optional. Turns off the keyless Threads browser search (Playwright). The browser lane counts as available only when Playwright's Chromium (`python -m playwright install chromium`), Google Chrome, or a system Chromium executable on PATH is available. With `THREADS_ACCESS_TOKEN` set, Threads still runs through the official API keyword search. |
| `LAST30DAYS_THREADS_PYTHON` | Optional. Interpreter (path or name on PATH) that has `playwright` installed, used to run the Threads browser helper. Unset: the engine's own interpreter when it has Playwright, else `uv run --with playwright`. |
| `THREADS_ACCESS_TOKEN` / `THREADS_APP_TOKEN` | Optional official Threads API tokens; see [Threads official API](#threads-official-api). |
| `LAST30DAYS_THREADS_TRENDS_COUNTRY` | Optional. `US` (default) or `JP`: the country whose Threads trending topics `THREADS_APP_TOKEN` checks. |
| `LAST30DAYS_TRUSTPILOT_NO_BROWSER=1` | Optional. A truthy value skips the entire Trustpilot source, including retrieval with a warm session, so automated/headless runs (cron, CI, the eval harness) never call the CLI. A research run does not open a browser either way; this also skips the session check. |

**Exa entity lookups.** In `auto` mode, when `EXA_API_KEY` is set, two entity-shaped calls use Exa even if Brave (or another backend) won the general web ladder above: an official-site search in Exa's `company` index after Wikidata names no company (a person's, programming language's, or OS's own domain is kept; competitor discovery still uses keyword SERPs for those topics, but a product company named after its app keeps company peers), and competitor discovery through Exa's `company` category once the topic has resolved as a company. These Exa calls are skipped when a different web backend is pinned. Those calls omit `startPublishedDate` / `endPublishedDate` because Exa rejects date filters on `company` and `people` (https://exa.ai/docs/reference/search). Last-30-days news still uses the uncategorized dated path with highlights (https://exa.ai/docs/search/best-practices). Keyless and Brave-only runs are unchanged.

Use keyless search for public research. By default it tries Brave for Reddit queries, then DuckDuckGo, Startpage, and your configured SearXNG instance until a search returns usable results. With `LAST30DAYS_SEARXNG_FIRST=1`, your instance receives the query first. An empty response or failure can still send your query to the public engines. Results may be cached snapshots. Automatic selection skips this floor when native search or a paid backend is available. An explicit `--web-backend=keyless` overrides that selection.

Visible quality difference between hosts with vs without native search or a configured backend. If your client setup produces thinner results than yours, this is usually why.

---

### `--hiring-signals` flag

Use `--hiring-signals` for a focused company hiring-signal report:

```bash
python3 skills/last30days/scripts/last30days.py "Listen Labs" --hiring-signals
```

The engine treats public jobs/careers postings as evidence of focus or priority shifts, not exact roadmap predictions. Standard company runs may include Hiring Signals automatically when multiple current roles support the same interpretation; weak or unavailable hiring evidence is omitted.

Hiring platforms and company-run job sites. When the run knows the company's official site (`--official-site`, `--company "Name:site"`, or the site Wikidata gives), the lane reads the careers page (a known careers URL, the site's `/careers` and `/jobs`, then `careers.<site>` and `jobs.<site>`), follows its redirects, and detects the hiring platform from the page: Oracle Recruiting Cloud (Oracle, JPMorgan, Dell), Jibe (AMD), Phenom (Adobe, Cisco, Disney), TalentBrew, Eightfold on any host (Microsoft, Qualcomm, Netflix), Kula (`careers.kula.ai`, Nothing), or a linked Workday board. It then reads that platform's public listing endpoint, with no key. For a Workday board it also reads the tenant's robots.txt (`*.myworkdayjobs.com/robots.txt`) and reads every career site listed there on that tenant, counting a role posted on two sites once. A few companies with their own job site are read through its public API: Apple (`jobs.apple.com`), Amazon (`www.amazon.jobs`), Google (`www.google.com/about/careers`, 20 roles a page, at most 500 rows, two pages at a time), IBM (its careers search API), and the Workday boards of Intel and Salesforce. Big boards are read concurrently (up to 16 pages at a time) up to 7,000 rows; Eightfold up to 400 and Google up to 500. When a site has no readable listing but publishes a job sitemap in its robots.txt (SAP, Uber, Walmart), the lane reads that sitemap: one role per job URL, titles from the URL or, when the URLs carry none, from the first 40 role pages. That digest is titles only and says so, and since a sitemap's `lastmod` is not a posting date it prints no count of roles new in the window. When a platform reader fails, the lane falls to the sitemap and then the web tier, and the footer says which happened. The footer prints the total the board reports (Amazon's search stops counting at 10,000, so its total carries a `+`), and a count of roles new in the window only when the board's rows carry a true posted date and the read went past the window's start. The job sites of Meta (its site prohibits automated collection) and Tesla (it answers every automated request with a block page) are not read; the footer then says `💼 Jobs: {Company}'s job site can't be read automatically (reason)`. A careers page or official site that does not answer on its `www.` or bare host form is tried once on the other form.

`LAST30DAYS_JOBS_RESPECT_ROBOTS=1` (env or `.env`) makes the jobs lane skip the listing endpoint of a registry or detected-platform board when the site's robots.txt disallows it for `User-agent: *`, falling to the site's job sitemap and then the web tier. Off by default: by the owner's decision the lane reads Google's listing although its robots.txt disallows that path (see `SECURITY.md`).

### `--company` and `--jobs-board` flags

```
--company "Anduril:anduril.com"
--company "Tesla:tesla.com,SpaceX:spacex.com"
--company "Anduril"
--jobs-board https://job-boards.greenhouse.io/andurilindustries
```

Both feed the jobs lane, and both come from the hosting model's web search before the run.

`--company` names the company behind a topic that is not itself the company: the company a person leads or founded (Palmer Luckey is `Anduril`), or the maker of a product. The company does not have to be listed, which is what separates it from `--ticker`. Each entry is `Name:site` or `Name` alone, in the shape of `--ticker`'s pairs: the name is everything before the first colon, so it cannot contain a colon or a comma, and the site is the company's own homepage as a bare domain or a URL, normalized the way `--official-site` is. Entries are separated by commas and only the first two are read; the engine logs the rest as ignored. An entry with no name is ignored, and a site that is not a domain is dropped while its name is kept; stderr says so. The jobs lane looks for the topic's own board first, then tries each name in the order given and uses the first that has a board. A company named by both `--company` and `--ticker` is tried once, `--company` names first. When Wikidata already resolved the topic to a company, that company is used and these names are not. The site passed with a name is that company's confirmed official site, with the same standing as `--official-site`. A name passed alone is looked up in Wikidata for its site instead. With a confirmed site, the lane reads that site's careers page, and a board found under the name that site states for its organization (`Anduril Industries`) is the company's when the board states the same name. A board that site links is the company's too. With no confirmed site, the lane guesses `<name>.com`, `.ai` and `.io`; a guessed domain can be another business's, so a board found through it gives a digest only when the board states the company's own name, and the footer count otherwise. Pass the site with the name, or `--jobs-board`, to get the digest in that case.

`--jobs-board` is the URL of the company's job board on a system the lane reads: Greenhouse (`boards.greenhouse.io/<slug>` or `job-boards.greenhouse.io/<slug>`), Ashby (`jobs.ashbyhq.com/<slug>`), Lever (`jobs.lever.co/<slug>`), Workable (`apply.workable.com/<slug>`), SmartRecruiters (`jobs.smartrecruiters.com/<Company>`) or Workday (`<tenant>.wdN.myworkdayjobs.com/<site>`). The engine takes the provider and slug from the URL and reads that board first. It never takes the board on the host's word. The board counts as the company's own, and gives a `## Jobs Digest`, only when one of these holds:

1. The company name the board states is the topic's or a `--company` name, or that name with whole words after it (`Anduril Industries` for `Anduril`; `Metabase` is not `Meta`).
2. The board states no name (Ashby, Lever, Workable, Workday) and its slug is that name.
3. The careers page of the official site (`--official-site`, or the site of a `--company` entry), or the jobs page it links, links to the board.

Any other board gives the footer count with no digest, a stderr line says why, and the lane goes on to look for the board itself. Whose board it is is settled before the board is read in full: until then the read has one share of the lane's 45 s, and a Workday or SmartRecruiters board that is not the company's is read one page only (its count carries a `+`). A URL on a host that is not one of those systems is ignored with one stderr line, and so is a board that cannot be read.

Either flag alone, `--official-site`, a usable `--ticker` pair, or a topic the engine resolves to a company marks the run as about a company. On such a run with a host `--plan` that names `jobs` in no subquery, the engine adds `jobs` to the primary subquery and logs `[Planner] Added jobs to primary: ...`. It does not do so on `--quick`, with a `--search` list that leaves `jobs` out, or with `EXCLUDE_SOURCES=jobs`. On a comparison run both flags apply to the main topic only.

### Patent filings

On a run about a company (a topic the engine resolves to a company, or a company the host names with `--company`), the engine reads that company's US patent applications published and patents granted inside the report window from USPTO Patent Public Search. It needs no key and no flag, and this lane adds no CLI flag. It is skipped on comparison runs, `--quick`, `--hiring-signals` and `--mock` runs.

Filings are grouped by the name they were filed under: the company's own name, subsidiaries its Wikidata record lists, and longer legal names that add words to the company's name, such as "Microsoft Technology Licensing, LLC". Other names are only counted. The report gets a `## Patent Digest` evidence block of first US publications and a `📜 Patents` footer line (each detailed entry prints up to 1,000 characters of its abstract and 1,200 of its first claim), and the skill may write a "Patent Secret Signals" section when a filing reveals a product the company has not shipped or a direction it is not known for.

A first US publication is an application published for the first time, or a grant with no earlier published application, that does not continue an older application. Continuations, grants of applications that were already published, and design patents are counted and never shown. Applications publish about 18 months after filing, so a filing shows what the company was working on well before it published.

Two ways to turn it off:

- `EXCLUDE_SOURCES=patents` skips the lane. Nothing is sent to USPTO.
- `LAST30DAYS_NO_PATENT_DIGEST=1` does the same from the process environment, for callers that cannot edit `.env`. The MCP server sets it on every run.

What leaves your machine: the company name, the names of its listed subsidiaries and the report's date window go to `ppubs.uspto.gov`; the reader links in the digest point at `image-ppubs.uspto.gov`. No account or key is involved. The Wikidata lookup the engine already makes for company topics now also asks Wikidata for the labels of the company's listed subsidiaries.

Name matching has limits. A filing made in the inventors' names before an assignment is recorded is not found, and neither is an entity that shares no word with the company and is missing from its Wikidata record. USPTO has announced that this search will require sign-in at some point; when it does, the lane goes quiet with no failure line.

### `--ticker` flag

```
--ticker "SYMBOL:Company name"
--ticker "TSLA:Tesla,SPCX:SpaceX"
```

The stock ticker for the share-price line, found by the hosting model's web search before the run, the way it finds the X handle. It names the listed company behind the topic: the company itself, the company a person leads (Jensen Huang is `NVDA:Nvidia`), or the listed parent of a product or subsidiary (Waymo is `GOOGL:Alphabet`). A person who leads two listed companies gets both.

Syntax: pairs separated by commas, each a symbol, a colon, and the company's name. The symbol is upper-cased and a leading `$` is dropped. The name is everything after the first colon, so it cannot contain a comma. Only the first two pairs are read; the engine logs the rest as ignored. A pair with no company name, or with a symbol that is not letters, digits, `.` or `-`, is rejected. An empty value counts as not passed.

The engine never takes the pair on the host's word. Yahoo Finance has to agree twice, through `yahoo-finance-pp-cli`:

1. The price chart for the symbol is a stock (not a fund, index or future) with at least two daily closes in the 30-day window. This is the same fetch the price line is built from.
2. The first stock Yahoo's symbol search lists for the company name is that symbol, or has the same company name as the chart (so `GOOGL:Alphabet` passes when the search lists `GOOG` first).

Where the ticker comes from, in order:

1. `--ticker` was passed and at least one pair passed the check: those tickers are used. Wikidata is still asked which company the topic names and for its website, but not for a listing.
2. `--ticker` was passed and no pair passed: there is no price line. Nothing else is tried, because another lookup could print a different company's stock.
3. `--ticker` was not passed: Wikidata, then Yahoo's symbol search when the Wikidata lookup fails, as described under Yahoo Finance in [Source requirements](#source-requirements).

One accepted ticker gives the usual line, with the company named beside the ticker when it is not the topic: `GOOGL (Alphabet) -3.1% in the L30`. Two share one line. The Resolved line reads `Ticker TSLA, SPCX (host search)`. The run's `resolved` data records `ticker_source` (`host`, `wikidata` or `yahoo-backup`) and, for each pair that was not used, the reason under `ticker_rejected`. A check that Yahoo could not answer (a timeout or a rate limit) leaves the pair unused and is reported as a degraded Yahoo Finance source.

`EXCLUDE_SOURCES=yahoo_finance`, `--mock`, and a missing `yahoo-finance-pp-cli` all mean no pair is checked and nothing is sent to Yahoo Finance. On a comparison run the flag applies to the main topic only; the other entities resolve as in step 3.

### `--x-posts` flag

`--x-posts <path>` hands the engine an X result the hosting model fetched itself (on Grok Bot, through the X for Grok Bot connector or the bot's built-in X tools); it replaces the engine's X fetch for that run and works on any host. The value is a file path only (inline JSON exits `2`): a regular `.json` file in the `last30days-x-posts/1` shape, never read from inside the config dir or a credential store.

| Field | Meaning |
| --- | --- |
| `schema`, `generated_at`, `topic`, `window {from, to}`, `provider`, `status` | Envelope header. `status` is `ok`, `partial`, or `error`; `error` is a short category (`credits`, `not-connected`, `unavailable`, `window-unsupported`), never raw tool output. `topic` must match the run topic and `generated_at` must be under 6 hours old, or the run fails closed with exit `2`. `provider` `x-native` (Grok Bot's built-in X tools) makes the footer read "via Grok Bot X"; `opencode-browse` (OpenCode's paired browse MCP) reads "via OpenCode Browse"; any other value reads "via X connector". |
| `calls[]` | One entry per query (merge a query's pages into one entry): `lane` (`topic`, `from`, `mention`, `related`), `handles` (a subset of the run's `--x-handle` / `--x-related` handles), and `posts`. |
| `posts[]` | Flat rows with exactly eight fields: `id`, `author_handle`, `created_at`, `text`, `likes`, `reposts`, `replies`, `quotes`. Any other key is ignored and counted. |

Limits: 8 MiB, strict UTF-8, at most 20 calls, 500 rows per call, 1,000 rows in total, 10,000 characters of text per row. Rows are rebuilt from validated parts: the citation is always `https://x.com/<handle>/status/<id>` (a row-supplied URL is never used), rows without an id or text, outside the window, or whose date disagrees with the id are dropped and counted, and an id sequence that looks generated rejects the whole file. The envelope is single-serve for the run, and its topic rows count against twice the per-stream limit (12 / 24 / 40 at quick / default / deep), the same budget as the engine's two X fetches. The hosted backend (`LAST30DAYS_API_BASE`) rejects the flag with exit `2`. Comparison runs take the per-entity `x_posts` field of `--competitors-plan` instead; a bare `--x-posts` on a comparison run exits `2`.

```bash
python3 skills/last30days/scripts/last30days.py "<topic>" --x-posts /tmp/x-posts.json
```

### `--reddit-threads` flag

`--reddit-threads <path|->` hands the engine Reddit thread URLs or ids the hosting model found with its own web search (the runbook collects `reddit.com/r/<sub>/comments/<id>/` links during the pre-research search). Unlike `--x-posts`, it carries identity only: the engine rehydrates every thread itself (the logged-in session when one is open, else Arctic Shift), so a title, score or text the host wrote is never used. Host threads join the other Reddit layers by thread id, count toward the ScrapeCreators floor like web-floor threads, and show as `host` in the Reddit served-path detail. The value is a file path or `-` for stdin (inline JSON exits `2`): a regular `.json` file in the `last30days-reddit-threads/1` shape, never read from inside the config dir or a credential store.

| Field | Meaning |
| --- | --- |
| `schema`, `topic` | `schema` must be `last30days-reddit-threads/1` and `topic` must match the run topic, or the run fails closed with exit `2`. Other top-level fields are ignored. |
| `threads[]` | Objects with a `url` (any `www.`, `old.`, `new.`, `np.`, `m.` or `sh.` reddit.com thread or comment link, or `redd.it/<id>`) or an `id` (base36, optionally `t3_`). Any other key is ignored and counted as `extra-fields`. |

Limits: 1 MiB, strict UTF-8, a non-empty `threads` list of at most 1,000 entries, of which the first 50 distinct threads are used (the rest are counted as `truncated`). Bad entries are dropped and counted, never fatal: `non-reddit`, `redirect` (Google, Vertex and other search-engine wrappers), `share-link` (`/r/<sub>/s/<code>`), `not-a-thread`, `invalid`, `duplicate`. After hydration a thread no hydrator could read (`unhydrated`), outside the research window (`out-of-window`) or whose title does not name the topic (`off-topic`, the same bar as the web floor) is dropped too. The refs serve the whole run: each kept thread goes to the planner subquery whose terms its title matches best. The report cache is bound to the file's sha256, so a different thread list never replays a cached report. The hosted backend (`LAST30DAYS_API_BASE`) rejects the flag with exit `2`, comparison runs reject it with exit `2`, and a run that excludes Reddit (`EXCLUDE_SOURCES=reddit` or a `--search` list without it) ignores the file. With `LAST30DAYS_REDDIT_BACKEND=scrapecreators` the file is not used.

```bash
python3 skills/last30days/scripts/last30days.py "<topic>" --reddit-threads /tmp/l30d-threads.json
```

When two or more of `--plan`, `--reddit-threads` and `--shortform-urls` take `-`, send one UTF-8 JSON object on stdin. Its fields are `plan`, `reddit_threads` and `shortform_urls` for the selected flags. Each field carries the same JSON object accepted on its own, up to 1 MiB per field. For example, `--plan - --reddit-threads -` reads `{"plan": …, "reddit_threads": …}`. Each active envelope goes through its usual topic, schema and source checks. A single `-` still reads the bare input and can be combined with files for other flags.

### `--shortform-urls` flag

`--shortform-urls <path|->` hands the keyless TikTok and Instagram lane ([Source requirements](#source-requirements)) post URLs and TikTok creator profile URLs the hosting model found with its own web search (the runbook runs 2-3 `site:tiktok.com` / `site:instagram.com` searches when TikTok or Instagram is active and `--diagnose` reports `has_scrapecreators: false`). Like `--reddit-threads`, it carries identity only: the engine dates each post from its id and drops stale ones before any fetch, reads the rest with `yt-dlp`, and drops posts outside the window or below the topic bar, so a caption, count or date the host wrote is never used. TikTok creator profiles are listed for their recent on-topic videos. Host URLs merge with the engine's own discovery (deduplicated by post id) and add up to one depth's worth of posts to the hydration budget; posts they supply show "via host search" in the source footer. The value is a file path or `-` for stdin (inline JSON exits `2`): a regular `.json` file in the `last30days-shortform-urls/1` shape, never read from inside the config dir or a credential store.

| Field | Meaning |
| --- | --- |
| `schema`, `topic` | `schema` must be `last30days-shortform-urls/1` and `topic` must match the run topic, or the run fails closed with exit `2`. Other top-level fields are ignored. |
| `urls[]` | Objects with a `url`: a TikTok post (`tiktok.com/@<handle>/video/<id>`), an Instagram post (`instagram.com/reel/<code>/`, `/reels/` or `/p/`), or a TikTok creator profile (`tiktok.com/@<handle>`). Any other key is ignored and counted as `extra-fields`. |

Limits: 1 MiB, strict UTF-8, a non-empty `urls` list of at most 1,000 entries, of which the first 40 distinct URLs are used (the rest are counted as `truncated`). Bad entries are dropped and counted, never fatal: `non-shortform`, `redirect` (search-engine wrappers), `not-a-post` (tag pages, `vm.tiktok.com` short links), `instagram-profile` (Instagram has no logged-out profile listing), `invalid`, `duplicate`. The URLs are used only when the keyless lane runs: with a ScrapeCreators key the engine prints one stderr line and keeps ScrapeCreators as the TikTok and Instagram path, falling back to the URLs only if it answers 402. The report cache is bound to the file's sha256. The hosted backend (`LAST30DAYS_API_BASE`) rejects the flag with exit `2`, comparison runs reject it with exit `2`, and a run that searches neither TikTok nor Instagram ignores the file.

```bash
python3 skills/last30days/scripts/last30days.py "<topic>" --shortform-urls /tmp/l30d-shortform.json
```

### `setup --store-key`

`setup --store-key <NAME>` persists one credential to the global `.env` (mode `600`) from a single line on stdin, without echoing it: stdout shows `NAME=****` plus a JSON line `{"persisted": true, "key": "NAME"}`. `NAME` must be one of the credential names the engine loads from `.env` (for example `X_BEARER_TOKEN`, `XAI_API_KEY`, `SCRAPECREATORS_API_KEY`); an unknown name or an empty value exits `2`. Running it again with a new value replaces the stored one (rotating a rejected credential); other lines in the file are untouched.

```bash
printf '%s\n' "$TOKEN" | python3 skills/last30days/scripts/last30days.py setup --store-key X_BEARER_TOKEN
```

---

## Health check (`doctor`)

One command answers "what could be on, what's turned on, what's working, and what isn't" — a four-state audit (WORKING / TURNED ON - UNVERIFIED / NOT WORKING / COULD BE ON), one line per source, with a CLI-health block for sources that need a downloaded binary, indented backup/comment sub-lanes, the backend the next run will use (for chained sources), and an exact fix on anything that isn't working:

```bash
python3 skills/last30days/scripts/last30days.py doctor              # four-state audit (text)
python3 skills/last30days/scripts/last30days.py doctor --json       # machine contract
python3 skills/last30days/scripts/last30days.py doctor --cached     # serve the cached report while fresh
python3 skills/last30days/scripts/last30days.py doctor --postmortem # what actually broke on the last run
python3 skills/last30days/scripts/last30days.py doctor --probe      # bounded live test (free/CLI sources)
```

Slash-command form: `/last30days doctor`. Reporting problems is a successful run — the exit code is always 0, no browser cookies are read, and no secret values appear anywhere (key presence is booleans only). Backends within a chained source are probed sequentially with a 5-second budget per binary probe, so a chained source's worst-case check time is additive across its backends (only reached when several binaries hang at once).

When a consented setup encounters a browser database permission error, it saves only the affected browser name. `doctor` labels this as a last-setup observation; it does not recheck browser access. A later setup refreshes the observation. Research runs also report a permission denial when X browser authentication fails, without printing cookie values or database paths.

`doctor --postmortem` reads the last run's `last-report.json` (any age, labeled) and reports what actually happened per source — Failed / Partial / Succeeded / Skipped, with details and fix hints — so a run that returned less than expected can be diagnosed after the fact. It makes no network calls.

**Network note:** plain `doctor` with a fresh run, `--cached`, and `--json` make **no** network calls. `doctor --probe` — and a plain `doctor` when there is **no** fresh run to learn from — run a **bounded** live test to verify WORKING instead of guessing. The probe is scoped to free HTTP endpoints (Reddit, Hacker News, Polymarket, GitHub) plus keyless CLIs; credit-gated and browser-driven sources (X, TikTok, Instagram, Threads, …) are never probed, so no ScrapeCreators credits are spent and no auth rate limits are tripped. Each source is probed concurrently under a per-source deadline so a slow source can never hang the command.

Every live run writes its JSON result to `~/.config/last30days/doctor-cache.json` (beside `last-run.json`; honors `LAST30DAYS_CONFIG_DIR`). `doctor --cached` returns that stored report when it is younger than the TTL, and falls through to a live run — rewriting the cache — when it is stale, absent, or corrupt. The cache also self-invalidates on configuration change: the payload carries a schema stamp plus a fingerprint of non-secret config signals (which credentials are present as booleans, the `LAST30DAYS_X_BACKEND` / `LAST30DAYS_REDDIT_BACKEND` pin values, and `INCLUDE_SOURCES`), so adding or removing a key, changing a pin, or toggling an opt-in source makes the next `--cached` call run live — no raw secret ever enters the fingerprint or the file. Every report also carries `from_cache` (true/false) and `generated_at` (when the report was built), in the `--json` top level and as a final `generated: … (cached|live)` text line, so you can always tell how old a cached answer is. A failed cache write is never fatal — doctor prints a one-line stderr warning and continues. An explicit `doctor` without `--cached` always runs live and refreshes the cache.

| Var | Effect |
| --- | --- |
| `LAST30DAYS_DOCTOR_TTL` | Freshness window for `doctor --cached`, in **seconds**. Defaults to `900` (15 minutes). `0` makes every `--cached` call run live. |
| `LAST30DAYS_DOCTOR_PROBE_TIMEOUT` | Per-source deadline (**seconds**) for `doctor --probe` live checks. Defaults to `10`. Caps each concurrent probe so a slow source cannot hang the command. |
| `LAST30DAYS_HOST` | Host self-identification. `grok-bot` switches X to the official chain (xapi → xai → xurl) and turns off browser-session discovery; any other value, or unset, leaves every host exactly as today. Persisted to `.env` by first-run setup on Grok Bot and exported per invocation by the skill; doctor prints the resolved value. The engine never infers the host any other way. |
| `X_BEARER_TOKEN` | App-only bearer for the official X API v2 (`xapi`). First rung of the chain on Grok Bot; opt-in elsewhere via `LAST30DAYS_X_BACKEND=xapi`. Full-archive search is tried first, then recent search, so coverage is recent posts, about the last week, unless your X developer project has full-archive access (the outcome detail says `window truncated to 7 days` when the fallback ran, and `search stopped at the lane deadline; results may be incomplete` when the shared 150s lane budget cut a search short). Exhausted credits (HTTP 402) report as `payment-required`. Doctor checks presence only, never the network. Loaded from `.env`, Keychain, or `pass` like the other keys. |
| `LAST30DAYS_X_HOST_LANE` | `1` declares that the hosting model fetched X itself (on Grok Bot, through its built-in X tools or the X connector) and is passing the posts, so `--diagnose` and planning list `x` as available and the run expects `--x-posts`. Read from the process environment only: a `.env` line is ignored (doctor says so), so a stale declaration never outlives the session. Export it only when the host fetch returned posts. A run with the signal but no `--x-posts` records X as `error` ("connector result not passed"). |
| `LAST30DAYS_X_BACKEND` | Pins the X backend (`bird` / `xai` / `xurl` / `xquik` / `grok` / `xapi`); doctor renders the pin and predicts "will use" accordingly. The unpinned auto chain is bird → xai → xurl → xquik (grok and xapi are opt-in only). Pin `grok` to enable it; a leftover `~/.grok/auth.json` is never auto-selected. Pin `xapi` to use `X_BEARER_TOKEN` on an ordinary host. On a Grok Bot host the unpinned chain is the official chain (xapi → xai → xurl) and this pin is the only way to select a backend outside it; the pin keeps its exclusive, no-failover meaning there, and doctor names the pinned backend. |
| `AGENTCOOKIE` | `on` permits sidecar reads and opts any host (incl. a MacBook) into the extra bird cookie lookups; CDP still needs its own consent. `off` disables the sidecar. Cookie refusal always wins over `on`. Unset uses host detection (Linux / Mac mini / Darwin sink), and the sidecar then requires affirmative `BROWSER_CONSENT`. See "Extra bird cookie lookups" above. |
| `BROWSER_CONSENT` | Browser-cookie decision saved by setup: `true` permits consented browser discovery; `false` blocks native browser, CDP, and sidecar reads across later runs. Native extraction still requires `FROM_BROWSER`; CDP permits a prior explicit Chromium / `auto` selection when this marker is absent. `FROM_BROWSER=off` always blocks all three sources; neither setting disables user-supplied credentials. |
| `LAST30DAYS_X_COOKIE_ACCESS_DENIED` | Setup-managed, non-secret last-scan observation: comma-separated browser names whose X cookie database read was denied, or `none` after a later setup without a denial. Doctor reads this marker without opening browser data. Do not set it manually; retry consented setup to refresh it. |
| `BROWSER_CDP_URL` | Explicit Chrome DevTools endpoint (e.g. `http://127.0.0.1:18800`) for the extra-host CDP cookie lookup. Preferred over the `18800` / `9222`+`$DISPLAY` defaults. Extra hosts only; setting an endpoint does not grant browser-cookie consent. |
| `LAST30DAYS_REDDIT_BACKEND` | `scrapecreators` makes ScrapeCreators the primary Reddit backend; doctor renders Reddit's conditional routing with the pin applied. |
| `LAST30DAYS_REDDIT_SC_MIN_ITEMS` | Integer thinness floor for ScrapeCreators Reddit **search** backfill. Default `5`: backfill when the free path returns fewer than 5 threads that are on topic (the ones the relevance prune keeps; off-topic listing threads from the targeted subreddits do not count), spending ScrapeCreators credits. The free path always runs first and stops 45 seconds earlier when a key is set, so the backfill also runs when the free path timed out with nothing. Set another positive count to move the floor, or `0` to backfill only when the free path returns nothing. Unset or blank means `5`; a malformed value behaves like `0` (spends nothing extra). A run makes at most one ScrapeCreators Reddit backfill per distinct query, date window, and subreddit set, and each backfill is several API calls (searches plus comment fetches, roughly 10 at default depth). A failed backfill after free items only adds a detail note. Merged results dedupe by post id. Requires `SCRAPECREATORS_API_KEY`. Ignored when `LAST30DAYS_REDDIT_BACKEND=scrapecreators` (SC is already primary). |
| `LAST30DAYS_YOUTUBE_BACKEND` | `yt-dlp` keeps YouTube off ScrapeCreators (search backfill, transcript rescue, and comments) while `SCRAPECREATORS_API_KEY` still serves TikTok, Instagram, and Reddit; yt-dlp then uses the keyless retry budget. Unset or any other value keeps the default yt-dlp → ScrapeCreators chain. Doctor shows the pin and the disarmed backstop. |
| `LAST30DAYS_YT_SC_MIN_ITEMS` | Keyed YouTube search backfill floor. Default `3`; `0` restores empty-only search fallback. Invalid values behave like `0`. See [YouTube search backfill](#youtube-search-backfill) for per-stream credit usage and retry behavior. |
| `SCRAPECREATORS_BASE_URL` | Base URL for ScrapeCreators API calls across TikTok, Instagram, Reddit, YouTube, LinkedIn, Telegram, Threads, Pinterest, and Meta Ads. Defaults to `https://api.scrapecreators.com`; override to point to an enterprise proxy, local mock server in tests, or compatible alternative provider. Trailing slashes are stripped. |
| `LAST30DAYS_NO_JOBS_DIGEST` | Truthy (`1`/`true`/`yes`/`on`): leaves the `## Jobs Digest` section out of the output; the footer Jobs line stays, and each ranked job posting keeps its own evidence line. For callers whose reader never sees the skill's instruction files: the MCP `research` tool sets it on every run. Process environment only. |
| `LAST30DAYS_NO_PATENT_DIGEST` | Truthy (`1`/`true`/`yes`/`on`): the run does not search a company's patent filings at all, so nothing is sent to USPTO and there is no `## Patent Digest` section or Patents footer line. For callers whose reader never sees the skill's instruction files: the MCP `research` tool sets it on every run. Process environment only. |
| `LAST30DAYS_NO_REPORT_CHECKLIST` | Truthy (`1`/`true`/`yes`/`on`): `--emit=compact` stdout ends at the canonical boundary, without the `## Before you write the report` format checklist the command line otherwise prints after it. For the same callers: the MCP `research` tool sets it on every run. Process environment only. |
| `LAST30DAYS_X_API_OPT_IN` | Truthy (`1`/`true`/`yes`/`on`): appends `xapi` to the tail of the default unpinned X backend chain as a paid fallback so an explicitly configured `X_BEARER_TOKEN` activates without overriding `LAST30DAYS_X_BACKEND` pins, and can spend X API credits when higher-priority routes (`AUTH_TOKEN`+`CT0`, `XAI_API_KEY`, `xurl`, `XQUIK_API_KEY`) are unavailable, fail, or return no results. Set by the MCP server when `X_BEARER_TOKEN` is supplied via MCP `user_config`. Process environment only. |

Set `LAST30DAYS_WEB_BACKEND` to persist a web backend, or use `--web-backend=<name>` to override it for one run (see [Web search backend priority](#web-search-backend-priority)).

### Strict exit for degraded runs

By default a research run exits `0` even when a source failed mid-run (rate-limited, auth-failed, unreachable, timeout, schema-drift) — the report still renders, with the failure annotated in the per-source footer and a partial-coverage warning. Wrappers that need to distinguish degraded coverage from success (cron briefs, CI, downstream agents) can opt in:

| Var | Effect |
| --- | --- |
| `LAST30DAYS_STRICT_EXIT` | Truthy (`1`/`true`/`yes`/`on`): the engine exits `3` when any source outcome is neither `ok`, `no-results`, nor `skipped-unconfigured` (so `partial`, `auth-failed`, `payment-required` for exhausted credits, `rate-limited`, and the other failure states all count as degraded). A one-line `strict-exit: degraded sources: ...` note goes to stderr. Default (unset): exit `0`, unchanged behavior. |

A clean run exits `0`. A completed report with degraded coverage exits `3` and writes the strict-exit note after the report. Hosted requests that need clarification also exit `3` and print the question to stderr. Set the variable in the shell or in `.env`.

MCP returns the completed report with `status: "degraded"` and a visible coverage notice. The watchlist stores available findings and labels the run `degraded`. Its new-finding notification includes a coverage notice when delivery is configured. Deltas continue to use clean completed runs.

---

## Native Rust compute core

`last30days-core` is the built-in default native binary for CPU-bound local work (parallel library Markdown scanning and redaction, near-duplicate filtering, candidate clustering, and signal annotation). End users never need Rust installed: `setup` and the first live local run download the matching prebuilt binary from GitHub Releases, verify its SHA-256 checksum against `last30days-core-SHA256SUMS.txt` and its protocol handshake, and install it to `~/.local/share/last30days/bin/last30days-core` (upgrading automatically when the skill version bumps). If a platform has no prebuilt binary or downloads are blocked offline, the engine falls back automatically to pure Python. Run `doctor` to see whether Rust core or Python fallback is active.

The binary is not an installer, so there is no reason to download it from the release page or open it by hand. Opened directly (for example, by double-clicking `last30days-core-windows-amd64.exe`), it opens a console window, explains what it is, and changes nothing on the computer. Versions up to 5.1.0 show an empty window instead, which is safe to close.

These variables are read from the process environment (not from `.env` files):

| Env var | Default | Accepted values | Behavior |
| --- | --- | --- | --- |
| `LAST30DAYS_ENGINE` | `auto` | `auto`, `rust` (`rs`, `force`, `required`), `python` (`py`, `off`, `0`, `false`) | Selects the local compute backend. `auto` uses `last30days-core` by default (auto-installing during `setup` and first live run) and falls back silently to pure Python if unavailable. `rust` requires the native binary and raises an error if it is missing or fails. `python` disables Rust completely and skips binary downloads. |
| `LAST30DAYS_RUST_BIN` | unset | Path to a `last30days-core` executable | Overrides binary discovery. Lookup order when unset or empty: `LAST30DAYS_RUST_BIN`, `~/.local/share/last30days/bin/last30days-core` (`.exe` on Windows), `<repo>/rust/target/release/last30days-core`, then `last30days-core` on `PATH`. |
| `LAST30DAYS_RUST_TIMEOUT` | `30` (seconds) | Positive finite number of seconds | Per-request deadline for the persistent stdio Rust worker (startup handshake is capped at `min(5, timeout)`). On timeout, the worker is killed; `auto` mode falls back to pure Python for that binary and `rust` mode raises `RustAccelError`. Invalid, zero, or negative values fall back to `30`. |

---

## Debug mode (`--debug`)

Add `--debug` to any run to emit verbose `[DEBUG]` log lines to stderr from the source modules (X API, HTTP, etc.). Helpful for diagnosing API errors or unexpected behavior.

**Always-on alternative:** set `LAST30DAYS_DEBUG=true` in your `.env` or export it from your shell. The flag still works as before; the env var is purely additive — works whether shell-exported or set in `.env`.

---

## Trend monitoring (`--store` + watchlist + briefings)

The default behavior - one slug-named file per topic, overwritten on rerun - is the snapshot mode. For continuous monitoring, the repo ships three components most users miss:

### `--store` flag

Adding `--store` to any run persists every finding to a SQLite database (default at `~/.local/share/last30days/research.db`). Findings dedupe on the `source_url` column (UNIQUE constraint), so the same URL across runs updates the existing row instead of creating a duplicate. The markdown file still saves; the SQLite is the time-series substrate.

**Always-on alternative:** set `LAST30DAYS_STORE=1` in your `.env` instead of remembering `--store` on every invocation. The flag still works as before; the env var is purely additive. Same hybrid pattern as `LAST30DAYS_DEBUG` — works whether shell-exported or in `.env`.

Relevant tables: `topics`, `research_runs`, `findings`, `settings`. Schema: [`scripts/store.py`](skills/last30days/scripts/store.py).

**Retention.** The store has no built-in automatic expiry; rows accumulate until you delete them. Enabling the store does not upload its database to a remote service.

To purge a store, first stop every research, watchlist, and other process using that database, and pause scheduled runs so they cannot reopen it during deletion. The store uses SQLite WAL mode: deleting `research.db` while a process still has it open can leave findings accessible in that process and in `research.db-wal`.

Choose the database for the run you want to purge. It is `research.db` inside the effective save directory: an explicit `--save-dir` takes precedence over `LAST30DAYS_MEMORY_DIR`. If no save directory is in effect, the database is `~/.local/share/last30days/research.db`. An explicitly empty `--save-dir` disables the configured save directory and uses this global store. When `LAST30DAYS_MEMORY_DIR` is set only in `.env`, your shell does not load it. Resolve the chosen directory to an absolute path, including expanding any leading `~`, before using the command below.

Deleting a store is irreversible and removes every table, including topics, run history, findings, settings, and discovery queue entries. If you need a backup, copy the database and any remaining `research.db-wal` and `research.db-shm` files together after stopping all processes. Once they are stopped, remove the chosen database and any remaining sidecars:

```bash
# Replace this with the resolved absolute path to the database you chose.
store_db='/absolute/path/to/research.db'
rm -f -- "$store_db" "${store_db}-wal" "${store_db}-shm"
```

The engine recreates an empty database on the next `--store` run. This deletes only the chosen store; saved Markdown/JSON reports, library indexes, backups, and stores in other directories remain.

### Discovery topic queue (`LAST30DAYS_DISCOVERY_QUEUE`)

`--discover` runs remember what they surfaced (table `discovery_topics` in the same research.db). Re-surfaced topics get a `**Pipeline:**` line on their card ("surfaced 2nd time", "marked covered") so the discovery brief doubles as a podcast / X-article content pipeline. On by default for real runs; `--mock` runs never write. With `--save-dir`, queue rows land in that directory's scoped `research.db`, never the global one.

| Var | Effect |
| --- | --- |
| `LAST30DAYS_DISCOVERY_QUEUE` | Set to `off` to disable queue writes and card annotations. Any other value (or unset) keeps the queue on. Works shell-exported or in `.env`. |
| `LAST30DAYS_ENRICH_BUDGET_SECONDS` | Wall-clock budget (seconds) for the deep-tier per-topic research batch on the discovery resume leg (`--discover --judgments <file>`). Default `450`; unset/invalid/non-positive values fall back to it. The one-shot `--discover` path keeps its fixed quick-tier 240s budget regardless. Works shell-exported or in `.env`. |
| `LAST30DAYS_X_BUDGET_SECONDS` | Wall-clock budget (seconds) for the shared X backend chain. Default `90`; a signed-in grok call measured 150–170s, so raise it when `LAST30DAYS_X_BACKEND=grok` returns no posts. A run that will submit X waits the configured budget plus a `10`-second margin for the stream, with the standard `180`s wait as a floor and the run's finalization cutoff as a hard ceiling; the supplemental handle lanes and thin-result retries' chain calls clamp to that same cutoff. An unset or invalid value keeps the standard wait. Values above `240` clamp to `240` (the default-depth grok per-call ceiling); blank, non-finite, or non-positive values fall back to `90`. Works shell-exported or in `.env`. |

Manage the queue from the engine CLI:

```bash
# Uncovered surfaced topics (name, domain, surface_count, last_surfaced, status)
python3 skills/last30days/scripts/last30days.py queue list

# Mark a topic done after you record the episode / publish the article.
# Requires the exact topic name; unknown names exit 2 instead of no-opping.
python3 skills/last30days/scripts/last30days.py queue cover "Gemma 4 chat templates"
```

Both respect `--save-dir` scoping.

### `watchlist.py` - recurring topics

[`scripts/watchlist.py`](skills/last30days/scripts/watchlist.py) manages topics that should be researched on a schedule. Subcommands: `add`, `remove`, `list`, `run-one`, `run-all`, `config`. Built-in delivery to Slack incoming webhooks (`hooks.slack.com/...`) or any public HTTPS endpoint, fired only when new findings appear. Webhook delivery requires a public `https://` endpoint (no embedded credentials, localhost, private/link-local IPs, or reserved internal hostnames), refuses HTTP redirects, and connects directly to resolved public IPs (bypassing `HTTP_PROXY` and `HTTPS_PROXY`).

Two-step flow (the watchlist holds the topic; an external scheduler invokes the run):

```bash
# 1. Add the topic to the watchlist
#    Default schedule daily 8am; --weekly switches to Mondays 8am
python3 skills/last30days/scripts/watchlist.py add "british airways middle east" --weekly

# 2. Configure delivery and budget (optional)
python3 skills/last30days/scripts/watchlist.py config delivery "https://hooks.slack.com/services/..."
python3 skills/last30days/scripts/watchlist.py config budget 5.00

# 3. Trigger via cron / Task Scheduler / GitHub Actions
python3 skills/last30days/scripts/watchlist.py run-one "british airways middle east"
# or run every enabled topic, gated by daily_budget
python3 skills/last30days/scripts/watchlist.py run-all
```

The schedule field stored on each topic is metadata - the actual cron / Task Scheduler invocation is your responsibility. A cron job that calls `last30days.py` directly should export `LAST30DAYS_SCHEDULED_RUN=1` so it is treated as unattended (no logged-in Reddit session without `LAST30DAYS_REDDIT_SESSION_SCHEDULED=1`); `watchlist.py` and `briefing.py` set it for you. Watchlist runs hardcode `--quick` and `--lookback-days 90` when spawning the underlying engine.

The watchlist stores up to 25 findings per entity in a comparison under the original watched topic and deduplicates shared URLs. A watchlist run requires structured local results. If your watchlist would use the hosted API, unset `LAST30DAYS_API_BASE` in the scheduler environment to run with local sources. The watchlist rejects an unsupported hosted run before submitting a request.

The daily budget defaults to USD 5.00 and applies before each `run-one` or `run-all` topic. It stops subsequent runs after recorded spending reaches the limit; it cannot cap an already-running request or spending outside this local store. Days use UTC. Free sources consume no budget. Watchlist runs record provider-reported OpenRouter account charges (`usage.cost`) and synchronous Perplexity Agent USD charges (`usage.cost.total_cost`), including charges incurred before a later error or local timeout. No model price estimates are substituted for missing billing data.

Removing a watchlist topic deletes its run history and findings that no other topic shares. The store retains each removed run's UTC day, known subtotal, and unknown-cost status for daily budget accounting.

If a paid backend does not report a supported USD amount, its cost is **unknown**. This includes direct OpenAI, Gemini, and xAI calls, the official X API (including xurl), ScrapeCreators, DataForTok video reads, paid web-search APIs, transcription, BrightData, Grok CLI, hosted research, and unfinished remote background operations. The output retains any known subtotal as `budget_used` and reports `budget_unknown_runs`; subsequent topics stop while today's store contains unknown spending. A provider's free allowance is not assumed to make an unreported charge zero. Existing zero-cost records and direct engine `--store` runs without accounting also remain unknown. For unattended runs that must continue below the limit, use free sources and providers with supported cost reporting, and inspect the provider's own billing limits for protection outside this guard.

`LAST30DAYS_USAGE_JOURNAL` and `LAST30DAYS_USAGE_NONCE` are internal subprocess variables managed by `watchlist.py`; do not configure them yourself. Watchlist creates an owner-only temporary journal, records requests before transport, persists the totals even on failure, tags stderr unknown-cost alerts with the per-run nonce so report text cannot spoof them, and removes the journal after the run. It contains provider names, amounts, and token counts, without credentials, queries, or response text. Watchlist disables child `LAST30DAYS_STORE` persistence so the parent records each run once.

### `briefing.py` - daily / weekly digests

[`scripts/briefing.py`](skills/last30days/scripts/briefing.py) reads the SQLite store and emits structured data the agent then synthesizes into prose. Modes: `generate` (daily), `generate --weekly`, `show [--date DATE]` (display a saved briefing). Briefs save to `~/.local/share/last30days/briefs/`.

### Recommended cadence pattern

| Step | Cadence | Command |
|---|---|---|
| Baseline | one-time per topic | `/last30days "<topic>" --days=30 --store` |
| Add to watchlist | one-time per topic | `python3 skills/last30days/scripts/watchlist.py add "<topic>" --weekly` |
| Recurring run | daily or weekly (external scheduler) | `python3 skills/last30days/scripts/watchlist.py run-all` |
| Digest | weekly | `python3 scripts/briefing.py generate --weekly` |

---

## Per-client patterns

The skill is built to flex around different client environments. Four patterns that compose well:

**Codex note:** the repository includes `.codex-plugin/plugin.json` so Codex can treat the existing
`skills/last30days/SKILL.md` tree as plugin metadata without maintaining a separate Codex copy.
The Codex marketplace catalog points at the repository root URL: Codex clones the repo, reads the
root `.codex-plugin/plugin.json`, and loads skills from `./skills/`. The Agent Skills install
command documented in the README remains the broadest cross-host path.

**Grok note:** the repository includes `.grok-plugin/plugin.json` and `.grok-plugin/marketplace.json`
so xAI's Grok Build CLI (`grok`) can install last30days as a native plugin. Grok also reads the
Claude Code manifests for compatibility; the native pair is the first-class lane. The Grok
marketplace catalog uses a bare Git URL source (no commit pin) so `grok plugin marketplace add
mvanhorn/last30days-skill` tracks HEAD — the same pattern as the Codex catalog. `npx skills add`
remains a valid cross-host fallback.

### 1. Trusted per-client `.claude/last30days.env`

When each client has its own working directory, drop a `.claude/last30days.env` into the client folder and opt in with `LAST30DAYS_TRUST_PROJECT_CONFIG=1` from your shell or global `~/.config/last30days/.env`. The skill loads the project file only after that trust signal. Typical contents:

```bash
LAST30DAYS_MEMORY_DIR=C:\Users\<you>\Clients\acme\Research\Last30Days
SCRAPECREATORS_API_KEY=<acme-scoped-key-or-shared>
INCLUDE_SOURCES=tiktok,instagram
BSKY_HANDLE=<acme-bluesky-handle>.bsky.social
```

`cd` into the client folder, run `/last30days <topic>` as normal, no wrappers. Combine with `--save-suffix=<client-slug>` per run if you also need to differentiate filenames within that folder.

### 2. Per-client save dir + suffix wrapper

For workflows where you don't `cd` into a client folder (running from anywhere, scripted batches), a tiny shell function isolates each client's research without engine changes.

PowerShell example:

```powershell
function Run-L30D-Client {
    param([string]$ClientSlug, [Parameter(ValueFromRemainingArguments=$true)]$Args)
    $env:LAST30DAYS_MEMORY_DIR = "C:\Users\$env:USERNAME\Clients\$ClientSlug\Research\Last30Days"
    /last30days @Args --save-suffix=$ClientSlug
}
# Usage: Run-L30D-Client acme "british airways middle east"
```

Bash example:

```bash
l30d-client() {
    local client=$1; shift
    LAST30DAYS_MEMORY_DIR="$HOME/Clients/$client/Research/Last30Days" \
        /last30days "$@" --save-suffix="$client"
}
# Usage: l30d-client acme "british airways middle east"
```

### 3. Custom category-peer subreddits

[`scripts/lib/categories.py`](skills/last30days/scripts/lib/categories.py) holds a table of `(category_id, trigger_keywords, peer_subreddits)`. If a client lives in a vertical that isn't covered (legal-tech, real-estate-tech, B2B HR SaaS), add a row. Pure data, no logic.

Section 2a of `skills/last30days/references/research-runbook.md` and `skills/last30days/references/category-peers.md` document the merging rule the skill applies when your topic matches a category.

### 4. Pre-built `--competitors-plan` JSON

For competitor-vs-comparisons that recur, a pre-written JSON skeleton per client industry saves real time:

```json
{
  "Competitor B": {
    "x_handle": "competitor_b_handle",
    "subreddits": ["sub1", "sub2"],
    "github_user": "competitor-b-org",
    "context": "Founded 2019, focused on ..."
  },
  "Competitor C": { ... }
}
```

Pass as `--competitors-plan @client/competitors-plan.json` (or as a string). See `skills/last30days/references/comparison.md` for the full schema.

### Grok Bot

On a Grok Bot host the bot exports `LAST30DAYS_HOST=grok-bot` on every engine call (first-run setup also persists it to `.env`), and X search runs through official channels only, in this order:

1. **Built-in X tools (primary).** Grok Bot's own X search (the `x` tools), available to every Grok Bot user with nothing to set up and no X API credits used. The bot fetches the posts itself (recency-sorted pages to the depth count, plus one relevance-sorted page for each of 10 equal slices of the window (5 on `--quick`) on the first query so busy topics still surface the month's most-engaged posts), writes them to a `last30days-x-posts/1` file with `"provider": "x-native"`, exports `LAST30DAYS_X_HOST_LANE=1`, and passes the file with `--x-posts <path>` (see [`--x-posts` flag](#--x-posts-flag)). The footer reads "via Grok Bot X".
2. **X connector.** When the built-in tools are missing or return nothing, the "X for Grok Bot" plugin (connect your X account in Grok Bot settings; it provisions an X developer account for you) serves the same file with `"provider": "x-connector"`, and the footer reads "via X connector". `--diagnose` lists `x` as available whenever the lane signal is set; a run with the signal but no `--x-posts` file records X as `error` ("connector result not passed"), so the bot exports the signal only when a fetch returned posts.
3. **`X_BEARER_TOKEN` (backup).** An app-only bearer from the X developer console, funded by your own X developer project. The engine tries full-archive search first and falls back to recent search, so coverage is recent posts, about the last week, unless your X developer project has full-archive access; the outcome detail says `window truncated to 7 days` when the fallback ran. Exhausted credits (HTTP 402) report as `payment-required`, which `LAST30DAYS_STRICT_EXIT` treats as degraded.
4. **`XAI_API_KEY` (backup).** xAI's licensed X search from console.x.ai: full window, topic search only (no from/mention handle lanes).

Persist either key without echoing it:

```bash
printf '%s\n' "$TOKEN" | python3 skills/last30days/scripts/last30days.py setup --store-key X_BEARER_TOKEN
```

Browser sessions are not read on this host, and no login window is opened; `setup` still installs the free CLIs. Doctor prints the resolved host value, so a missing `LAST30DAYS_HOST` export is visible at a glance.

### DeepSeek Harness

[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) (DSH) discovers skills through its `dsh-skill-filesystem` provider, which scans `~/.agents/skills` (`$DSH_AGENTS_HOME/skills` when `DSH_AGENTS_HOME` is set) along with `~/.dsh/skills` and the project's `.agents/skills` and `.dsh/skills`. The global `npx skills add mvanhorn/last30days-skill -g` install already writes to `~/.agents/skills/last30days`, so no DSH-specific install step exists. If you keep skills under a custom agents root, set `DSH_AGENTS_HOME` to the same directory `npx skills` installs into. Restart DSH after installing or updating so the catalog refreshes. DSH's question tool is `ask_user_question`, not `AskUserQuestion`, so first-run onboarding takes the Non-Modal Prose Flow.

### ChatGPT Work

The project has no verified installation method for ChatGPT Work. To use `/last30days`, choose Claude Code, Codex, or another host from the [installation table](README.md#install).

In [issue #1351](https://github.com/mvanhorn/last30days-skill/issues/1351), a user reported that the installation agent tried to save a modified copy of v3.31.0 as a personal skill. ChatGPT Work returned HTTP 422 (`invalid push content: skill did not pass the safety scan`). The response identified no specific file or behavior. The cause is unknown.

### OpenCode browse MCP

On OpenCode, install the browse Chrome extension and pair the device with the browser agent. When the session exposes the paired `browse` MCP, `browse status` reports the relay and browser; if none is connected, its `nextStep` is shown to the user and research continues with the normal sources. The agent can then read public X posts and Reddit thread links in the user's logged-in browser and pass them to the engine as `last30days-x-posts/1` and `last30days-reddit-threads/1` files (`--x-posts` and `--reddit-threads`). Use `"provider": "opencode-browse"` in the X envelope so the footer reads "via OpenCode Browse"; export `LAST30DAYS_X_HOST_LANE=1` only in the shell where posts came back.

The lane is read-only: no posting, liking, or reading private areas; `browse handoff` handles login and captcha. It is not a web-search replacement, so the runbook's `--plan` / `--auto-resolve` rules still apply. Reddit links are identity only - the engine rehydrates them itself, so a network that blocks Reddit hydration cannot be rescued by this lane. No API key or new environment variable is required. See `skills/last30days/references/opencode-browse-lane.md`.

---

## Beta channel

Experimental customizations live on a private companion repo (`mvanhorn/last30days-skill-private`) installed as `/last30days-beta`. Never ship beta-only changes to the public marketplace without a review PR against the public repo. Workflow guide: `BETA.md` in the private repo.

This is the right home for client-specific changes you don't intend to upstream - custom category rows, internal subreddit lists, per-vertical plan templates.

---

## Cross-references

- The CLI flag surface: `python3 scripts/last30days.py --help`
- The skill contract (voice, LAWs, pre-flight protocol): [`skills/last30days/SKILL.md`](skills/last30days/SKILL.md)
- Shared package vocabulary and engine/harness terminology: [`CONCEPTS.md`](CONCEPTS.md)
- Contributor guidance: [`CONTRIBUTORS.md`](CONTRIBUTORS.md)
