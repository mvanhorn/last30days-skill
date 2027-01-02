//! Ported behavior parity tests mapping back to Python's unit test suites.

use std::collections::{BTreeMap, BTreeSet};

use last30days_core::cjk;
use last30days_core::cluster::{ClusterCandidate, ClusterPlan, WindowState, cluster_candidates};
use last30days_core::dedupe::{
    self, DedupeEntry, DedupeMode, dedupe_kept_indices, hybrid_similarity, jaccard_similarity,
    ngrams, normalize_text, token_jaccard,
};
use last30days_core::entity::{entity_overlap, extract_text_entities, has_anchor_signal};
use last30days_core::markdown::{
    self, MarkdownBatchItem, PRIVATE_CORPUS_END, PRIVATE_CORPUS_START, PUBLIC_CLUSTERS_MARKER,
    PUBLIC_DRILL_MARKER, PUBLIC_FRESHNESS_MARKER,
};
use last30days_core::relevance::{PreparedQuery, token_overlap_relevance, tokenize};
use last30days_core::signals::{
    DateKind, FreshnessMode, GithubItemKind, GroundingPolicy, SignalItem, annotate_stream,
    engagement_raw, engagement_score, parse_ymd_days, recency_score_from_days,
};

fn str_set(items: &[&str]) -> BTreeSet<String> {
    items.iter().map(|s| (*s).to_owned()).collect()
}

fn approx_eq(a: f64, b: f64, eps: f64) {
    assert!(
        (a - b).abs() <= eps,
        "expected {a} to be within {eps} of {b}"
    );
}

// ---------------------------------------------------------------------------
// Ported from tests/test_cjk.py
// ---------------------------------------------------------------------------

#[test]
fn cjk_has_cjk_matches_python() {
    assert!(cjk::has_cjk("国产大模型"), "Chinese text has CJK");
    assert!(cjk::has_cjk("GPT4很强"), "mixed text has CJK");
    assert!(!cjk::has_cjk("hello world"), "ASCII text has no CJK");
    assert!(!cjk::has_cjk(""), "empty string has no CJK");
}

#[test]
fn cjk_segment_ascii_chinese_mixed_and_single() {
    assert_eq!(
        cjk::segment("best react hooks"),
        vec!["best", "react", "hooks"],
        "ASCII segmentation"
    );
    let zh = cjk::segment("大模型");
    assert!(zh.contains(&"大模".to_owned()), "missing bigram 大模");
    assert!(zh.contains(&"模型".to_owned()), "missing bigram 模型");

    let mixed = cjk::segment("GPT4很强 react");
    assert!(mixed.contains(&"gpt4".to_owned()), "missing gpt4");
    assert!(mixed.contains(&"react".to_owned()), "missing react");
    assert!(mixed.contains(&"很强".to_owned()), "missing 很强");

    assert_eq!(cjk::segment("中"), vec!["中"], "single CJK char");
}

#[test]
fn cjk_chinese_relevance_and_phrase_bonus() {
    let q = PreparedQuery::new("国产大模型 测评");
    let score = token_overlap_relevance(&q, "这是国产大模型的最新测评", &[]);
    assert!(score > 0.5, "expected score > 0.5, got {score}");

    let unrelated = token_overlap_relevance(&q, "今天天气很好适合出门散步", &[]);
    approx_eq(unrelated, 0.0, 1e-9);

    let contiguous = token_overlap_relevance(&q, "国产大模型测评合集", &[]);
    let scattered = token_overlap_relevance(&q, "测评了很多东西也聊到国产大模型", &[]);
    assert!(
        contiguous > scattered,
        "contiguous {contiguous} should beat scattered {scattered}"
    );

    let en_q = PreparedQuery::new("react hooks");
    approx_eq(
        token_overlap_relevance(&en_q, "react myreacthooks bundle", &[]),
        0.58,
        1e-9,
    );
    approx_eq(
        token_overlap_relevance(&en_q, "react unrelated bundle", &[]),
        0.58,
        1e-9,
    );
}

#[test]
fn cjk_chinese_dedupe() {
    let near = hybrid_similarity("国产大模型最新测评对比", "国产大模型测评对比最新");
    assert!(near > 0.5, "reordered Chinese should be near-dup: {near}");
    let distinct = hybrid_similarity("国产大模型测评", "今天天气很好出门散步");
    assert!(
        distinct < 0.3,
        "distinct Chinese should have low sim: {distinct}"
    );
}

// ---------------------------------------------------------------------------
// Ported from tests/test_dedupe_v3.py
// ---------------------------------------------------------------------------

#[test]
fn dedupe_normalize_text() {
    assert_eq!(normalize_text("Hello World"), "hello world", "lowercases");
    assert_eq!(
        normalize_text("it's a test!"),
        "it s a test",
        "strips punctuation"
    );
    assert_eq!(normalize_text("a   b\t\nc"), "a b c", "collapses ws");
    assert_eq!(normalize_text(""), "", "empty");
}

