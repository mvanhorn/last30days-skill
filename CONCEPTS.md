---
type: Reference
title: "Concepts"
description: "Defines project-specific terms used by contributors and agent hosts."
generated: { by: claude-code/claude-opus-5-5, at: "2026-11-26T20:22:10Z" }
---

# Concepts

Shared vocabulary for `last30days-skill`. Terms here have a precise project-specific meaning — distinct enough from their general technical sense that a new contributor would need them defined to follow conversations, PR descriptions, or the SKILL.md contract.

## The package

### Skill

A self-contained agent-instructions package consisting of a `SKILL.md` prose contract plus a sibling `scripts/` directory containing the executable code the SKILL.md invokes. The package conforms to the [Agent Skills](https://agentskills.io) open format and installs across every major harness (Claude Code, Codex, Cursor, GitHub Copilot, Gemini CLI, and 50+ others) via `npx skills add`, harness-native plugin installers, or per-harness skill directories. A Skill is the unit of distribution; the Skill is the product.

### Engine

The Python script (`scripts/last30days.py`) the Skill's SKILL.md invokes to do the actual research work. The Engine and SKILL.md have a contract: SKILL.md tells the model which flags to pass (`--plan`, `--competitors-plan`, `--x-handle`, `--subreddits`, `--emit=compact`, etc.), and the Engine produces a specific output shape (badge line, ranked evidence clusters, emoji-tree footer) that the model is contractually required to pass through. The Engine is implementation; the SKILL.md prose is the agent-facing surface.

### Harness

The agent runtime that loads Skills and invokes them on the user's behalf. Claude Code is the most common Harness for this Skill but not the only one — Codex, Cursor, GitHub Copilot, Gemini CLI, and the rest of the Agent Skills ecosystem also count. "Multi-harness" describes a Skill that works correctly across every Harness it installs into; features written without multi-harness awareness (e.g., engine flags with no SKILL.md integration, or paths hardcoded to one Harness's install layout) regress on Harnesses other than the one they were tested against.

### Finished brief

The synthesized, human-readable `/last30days` report rendered in chat—bounded by its opening `🌐 last30days` badge and closing fenced engine footer—as distinct from the raw evidence dump (`*-raw*.md`) written by the Engine. Captured Finished briefs live in `<save_dir>/finished/<slug>-YYYY-MM-DD.md` (via silent post-turn harness hooks or offline `library harvest`), use owner-only permissions when tainted by local `--corpus` notes, and take precedence over unsuffixed raw dumps for the same topic and date in `library search` and `library feed`.

## Research pipeline

### Primary entity

The brand or proper-noun core of a research topic — the topic with its Intent modifier stripped. It is what the research is *about*, as distinct from how the user phrased the search.

### Intent modifier

A trailing word or phrase in a topic that expresses what the user wants to know rather than what the topic is ("review", "use cases", "pricing"). Stripped when deriving the Primary entity.

### Entity grounding

The check that a candidate item plausibly mentions the Primary entity before final ranking. Grounding keys on the head token (first word) of the Primary entity rather than the full phrase — trailing words are usually search descriptors, so requiring them falsely demotes on-entity items.

An item that fails grounding receives a decisive entity-miss demotion, designed so engagement cannot rescue off-entity content. Because the demotion is decisive, the grounding bar is deliberately conservative: its failure modes degrade toward "no penalty," never toward burying on-entity signal.

### Subquery stream

One source's ranked result list for one planner subquery. A run fans out into several subqueries, and each subquery queries each source separately, so the same thread can appear in several streams. A stream orders and truncates its own items and assigns them positional labels, so a label is only meaningful inside its stream; identity across streams is the item's normalized URL.

### Candidate

The fused unit of evidence that ranking, clustering, and rendering operate on: every copy of one item across all Subquery streams, merged by normalized URL into a single record that carries the copies' combined rank evidence. When copies of the same item differ in what they carry (one stream fetched its comments, another did not), the candidate keeps the richer version rather than the first one seen.

### Keyless path

The research flow available with no API keys: source data is gathered by scraping public web pages rather than authenticated APIs, and ranking falls back to local scoring instead of LLM-based reranking. This is the free tier of the Skill; lexical quality safeguards like Entity grounding matter most here, because no LLM is available to judge relevance semantically.

### Reddit session layer

