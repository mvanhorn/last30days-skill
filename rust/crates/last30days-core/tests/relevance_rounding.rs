//! Ranking parity with Python when scaling a score creates a false tie.

use std::collections::BTreeMap;

use last30days_core::signals::{
    DateKind, FreshnessMode, GithubItemKind, GroundingPolicy, SignalItem, annotate_stream,
};

fn web_item(title: &str, date: &str) -> SignalItem {
    SignalItem {
        source: "web".into(),
        title: title.into(),
        body: String::new(),
        snippet: String::new(),
        published_at: Some(date.into()),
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
fn five_matches_in_eight_tokens_outrank_a_fresher_result() {
    let title = "solar battery storage panel costs home energy system";
    let items = [
        web_item(&format!("{title} pricing"), "2026-11-18"),
        web_item(title, "2026-11-17"),
    ];
    let ranked = annotate_stream(
        &items,
        "solar panel battery storage costs",
        FreshnessMode::StrictRecent,
        "2026-11-20",
        30,
    )
    .expect("valid reference date");

    assert_eq!(ranked.len(), 2, "both web items should be ranked");
    for (item, (index, relevance, score)) in
        ranked.iter().zip([(1, 0.93, 0.8295), (0, 0.91, 0.824)])
    {
        assert_eq!(item.index, index, "expected Python result order");
        assert!(
            (item.local_relevance - relevance).abs() < f64::EPSILON,
            "unexpected relevance for item {index}: {}",
            item.local_relevance
        );
        assert!(
            (item.local_rank_score - score).abs() < f64::EPSILON,
            "unexpected rank score for item {index}: {}",
            item.local_rank_score
        );
    }
}