#[test]
fn dedupe_normalize_text_matches_python_word_class() {
    // Python's `\w` excludes combining marks and circled letters that
    // Unicode `Alphabetic` includes; letters and numbers outside ASCII stay.
    assert_eq!(
        normalize_text("\u{92d}\u{93e}\u{930}\u{924}"),
        "\u{92d} \u{930}\u{924}",
        "Devanagari vowel sign is a separator, as in Python"
    );
    assert_eq!(
        normalize_text("\u{24b6}b \u{2460}"),
        "b \u{2460}",
        "circled letter dropped, circled digit kept"
    );
    assert_eq!(
        normalize_text("\u{2177} caf\u{e9}_x"),
        "\u{2177} caf\u{e9}_x",
        "letter numbers, accented letters and underscore kept"
    );

    // Python's dedupe_items (similarity 0.76) collapses these two headlines.
    let entries = vec![
        DedupeEntry {
            mode: DedupeMode::Fuzzy,
            text: "\u{92d}\u{93e}\u{930}\u{924} \u{928}\u{947} \u{911}\u{938}\u{94d}\u{91f}\u{94d}\u{930}\u{947}\u{932}\u{93f}\u{92f}\u{93e} \u{915}\u{94b} \u{939}\u{930}\u{93e}\u{92f}\u{93e}".to_owned(),
        },
        DedupeEntry {
            mode: DedupeMode::Fuzzy,
            text: "\u{92d}\u{93e}\u{930}\u{924} \u{928} \u{906}\u{938}\u{94d}\u{91f}\u{94d}\u{930}\u{947}\u{932}\u{93f}\u{92f}\u{93e} \u{915} \u{939}\u{930}\u{93e}\u{92f}\u{93e}".to_owned(),
        },
    ];
    assert_eq!(
        dedupe_kept_indices(&entries, 0.7).unwrap(),
        vec![0],
        "near-duplicate Hindi headline dropped, as in Python"
    );
}

#[test]
fn dedupe_ngrams() {
    assert_eq!(
        ngrams("abcde", 3).unwrap(),
        str_set(&["abc", "bcd", "cde"]),
        "simple trigrams"
    );
    assert_eq!(ngrams("ab", 3).unwrap(), str_set(&["ab"]), "short text");
    assert!(ngrams("", 3).unwrap().is_empty(), "empty text");
    assert_eq!(
        ngrams("A!B", 3).unwrap(),
        str_set(&["a b"]),
        "normalizes before ngrams"
    );
    assert!(ngrams("abc", 0).is_err(), "zero n-gram rejected");
}

#[test]
fn dedupe_jaccard_and_token_jaccard() {
    approx_eq(
        jaccard_similarity(&str_set(&["a", "b"]), &str_set(&["a", "b"])),
        1.0,
        1e-9,
    );
    approx_eq(
        jaccard_similarity(&str_set(&["a"]), &str_set(&["b"])),
        0.0,
        1e-9,
    );
    approx_eq(
        jaccard_similarity(&str_set(&["a", "b", "c"]), &str_set(&["b", "c", "d"])),
        0.5,
        1e-9,
    );
    approx_eq(
        jaccard_similarity(&BTreeSet::new(), &str_set(&["a"])),
        0.0,
        1e-9,
    );
    approx_eq(token_jaccard("hello world", "hello world"), 1.0, 1e-9);
    approx_eq(token_jaccard("alpha beta", "gamma delta"), 0.0, 1e-9);
    approx_eq(token_jaccard("the big cat", "a big dog"), 1.0 / 3.0, 1e-9);
    approx_eq(
        token_jaccard("x shared alpha", "x shared beta"),
        1.0 / 3.0,
        1e-9,
    );
    approx_eq(token_jaccard("x alpha", "x beta"), 0.0, 1e-9);
}

#[test]
fn dedupe_kept_indices_behavior() {
    let entries = vec![
        DedupeEntry {
            mode: DedupeMode::Fuzzy,
            text: "OpenClaw vs NanoClaw comparison review".to_owned(),
        },
        DedupeEntry {
            mode: DedupeMode::Fuzzy,
            text: "OpenClaw vs NanoClaw comparison review thread".to_owned(),
        },
        DedupeEntry {
            mode: DedupeMode::UrlOnly,
            text: "OpenClaw vs NanoClaw comparison review".to_owned(),
        },
        DedupeEntry {
            mode: DedupeMode::Fuzzy,
            text: String::new(),
        },
    ];
    let kept = dedupe_kept_indices(&entries, 0.7).unwrap();
    assert_eq!(
        kept,
        vec![0, 2, 3],
        "fuzzy dup dropped, url_only & empty kept"
    );

    let analysis = vec![
        DedupeEntry {
            mode: DedupeMode::Fuzzy,
            text: "OpenClaw security analysis".to_owned(),
        },
        DedupeEntry {
            mode: DedupeMode::Fuzzy,
            text: "OpenClaw security review".to_owned(),
        },
    ];
    assert_eq!(
        dedupe_kept_indices(&analysis, 1.0).unwrap(),
        vec![0, 1],
        "threshold 1.0 keeps non-exact"
    );
    assert_eq!(
        dedupe_kept_indices(&analysis, 0.3).unwrap(),
        vec![0],
        "threshold 0.3 collapses similar"
    );
    assert!(
        dedupe_kept_indices(&analysis, 1.5).is_err(),
        "out-of-range threshold rejected"
    );
    // Verify hybrid_similarity matches max(ngram, token).
    let a = "OpenClaw security issues discussion";
    let b = "OpenClaw security issues thread";
    let expected =
        jaccard_similarity(&ngrams(a, 3).unwrap(), &ngrams(b, 3).unwrap()).max(token_jaccard(a, b));
    approx_eq(dedupe::hybrid_similarity(a, b), expected, 1e-9);
}

