//! Digit anchors follow Python's `str.isdigit()`, not `char::is_numeric`.

use last30days_core::cluster::{ClusterCandidate, ClusterPlan, WindowState, cluster_candidates};
use last30days_core::entity::{extract_text_entities, has_anchor_signal};

#[test]
fn vulgar_fractions_and_roman_numerals_are_not_digit_anchors() {
    assert!(!has_anchor_signal("½oz"), "fraction is Numeric, not Digit");
    assert!(!has_anchor_signal("cup¾"), "trailing fraction");
    assert!(
        !has_anchor_signal("chapterⅧ"),
        "Roman numeral letter number"
    );
    assert!(
        !extract_text_entities("Gold ½oz Maple sale").contains("½oz"),
        "a three-character fraction token is not an entity"
    );
}

#[test]
fn superscript_and_circled_digits_are_digit_anchors() {
    assert!(has_anchor_signal("x²"), "superscript two");
    assert!(has_anchor_signal("m³"), "superscript three");
    assert!(has_anchor_signal("h₂o"), "subscript two");
    assert!(has_anchor_signal("①st"), "circled digit one");
}

#[test]
fn non_ascii_decimal_digits_are_digit_anchors() {
    assert!(has_anchor_signal("v٣"), "Arabic-Indic three");
    assert!(has_anchor_signal("v७"), "Devanagari seven");
    assert!(has_anchor_signal("v３"), "fullwidth three");
    assert!(
        extract_text_entities("iOS v１７ ships").contains("v１７"),
        "fullwidth digit makes a short token an entity"
    );
}

#[test]
fn shared_fraction_does_not_merge_unrelated_stories() {
    let plan = ClusterPlan {
        intent: "breaking_news".to_owned(),
        cluster_mode: "story".to_owned(),
        raw_topic: "gold".to_owned(),
    };
    let candidate = |id: &str, source: &str, title: &str, score: f64| ClusterCandidate {
        candidate_id: id.to_owned(),
        title: title.to_owned(),
        snippet: String::new(),
        sources: vec![source.to_owned()],
        final_score: score,
        window_state: WindowState::InWindow,
    };
    let candidates = [
        candidate("c-0", "reddit", "Gold ½oz Maple sale", 70.0),
        candidate("c-1", "x", "Rare ½oz gold bars", 71.0),
    ];
    let clusters = cluster_candidates(&candidates, &plan);
    let ids: Vec<Vec<String>> = clusters.into_iter().map(|c| c.candidate_ids).collect();
    assert_eq!(
        ids,
        vec![vec!["c-1".to_owned()], vec!["c-0".to_owned()]],
        "gold is the only shared entity besides the fraction, so the stories stay apart"
    );
}