The optional logged-in layer of free Reddit: with its own consent (`REDDIT_BROWSER_CONSENT`), the Engine reads the user's `reddit_session` browser cookie and searches reddit.com as that account, so posts, comment matches and communities come back with live scores. It runs before the Keyless path's site search and the web floor and replaces them when it serves; when it is off, expired or blocked, the Keyless path runs unchanged. It never runs on a Grok Bot host, the hosted backend or an unattended scheduled run.

### Comment-enrichment slots

The small, depth-dependent budget of Reddit posts whose comments get fetched in the Keyless path (4 / 8 / 12 per subquery at quick / default / deep). Slot selection is relevance-aware and comment-first: posts that pass Entity grounding claim slots first, and within that tier the most-commented threads go first, so the budget is not spent on high-engagement posts that final ranking will demote or on near-empty threads.

### Engagement keeper

A Reddit thread that clears the relevance floor, passes Entity grounding, and ranks in the top three of its stream by upvotes plus comments. Keepers survive per-stream truncation regardless of their local rank score, and the fused candidate pool reserves a few slots (2 / 3 / 4 by depth) for the same class of thread, so the month's most-discussed on-topic threads reach the ranked output even when their title overlap with the query is weak. When the Primary entity's head token is generic ("ai", "new"), the floor rises so viral off-topic threads cannot claim the slots.

### Prominent Digg story

A Digg story whose title names the run topic as a whole word or phrase and that has a Digg Score of at least 40 and at least 5 sources. A story that names the topic in its title but is smaller, or whose title carries part of the topic (one word of a two-word name, or a telling word of a longer description), is an ordinary story. Every other story is dropped from the run, including one that names the topic only in its summary. The verdict is worked out from the topic and the story's own text and numbers each time it is needed and is never stored on the item. Clusters from digg-pp-cli 2026.10.x carry no story UUID and are not judged.

### Person run

A run about a working person that the host starts by passing an employer, a LinkedIn URL, or an email (`--employer`, `--linkedin`, `--email`). It resolves who the person is before searching: their LinkedIn profile (with a Deepline key), their bio on the employer's site, and their own X, GitHub, and site links. Only an Identity anchor or a first-party source admits evidence. A run on a bare name is not a person run and behaves as before.

### Identity anchor

A non-name fact that ties an item to the person in a Person run: the employer's name or domain, a work email's domain, the person's LinkedIn URL, or the employer their verified profile lists. An item that matches only the name is dropped and counted. Items from the person's own accounts pass on a first-party marker. A personal email domain is never an anchor, and a handle the Engine discovered for the person anchors only items that handle wrote; it never confirms the person's identity.

### Older evidence

The person's own LinkedIn posts from before the window, up to a year back, shown with their real dates in the `## Person Profile` block when fewer than three first-party items fall inside the window. Older evidence never enters the ranked findings, so a report never presents it as recent.

### Patent Digest

The bounded evidence block (`## Patent Digest`) the Engine prints on a company run from USPTO Patent Public Search: how many of the company's US applications were published and patents granted in the window, the names they were filed under, up to 12 First US publications with their abstract and first claim, and more by title. A filer known to belong to the company, such as a subsidiary Wikidata names, is the company's, and up to three such filers each get one of the 12 so the parent's filings cannot fill every slot. Filings under a name that only extends the company's name, which the Engine could not tie to the company, are marked not verified. The digest is evidence only: the Engine decides nothing about what a filing means, and the hosting model, following `references/patent-signals.md`, decides whether the report carries a Patent Secret Signals section. No digest means no section.

### First US publication

A published application, or a grant with no earlier publication, that does not continue an older application: the first time the USPTO published that invention. Only these are listed in a Patent Digest; continuations, divisionals, grants of applications published earlier, and design patents are counted and never shown. It does not mean the first time anyone published the invention (it may have published abroad earlier) or that the work is recent: a filing is written well before it publishes.

## Discovery

### Discovery

The topic-less research mode: instead of researching a named topic, it finds what is worth researching. On a reasoning-model host it runs as a three-leg host-judged protocol: leg 1 sweeps the river listings and writes a nominations bundle, the host judges every Nomination (name, junk, worthiness) into a judgments file, leg 2 resumes from the bundle and runs the Enrichment passes, and leg 3 applies host-written content angles and renders the brief. Headless/cron runs keep the one-shot form - same sweep and enrichment, deterministic heuristics in place of the judge, no angles. Either way every surviving topic must clear the Confidence floor before it is shown. Global Discovery (no domain given) sweeps every river feed's own hot list with no keyword gate; domain Discovery scopes and keyword-gates the sweep.

