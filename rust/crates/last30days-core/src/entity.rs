//! Text entity extraction and overlap scoring for cross-source clustering.
//!
//! Mirrors `skills/last30days/scripts/lib/entity_extract.py`.

use std::collections::BTreeSet;
use std::sync::LazyLock;

use regex::Regex;

use crate::cjk;

/// Stopwords ignored during text entity extraction.
pub const ENTITY_STOPWORDS: &[&str] = &[
    "the", "a", "an", "to", "for", "how", "is", "in", "of", "on", "and", "with", "from", "by",
    "at", "this", "that", "it", "what", "are", "do", "can", "his", "her", "he", "she", "its",
    "was", "has", "new", "just", "says", "said", "will", "about", "after", "now", "all", "been",
    "here", "not", "out", "up", "more", "also", "but", "who", "year", "first", "make", "being",
    "making", "over", "into", "than", "they", "their", "would", "could", "get", "got", "some",
    "like", "back", "going", "breaking", "https", "http", "www", "com",
];

/// Unicode `Decimal_Number` (`Nd`), the code points with `Numeric_Type=Decimal`.
static DECIMAL_DIGIT_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^\p{Nd}$").expect("DECIMAL_DIGIT_RE is a valid literal regex"));

/// Code points with `Numeric_Type=Digit`: superscript, subscript, circled,
/// parenthesized and dingbat digits, plus a few historic-script digits.
/// None of them is `Nd`, and Rust has no predicate for this set.
const NUMERIC_TYPE_DIGIT_RANGES: &[(char, char)] = &[
    ('\u{00B2}', '\u{00B3}'),
    ('\u{00B9}', '\u{00B9}'),
    ('\u{1369}', '\u{1371}'),
    ('\u{19DA}', '\u{19DA}'),
    ('\u{2070}', '\u{2070}'),
    ('\u{2074}', '\u{2079}'),
    ('\u{2080}', '\u{2089}'),
    ('\u{2460}', '\u{2468}'),
    ('\u{2474}', '\u{247C}'),
    ('\u{2488}', '\u{2490}'),
    ('\u{24EA}', '\u{24EA}'),
    ('\u{24F5}', '\u{24FD}'),
    ('\u{24FF}', '\u{24FF}'),
    ('\u{2776}', '\u{277E}'),
    ('\u{2780}', '\u{2788}'),
    ('\u{278A}', '\u{2792}'),
    ('\u{10A40}', '\u{10A43}'),
    ('\u{10E60}', '\u{10E68}'),
    ('\u{11052}', '\u{1105A}'),
    ('\u{1F100}', '\u{1F10A}'),
];

/// Python's `str.isdigit()` for one character: `Numeric_Type` is `Decimal` or `Digit`.
///
/// `char::is_numeric` is wider. It also accepts `Numeric_Type=Numeric` code
/// points such as vulgar fractions (`½`) and Roman numerals (`Ⅷ`), which
/// Python does not count as digits.
fn is_python_digit(ch: char) -> bool {
    if ch.is_ascii() {
        return ch.is_ascii_digit();
    }
    if !ch.is_numeric() {
        return false;
    }
    NUMERIC_TYPE_DIGIT_RANGES
        .iter()
        .any(|&(lo, hi)| (lo..=hi).contains(&ch))
        || DECIMAL_DIGIT_RE.is_match(ch.encode_utf8(&mut [0; 4]))
}

/// Returns `true` when `word` carries an anchor signal: leading uppercase,
/// all cased characters uppercase (matching Python `str.isupper()`), or any
/// digit (matching Python `str.isdigit()`, so `½` is not a digit).
pub fn has_anchor_signal(word: &str) -> bool {
    let mut chars = word.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    if first.is_uppercase() {
        return true;
    }
    let mut has_cased = first.is_lowercase();
    let mut all_upper = false;
    if is_python_digit(first) {
        return true;
    }
    if !has_cased {
        all_upper = true;
    }
    for ch in chars {
        if is_python_digit(ch) {
            return true;
        }
        if ch.is_uppercase() {
            has_cased = true;
        } else if ch.is_lowercase() {
            has_cased = true;
            all_upper = false;
        }
    }
    has_cased && all_upper
}

/// Extracts significant lowercased entity words used by clustering and evaluation.
pub fn extract_text_entities(text: &str) -> BTreeSet<String> {
    let mut cleaned = String::with_capacity(text.len());
    for ch in text.chars() {
        if cjk::is_word_char(ch) || ch.is_whitespace() {
            cleaned.push(ch);
        } else {
            cleaned.push(' ');
        }
    }
    let mut entities = BTreeSet::new();
    for word in cleaned.split_whitespace() {
        let lower = word.to_lowercase();
        let char_len = word.chars().count();
        if char_len <= 2 || ENTITY_STOPWORDS.contains(&lower.as_str()) {
            continue;
        }
        if has_anchor_signal(word) || char_len >= 4 {
            entities.insert(lower);
        }
    }
    entities
}

#[inline]
#[expect(
    clippy::as_conversions,
    clippy::cast_precision_loss,
    reason = "entity set sizes are small and convert cleanly to f64"
)]
fn ratio(num: usize, den: usize) -> f64 {
    (num as f64) / (den as f64)
}

/// Computes the Szymkiewicz-Simpson overlap coefficient for two entity sets.
pub fn entity_overlap(entities_a: &BTreeSet<String>, entities_b: &BTreeSet<String>) -> f64 {
    if entities_a.is_empty() || entities_b.is_empty() {
        return 0.0;
    }
    let shared = entities_a.intersection(entities_b).count();
    let min_len = entities_a.len().min(entities_b.len());
    ratio(shared, min_len)
}
