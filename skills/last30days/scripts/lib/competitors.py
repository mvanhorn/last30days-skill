"""Discover peer entities ("competitors") for a topic via web search.

Mirrors the `resolve.auto_resolve()` pattern: fan out 2-3 web searches via
`grounding.web_search()`, then extract capitalized entity candidates from
titles and snippets with deterministic text mining. No LLM call — the
hosting reasoning model can always override discovery via
`--competitors-list`.

Comparison titles from distinct hosts can identify peers directly. With
limited evidence, keyword frequency supplies the ranking. The requested count
is an upper bound.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import company_resolve, dates, env, grounding, log, relevance
from .company_names import name_key
from .resolve import _has_backend

# Peer cap vs total vs-entity cap (main + peers).
COMPETITORS_MIN = 1
COMPETITORS_MAX = 6
COMPETITORS_DEFAULT = 2
COMPARISON_ENTITY_MAX = COMPETITORS_MAX + 1
# Discovery SERP fan-out is small (3 queries today) but still needs a ceiling
# so a future query expansion cannot open one worker per query unbounded.
MAX_DISCOVERY_WORKERS = 3

# A "brand-shaped" token starts with uppercase OR is camelCase with an
# uppercase letter later. Catches "Anthropic", "OpenAI", "xAI", "iPhone",
# "eBay", "Hugging", "Face".
_BRAND_TOKEN = (
    r"(?:[A-Z][A-Za-z0-9&.\-]*"
    r"|[a-z][A-Za-z0-9&.\-]*[A-Z][A-Za-z0-9&.\-]*)"
)

# A capitalized phrase of 1-4 brand tokens separated by whitespace.
_CAPITALIZED_PHRASE = re.compile(
    rf"\b{_BRAND_TOKEN}(?:\s+{_BRAND_TOKEN}){{0,3}}\b"
)

# Title-case fillers common in listicle SERPs. Kept flat — extraction
# rejects a candidate whose entire tokens are stopwords, not candidates
# that merely contain one.
_STOPWORD_TOKENS: frozenset[str] = frozenset(
    token.lower()
    for token in (
        # Listicle fillers
        "Top", "Best", "Worst", "Popular", "Leading", "Similar",
        "Alternatives", "Alternative", "Competitor", "Competitors",
        "vs", "Vs", "Versus", "Review", "Reviews", "Comparison",
        "Guide", "List", "Lists", "Full", "Complete", "Free", "Paid",
        "Tools", "Tool", "Options", "Rivals", "Rival", "Similar",
        "Pick", "Picks", "Ranking", "Ranked", "Recommended",
        # Grammar / time
        "The", "A", "An", "Of", "In", "For", "To", "With", "On", "At",
        "By", "From", "Is", "Are", "And", "Or", "But", "Than", "As",
        "This", "That", "These", "Those", "Our", "Your", "Their",
        "January", "February", "March", "April", "May", "June", "July",
        "August", "September", "October", "November", "December",
        # Years likely to appear as standalone tokens
        *(str(year) for year in range(2018, 2031)),
        # Miscellaneous SERP noise
        "AI", "Apps", "App", "Software", "Platform", "Service", "Startups",
        "Companies", "Company", "Products", "Product", "Brands", "Brand",
    )
)


def _log(msg: str) -> None:
    log.source_log("Competitors", msg, tty_only=False)


_BRAND_SUFFIX_TOKENS: frozenset[str] = frozenset({
    "com", "org", "net", "io", "co", "ai", "dev", "js", "ts", "py",
    "app", "so", "gg", "sh", "tv", "me", "us", "uk", "de", "fr",
    "inc", "llc", "ltd", "corp",
})


def _brand_tokens(text: str) -> list[str]:
    """Extract lowercase brand-preserving tokens, trimming stray edge punctuation."""
    return [
        cleaned
        for raw in re.findall(r"[A-Za-z0-9&.\-]+", text.lower())
        if (cleaned := raw.strip(".-&"))
    ]


def _identity_token_set(tokens: list[str]) -> set[str]:
    """Expand brand tokens into comparable self-identity keys without leaking
    generic suffixes (.com/.js/.io/.dev/.ai) or single-letter fragments."""
    keys: set[str] = set()
    for tok in tokens:
        keys.add(tok)
        if any(ch in tok for ch in "&.-"):
            joined = re.sub(r"[^a-z0-9]", "", tok)
            if len(joined) >= 2:
                keys.add(joined)
            if "." in tok:
                base, suffix = tok.rsplit(".", 1)
                if suffix in _BRAND_SUFFIX_TOKENS and len(base) >= 2 and base not in _STOPWORD_TOKENS:
                    keys.add(base)
    max_span = min(len(tokens), 4)
    for span in range(2, max_span + 1):
        for start in range(len(tokens) - span + 1):
            joined_slice = re.sub(r"[^a-z0-9]", "", "".join(tokens[start : start + span]))
            if len(joined_slice) >= 2:
                keys.add(joined_slice)
    if len(tokens) > max_span:
        whole_joined = re.sub(r"[^a-z0-9]", "", "".join(tokens))
        if len(whole_joined) >= 2:
            keys.add(whole_joined)
    return keys


def _topic_tokens(topic: str) -> set[str]:
    """Return comparable lowercase identity tokens of the topic, excluding
    stopwords unless every topic token is a stopword."""
    tokens = _brand_tokens(topic)
    if not tokens:
        return set()
    all_keys = _identity_token_set(tokens)
    filtered = {tok for tok in all_keys if tok not in _STOPWORD_TOKENS}
    return filtered or all_keys


def _candidate_ok(candidate: str, topic_tokens: set[str]) -> bool:
    """Filter a candidate phrase against stopwords and topic overlap."""
    tokens = _brand_tokens(candidate)
    if not tokens:
        return False
    # Reject candidates made entirely of stopwords (e.g., "Top Alternatives").
    if all(tok in _STOPWORD_TOKENS for tok in tokens):
        return False
    # Reject candidates that overlap with the topic (e.g., topic="OpenAI"
    # should not return "OpenAI Alternatives" or "OpenAI", and punctuated
    # brands like "AT&T", "Node.js", or "Coca-Cola" must not match themselves).
    if _identity_token_set(tokens) & topic_tokens:
        return False
    # Reject too-short one-letter tokens like "I" or single digits.
    if len(tokens) == 1 and len(tokens[0]) < 2:
        return False
    return True


def _normalize_candidate(candidate: str) -> str:
    """Collapse whitespace and strip trailing punctuation."""
    return re.sub(r"\s+", " ", candidate).strip(".,;:!?'\"()[] ")


_TABLE_FEATURE_CELLS = re.compile(r"^([ \t]*\|[ \t]*[^|\s][^|\r\n]*\|)[^\r\n]*\|[^\r\n]*$", re.MULTILINE)
_ALTERNATIVE_USE_CASE = re.compile(r"(\balternatives?)\s+for\s+[^|:;?–—-]*", re.IGNORECASE)
_PEER_INTRO = re.compile(
    r"\b(?:(?P<explicit>(?:alternatives?|competitors?|other options?) (?:include|are))|"
    r"try|choose|consider|recommend|switch to)\s+", re.IGNORECASE,
)
_PEER_LIST_JOIN = re.compile(r"(?:,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+)", re.IGNORECASE)
_PEER_LIST_END = re.compile(
    r"\s*(?:$|[|.!?;])|\s+(?:instead\b|as an? (?:alternative|competitor|option)\b)", re.IGNORECASE,
)
_PEER_DESCRIPTION = re.compile(
    r"\s+(?:competes with|(?:is|as) (?:also )?(?:an? |another )?(?:\w+ ){0,2}(?:alternative|competitor|option))\b",
    re.IGNORECASE,
)


def _comparison_snippet_peers(snippet: str, participants: set[str]) -> list[str]:
    """Read additional choices in an excerpt whose title already identifies the comparison."""
    # A sentence boundary ends a name, while the period in "U.S. Bank" does not.
    snippet = re.sub(r"(?<!\b[A-Z])\.(?=\s)|[\r\n]+", "|", snippet)
    names = []
    for intro in _PEER_INTRO.finditer(snippet):
        pos = intro.end()
        choices = []
        end = pos
        while match := _CAPITALIZED_PHRASE.match(snippet, pos):
            choices.append(match.group())
            end = match.end()
            separator = _PEER_LIST_JOIN.match(snippet, end)
            if not separator:
                break
            pos = separator.end()
        # "Try A or B." offers choices. "Try A for exports" can describe a feature.
        if intro["explicit"] or _PEER_LIST_END.match(snippet, end):
            names.extend(choices)
    names.extend(
        match.group() for match in _CAPITALIZED_PHRASE.finditer(snippet)
        if _PEER_DESCRIPTION.match(snippet, match.end())
    )
    # Compare quoted choices to a known participant. A separate comparison of
    # file formats or features in the same excerpt cannot nominate a product.
    for clause in re.split(r"[|;!?]", snippet):
        comparison = re.sub(r"\s+compared\s+(?:with|to)\s+", " vs ", clause, flags=re.IGNORECASE)
        intro = re.search(r"\b(?:between|compare|compares|compared|comparing)\s+", comparison, re.IGNORECASE)
        if intro:
            comparison = re.sub(r"\s+(?:and|with|to)\s+", " vs ", comparison[intro.end():],
                                count=1, flags=re.IGNORECASE)
        sides = _comparison_title_names(comparison.strip(" .\t"))
        if any(name_key(side) in participants for side in sides):
            names.extend(sides)
    return list(dict.fromkeys(names))


def _search_result_phrases(
    item: dict, topic_tokens: set[str], participants: set[str], *,
    title_names: list[str] | None, related: bool,
) -> list[str]:
    """Mine each search field independently, preserving the only usable brand spelling."""
    title = item.get("title")
    snippet = item.get("snippet")
    title = title if isinstance(title, str) else ""
    snippet = snippet if isinstance(snippet, str) else ""
    if participants:
        # "Alternatives for UI design" names a use case. Peers may follow a colon.
        title = _ALTERNATIVE_USE_CASE.sub(r"\1", title)
        # Keep the row label. A blank corner cell starts a column-header row.
        snippet = _TABLE_FEATURE_CELLS.sub(r"\1", snippet)
    _, separator, credit = title.rpartition("|")
    if title_names is None:
        if related:
            # Only the first valid comparison supplies names. A subtitle may say "Support VS Code".
            clauses = _TITLE_BREAK.split(title)
            for i, clause in enumerate(clauses):
                if _comparison_title_names(clause):
                    clauses[i] = _VERSUS.sub(" vs ", clause.strip())
                    break
            title = " | ".join(clauses)
        title_names = _CAPITALIZED_PHRASE.findall(title)
        snippet_phrases = _CAPITALIZED_PHRASE.findall(snippet)
    else:
        snippet_phrases = _comparison_snippet_peers(snippet, participants)
    phrases = title_names + snippet_phrases

    # "Gamma vs Canva | Gamma.app" on gamma.app credits the publisher.
    # Keep a domain-only brand or a domain explicitly named by another site.
    credit = credit.strip().lower().removeprefix("www.")
    if separator and "." in credit and credit == company_resolve._site_host(item.get("url")):
        brand_label = credit.split(".", 1)[0]
        publisher_is_topic = bool(_identity_token_set([brand_label]) & topic_tokens)
        brand_is_named = _candidate_ok(brand_label, topic_tokens) and any(
            _normalize_candidate(phrase).lower() == brand_label for phrase in phrases
        )
        if publisher_is_topic or brand_is_named:
            # The same domain can also appear in the headline or the snippet.
            spellings = {credit, f"www.{credit}"}
            return [phrase for phrase in phrases if spellings.isdisjoint(_brand_tokens(phrase))]

    return phrases


_VERSUS = re.compile(r"\s+(?:vs\.?|versus)\s+", re.IGNORECASE)
_TITLE_BREAK = re.compile(r"[|:?,]|\s+[-–—]\s+")
_TITLE_SUFFIX = re.compile(r"\s+(?:\((?:19|20)\d{2}\)|compared)$", re.IGNORECASE)
_BARE_YEAR = re.compile(r"\s+(?:19|20)\d{2}$")
_CATEGORY_ENDINGS = frozenset({"apps", "editors", "platforms", "providers", "services", "tools"})
_ALTERNATIVE_TARGET = re.compile(rf"\b(?i:alternatives?\s+to)\s+({_CAPITALIZED_PHRASE.pattern})$")


def _comparison_title_names(title: str) -> list[str]:
    """Read literal names on the sides of a comparison, before any subtitle."""
    for clause in _TITLE_BREAK.split(title):
        sides = _VERSUS.split(clause.strip())
        if len(sides) < 2:
            continue
        # A trailing edition year often qualifies the article. Keep a comparison
        # between separately dated editions on the ordinary keyword path.
        if any(_BARE_YEAR.search(side) for side in sides[:-1]):
            continue
        sides[-1] = _BARE_YEAR.sub("", sides[-1])
        names = [_TITLE_SUFFIX.sub("", side).strip() for side in sides]
        names = [
            name for name in names if _CAPITALIZED_PHRASE.fullmatch(name) and _candidate_ok(name, set())
        ]
        if len({name.lower() for name in names}) >= 2:
            return names
    return []


def _expand_headline_shorthand(item: dict) -> dict:
    """Use the full alternative target when this headline restates it in a comparison."""
    title = item.get("title")
    if not isinstance(title, str) or ":" not in title:
        return item
    heading, _, rest = title.partition(":")
    target = _ALTERNATIVE_TARGET.search(heading.strip())
    if not target or _VERSUS.search(heading):
        return item
    clause = _TITLE_BREAK.split(rest, maxsplit=1)[0]
    separators = list(_VERSUS.finditer(clause.strip()))
    names = _comparison_title_names(clause)
    if len(separators) != 1 or len(names) != 2:
        return item
    full = target.group(1)
    full_key = name_key(full)
    keys = [name_key(name) for name in names]
    short = [i for i, key in enumerate(keys) if key and full_key.startswith(key + " ")]
    if len(short) != 1 or full_key in keys:
        return item
    # Only qualify this occurrence. Another article may compare the company itself.
    side = short[0]
    pivot = len(clause) - len(clause.lstrip()) + separators[0].end() if side else 0
    start = len(heading) + 1 + clause.index(names[side], pivot)
    return {**item, "title": title[:start] + full + title[start + len(names[side]):]}


_RENAME_CUE = re.compile(r"\b(?:formerly|previously|renamed|rebranded|now (?:called|known as))\b", re.I)
_RENAME_CLAUSES = re.compile(r"(?<!\b[A-Z]\.)(?<=[.!?])\s+|[\r\n|;]+")
_RENAMED = re.compile(
    rf"^(?P<old>{_CAPITALIZED_PHRASE.pattern})\s+"
    r"(?i:is now (?:called|known as)|(?:was|has been) renamed(?: to)?|(?:was |has been )?rebranded as)\s+"
    rf"(?P<new>{_CAPITALIZED_PHRASE.pattern})(?=\s*(?:$|[.!,:])|\s+(?i:in|on|as of)\s+)",
)
_FORMERLY = re.compile(
    rf"(?P<new>{_CAPITALIZED_PHRASE.pattern})\s*\(\s*(?i:formerly|previously)"
    rf"(?:\s+(?i:known as|called))?\s+(?P<old>{_CAPITALIZED_PHRASE.pattern})\s*\)",
)


def _peer_renames(
    items: list[dict], topic: str, company_names: tuple[str, ...] = (),
    historical_window: tuple[str, str] | None = None,
) -> dict[str, str]:
    """Map a complete old label to an unambiguous current label in the supplied evidence."""
    targets: dict[str, set[str]] = defaultdict(set)
    for item in items:
        for field in (item.get("title"), item.get("snippet")):
            if not isinstance(field, str) or not _RENAME_CUE.search(field):
                continue
            if historical_window and not grounding._in_date_range(
                grounding._normalize_date(item.get("date")), historical_window,
            ):
                continue
            for clause in _RENAME_CLAUSES.split(field):
                clause = clause.strip(" \t#*>-")
                if "?" in clause:
                    continue
                for match in (*_RENAMED.finditer(clause), *_FORMERLY.finditer(clause)):
                    old, new = match["old"].lower(), match["new"].lower()
                    if old != new:
                        targets[old].add(new)
    if not targets:
        return {}

    # Both ends must already be plausible research labels. The announcement
    # itself must not introduce a target such as "Meet New Product".
    known = {name.lower(): name for name in (topic, *company_names)}
    for item in items:
        title = item.get("title")
        if isinstance(title, str):
            for name in _comparison_title_names(title):
                known.setdefault(name.lower(), name)
        for field in (title, item.get("snippet")):
            if isinstance(field, str) and not _RENAME_CUE.search(field):
                for name in _CAPITALIZED_PHRASE.findall(field):
                    known.setdefault(name.lower(), name)

    aliases = {}
    for old in targets.keys() & known.keys():
        current = old
        path = set()
        while current in targets and current not in path and len(targets[current]) == 1:
            path.add(current)
            current = next(iter(targets[current]))
        if current not in targets and current in known:
            aliases[old] = known[current]
    return aliases


def _peer_spelling(name: str, aliases: dict[str, str]) -> str:
    return aliases.get(name.lower(), name)


def _distinct_category_name(name: str, topic_words: list[str], topic_tokens: set[str]) -> bool:
    """A complete name such as PDF Expert or VS Code can contain the category word."""
    words = name_key(name).split()
    distinguishing = set(words).difference(topic_words)
    acronym = any(word.isupper() and word.lower() in distinguishing for word in name.split())
    return (
        len(words) > 1 and bool(distinguishing - _STOPWORD_TOKENS or acronym)
        and "".join(topic_words) not in _identity_token_set(words)
        and "".join(words) not in topic_tokens
    )


def _connected_comparisons(comparisons: dict[int, list[str]], topic_identity: str) -> set[int]:
    """Follow shared comparison participants starting at the named topic."""
    groups = {
        index: {name_key(name).replace(" ", "") for name in names}
        for index, names in comparisons.items()
    }
    by_participant: dict[str, set[int]] = defaultdict(set)
    for index, group in groups.items():
        for participant in group:
            by_participant[participant].add(index)
    reached: set[int] = set()
    pending = [topic_identity]
    while pending:
        for index in by_participant.get(pending.pop(), ()):
            if index not in reached:
                reached.add(index)
                pending.extend(groups[index])
    return reached


def _corroborated_titles(
    items: list[dict], hosts: list[str], topic: str, topic_tokens: set[str], aliases: dict[str, str],
) -> tuple[dict[int, list[str]], set[int]]:
    """Return independently supported peers and the comparisons linked to the topic."""
    comparisons: dict[int, list[str]] = {}
    fields: list[tuple[str, set[str]]] = []
    publishers: dict[str, set[str]] = defaultdict(set)
    headline_hosts: dict[str, set[str]] = defaultdict(set)
    for index, (item, host) in enumerate(zip(items, hosts)):
        title = item.get("title")
        snippet = item.get("snippet")
        if host and isinstance(snippet, str):
            fields.append((host, {_peer_spelling(p, aliases).lower() for p in _CAPITALIZED_PHRASE.findall(snippet)}))
        if not isinstance(title, str):
            continue
        names = list(dict.fromkeys(_peer_spelling(name, aliases) for name in _comparison_title_names(title)))
        if len({name.lower() for name in names}) >= 2:
            comparisons[index] = names
        if not host:
            continue
        for name in comparisons.get(index, ()):
            publishers[name.lower()].add(host)
        headline = {_peer_spelling(p, aliases).lower() for p in _CAPITALIZED_PHRASE.findall(title)}
        headline.update(name.lower() for name in names)
        fields.append((host, headline))
        for key in headline:
            headline_hosts[key].add(host)
    shared = {name for name, sources in publishers.items() if len(sources) > 1}
    topic_words = name_key(topic).split()
    category = bool(
        topic_words and topic_words[-1] in _CATEGORY_ENDINGS
        and " ".join(topic_words) not in publishers and " ".join(topic_words[:-1]) not in publishers
    )
    # A single direct comparison can identify the subject before a second site confirms it.
    related = _connected_comparisons(comparisons, "".join(topic_words))
    confirmed = {}
    for index, names in comparisons.items():
        if related and index not in related:
            confirmed[index] = []
            continue
        if not hosts[index]:
            continue
        sides = {name.lower() for name in names}
        if sides.isdisjoint(shared) and not any(
            host != hosts[index] and len(sides & names_in_field) >= 2 for host, names_in_field in fields
        ):
            continue
        peers = [
            name for name in names
            if _candidate_ok(name, topic_tokens) or (
                category and len(headline_hosts[name.lower()]) > 1
                and _distinct_category_name(name, topic_words, topic_tokens)
            )
        ]
        if peers:
            confirmed[index] = peers
    return confirmed, related


def _extract_peer_entities(
    items: list[dict], topic: str, limit: int | None, *, aliases: dict[str, str] | None = None,
) -> list[str]:
    """Rank named comparison participants, with keyword frequency as fallback."""
    items = [_expand_headline_shorthand(item) for item in items]
    if aliases is None:
        aliases = _peer_renames(items, topic)
    topic = _peer_spelling(topic, aliases)
    topic_tokens = _topic_tokens(topic)
    hosts = [company_resolve._site_host(item.get("url")) for item in items]
    comparisons, related = _corroborated_titles(items, hosts, topic, topic_tokens, aliases)
    participants = {name_key(name) for names in comparisons.values() for name in names}
    if participants:
        participants.add(name_key(topic))
        participants.update(name_key(old) for old, new in aliases.items() if name_key(new) in participants)
    compared: set[str] = set()
    mentions: dict[str, set[str]] = defaultdict(set)
    counts: Counter[str] = Counter()
    canonical: dict[str, str] = {}
    for index, item in enumerate(items):
        names = comparisons.get(index)
        if names == []:
            continue  # This comparison belongs to a different topic.
        excerpt = item.get("snippet")
        if names and isinstance(excerpt, str):
            # A bare name can corroborate another site's nomination. It cannot
            # nominate a product on its own, even when two sites repeat it.
            standalone = excerpt.strip(" \t\r\n.!?")
            if _CAPITALIZED_PHRASE.fullmatch(standalone):
                mentions[_peer_spelling(standalone, aliases).lower()].add(hosts[index])
        names_in_title = set(names or ())
        phrases = _search_result_phrases(item, topic_tokens, participants, title_names=names, related=index in related)
        for raw in phrases:
            candidate = _peer_spelling(_normalize_candidate(raw), aliases)
            in_title = raw in names_in_title
            if not in_title and not _candidate_ok(candidate, topic_tokens):
                continue
            key = candidate.lower()
            canonical.setdefault(key, candidate)
            counts[key] += 1
            if in_title:
                compared.add(key)
            if comparisons and hosts[index]:
                mentions[key].add(hosts[index])

    # A second result from the same host cannot vouch for an incidental phrase.
    # With sparse results, preserve the original frequency and first-seen order.
    if compared:
        eligible = (key for key in counts if key in compared or (
            len(mentions[key]) > 1 and key not in relevance.STOPWORDS
        ))
        ranked_keys = sorted(
            eligible, key=lambda key: (key in compared, len(mentions[key]), counts[key]), reverse=True,
        )
    else:
        ranked_keys = sorted(counts, key=counts.__getitem__, reverse=True)
    return [canonical[k] for k in ranked_keys[:limit]]


def _queries_for(topic: str) -> dict[str, str]:
    return {
        "competitors": f"{topic} competitors",
        "alternatives": f"{topic} alternatives",
        "vs": f"{topic} vs",
    }


_TRAILING_QUALIFIER = re.compile(r"\s*[\(\[][^)\]]*[\)\]]?\s*$")


def _strip_trailing_qualifiers(name: str) -> str:
    """Drop trailing '(YC W24)' / '[stealth]' tags, including unbalanced leftovers."""
    cleaned = name
    while True:
        next_name = _TRAILING_QUALIFIER.sub("", cleaned)
        if next_name == cleaned:
            return cleaned.strip()
        cleaned = next_name


def _company_name_from_title(title: str) -> str:
    """Strip listicle suffixes ('Anthropic | Building…', 'Adyen - payments')."""
    title = title.split("|")[0]
    for sep in (" — ", " – ", " - "):
        title = title.split(sep, 1)[0]
    return _normalize_candidate(_strip_trailing_qualifiers(title))


def _exa_competitor_items(topic: str, count: int, api_key: str) -> list[dict]:
    """Discover peers from Exa's company index. No publication-date filters."""
    try:
        items, _artifact = grounding.exa_company_search(
            f"companies developing products like {topic} or competing with {topic}",
            api_key,
            count=max(count + 3, 8),
            objective=(
                f"Find independent companies that compete with {topic} or build "
                f"similar products. Do not return {topic} itself, subsidiaries, "
                "or directory and list pages."
            ),
        )
    except Exception as exc:
        _log(f"Exa company search failed: {exc}")
        return []
    return items