### Nomination

A named candidate topic produced by Discovery's listing sweep: clustered items from the river feeds, given a short searchable name plus a Junk shape flag and a content-worthiness score that blends into its seed rank. On protocol runs the hosting model judges all three via the judgments file - the engine's deterministic heuristics only fill rows the host left absent; on headless one-shot runs deterministic distillation supplies the name and junk flag and no worthiness signal exists. A Nomination is only a candidate - its blended seed rank decides which topics deserve an Enrichment pass and the display order of survivors; the Confidence floor judgment and the displayed velocity score are computed from the enriched evidence, never the seed score. The Nomination's name doubles as its Enrichment pass search query and its research handoff, so naming happens before enrichment, never at render time.

### Handoff checkpoint

The persisted state that lets Discovery's protocol pause for host judgment and resume in a later invocation: the nominations bundle (the full judge pool with its seed evidence, written by leg 1, awaiting the host's judgments) and the pending report (the enriched, floored, ranked round written by leg 2, awaiting the host's angles). A checkpoint is identity-bound - every host-written file must echo the checkpoint's bundle id, and a mismatch is a fix-the-id-and-retry error, never a redo of the expensive leg - and time-bound by its own TTL so a stale round is rejected rather than resumed. Checkpoints also carry provenance the resume legs enforce: mock and real state never cross, degraded sweep coverage survives into later legs instead of reading as clean, and an explicitly scoped store is the only place its checkpoints are looked for. Structurally empty checkpoint state is treated as corruption and fails closed - it never becomes an authoritative-looking empty result.

### Enrichment pass

A full research-pipeline run executed on one Nomination's topic name during Discovery. This is what gives a trend card the whole multi-source corpus (community comments, prediction markets, keyword-driven sources that have no hot-list of their own) instead of thin listing evidence. Enrichment passes run in parallel against a wall-clock budget; a pass that fails or outruns the budget downgrades its topic to nomination-only evidence, never fails the run.

### Confidence floor

The absolute evidence bar every Discovery topic must clear before it may rank: an engagement junk-gate first, then either independent cross-source corroboration or a genuinely strong single-source spike. Topics with a Junk shape get a stricter read: the single-source spike bypass is off, and their corroboration is counted against the seed listing sources the sweep actually found - never the enriched corpus, because an Enrichment pass makes almost any topic look multi-source. The floor is absolute, not relative to the current pool - a relative bar would degrade with the pool, which is the failure it exists to prevent. Its thresholds are deliberately tunable; the behavior contract is only that sub-floor evidence never ranks.

### Nothing-solid

The honest empty outcome of a Discovery run in which zero topics cleared the Confidence floor. A first-class result, not an error: the run reports that nothing in the window was strong enough to call a trend, and names the closest sub-floor candidate (the weak signal, preferring a non-junk-shaped one) so the user knows where the signal petered out. Rendering junk instead of Nothing-solid is the named failure this outcome replaced.

### Junk shape

A classification applied to a Nomination whose leading item reads as a help-me question, beginner ask, or personal musing rather than a story - the post shapes that engagement alone cannot distinguish from news. Its force depends on who flagged it: a host junk verdict is authoritative and excludes the Nomination from Enrichment passes outright (it can still appear as the weak signal in a Nothing-solid brief), while a heuristic junk shape on a row the host never judged only removes the Confidence floor's single-source bypass, so that topic surfaces solely with independent seed-source corroboration.

### Topic queue

The persistent memory of what Discovery has surfaced: each surfaced topic is recorded per research store, so later runs can annotate repeats ("surfaced Nth time") and the user can mark stories Covered. On by default for every real Discovery run, with an engine toggle to disable; mock runs never write it.

Identity in the queue is annotate-only: a new topic name that closely matches an earlier row (exact normalized match, else entity overlap) annotates the rendered card but never merges or rewrites rows - a false match costs one noisy line, never a hidden story. Queue annotations always describe the state before the current run, and a failed queue write degrades to a warning; it must never destroy a finished run's output.

### Covered

The user-set status on a Topic queue row meaning "I already produced content for this story." Set by marking a topic covered by its exact name; surfaced is the only other status. A resurfacing never un-covers a row, and a new name that fuzzily matches a Covered row is born Covered - so the mark survives the judge (now the hosting model) renaming the same story across runs instead of silently re-pitching it.

## X source routing

### X backend chain

The ordered list of X backends the Engine tries for one run when none is pinned, failing over to the next when one returns nothing. On an ordinary host the chain puts the free browser-session path first and the key-based backends after it. The chain is defined once and read everywhere it is described or predicted, so what doctor says the run will use and what the run actually uses cannot disagree.

### Browser-session failover

The move, inside the browser-session X backend, from one browser's x.com session to the next browser's when X rejects the session in use; distinct from the X backend chain, which moves between backends.

The first browser holding a complete session is used as before, and later browsers are read only after a rejection, so a working setup costs no extra request or Keychain prompt. A session X rejected is never retried in the same run, a switch holds for the rest of the run across every phase, and reading another browser never runs past the search's time budget. It applies only to sessions read from a browser, never to one the user supplied directly or one obtained by an Extras host's additional paths.

### Opt-in backend

An X backend that is never part of the unpinned X backend chain and runs only when explicitly selected by the backend pin. The point is that a leftover login or an ambient credential on the machine can never silently claim the X lane, or spend metered credits, on a host that never asked for it. On ordinary hosts the Grok CLI and the direct X API bearer are Opt-in backends.

### Extras host

A host class (Linux, a Mac mini, or a machine that opted in explicitly) where the ordinary browser-session extract cannot reach a usable Chrome profile, so the Engine tries additional ways to obtain a complete X session before giving up on the free X path. Membership is decided from named signals only, never inferred from the home directory, PATH, or which Harness is running; a MacBook is never an Extras host unless it opts in.

### Official X policy

The host-conditional X routing rule that applies when the Harness identifies itself as a Grok Bot host through the host signal: the unpinned X backend chain contains only licensed backends (the direct X API bearer, xAI's licensed X search, and the X API through X's own CLI), no browser session is discovered or read, and every onboarding, doctor, and repair message names only those paths. The Engine trusts the host's self-identification and never sniffs the host. A backend pin keeps its exclusive meaning on such a host and is the only way to select a backend outside the official chain.

### Host-fetched lane

An X result the hosting model fetched itself, through its own X connector, and handed to the Engine as a file (the X connector envelope, passed with `--x-posts`), which then serves as the run's X source in place of the X backend chain. The envelope is strict at the top level (a malformed, stale, or off-topic file fails closed), lenient per row (a bad row is dropped and counted), and trusted for nothing beyond a numeric post id and a grammar-valid handle: citations are rebuilt by the Engine, never copied from the file. It is single-serve (one run, consumed once) and accepted on any host; a session-level lane signal tells planning that X is available before the file exists.

### Comparison sub-run

One full research run for one entity of an "X vs Y" comparison; the Engine runs every entity's sub-run in parallel and renders them side by side. *Avoid: competitor run, peer run (for the run itself; "peer" still names a non-main entity).*

Sub-runs share the process's limits (the YouTube fetch gate, paid-call budgets), so any per-run budget for work behind one of those limits is split across the sub-runs rather than granted to each in full. Otherwise the comparison multiplies the work and every sub-run misses the wait a single run fits inside.

## Paid lanes

### Proxy lane

A paid provider lane (ScrapeCreators, xAI, Serper, Parallel) that, in proxy mode (`LAST30DAYS_API_MODE=proxy` with an API key and base), runs on the local Engine but is billed to the API key: the user holds no key for that provider, so its calls go through the hosted service's metered proxy. A key the user set always keeps its provider's lane direct, and a backend the user holds a key for ranks ahead of a Proxy lane serving the same need. Only calls made through the Engine's shared HTTP layer can be Proxy lanes; CLI-based backends and raw-socket clients never are. Free sources are never Proxy lanes. Once the key runs out of credits or hits its spend ceiling, every Proxy lane is off for the rest of the run. *Avoid: hosted mode (that hands the whole run to the service).*

## Flagged ambiguities

- "Enrichment" is used for two distinct things: Comment-enrichment slots (fetching comments for already-ranked Reddit posts in the Keyless path) and Discovery's Enrichment pass (a full research run per Nomination). Context disambiguates; prefer the full term when writing.
