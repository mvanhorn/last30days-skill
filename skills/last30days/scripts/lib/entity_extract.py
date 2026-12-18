"""Entity extraction from initial search results for supplemental searches."""

import re
from collections import Counter
from typing import Any, Dict, List

# Handles that appear too frequently to be useful for targeted search.
# These are generic/platform accounts, not topic-specific voices.
GENERIC_HANDLES = {
    "elonmusk", "openai", "google", "microsoft", "apple", "meta",
    "github", "youtube", "x", "twitter", "reddit", "wikipedia",
    "nytimes", "washingtonpost", "cnn", "bbc", "reuters",
    "verified", "jack", "sundarpichai",
}

# An X mention: 1-15 ASCII letters, digits or underscores. The bounds keep out
# emails (hello@gmail.com) and fediverse addresses (@dev@mastodon.social), and
# end the handle where unspaced text follows it (@handleさん).
_X_MENTION = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z0-9_]{1,15})(?![A-Za-z0-9_@])")
# A local part can end in punctuation (contact-@gmail.com). Check at the
# candidate @ so a long local part is never rescanned from each character.
_EMAIL_DOMAIN = re.compile(r"""(?<=[\w!#$%&'*+/=?^`{|}~"-])@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+""")

ENTITY_STOPWORDS = frozenset({
    "the", "a", "an", "to", "for", "how", "is", "in", "of", "on", "and",
    "with", "from", "by", "at", "this", "that", "it", "what", "are", "do",
    "can", "his", "her", "he", "she", "its", "was", "has", "new", "just",
    "says", "said", "will", "about", "after", "now", "all", "been", "here",
    "not", "out", "up", "more", "also", "but", "who", "year", "first",
    "make", "being", "making", "over", "into", "than", "they", "their",
    "would", "could", "get", "got", "some", "like", "back", "going",
    "breaking", "https", "http", "www", "com",
})


def has_anchor_signal(word: str) -> bool:
    """True when a word carries an anchor signal: leading capital, all-caps,
    or any digit (product/person/version anchors)."""
    return word[0].isupper() or word.isupper() or any(char.isdigit() for char in word)


def extract_text_entities(text: str) -> set[str]:
    """Extract significant words used by clustering and eval scoring."""
    words = re.sub(r"[^\w\s]", " ", text).split()
    entities = set()
    for word in words:
        lower = word.lower()
        if lower in ENTITY_STOPWORDS or len(word) <= 2:
            continue
        if has_anchor_signal(word) or len(word) >= 4:
            entities.add(lower)
    return entities


def entity_overlap(entities_a: set[str], entities_b: set[str]) -> float:
    """Return overlap coefficient for two extracted entity sets."""
    if not entities_a or not entities_b:
        return 0.0
    return len(entities_a & entities_b) / min(len(entities_a), len(entities_b))


def extract_entities(
    reddit_items: List[Dict[str, Any]],
    x_items: List[Dict[str, Any]],
    max_handles: int = 5,
    max_hashtags: int = 3,
    max_subreddits: int = 5,
) -> Dict[str, List[str]]:
    """Extract key entities from Phase 1 results for supplemental searches.

    Parses X results for @handles and #hashtags, Reddit results for subreddit
    names and cross-referenced communities.

    Args:
        reddit_items: Raw Reddit item dicts from Phase 1
        x_items: Raw X item dicts from Phase 1
        max_handles: Maximum handles to return
        max_hashtags: Maximum hashtags to return
        max_subreddits: Maximum subreddits to return

    Returns:
        Dict with keys: x_handles, x_hashtags, reddit_subreddits
    """
    handles = _extract_x_handles(x_items)
    hashtags = _extract_x_hashtags(x_items)
    subreddits = _extract_subreddits(reddit_items)

    return {
        "x_handles": handles[:max_handles],
        "x_hashtags": hashtags[:max_hashtags],
        "reddit_subreddits": subreddits[:max_subreddits],
    }


def _extract_x_handles(x_items: List[Dict[str, Any]]) -> List[str]:
    """Extract and rank @handles from X results.

    Sources handles from:
    1. author_handle field (who posted)
    2. @mentions in post text (who they're talking about/to)

    Returns handles ranked by frequency, filtered for generic accounts.
    """
    handle_counts = Counter()

    for item in x_items:
        # Author handle
        author = item.get("author_handle", "").strip().lstrip("@").lower()
        if author and author not in GENERIC_HANDLES:
            handle_counts[author] += 1

        # @mentions in text
        text = item.get("text", "")
        for mention in _X_MENTION.finditer(text):
            if _EMAIL_DOMAIN.match(text, mention.start()):
                continue
            mention_lower = mention.group(1).lower()
            if mention_lower not in GENERIC_HANDLES:
                handle_counts[mention_lower] += 1

    # Return all handles ranked by frequency
    return [h for h, _ in handle_counts.most_common()]