// ---------------------------------------------------------------------------
// Ported from tests/test_relevance.py
// ---------------------------------------------------------------------------

#[test]
fn relevance_tokenize_and_synonyms() {
    let tokens = tokenize("how to use the AI tools");
    assert!(!tokens.contains("how"), "stopword removed");
    assert!(!tokens.contains("the"), "stopword removed");
    assert!(tokens.contains("ai"), "ai kept");
    assert!(tokens.contains("artificial"), "ai synonym expanded");
    assert!(tokens.contains("intelligence"), "ai synonym expanded");
    assert!(
        tokenize("js framework").contains("javascript"),
        "js synonym"
    );
    assert!(
        tokenize("svelte app").contains("sveltejs"),
        "svelte synonym"
    );
    assert!(tokenize("vue components").contains("vuejs"), "vue synonym");
    assert!(
        !tokenize("a b c python").contains("a"),
        "single char dropped"
    );
}

#[test]
fn relevance_scoring_and_hashtags() {
    let q_claude = PreparedQuery::new("claude code");
    assert!(
        token_overlap_relevance(&q_claude, "Claude Code tricks and tips", &[]) > 0.7,
        "exact match high"
    );
    let q_empty = PreparedQuery::new("");
    approx_eq(
        token_overlap_relevance(&q_empty, "Some video", &[]),
        0.5,
        1e-9,
    );
    let q_stop = PreparedQuery::new("the a is");
    approx_eq(
        token_overlap_relevance(&q_stop, "some content", &[]),
        0.5,
        1e-9,
    );

    let q_py = PreparedQuery::new("python tutorial");
    approx_eq(
        token_overlap_relevance(&q_py, "Python Tutorial for Beginners", &[]),
        1.0,
        1e-9,
    );

    let q_odds = PreparedQuery::new("anthropic odds");
    let generic = token_overlap_relevance(&q_odds, "Republican house odds update", &[]);
    let informative = token_overlap_relevance(&q_odds, "Anthropic valuation market", &[]);
    assert!(generic < 0.1, "generic-only capped below floor: {generic}");
    assert!(
        informative > generic,
        "informative {informative} > generic {generic}"
    );

    let tags = vec!["claudecode".to_owned(), "ai".to_owned()];
    let no_hash = token_overlap_relevance(&q_claude, "random video about stuff", &[]);
    let with_hash = token_overlap_relevance(&q_claude, "random video about stuff", &tags);
    assert!(
        with_hash > no_hash,
        "hashtags boost relevance: {with_hash} > {no_hash}"
    );
}

#[test]
fn relevance_hashtag_edges_and_adjacent_query_words() {
    for (query, tag, expected) in [
        ("claude", "claudecode", 1.0),
        ("code", "claudecode", 1.0),
        ("ai", "mountains", 0.0),
        ("claude code", "best_claude_code", 0.93),
        ("OpenAI", "best_OpenAI_tools", 1.0),
        ("ChatGPT", "new_ChatGPT_tips", 1.0),
        ("OpenAI", "bestOpenAITools", 1.0),
        ("ChatGPT", "newChatGPTTips", 1.0),
        ("GitHubCopilot", "dailyGitHubCopilotNews", 1.0),
        ("OpenAI", "bestReopenAITools", 0.0),
        ("OpenAI", "bestOpenAirtime", 0.0),
        ("OpenAI", "İstanbulOpenAITools", 1.0),
        ("ai", "best_OpenAI_tools", 0.47),
        ("ai", "open_ai_tools", 0.47),
        ("ai", "open_mountains_tools", 0.0),
        ("claude", "bestClaudeCode", 1.0),
        ("ai", "openAITools", 0.47),
        ("code claude", "bestClaudeCodeTips", 0.93),
        ("claude code", "bestclaudecode", 0.93),
        ("latest claude code", "bestclaudecodetips", 0.70),
        ("code claude", "bestclaudecodetips", 0.0),
        ("ai tools", "mountains", 0.0),
    ] {
        let query = PreparedQuery::new(query);
        approx_eq(
            token_overlap_relevance(&query, &format!("#{tag}"), &[tag.to_owned()]),
            expected,
            1e-9,
        );
    }
}

// ---------------------------------------------------------------------------
// Ported from tests/test_signals_v3.py
// ---------------------------------------------------------------------------

fn make_signal_item(source: &str, title: &str, body: &str) -> SignalItem {
    SignalItem {
        source: source.to_owned(),
        title: title.to_owned(),
        body: body.to_owned(),
        snippet: String::new(),
        published_at: Some("2026-03-15".to_owned()),
        date_kind: DateKind::Event,
        hashtags: Vec::new(),
        labels: Vec::new(),
        grounding: GroundingPolicy::Standard,
        github_kind: GithubItemKind::Standard,
        engagement: BTreeMap::new(),
        has_stars_key: false,
        is_repo_snapshot: None,
        top_comment_score: None,
    }
}

#[test]
fn trendshift_rank_is_not_engagement() {
    let mut item = make_signal_item("trendshift", "example/rocket", "Rocket");
    item.engagement.insert("rank".to_owned(), 50.0);
    assert_eq!(engagement_raw(&item), None);
    assert_eq!(engagement_score(&item), None);
}