def _merge_peer_names(*groups: list[str], limit: int) -> list[str]:
    """Keep first-seen order across sources, case-insensitive."""
    merged: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for name in group:
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            merged.append(name)
            if len(merged) >= limit:
                return merged
    return merged


def _discovered_names(
    topic: str, count: int, company_items: list[dict], keyword_items: list[dict],
    historical_window: tuple[str, str] | None = None,
) -> list[str]:
    company_names = tuple(
        _company_name_from_title(item["title"]) for item in company_items if isinstance(item.get("title"), str)
    )
    aliases = _peer_renames(company_items + keyword_items, topic, company_names, historical_window)
    topic_tokens = _topic_tokens(_peer_spelling(topic, aliases))
    companies = [_peer_spelling(name, aliases) for name in company_names]
    companies = [name for name in companies if _candidate_ok(name, topic_tokens)]
    keywords = _extract_peer_entities(keyword_items, topic, limit=None, aliases=aliases) if keyword_items else []
    return _merge_peer_names(companies, keywords, limit=count)


def _topic_is_company(config: dict, is_company: bool | None) -> bool:
    """True when the topic is already established as a company, not a person."""
    if is_company is False:
        return False
    company = config.get("_company") if isinstance(config.get("_company"), dict) else {}
    if company.get("company_via_person"):
        return False
    if company.get("company_peer_discovery") == company_resolve.COMPANY_PEER_KEYWORD:
        return False
    if is_company is True:
        return True
    if company.get("company"):
        return True
    return bool(config.get("_company_signal"))