def _extract_x_hashtags(x_items: List[Dict[str, Any]]) -> List[str]:
    """Extract and rank #hashtags from X results.

    Returns hashtags ranked by frequency.
    """
    hashtag_counts = Counter()

    for item in x_items:
        text = item.get("text", "")
        tags = re.findall(r'#(\w{2,30})', text)
        for tag in tags:
            hashtag_counts[tag.lower()] += 1

    # Return all hashtags ranked by frequency
    return [f"#{t}" for t, _ in hashtag_counts.most_common()]


def _extract_subreddits(reddit_items: List[Dict[str, Any]]) -> List[str]:
    """Extract and rank subreddits from Reddit results.

    Sources from:
    1. subreddit field on each result
    2. Cross-references in comment text (e.g., "check out r/localLLaMA")

    Returns subreddits ranked by frequency.
    """
    sub_counts = Counter()

    for item in reddit_items:
        # Primary subreddit
        sub = item.get("subreddit", "").strip().removeprefix("r/")
        if sub:
            sub_counts[sub] += 1

        # Cross-references in comment insights
        for insight in item.get("comment_insights", []):
            cross_refs = re.findall(r'r/(\w{2,30})', insight)
            for ref in cross_refs:
                sub_counts[ref] += 1

        # Cross-references in top comments
        for comment in item.get("top_comments", []):
            excerpt = comment.get("excerpt", "")
            cross_refs = re.findall(r'r/(\w{2,30})', excerpt)
            for ref in cross_refs:
                sub_counts[ref] += 1

    # Return subreddits ranked by frequency
    return [sub for sub, _ in sub_counts.most_common()]


def matches_person_identity(
    item, anchors: list[str], primary_handle: str | None = None, *, person_run: bool = False,
) -> bool:
    """Fail closed for scoped person evidence; a shared name is insufficient.

    Only the explicitly resolved X subject may omit the identity anchors.
    Related/discovered handles and other platforms cannot inherit that trust.

    An item the engine fetched from the person's own resolved account carries
    ``identity_anchor`` in its metadata and passes on that marker. In a person
    run (``person_run``) the gate stays closed with no anchors at all: only
    marked items and the resolved X subject's posts pass. Outside a person
    run, no anchors means no gate.
    """
    metadata = item.metadata or {}
    if metadata.get("identity_anchor") is True:
        return True
    # Amazon listings found with a caller-supplied keyword are the subject's
    # product evidence. Their text is buyer reviews, which never name the
    # person and often not the parent company either (Ninja listings in a
    # SharkNinja run), so an anchor match would drop every one of them. A
    # keyword derived from the topic does not set the mark, and a person-name
    # search keeps the gate closed.
    if (item.source == "amazon" and metadata.get("grounding_exempt")
            and metadata.get("amazon_keyword_explicit") is True):
        return True
    if not anchors and not person_run:
        return True
    if (item.source == "x" and primary_handle and item.author
            and item.author.lstrip("@").lower() == primary_handle.lstrip("@").lower()):
        return True
    if not anchors:
        return False
    parts = [item.title or "", item.body or "", item.snippet or ""]
    transcript = metadata.get("transcript_snippet")
    if isinstance(transcript, str):
        parts.append(transcript)
    for field in ("transcript_highlights", "comment_insights"):
        parts.extend(value for value in metadata.get(field) or [] if isinstance(value, str))
    for chapter in metadata.get("chapters") or []:
        if isinstance(chapter, dict):
            ch_title = chapter.get("title")
            if isinstance(ch_title, str):
                parts.append(ch_title)
    for comment in metadata.get("top_comments") or []:
        if isinstance(comment, str):
            parts.append(comment)
        elif isinstance(comment, dict):
            text = comment.get("excerpt") or comment.get("text")
            if isinstance(text, str):
                parts.append(text)
    normalized = " ".join(re.findall(r"\w+", " ".join(parts).casefold()))
    return any(
        re.search(r"(?<!\w)" + re.escape(" ".join(re.findall(r"\w+", anchor.casefold())))
                  + r"(?!\w)", normalized)
        for anchor in anchors
        if re.search(r"\w", anchor)
    )