#[test]
fn signals_engagement_formulas() {
    let mut reddit = make_signal_item("reddit", "Title", "Body");
    reddit.engagement.insert("score".to_owned(), 99.0);
    reddit.engagement.insert("num_comments".to_owned(), 20.0);
    reddit.engagement.insert("upvote_ratio".to_owned(), 0.8);
    reddit.top_comment_score = Some(10.0);
    let expected = 0.50 * 99.0_f64.ln_1p()
        + 0.35 * 20.0_f64.ln_1p()
        + 0.05 * (0.8 * 10.0)
        + 0.10 * 10.0_f64.ln_1p();
    approx_eq(engagement_raw(&reddit).unwrap(), expected, 1e-9);

    let mut yt = make_signal_item("youtube", "Title", "Body");
    yt.engagement.insert("views".to_owned(), 10_000.0);
    yt.engagement.insert("likes".to_owned(), 500.0);
    yt.engagement.insert("comments".to_owned(), 30.0);
    yt.top_comment_score = Some(500.0);
    let expected_yt = 0.45 * 10_000.0_f64.ln_1p()
        + 0.32 * 500.0_f64.ln_1p()
        + 0.13 * 30.0_f64.ln_1p()
        + 0.10 * 500.0_f64.ln_1p();
    approx_eq(engagement_raw(&yt).unwrap(), expected_yt, 1e-6);

    let mut hn = make_signal_item("hackernews", "Show HN", "Desc");
    hn.engagement.insert("points".to_owned(), 150.0);
    hn.engagement.insert("comments".to_owned(), 45.0);
    let expected_hn = 0.55 * 150.0_f64.ln_1p() + 0.45 * 45.0_f64.ln_1p();
    approx_eq(engagement_raw(&hn).unwrap(), expected_hn, 1e-9);

    let mut pm = make_signal_item("polymarket", "Title", "Body");
    pm.engagement.insert("volume".to_owned(), 1000.0);
    pm.engagement.insert("liquidity".to_owned(), 250.0);
    let expected_pm = 0.60 * 1000.0_f64.ln_1p() + 0.40 * 250.0_f64.ln_1p();
    approx_eq(engagement_raw(&pm).unwrap(), expected_pm, 1e-9);

    // GitHub repo snapshot returns None for engagement_score
    let mut gh_repo = make_signal_item("github", "Repo", "Desc");
    gh_repo.engagement.insert("stars".to_owned(), 5000.0);
    gh_repo.has_stars_key = true;
    assert_eq!(
        engagement_score(&gh_repo),
        None,
        "repo snapshot has no engagement score"
    );
}

#[test]
fn signals_parse_ymd_days_rejects_noncanonical_dates() {
    for raw in [
        "2026-+1-01",
        "+026-01-01",
        "2026-01-+1",
        "0000-01-01",
        "2026-00-01",
        "2026-01-00",
        "2023-02-29",
    ] {
        assert!(parse_ymd_days(raw).is_err(), "accepted {raw}");
    }
    assert!(parse_ymd_days("2024-02-29").is_ok(), "leap day rejected");

    let reference = parse_ymd_days("2026-01-10").expect("reference date");
    assert_eq!(
        recency_score_from_days(Some("2026-+1-03"), 30, reference),
        0,
        "signed month should not score as fresh"
    );
}

#[test]
fn signals_same_day_lookback_scores_the_end_date() {
    let reference = parse_ymd_days("2026-01-10").expect("reference date");
    assert_eq!(
        recency_score_from_days(Some("2026-01-10"), 0, reference),
        100
    );
    assert_eq!(recency_score_from_days(Some("2026-01-09"), 0, reference), 0);
}

#[test]
fn signals_recency_floors_the_exact_percentage() {
    let reference = parse_ymd_days("2026-11-30").expect("reference date");
    assert_eq!(
        recency_score_from_days(Some("2026-11-03"), 30, reference),
        10,
        "a whole percentage should not be rounded down by floating-point error"
    );
    assert_eq!(
        recency_score_from_days(Some("2026-11-04"), 30, reference),
        13,
        "a fractional percentage should still be rounded down"
    );
}

#[test]
fn signals_annotate_stream_orders_relevant_above_noise() {
    let mut relevant = make_signal_item(
        "reddit",
        "Deploy to Fly.io with MCP in 60 seconds",
        "Deploy to Fly.io guide with concrete steps.",
    );
    relevant.engagement.insert("score".to_owned(), 2.0);
    relevant.engagement.insert("upvote_ratio".to_owned(), 0.8);

    let mut noisy = make_signal_item(
        "reddit",
        "BATTLEFIELD 6 GAME UPDATE 1.2.2.0",
        "Patch notes and gameplay discussion.",
    );
    noisy.engagement.insert("score".to_owned(), 5000.0);
    noisy.engagement.insert("num_comments".to_owned(), 1200.0);
    noisy.engagement.insert("upvote_ratio".to_owned(), 0.95);
    noisy.top_comment_score = Some(400.0);

    let ranked = annotate_stream(
        &[noisy, relevant],
        "How do I deploy on Fly.io?",
        FreshnessMode::EvergreenOk,
        "2026-03-16",
        30,
    )
    .unwrap();
    assert_eq!(ranked[0].index, 1, "relevant item must rank first");
}

