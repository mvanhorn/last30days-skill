//! Query-centric token-overlap relevance scoring.
//!
//! Mirrors `skills/last30days/scripts/lib/relevance.py`.

use std::collections::BTreeSet;
use std::sync::LazyLock;

use regex::Regex;

use crate::cjk;
use crate::dedupe;

/// Shared relevance floor below which posts are treated as off-topic.
pub const RELEVANCE_FLOOR: f64 = 0.1;

/// Cap applied when only generic low-signal tokens overlapped (`0.09`).
pub const GENERIC_ONLY_CAP: f64 = 0.09;

/// English and Hebrew stopwords excluded from relevance tokenization.
pub const STOPWORDS: &[&str] = &[
    "the",
    "a",
    "an",
    "to",
    "for",
    "how",
    "is",
    "in",
    "of",
    "on",
    "and",
    "with",
    "from",
    "by",
    "at",
    "this",
    "that",
    "it",
    "my",
    "your",
    "i",
    "me",
    "we",
    "you",
    "what",
    "are",
    "do",
    "can",
    "its",
    "be",
    "or",
    "not",
    "no",
    "so",
    "if",
    "but",
    "about",
    "all",
    "just",
    "get",
    "has",
    "have",
    "was",
    "will", // Hebrew function words
    "את",
    "של",
    "על",
    "עם",
    "אל",
    "כי",
    "לא",
    "הוא",
    "היא",
    "הם",
    "הן",
    "אנו",
    "אנחנו",
    "זה",
    "זו",
    "זאת",
    "כל",
    "יש",
    "אין",
    "כבר",
    "רק",
    "גם",
    "כן",
    "אם",
    "או",
    "אבל",
    "כך",
    "מה",
    "מי",
    "איך",
    "למה",
    "כמה",
    "היה",
    "הייתה",
    "היו",
    "יהיה",
    "יהיו",
    // Hebrew single-letter prefixes
    "ה",
    "ב",
    "ל",
    "מ",
    "כ",
    "ו",
    "ש",
];

/// Generic query words that cannot carry relevance on their own.
pub const LOW_SIGNAL_QUERY_TOKENS: &[&str] = &[
    "advice",
    "animation",
    "animations",
    "best",
    "chance",
    "chances",
    "code",
    "compare",
    "comparison",
    "differences",
    "explain",
    "guide",
    "guides",
    "how",
    "latest",
    "news",
    "odds",
    "opinion",
    "opinions",
    "prediction",
    "predictions",
    "probability",
    "probabilities",
    "prompt",
    "prompting",
    "prompts",
    "rate",
    "review",
    "reviews",
    "thoughts",
    "tip",
    "tips",
    "tutorial",
    "tutorials",
    "update",
    "updates",
    "use",
    "using",
    "versus",
    "vs",
    "worth",
    // Planner ranking-query scaffolding
    "30",
    "current",
    "days",
    "describing",
    "especially",
    "evidence",
    "exist",
    "follow",
    "hands",
    "last",
    "matter",
    "most",
    "new",
    "people",
    "real",
    "recent",
    "relevant",
    "running",
    "up",
    "world",
    "q&a",
];

/// Returns synonym expansions for `token`, matching `relevance.SYNONYMS`.
pub fn synonyms_for(token: &str) -> &'static [&'static str] {
    match token {
        "hip" | "hop" => &["rap", "hiphop"],
        "rap" => &["hip", "hop", "hiphop"],
        "hiphop" => &["rap", "hip", "hop"],
        "js" => &["javascript"],
        "javascript" => &["js"],
        "ts" => &["typescript"],
        "typescript" => &["ts"],
        "ai" => &["artificial", "intelligence"],
        "ml" => &["machine", "learning"],
        "react" => &["reactjs"],
        "reactjs" => &["react"],
        "svelte" => &["sveltejs"],
        "sveltejs" => &["svelte"],
        "vue" => &["vuejs"],
        "vuejs" => &["vue"],
        _ => &[],
    }
}

/// Returns `true` if `token` is a relevance stopword.
#[inline]
pub fn is_stopword(token: &str) -> bool {
    STOPWORDS.contains(&token) || cjk::is_chinese_stopword(token)
}

/// Returns `true` if `token` is a low-signal generic query word.
#[inline]
pub fn is_low_signal(token: &str) -> bool {
    LOW_SIGNAL_QUERY_TOKENS.contains(&token)
}

