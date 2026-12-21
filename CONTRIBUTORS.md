---
type: Reference
title: "Contributors"
description: "Credits community contributors and ideas that influenced version 3."
generated: { by: claude-code/claude-opus-5-5, at: "2026-11-15T16:12:04Z" }
---

# Contributors

last30days is built by [@mvanhorn](https://github.com/mvanhorn) with help from the community.

## v3 Inspiration

These contributors submitted PRs and issues that directly inspired v3 features. The v3 engine was a ground-up rewrite, so their original code wasn't merged, but their ideas shaped what shipped.

Want to claim your entry? Submit a PR replacing the placeholder line below your name with your bio, website, or anything you'd like.

---

### @uppinote20
[PR #143](https://github.com/mvanhorn/last30days-skill/pull/143) - Rich Reddit comments, top 3 per post
v3 ships top comments with upvote counts on every thread.
> _Add your bio, website, or anything you'd like here._

### @zerone0x
[Issue #134](https://github.com/mvanhorn/last30days-skill/issues/134) + [PR #136](https://github.com/mvanhorn/last30days-skill/pull/136) - GitHub as a first-class data source
v3 has full GitHub search: issues, PRs, person-mode profiles, project-mode repos with live star counts.
> _Add your bio, website, or anything you'd like here._

### @thinkun
[PR #116](https://github.com/mvanhorn/last30days-skill/pull/116) - Resilient Reddit, prevent enrichment timeout from discarding results
v3 has parallel enrichment with per-item timeouts. No results are ever dropped.
> Thinker, technologist, AI expert, music-tinkerer. Founder of [Thinkun](https://thinkun.com). [@thinkun on GitHub](https://github.com/thinkun) · [@unthink on X](https://x.com/unthink)

### @thomasmktong
[PR #124](https://github.com/mvanhorn/last30days-skill/pull/124) - Pure Python Reddit fallback
v3 Reddit is 100% pure Python with zero external dependencies.
> _Add your bio, website, or anything you'd like here._

### @fanispoulinakisai-boop
[Issue #100](https://github.com/mvanhorn/last30days-skill/issues/100) - Reddit timeout report
Drove the timeout resilience work that made v3 Reddit bulletproof.
> _Add your bio, website, or anything you'd like here._

### @pejmanjohn
[Issue #78](https://github.com/mvanhorn/last30days-skill/issues/78) - ScrapeCreators silent failures
v3 surfaces all API errors with clear diagnostics instead of silently returning empty results.
> Repping the mighty MI; home of the most cracked agentic engineers. https://github.com/pejmanjohn

### @zl190
[PR #115](https://github.com/mvanhorn/last30days-skill/pull/115) - HN trending merge
v3 merges trending and keyword HN results with deduplication for better coverage.
> Healthcare AI engineer. [Blog](https://zl190.github.io/blog)

### @hnshah
[PR #84](https://github.com/mvanhorn/last30days-skill/pull/84), [#85](https://github.com/mvanhorn/last30days-skill/pull/85), [#86](https://github.com/mvanhorn/last30days-skill/pull/86) - Watchlist delivery, 90-day scanning window, HN/Polymarket storage
v3 has durable watchlist with multi-source storage and extended time windows.
> Hiten Shah. Founder. Builds in public. https://github.com/hnshah

---

## Past Contributors

- [@Mattbusel](https://github.com/Mattbusel) (Matthew Charles Busel) - preserved missing Instagram engagement counts in [PR #1996](https://github.com/mvanhorn/last30days-skill/pull/1996). The same fix also applies to TikTok.
- [@vincentkoc](https://github.com/vincentkoc) (Vincent Koc) - sidecar cookie reads require positive consent (`AGENTCOOKIE=on` or `BROWSER_CONSENT`), with a doctor opt-in hint, via original PR [#1365](https://github.com/mvanhorn/last30days-skill/pull/1365), landed on main via successor [#1440](https://github.com/mvanhorn/last30days-skill/pull/1440)
- [@SajjadPSavoji](https://github.com/SajjadPSavoji) (Sajjad Pakdamansavoji) - stale Gemini planner/rerank model pins warn and fall back instead of failing, and Gemini 4+ is accepted ([#1429](https://github.com/mvanhorn/last30days-skill/issues/1429)) via original PR [#1430](https://github.com/mvanhorn/last30days-skill/pull/1430), landed on main via successor [#1439](https://github.com/mvanhorn/last30days-skill/pull/1439)
- [@sk-holmes](https://github.com/sk-holmes) (Sk) - Perplexity direct API modes and async Deep Research ([#629](https://github.com/mvanhorn/last30days-skill/pull/629)); Perplexity Agent API migration ([#1019](https://github.com/mvanhorn/last30days-skill/pull/1019)); Perplexity Fast Search selector and HTTP error-body deadline fix via original PR [#1184](https://github.com/mvanhorn/last30days-skill/pull/1184), landed on main via successor [#1187](https://github.com/mvanhorn/last30days-skill/pull/1187)
- [@terry-li-hm](https://github.com/terry-li-hm) (Terry Li) - empty/qualifier-only GitHub topics → clean no-results ([#953](https://github.com/mvanhorn/last30days-skill/issues/953)) via original PR [#1041](https://github.com/mvanhorn/last30days-skill/pull/1041), landed on main via successor [#1130](https://github.com/mvanhorn/last30days-skill/pull/1130)
- [@23241a6749](https://github.com/23241a6749) - Windows cp1252 fixes ([#549](https://github.com/mvanhorn/last30days-skill/pull/549)); Windows killpg guard ([#552](https://github.com/mvanhorn/last30days-skill/pull/552)); browser promo clarity ([#387](https://github.com/mvanhorn/last30days-skill/pull/561)); setup wizard fix ([#574](https://github.com/mvanhorn/last30days-skill/pull/578)); check-config xargs fix ([#506](https://github.com/mvanhorn/last30days-skill/issues/506)); check-config clean-exit on missing last-run ([#463](https://github.com/mvanhorn/last30days-skill/issues/463)); Firefox multi-profile cookies ([#498](https://github.com/mvanhorn/last30days-skill/issues/498)); X/Twitter CT0 template ([#396](https://github.com/mvanhorn/last30days-skill/issues/396)); .env permission auto-fix ([#573](https://github.com/mvanhorn/last30days-skill/pull/599)); MCP Go tests in CI ([#621](https://github.com/mvanhorn/last30days-skill/issues/621))
- [@JosephOIbrahim](https://github.com/JosephOIbrahim) - Windows Unicode fix ([#17](https://github.com/mvanhorn/last30days-skill/pull/17))
- [@levineam](https://github.com/levineam) - Model fallback for unverified orgs ([#16](https://github.com/mvanhorn/last30days-skill/pull/16))
- [@jonthebeef](https://github.com/jonthebeef) - Early testing and feedback