#[test]
fn signals_podcasts_matches_python_parity() {
    let mut pod_on_topic = make_signal_item(
        "podcasts",
        "Deep Dive on Fly.io Deployments",
        "Deploying apps to Fly.io with zero downtime.",
    );
    pod_on_topic.engagement.insert("views".to_owned(), 25_000.0);
    pod_on_topic.engagement.insert("likes".to_owned(), 900.0);
    pod_on_topic.engagement.insert("comments".to_owned(), 80.0);

    let mut pod_off_topic_viral = make_signal_item(
        "podcasts",
        "Cooking Pasta From Scratch",
        "Unrelated culinary episode with huge viewership.",
    );
    pod_off_topic_viral
        .engagement
        .insert("views".to_owned(), 500_000.0);
    pod_off_topic_viral
        .engagement
        .insert("likes".to_owned(), 20_000.0);

    let ranked = annotate_stream(
        &[pod_off_topic_viral, pod_on_topic],
        "Fly.io deployments",
        FreshnessMode::EvergreenOk,
        "2026-12-06",
        30,
    )
    .unwrap();
    assert_eq!(
        ranked[0].index, 1,
        "on-topic podcast must outrank off-topic viral podcast"
    );
    approx_eq(ranked[0].source_quality, 0.88, 1e-9);
    assert!(
        ranked[0].engagement_score.unwrap_or(0) > 0,
        "podcast engagement must be computed from views/likes/comments"
    );
}

// ---------------------------------------------------------------------------
// Ported from tests/test_cluster_v3.py & test_entity_extract.py
// ---------------------------------------------------------------------------

fn make_cand(id: &str, source: &str, title: &str, snippet: &str, score: f64) -> ClusterCandidate {
    ClusterCandidate {
        candidate_id: id.to_owned(),
        title: title.to_owned(),
        snippet: snippet.to_owned(),
        sources: vec![source.to_owned()],
        final_score: score,
        window_state: WindowState::InWindow,
    }
}

#[test]
fn entity_anchor_and_overlap() {
    assert!(has_anchor_signal("Rust"), "leading capital");
    assert!(has_anchor_signal("GPT4"), "all caps + digit");
    assert!(has_anchor_signal("v2"), "digit");
    assert!(!has_anchor_signal("plain"), "lowercase no digit");
    let a = extract_text_entities("Kanye West Wireless Festival 2026");
    let b = extract_text_entities("BREAKING: Kanye West UK comeback Wireless Festival");
    assert!(entity_overlap(&a, &b) >= 0.45, "shared event entities");
}

#[test]
fn cluster_cross_source_merge_and_polymarket_isolation() {
    let plan = ClusterPlan {
        intent: "breaking_news".to_owned(),
        cluster_mode: "story".to_owned(),
        raw_topic: "test".to_owned(),
    };

    let cands = vec![
        make_cand(
            "c1",
            "reddit",
            "Kanye West to headline all three nights of Wireless Festival 2026",
            "Big announcement for Wireless.",
            80.0,
        ),
        make_cand(
            "c2",
            "x",
            "BREAKING: Kanye West is making his massive UK comeback at Wireless Festival this July",
            "Ye returns to UK.",
            75.0,
        ),
        make_cand(
            "c3",
            "youtube",
            "Kanye West BULLY Album Review - Knox Hill Reacts",
            "Full album reaction and breakdown.",
            70.0,
        ),
    ];
    let clusters = cluster_candidates(&cands, &plan);
    assert_eq!(clusters.len(), 2, "c1 and c2 merge, c3 stays separate");
    let wireless = clusters
        .iter()
        .find(|cl| cl.candidate_ids.len() == 2)
        .expect("merged wireless cluster");
    assert_eq!(
        wireless.sources,
        vec!["reddit", "x"],
        "sorted merged sources"
    );
    assert_ne!(
        wireless.uncertainty.as_deref(),
        Some("single-source"),
        "multi-source cluster is not single-source"
    );

    // Polymarket isolation
    let poly_cands = vec![
        make_cand(
            "p1",
            "reddit",
            "Sam Altman personal rivalry with Elon Musk escalates",
            "The feud between Sam Altman and Elon Musk continues.",
            80.0,
        ),
        make_cand(
            "p2",
            "polymarket",
            "Sam Altman equity stake in OpenAI valued at $500M",
            "Will Sam Altman receive equity in OpenAI restructuring?",
            75.0,
        ),
    ];
    let poly_clusters = cluster_candidates(&poly_cands, &plan);
    assert_eq!(
        poly_clusters.len(),
        2,
        "Polymarket cluster must not merge with news cluster"
    );
}

#[test]
fn cluster_stale_candidate_demoted_below_fresh() {
    let plan = ClusterPlan {
        intent: "breaking_news".to_owned(),
        cluster_mode: "story".to_owned(),
        raw_topic: "test".to_owned(),
    };
    let mut stale = make_cand(
        "stale",
        "reddit",
        "Model launch reactions discussion",
        "Model launch reactions discussion",
        95.0,
    );
    stale.window_state = WindowState::OutOfWindow;
    let fresh = make_cand(
        "fresh",
        "x",
        "Model launch reactions update",
        "Model launch reactions update",
        50.0,
    );
    let clusters = cluster_candidates(&[stale, fresh], &plan);
    assert_eq!(clusters.len(), 1, "similar items cluster together");
    assert_eq!(
        clusters[0].representative_ids[0], "fresh",
        "fresh leads cluster"
    );
    assert_eq!(
        clusters[0].title, "Model launch reactions update",
        "fresh supplies title"
    );
}