def discover_competitors(
    topic: str,
    count: int,
    config: dict,
    *,
    lookback_days: int = 30,
    as_of_date: str | None = None,
    is_company: bool | None = None,
) -> list[str]:
    """Discover `count` peer entities for `topic` via web search.

    When ``EXA_API_KEY`` is set, the backend is auto or Exa, and the topic is
    a resolved company, Exa's ``company`` category runs first. Artist and
    person topics keep keyword SERP mining only. Keyword SERPs fill any
    remaining slots and are the only path without that key or a company signal.

    Args:
        topic: The primary research topic.
        count: Desired number of competitor entities (1..N).
        config: Runtime config dict — expects the same shape as the engine
            config (BRAVE_API_KEY / EXA_API_KEY / SERPER_API_KEY / etc.).
        lookback_days: Date range for freshness. Defaults to 30.
        as_of_date: Inclusive end of the search window. A past cutoff uses
            keyword search because the company index has no historical snapshot.
        is_company: True when company resolution (or a host company
            signal) already established this topic as a company. False
            skips the company index. None reads ``config["_company"]`` /
            ``config["_company_signal"]``.

    Returns:
        A list of up to `count` entity names, deduped and ordered by score.
        Empty list when no web backend is configured or every search fails
        or returns zero usable candidates.
    """
    if count < 1:
        return []
    if not _has_backend(config):
        _log("No web search backend available, skipping competitor discovery")
        return []

    date_range = dates.get_date_range(lookback_days, as_of_date=as_of_date)
    historical_window = date_range if as_of_date and date_range[1] < dates.get_date_range(0)[1] else None
    company_items: list[dict] = []
    exa_names: list[str] = []
    exa_key = grounding.exa_api_key(config)
    if (
        exa_key
        and not historical_window
        and env.web_backend(config) in ("auto", "exa")
        and _topic_is_company(config, is_company)
    ):
        company_items = _exa_competitor_items(topic, count, exa_key)
        exa_names = _discovered_names(topic, count, company_items, [])
        if len(exa_names) >= count:
            _log(
                f"Discovered {len(exa_names)} competitor(s) for {topic!r} "
                f"via Exa company search: {exa_names}"
            )
            return exa_names

    queries = _queries_for(topic)
    results_by_query: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=min(len(queries), MAX_DISCOVERY_WORKERS)) as executor:
        futures = {
            executor.submit(grounding.web_search, query, date_range, config): label
            for label, query in queries.items()
        }
        for future in as_completed(futures):
            label = futures[future]
            try:
                items, artifact = future.result()
                if historical_window and artifact.get("label") == "keyless":
                    # A configured provider may fall back to HTML without either date bound.
                    items = [item for item in items if grounding._in_date_range(
                        grounding._normalize_date(item.get("date")), historical_window,
                    )]
                results_by_query[label] = list(items)
            except Exception as exc:
                _log(f"Search failed for {label}: {exc}")

    # First-seen breaks frequency ties. Keep declared query order and each
    # provider's result order, regardless of when the workers finish.
    collected = [item for label in queries for item in results_by_query.get(label, [])]
    if historical_window:
        collected = [
            item for item in collected if not grounding._known_date_out_of_range(
                grounding._normalize_date(item.get("date")), historical_window,
            )
        ]
    searches_run = len(results_by_query)
    entities = _discovered_names(topic, count, company_items, collected, historical_window)
    if not entities:
        if not collected and not exa_names:
            _log(
                f"No SERP results for {topic!r} across "
                f"{searches_run}/{len(queries)} queries"
            )
        return []

    source = "Exa company search and " if exa_names else ""
    _log(
        f"Discovered {len(entities)} competitor(s) for {topic!r} "
        f"from {source}{searches_run}/{len(queries)} queries: {entities}"
    )
    return entities
