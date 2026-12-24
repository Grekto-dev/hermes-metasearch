"""Merge, deduplicate, score and diversify provider rows."""

from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from . import authority
from .models import Hit
from .planner import Plan, fold, tokens

_TRACKING = re.compile(r"^(utm_\w+|gclid|fbclid|msclkid|yclid|igshid|mc_[ce]id|ref|ref_src|source|amp|cmpid|ocid|smid|srsltid|_ga|spm|share|trk)$", re.I)
_DOI = re.compile(r"(10\.\d{4,9}/[^\s?#]+)", re.I)
_ARXIV = re.compile(r"arxiv\.org/(?:abs|pdf|html)/([a-z-]+/\d{7}|\d{4}\.\d{4,5})", re.I)
_MONTHS = {m: i for i, group in enumerate(
    ["jan", "fev feb", "mar", "abr apr", "mai may", "jun", "jul", "ago aug", "set sep", "out oct", "nov", "dez dec"], 1) for m in group.split()}


def canonical_url(url: str) -> str:
    """Key under which the same document from different indexes meets."""
    text = url.strip()
    if match := _ARXIV.search(text):
        return f"arxiv:{match.group(1).lower()}"
    parts = urlsplit(text)
    host = authority.host_of(text)
    if host in ("doi.org", "dx.doi.org", "oadoi.org") and (match := _DOI.search(unquote(parts.path))):
        return f"doi:{match.group(1).lower().rstrip('/')}"
    path = re.sub(r"/(index|default)\.(html?|php|aspx?)$", "/", unquote(parts.path))
    path = re.sub(r"(/amp)?/*$", "", re.sub(r"/{2,}", "/", path))
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query) if not _TRACKING.match(k)))
    return f"{host}{path}" + (f"?{query}" if query else "")


def tidy_url(url: str) -> str:
    """URL shown to the agent: tracking parameters and fragments removed, otherwise untouched."""
    parts = urlsplit(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING.match(k)], doseq=True)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query if query != parts.query and len(query) < len(parts.query) else parts.query, ""))


def infer_date(url: str, snippet: str, today: dt.date) -> str | None:
    """Publication date from the URL path or a leading snippet date, when the index gave none."""
    match = re.search(r"/(20\d{2})[/-](\d{1,2}|[a-z]{3})[/-](\d{1,2})(?=[/\-_.]|$)", url.lower())
    if match:
        year, month, day = match.groups()
        found = _date(year, month if month.isdigit() else str(_MONTHS.get(month, 0)), day)
        if found and found <= today:
            return found.isoformat()
    head = snippet[:80].lower()
    match = re.search(r"(\d{1,2})[ºo]? (?:de )?([a-zç]{3})[a-zç]*\.? (?:de )?(20\d{2})", head)
    if match and match.group(2) in _MONTHS:
        found = _date(match.group(3), str(_MONTHS[match.group(2)]), match.group(1))
    elif match := re.search(r"\b([a-z]{3})[a-z]*\.? (\d{1,2}), (20\d{2})", head):
        found = _date(match.group(3), str(_MONTHS.get(match.group(1), 0)), match.group(2))
    elif match := re.search(r"\b(\d{2})/(\d{2})/(20\d{2})", head):
        found = _date(match.group(3), match.group(2), match.group(1))
    else:
        return None
    return found.isoformat() if found and found <= today else None


def _date(year: str, month: str, day: str) -> dt.date | None:
    try:
        return dt.date(int(year), int(month), int(day))
    except ValueError:
        return None


@dataclass
class Document:
    """One page, whatever number of indexes returned it."""

    key: str
    url: str
    title: str
    hits: list[Hit]
    published: str | None = None
    source_type: str = "other"
    prior: float = 0.5
    snippet: str = ""
    also_at: list[str] = field(default_factory=list)  # syndicated or duplicate copies
    relevance: float = 0.0
    fusion: float = 0.0
    freshness: float = 0.5
    score: float = 0.0
    vector: list[float] | None = None

    @property
    def providers(self) -> list[str]:
        return sorted({h.provider for h in self.hits})

    @property
    def host(self) -> str:
        return authority.host_of(self.url)

    @property
    def site(self) -> str:
        return authority.site_of(self.url)

    @property
    def extra(self) -> dict:
        merged: dict = {}
        for hit in self.hits:
            merged.update({k: v for k, v in hit.extra.items() if v not in (None, "", [])})
        return merged


def _overlap(text: str, terms: set[str]) -> float:
    return len(terms & set(tokens(fold(text)))) / len(terms) if terms else 0.0