// ---------------------------------------------------------------------------
// Ported from tests/test_library_feed.py & test_library_search.py
// ---------------------------------------------------------------------------

#[test]
fn markdown_redacts_private_blocks_and_drills_respecting_fences() {
    let md = format!(
        "# last30days v4.6.0: Test Topic\n\n\
         {PRIVATE_CORPUS_START}\n## From your files\nSecret note.\n{PRIVATE_CORPUS_END}\n\n\
         ## Public Section\n\n\
         ```markdown\n## From your files\nCode fence example stays intact.\n```\n\n\
         {PUBLIC_DRILL_MARKER}\n## Drill Follow-up\n\nPublic drill stays.\n\n\
         ## Drill Follow-up\n\nLegacy unmarked drill gets stripped.\n\n\
         ### Deeper\n\n- 3 new items after dedupe\n- Re-researched sources: Reddit\n\n\
         {PUBLIC_FRESHNESS_MARKER}\n## Freshness Verification\n\n\
         | Verdict | Claim | Evidence | Checked |\n\
         | --- | --- | --- | --- |\n\
         | **supported** | Public claim | https://example.com | 2026-11-20 |\n\
         | **contradicted** | Private claim | [notes](corpus://secret.md) | 2026-11-20 |\n\n\
         {PUBLIC_CLUSTERS_MARKER}\n## Ranked Evidence Clusters\n\n\
         ### 1. Public headline (score 80, 1 item, sources: Reddit)\n"
    );

    let cleaned = markdown::public_markdown(&md);
    assert!(!cleaned.contains("Secret note."), "private block stripped");
    assert!(
        cleaned.contains("Code fence example stays intact."),
        "fenced heading preserved"
    );
    assert!(
        cleaned.contains("Public drill stays."),
        "marked public drill preserved"
    );
    assert!(
        !cleaned.contains("Legacy unmarked drill gets stripped."),
        "unmarked drill stripped"
    );
    assert!(
        cleaned.contains("Public claim"),
        "public freshness row preserved"
    );
    assert!(
        !cleaned.contains("corpus://secret.md"),
        "private freshness row stripped"
    );
}

#[test]
fn markdown_unbounded_private_brief_excluded() {
    let brief = "🌐 last30days · Secret Topic · Nov 20, 2026 · v4.6.0\n\n\
                 Based on Your files, here is the private summary.\n";
    assert!(
        markdown::is_unbounded_private_brief(brief, Some("finished-brief")),
        "unbounded private finished brief detected"
    );
    assert_eq!(
        markdown::public_markdown(brief),
        "",
        "unbounded private brief redacts to empty"
    );
}

#[test]
fn markdown_batch_and_meta_parse() {
    let doc = "# last30days v4.6.0: OpenClaw\n\n\
               - Date range: 2026-06-10 to 2026-07-01\n\n\
               ## Ranked Evidence Clusters\n\n\
               ### 1. MCP servers need permission boundaries (score 42, 2 items, sources: Reddit)\n\
               1. [reddit] A useful thread\n\
                  - URL: https://example.com/openclaw\n\
                  - Evidence: MCP servers should isolate tools and credentials.\n";
    let meta = markdown::parse_markdown_meta(
        doc,
        "/tmp/openclaw-raw.md",
        "openclaw-raw",
        "markdown",
        "2026-07-01",
    )
    .unwrap();
    assert_eq!(meta.topic, "OpenClaw", "topic");
    assert_eq!(meta.slug, "openclaw", "slug");
    assert_eq!(meta.published_date, "2026-07-01", "date");
    assert_eq!(
        meta.headline, "MCP servers need permission boundaries",
        "headline"
    );
    assert_eq!(
        meta.summary, "MCP servers should isolate tools and credentials.",
        "summary"
    );
    assert!(!meta.unbounded_private, "public report");
    assert_eq!(meta.indexable_fingerprint.len(), 64, "sha256 hex length");

    let batch = markdown::sanitize_markdown_batch(&[MarkdownBatchItem {
        content: doc.to_owned(),
        source_format: Some("markdown".to_owned()),
    }]);
    assert_eq!(batch.len(), 1, "batch length");
    assert_eq!(
        batch[0].indexable_fingerprint, meta.indexable_fingerprint,
        "fingerprint matches"
    );
}

#[test]
fn markdown_nested_inline_emphasis_matches_python_clean_inline() {
    let cases = [
        ("# **__Rust__**\n", "_Rust_", "rust"),
        ("# __**Rust**__\n", "*Rust*", "rust"),
        (
            "# **bold** and __bold2__\n",
            "bold and bold2",
            "bold-and-bold2",
        ),
        ("# snake_case_name\n", "snake_case_name", "snake-case-name"),
        (
            "# **__nested__** and *italic* and `code`\n",
            "_nested_ and italic and code",
            "nested-and-italic-and-code",
        ),
    ];
    for (doc, expected_topic, expected_slug) in cases {
        let meta = markdown::parse_markdown_meta(
            doc,
            "/tmp/sample.md",
            "sample",
            "markdown",
            "2026-11-26",
        )
        .unwrap();
        assert_eq!(meta.topic, expected_topic, "topic mismatch for {doc:?}");
        assert_eq!(meta.slug, expected_slug, "slug mismatch for {doc:?}");
    }
}