/// Names like C++, C#, AT&T and R&D, before the edge check in [`symbol_names`].
static SYMBOL_NAME_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"[a-z](?:\+\+|#)|[a-z]{1,2}(?:&[a-z]{1,2})+")
        .expect("SYMBOL_NAME_RE is a valid literal regex")
});

/// Returns the names written with symbols in `text`, lowercased.
///
/// Mirrors `relevance._SYMBOL_NAME_RE`; the edges are checked by hand because
/// `regex` has no lookaround.
fn symbol_names(text: &str) -> Vec<String> {
    let lowered = text.to_lowercase();
    SYMBOL_NAME_RE
        .find_iter(&lowered)
        .filter(|name| {
            let before = lowered[..name.start()].chars().next_back();
            let after = lowered[name.end()..].chars().next();
            !before.is_some_and(|ch| matches!(ch, 'a'..='z' | '0'..='9' | '_' | '&'))
                && !after.is_some_and(|ch| matches!(ch, 'a'..='z' | '_' | '+' | '#' | '&'))
        })
        .map(|name| name.as_str().to_owned())
        .collect()
}

/// Lowercases, segments, removes stopwords and single-char tokens, and expands synonyms.
///
/// Names written with symbols (C++, AT&T) are kept whole.
pub fn tokenize(text: &str) -> BTreeSet<String> {
    let mut base = BTreeSet::new();
    for word in cjk::segment(text).into_iter().chain(symbol_names(text)) {
        if word.chars().nth(1).is_some() && !is_stopword(&word) {
            base.insert(word);
        }
    }
    let mut expanded = base.clone();
    for token in &base {
        for &syn in synonyms_for(token) {
            expanded.insert(syn.to_owned());
        }
    }
    expanded
}

/// Precomputed query representation reused across items in a stream.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PreparedQuery {
    raw: String,
    q_tokens: BTreeSet<String>,
    informative_q_tokens: BTreeSet<String>,
    normalized_phrase: String,
    phrase_has_cjk: bool,
    phrase_no_spaces: String,
    phrase_word_count: usize,
}

impl PreparedQuery {
    /// Builds a [`PreparedQuery`] from a raw search or ranking query.
    pub fn new(query: &str) -> Self {
        let q_tokens = tokenize(query);
        let informative: BTreeSet<String> = q_tokens
            .iter()
            .filter(|t| !is_low_signal(t))
            .cloned()
            .collect();
        let informative_q_tokens = if informative.is_empty() {
            q_tokens.clone()
        } else {
            informative
        };
        let normalized_phrase = dedupe::normalize_text(query);
        let phrase_has_cjk = cjk::has_cjk(&normalized_phrase);
        let phrase_no_spaces = if phrase_has_cjk {
            normalized_phrase.replace(' ', "")
        } else {
            String::new()
        };
        let phrase_word_count = normalized_phrase.split_whitespace().count();
        Self {
            raw: query.to_owned(),
            q_tokens,
            informative_q_tokens,
            normalized_phrase,
            phrase_has_cjk,
            phrase_no_spaces,
            phrase_word_count,
        }
    }

    /// Returns the original raw query string.
    pub fn raw(&self) -> &str {
        &self.raw
    }

    /// Returns the expanded query token set.
    pub fn tokens(&self) -> &BTreeSet<String> {
        &self.q_tokens
    }

    /// Returns the informative (non-generic) query token set.
    pub fn informative_tokens(&self) -> &BTreeSet<String> {
        &self.informative_q_tokens
    }

    /// Returns the normalized phrase used for exact phrase bonus checks.
    pub fn normalized_phrase(&self) -> &str {
        &self.normalized_phrase
    }
}

#[inline]
#[expect(
    clippy::as_conversions,
    clippy::cast_precision_loss,
    reason = "token counts are bounded by item length and convert cleanly to f64"
)]
fn usize_to_f64(value: usize) -> f64 {
    value as f64
}

/// Rounds `value` to 2 decimal places using banker's rounding (matches Python `round(x, 2)`).
#[inline]
#[expect(
    clippy::float_cmp,
    reason = "only an exact scaled midpoint is ambiguous"
)]
pub(crate) fn round_2(value: f64) -> f64 {
    let scaled = value * 100.0;
    if scaled.fract().abs() == 0.5 {
        // Scaling can round a nearby value onto a half-cent. A fused multiply-add
        // recovers the discarded remainder without rounding the product first.
        let remainder = value.mul_add(100.0, -scaled);
        if remainder > 0.0 {
            return scaled.ceil() / 100.0;
        }
        if remainder < 0.0 {
            return scaled.floor() / 100.0;
        }
    }
    scaled.round_ties_even() / 100.0
}