def best_passage(text: str, terms: set[str], cap: int) -> str:
    """The *cap*-sized window of *text* that covers most query terms."""
    if len(text) <= cap:
        return text
    pieces = re.split(r"(?<=[.!?…])\s+", text)
    best, best_score, start = "", -1.0, 0
    while start < len(pieces):
        window, i = "", start
        while i < len(pieces) and len(window) + len(pieces[i]) + 1 <= cap:
            window = f"{window} {pieces[i]}".strip()
            i += 1
        window = window or pieces[start][:cap]
        score = _overlap(window, terms) - 0.01 * start + 0.1 * min(1, len(window) / cap)
        if score > best_score:
            best, best_score = ("… " if start else "") + window, score
        start += 1
    return best


def _titles_match(a: set[str], b: set[str]) -> bool:
    return len(a) >= 5 and len(b) >= 5 and len(a & b) / len(a | b) >= 0.85


def _shingles(text: str) -> set[int]:
    words = tokens(fold(text))
    return {hash(tuple(words[i:i + 6])) for i in range(len(words) - 5)}


def merge(hits: list[Hit], today: dt.date, subjects: set[str] = frozenset()) -> list[Document]:
    """Group by canonical URL, then fold copies of the same text into one document."""
    groups: dict[str, list[Hit]] = {}
    alias: dict[str, str] = {}
    for hit in hits:
        if not hit.url.startswith(("http://", "https://")) or not authority.host_of(hit.url):
            continue
        key = canonical_url(hit.url)
        doi = str(hit.extra.get("doi") or "").lower()
        if doi:  # a journal landing page and its DOI are one paper
            key = alias.setdefault(f"doi:{doi}", key if key.startswith("arxiv:") else f"doi:{doi}")
        groups.setdefault(alias.get(key, key), []).append(hit)

    documents = []
    for key, group in groups.items():
        lead = min(group, key=lambda h: h.rank)
        title = max((h.title for h in group), key=lambda t: (t not in ("", "N/A") and not t.startswith("http"), min(len(t), 90)), default="")
        source_type, prior = authority.classify(lead.url, any(h.extra.get("scholarly") for h in group), subjects)
        dates = Counter(h.published for h in group if h.published and h.published <= today.isoformat())
        doc = Document(key, tidy_url(lead.url), title, group, source_type=source_type, prior=prior)
        doc.snippet = max((h.snippet for h in group), key=len, default="")
        inferred = infer_date(lead.url, doc.snippet, today)
        doc.published = inferred if inferred and not dates else dates.most_common(1)[0][0] if dates else None
        documents.append(doc)

    documents.sort(key=lambda d: (-d.prior, -len(d.providers)))
    kept: list[tuple[Document, set[str], set[int]]] = []
    for doc in documents:
        title_words, grams = set(tokens(fold(doc.title))), _shingles(doc.snippet)
        for other, other_title, other_grams in kept:
            # Excerpts differ per index, so compare against the shorter one for the "same words" signal, and against
            # the longer one to tell a copy from a page that merely quotes the other.
            common = len(grams & other_grams) if len(grams) >= 25 and len(other_grams) >= 25 else 0
            inside = common / min(len(grams), len(other_grams)) if common else 0
            whole = common / max(len(grams), len(other_grams)) if common else 0
            same_title = _titles_match(title_words, other_title)
            scholarly = doc.source_type == other.source_type == "scholarly"
            if whole >= 0.6 or (same_title and (inside >= 0.3 or doc.host == other.host or scholarly)):
                other.also_at.append(doc.url)
                other.hits.extend(doc.hits)
                other.published = other.published or doc.published
                break
        else:
            kept.append((doc, title_words, grams))
    return [doc for doc, _, _ in kept]


# Votes of the side lists: they widen the pool, the plain question decides the order.
PASS_WEIGHT = {"official": 0.5, "variant": 0.5, "goal": 0.5, "follow-up": 0.6}


def rrf(documents: list[Document], weights: dict[str, float], families: dict[str, str], k: int = 3) -> None:
    """Weighted reciprocal-rank fusion. One vote per index family: its best list position counts in full,
    further phrasings from the same family add a quarter. The small *k* keeps each index's first places valuable: on the
    judged queries the indexes' own order carried more signal than any local re-ranker (docs/RESULTADOS.md)."""
    for doc in documents:
        votes: dict[str, list[float]] = {}
        for hit in doc.hits:
            votes.setdefault(families.get(hit.provider, hit.provider), []).append(
                weights.get(hit.provider, 0.7) * PASS_WEIGHT.get(hit.extra.get("pass", ""), 1.0) / (k + hit.rank))
        doc.fusion = sum(max(v) + 0.25 * (sum(v) - max(v)) for v in votes.values())
    top = max((d.fusion for d in documents), default=0) or 1
    for doc in documents:
        doc.fusion /= top