#[test]
fn markdown_unicode_line_breaks_redact_private_sections() {
    let breaks = [
        "\u{2028}", "\u{2029}", "\u{0085}", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e",
    ];
    for brk in breaks {
        let doc = format!("Intro{brk}## From your files\nSecret note\n## Public\nVisible\n");
        let redacted = markdown::public_markdown(&doc);
        assert!(
            !redacted.contains("Secret note"),
            "private section leaked after break {brk:?}: {redacted:?}"
        );
        assert!(
            redacted.contains("## Public\nVisible\n"),
            "public section lost after break {brk:?}: {redacted:?}"
        );
        assert_eq!(redacted, format!("Intro{brk}## Public\nVisible\n"));
    }
}

#[test]
fn markdown_nbsp_from_your_files_label_in_legacy_cluster_is_redacted() {
    let doc = "## Ranked Evidence Clusters\n### 1. Notes\n\u{00a0}**From your files**\nSecret\n";
    let redacted = markdown::public_markdown(doc);
    assert!(
        !redacted.contains("Secret"),
        "private note leaked when preceded by NBSP: {redacted:?}"
    );
    assert!(
        !redacted.contains("From your files"),
        "private label leaked when preceded by NBSP: {redacted:?}"
    );
}

#[test]
fn markdown_unicode_case_variants_from_your_files_are_redacted() {
    for heading in [
        "## From your f\u{0131}les",
        "## From your file\u{017f}",
        "### From your f\u{0131}les",
        "**From your f\u{0131}les**",
    ] {
        let doc = format!("{heading}\nSecret\n## Public\nVisible\n");
        let redacted = markdown::public_markdown(&doc);
        assert!(
            !redacted.contains("Secret"),
            "private note leaked for {heading:?}: {redacted:?}"
        );
        assert_eq!(redacted, "## Public\nVisible\n", "mismatch for {heading:?}");
    }
}

// ---------------------------------------------------------------------------
// Ported from tests/test_library_badge_and_dates.py
// ---------------------------------------------------------------------------

fn finished_brief_meta(doc: &str) -> markdown::MarkdownFileMeta {
    markdown::parse_markdown_meta(
        doc,
        "/tmp/brief.md",
        "brief",
        "finished-brief",
        "2026-06-01",
    )
    .expect("finished brief has a topic")
}

#[test]
fn markdown_badge_topic_keeps_separators_inside_the_topic() {
    let cases = [
        (
            "🌐 last30days · US · China trade · Oct 22 to Nov 21, 2026 · v4.5.0",
            "US · China trade",
            "us-china-trade",
        ),
        (
            "🌐 last30days · AI · agents · 2026 outlook · Oct 22 to Nov 21, 2026 · v4.5.0",
            "AI · agents · 2026 outlook",
            "ai-agents-2026-outlook",
        ),
        (
            "🌐 last30days · US · China trade · Oct 22 to Nov 21, 2026 · v4.5.0 · cached",
            "US · China trade",
            "us-china-trade",
        ),
        (
            "🌐 last30days · Anthropic · Oct 22 to Nov 21, 2026 · v4.5.0",
            "Anthropic",
            "anthropic",
        ),
        (
            "🌐 last30days · C# · Oct 22 to Nov 21, 2026 · v4.5.0",
            "C#",
            "c",
        ),
        (
            "🌐 last30days · Codex vs Cursor · Oct 22 to Nov 21, 2026 · v4.5.0",
            "Codex vs Cursor",
            "codex-vs-cursor",
        ),
    ];
    for (badge, topic, slug) in cases {
        let meta = finished_brief_meta(&format!("{badge}\n\nIntro paragraph.\n"));
        assert_eq!(meta.topic, topic, "topic for {badge:?}");
        assert_eq!(meta.slug, slug, "slug for {badge:?}");
        assert_eq!(meta.published_date, "2026-11-21", "date for {badge:?}");
    }
}

#[test]
fn markdown_badge_with_unknown_version_keeps_topic_and_date() {
    for badge in [
        "🌐 last30days · Anthropic · Oct 22 to Nov 21, 2026 · v?",
        "🌐 last30days · US · China trade · Oct 22 to Nov 21, 2026 · v?",
    ] {
        let meta = finished_brief_meta(&format!("{badge}\n\nIntro paragraph.\n"));
        assert!(
            !meta.topic.contains("v?") && !meta.topic.contains("Nov 21"),
            "version or window leaked into topic for {badge:?}: {:?}",
            meta.topic
        );
        assert_eq!(meta.published_date, "2026-11-21", "date for {badge:?}");
    }
    let meta = finished_brief_meta(
        "🌐 last30days · US · China trade · Oct 22 to Nov 21, 2026 · v?\n\nIntro.\n",
    );
    assert_eq!(meta.topic, "US · China trade");
}