fn hashtag_boundaries(tag: &str) -> BTreeSet<usize> {
    let mut boundaries = BTreeSet::new();
    let mut offset = 0;
    let mut previous_lower = false;
    let mut chars = tag.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch == '_' {
            boundaries.extend([offset, offset + 1]);
        } else if offset > 0
            && ch.is_uppercase()
            && (previous_lower || chars.peek().is_some_and(|next| next.is_lowercase()))
        {
            boundaries.insert(offset);
        }
        previous_lower = ch.is_lowercase();
        offset += ch.to_lowercase().map(char::len_utf8).sum::<usize>();
    }
    boundaries
}

/// Computes a query-centric relevance score in `[0.0, 1.0]` (`0.5` for empty queries).
pub fn token_overlap_relevance(query: &PreparedQuery, text: &str, hashtags: &[String]) -> f64 {
    let combined_owned;
    let combined: &str = if hashtags.is_empty() {
        text
    } else {
        let mut buf = String::with_capacity(
            text.len() + 1 + hashtags.iter().map(|h| h.len() + 1).sum::<usize>(),
        );
        buf.push_str(text);
        for tag in hashtags {
            buf.push(' ');
            buf.push_str(tag);
        }
        combined_owned = buf;
        &combined_owned
    };

    let mut t_tokens = tokenize(combined);

    if !hashtags.is_empty() {
        let tags: Vec<_> = hashtags.iter().map(|tag| tag.to_lowercase()).collect();
        for (raw, tag) in hashtags.iter().zip(&tags) {
            let boundaries = if raw.contains('_') || raw != tag {
                hashtag_boundaries(raw)
            } else {
                BTreeSet::new()
            };
            for qt in &query.q_tokens {
                if qt != tag
                    && (tag.starts_with(qt)
                        || tag.ends_with(qt)
                        || boundaries.iter().any(|&start| {
                            let end = start + qt.len();
                            boundaries.contains(&end) && tag.get(start..end) == Some(qt.as_str())
                        }))
                {
                    t_tokens.insert(qt.clone());
                }
            }
        }
        let words = query.normalized_phrase.split_whitespace();
        for (left, right) in words.clone().zip(words.skip(1)) {
            if query.q_tokens.contains(left) && query.q_tokens.contains(right) {
                let joined = format!("{left}{right}");
                if tags.iter().any(|tag| tag.contains(&joined)) {
                    t_tokens.insert(left.to_owned());
                    t_tokens.insert(right.to_owned());
                }
            }
        }
    }

    if query.q_tokens.is_empty() {
        return 0.5;
    }

    let overlap = query.q_tokens.intersection(&t_tokens).count();
    if overlap == 0 {
        return 0.0;
    }

    let informative_hits = query.informative_q_tokens.intersection(&t_tokens).count();
    let coverage = usize_to_f64(overlap) / usize_to_f64(query.q_tokens.len());
    let informative_overlap =
        usize_to_f64(informative_hits) / usize_to_f64(query.informative_q_tokens.len());
    let precision_denom = t_tokens.len().min(query.q_tokens.len() + 4).max(1);
    let precision = usize_to_f64(overlap) / usize_to_f64(precision_denom);

    let mut phrase_bonus = 0.0;
    if !query.normalized_phrase.is_empty() {
        let normalized_text = dedupe::normalize_text(combined);
        let mut contained = normalized_text.contains(&query.normalized_phrase);
        if !contained && query.phrase_has_cjk {
            let stripped_text = normalized_text.replace(' ', "");
            contained = stripped_text.contains(&query.phrase_no_spaces);
        }
        if contained {
            phrase_bonus = if query.phrase_word_count > 1 {
                0.12
            } else {
                0.16
            };
        }
    }

    let base = 0.55 * coverage.powf(1.35) + 0.25 * informative_overlap + 0.20 * precision;

    if !query.informative_q_tokens.is_empty() && informative_hits == 0 {
        return round_2(GENERIC_ONLY_CAP.min(base));
    }

    round_2((base + phrase_bonus).min(1.0))
}

#[cfg(test)]
mod tests {
    use super::round_2;

    #[test]
    fn distinguishes_rounded_midpoints_from_exact_ties() {
        for (value, expected) in [
            (0.925, 0.93_f64),
            (0.955, 0.95),
            (0.125, 0.12),
            (0.375, 0.38),
        ] {
            assert_eq!(
                round_2(value).to_bits(),
                expected.to_bits(),
                "round({value}, 2) should match Python"
            );
        }
    }
}