def lexical_relevance(plan: Plan, documents: list[Document]) -> None:
    """BM25 over title+snippet, used when the cross-encoder is unavailable. Scaled to 0..1."""
    query_terms = [t for q in [plan.query, *plan.variants[:1]] for t in dict.fromkeys(tokens(fold(q))) if len(t) > 2]
    corpus = [tokens(fold(f"{d.title} {d.title} {d.snippet}")) for d in documents]
    if not corpus or not query_terms:
        return
    average = sum(map(len, corpus)) / len(corpus) or 1
    frequency = Counter(t for words in corpus for t in set(words))
    raw = []
    for words in corpus:
        counts = Counter(words)
        raw.append(sum(
            math.log(1 + (len(corpus) - frequency[t] + 0.5) / (frequency[t] + 0.5)) * counts[t] * 2.2
            / (counts[t] + 1.2 * (0.25 + 0.75 * len(words) / average)) for t in query_terms if counts[t]))
    top = max(raw) or 1
    for doc, value in zip(documents, raw, strict=True):
        doc.relevance = value / top


def freshness(plan: Plan, documents: list[Document], today: dt.date) -> None:
    half_life = 21 if "news" in plan.intents else 150
    for doc in documents:
        if not doc.published:
            doc.freshness = 0.35
            continue
        age = max(0, (today - dt.date.fromisoformat(doc.published)).days)
        doc.freshness = 0.5 ** (age / half_life)


@dataclass(frozen=True)
class Weights:
    fusion: float = 1.0
    prior: float = 0.03  # source quality: a tie-breaker
    fresh: float = 0.08  # only for time-sensitive queries
    exact: float = 0.10  # quoted phrase present
    same_site: float = 0.06  # taken off per earlier result of the same site
    same_story: float = 0.03  # taken off per chosen result that says the same thing


def score(plan: Plan, documents: list[Document], w: Weights) -> None:
    for doc in documents:
        doc.score = w.fusion * doc.fusion + w.prior * doc.prior
        if plan.fresh:
            doc.score += w.fresh * doc.freshness
        if plan.phrases and all(fold(p) in fold(f"{doc.title} {doc.snippet}") for p in plan.phrases):
            doc.score += w.exact
        if doc.source_type == "low":
            doc.score -= 0.08


SAME_STORY = 0.965  # cosine of e5 vectors, which live in a narrow cone: unrelated pages already reach 0.80


def _similarity(a: Document, b: Document) -> float:
    return sum(x * y for x, y in zip(a.vector, b.vector, strict=True)) if a.vector and b.vector else 0.0


def fold_same_meaning(documents: list[Document]) -> list[Document]:
    """Fold copies whose excerpts share few exact words: near-identical meaning, or close meaning under the same title.
    Outlets that report one event in their own words stay apart, since they are independent confirmation."""
    kept: list[Document] = []
    for doc in documents:
        words = set(tokens(fold(doc.title)))
        for other in kept:
            near = _similarity(doc, other)
            titles = set(tokens(fold(other.title)))
            if near >= 0.98 or (near >= SAME_STORY and words and titles and len(words & titles) / len(words | titles) >= 0.6):
                primary = doc.prior > other.prior + 0.1
                if primary:  # show the original, keep the place the copy had earned
                    doc.score, doc.also_at = max(doc.score, other.score), [*doc.also_at, other.url, *other.also_at]
                    doc.hits.extend(other.hits)
                    kept[kept.index(other)] = doc
                else:
                    other.also_at += [doc.url, *doc.also_at]
                    other.hits.extend(doc.hits)
                break
        else:
            kept.append(doc)
    return kept


def diversify(plan: Plan, documents: list[Document], limit: int, w: Weights) -> list[Document]:
    """Greedy pick: best score minus penalties for repeating a site or a text already chosen."""
    pool = sorted(documents, key=lambda d: -d.score)
    chosen: list[Document] = []
    free_sites = bool(plan.include_domains) or plan.navigational
    pool = pool[: max(limit * 4, 40)]
    while pool and len(chosen) < limit:
        def value(doc: Document) -> float:
            repeat = 0 if free_sites else sum(doc.site == c.site for c in chosen)
            told = sum(_similarity(doc, c) >= SAME_STORY for c in chosen)
            return doc.score - w.same_site * repeat - w.same_story * told

        best = max(pool, key=value)
        pool.remove(best)
        chosen.append(best)
    return chosen