#[test]
fn markdown_badge_without_topic_or_window_matches_python() {
    let synced =
        finished_brief_meta("🌐 last30days v3.32.0 · synced 2026-11-09\n\n# Rust\n\nBody.\n");
    assert_eq!(
        synced.topic, "Rust",
        "synced badge has no topic; heading wins"
    );
    assert_eq!(synced.published_date, "2026-11-09");

    let no_window = finished_brief_meta("🌐 last30days · Anthropic\n\nBody.\n");
    assert_eq!(no_window.topic, "Anthropic");
    assert_eq!(
        no_window.published_date, "2026-06-01",
        "falls back to the given date"
    );

    let impossible_window = finished_brief_meta(
        "🌐 last30days · US · China trade · Feb 1 to Feb 30, 2026 · v4.5.0\n\nBody.\n",
    );
    assert_eq!(
        impossible_window.topic, "US · China trade",
        "a window with an off-calendar date is still the window"
    );
    assert_eq!(impossible_window.published_date, "2026-06-01");
}

#[test]
fn markdown_invalid_iso_dates_fall_back_to_the_next_source() {
    let doc = "# last30days v4.8.1: AI agents\n\n- Date range: 2026-01-01 to 2026-02-30\n";
    let filename = markdown::parse_markdown_meta(
        doc,
        "/tmp/ai-agents-2026-03-04.md",
        "ai-agents-2026-03-04",
        "markdown",
        "2026-07-10",
    )
    .unwrap();
    assert_eq!(filename.published_date, "2026-03-04", "filename date used");

    let mtime = markdown::parse_markdown_meta(
        doc,
        "/tmp/ai-agents-2026-02-30.md",
        "ai-agents-2026-02-30",
        "markdown",
        "2026-07-10",
    )
    .unwrap();
    assert_eq!(mtime.published_date, "2026-07-10", "mtime fallback used");
}

/// Python's `\s` (and so `library._markdown_summary`) accepts these around
/// the Evidence bullet and the "What I learned" heading.
const PYTHON_ONLY_AND_UNICODE_SPACES: [&str; 9] = [
    "\u{00a0}", "\u{2003}", "\u{3000}", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x1f",
];

#[test]
fn markdown_evidence_bullet_accepts_python_whitespace() {
    for space in PYTHON_ONLY_AND_UNICODE_SPACES {
        for doc in [
            format!("# Topic\n\n{space}- Evidence: Anchored by unicode whitespace.\n"),
            format!("# Topic\n\n-{space}Evidence:{space}Anchored by unicode whitespace.{space}\n"),
        ] {
            let meta = markdown::parse_markdown_meta(
                &doc,
                "/tmp/sample.md",
                "sample",
                "markdown",
                "2026-11-26",
            )
            .unwrap();
            assert_eq!(
                meta.summary, "Anchored by unicode whitespace.",
                "evidence summary for {space:?}"
            );
        }
    }
}

#[test]
fn markdown_learned_heading_accepts_python_whitespace() {
    for space in PYTHON_ONLY_AND_UNICODE_SPACES {
        for heading in [
            format!("## What I learned{space}"),
            format!("##{space}What I learned"),
            format!("**What I learned:**{space}"),
        ] {
            // The introductory paragraph is what `brief_prose_summary` would
            // return if the heading were missed, so a regression cannot hide
            // behind the prose fallback.
            let doc =
                format!("# Topic\n\nIntroductory paragraph.\n\n{heading}\n\nLearned paragraph.\n");
            let meta = markdown::parse_markdown_meta(
                &doc,
                "/tmp/sample.md",
                "sample",
                "markdown",
                "2026-11-26",
            )
            .unwrap();
            assert_eq!(
                meta.summary, "Learned paragraph.",
                "learned summary for {heading:?}"
            );
        }
    }
}

#[test]
fn github_repo_snapshot_explicit_override_matches_python() {
    use last30days_core::signals::is_repo_snapshot;

    let mut repo_no_stars = make_signal_item("github", "acme/widget", "Great repo");
    repo_no_stars
        .engagement
        .insert("reactions".to_owned(), 50.0);
    repo_no_stars.engagement.insert("comments".to_owned(), 10.0);
    repo_no_stars.is_repo_snapshot = Some(true);
    assert!(is_repo_snapshot(&repo_no_stars));
    assert_eq!(engagement_score(&repo_no_stars), None);

    let mut issue_with_stars = make_signal_item("github", "Fix bug", "Issue body");
    issue_with_stars
        .engagement
        .insert("reactions".to_owned(), 50.0);
    issue_with_stars
        .engagement
        .insert("comments".to_owned(), 10.0);
    issue_with_stars
        .engagement
        .insert("stars".to_owned(), 999.0);
    issue_with_stars.has_stars_key = true;
    issue_with_stars.is_repo_snapshot = Some(false);
    assert!(!is_repo_snapshot(&issue_with_stars));
    assert_eq!(engagement_score(&issue_with_stars), Some(36));

    // Legacy fallback when is_repo_snapshot is omitted (None) still behaves as before.
    let mut legacy_repo = make_signal_item("github", "acme/legacy", "Repo");
    legacy_repo.has_stars_key = true;
    assert!(is_repo_snapshot(&legacy_repo));

    let mut legacy_pr = make_signal_item("github", "PR", "Body");
    legacy_pr.has_stars_key = true;
    legacy_pr.github_kind = GithubItemKind::PullRequest;
    assert!(!is_repo_snapshot(&legacy_pr));
}
