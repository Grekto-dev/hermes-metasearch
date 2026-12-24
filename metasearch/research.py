"""Deep research: search in rounds, read the best pages, return the passages that answer."""

from __future__ import annotations

import datetime as dt
import re
import time
from dataclasses import dataclass, field

from .engine import Engine, Outcome
from .extract import Extractor, Page
from .fusion import Document
from .planner import fold, tokens
from .providers import Context

READ = {"standard": 5, "deep": 9}
PASSAGE = 900


@dataclass
class Source:
    document: Document
    page: Page | None = None
    passages: list[tuple[float, str]] = field(default_factory=list)


@dataclass
class Report:
    outcome: Outcome
    sources: list[Source]
    coverage: list[dict]
    seconds: float


def chunks(text: str, size: int = PASSAGE) -> list[str]:
    """Paragraph-aligned pieces of about *size* characters."""
    out, current = [], ""
    for block in re.split(r"\n\s*\n|\n(?=#)", text):
        block = re.sub(r"[ \t]+", " ", block).strip()
        while len(block) > size * 1.4:
            cut = max(block.rfind(". ", 0, size), block.rfind("; ", 0, size))
            cut = cut + 1 if cut > size // 2 else size
            if current:
                out.append(current)
                current = ""
            out.append(block[:cut].strip())
            block = block[cut:].strip()
        if len(current) + len(block) > size and current:
            out.append(current)
            current = block
        else:
            current = f"{current}\n{block}".strip()
    if current:
        out.append(current)
    return [c for c in out if len(c) >= 80]


def with_facets(chosen: list[Document], pool: list[Document], queries: list[str], limit: int, each: int = 2) -> list[Document]:
    """Keep room for every sub-question: the main ranking favours pages about the whole and would crowd out its parts."""
    kept, places = list(chosen), {id(d) for d in chosen}
    reserved: list[Document] = []
    for query in queries:
        ranks = {id(d): min(h.rank for h in d.hits if h.query == query) for d in pool if any(h.query == query for h in d.hits)}
        present = sum(ranks.get(id(d), 99) <= 5 for d in kept + reserved)
        support = {id(d): sum(h.query == query for h in d.hits) for d in pool}
        for doc in sorted((d for d in pool if id(d) in ranks and id(d) not in places), key=lambda d: (-support[id(d)], ranks[id(d)], -d.prior))[: max(0, each - present)]:
            doc.hits[0].extra["facet"] = query
            places.add(id(doc))
            reserved.append(doc)
    return kept[: max(limit // 2, limit - len(reserved))] + reserved if reserved else kept


def _overlap(text: str, terms: set[str]) -> float:
    words = tokens(fold(text))
    return len(terms & set(words)) / max(1, len(terms)) if words else 0.0


def research(engine: Engine, extractor: Extractor, ctx: Context, question: str, *, queries: list[str] | None = None, depth: str = "deep",
             limit: int = 12, after: str | None = None, domains: list[str] | None = None, chars: int = 14000) -> Report:
    started = time.monotonic()
    outcome = engine.search(question, ctx, limit=limit, depth=depth, variants=queries, after=after, domains=domains)
    documents = with_facets(outcome.documents, outcome.pool, queries or [], limit)
    reserved = [d for d in documents if d.extra.get("facet")]
    general = [d for d in documents if not d.extra.get("facet")]
    to_read = (general[: max(3, READ[depth] - len(reserved))] + reserved)[: READ[depth] + 3]
    addresses = [str(d.extra.get("oa_url") or d.url) if d.source_type == "scholarly" else d.url for d in to_read]
    pages = extractor.read_many(addresses, ctx, 25) if not engine.interrupted() else []
    read = {id(d): p for d, p in zip(to_read, pages, strict=False)}

    facets = [question, *(queries or [])[:5]]
    facet_terms = [{t for t in tokens(fold(f)) if len(t) > 2} for f in facets]
    candidates: list[tuple[Document, str]] = []
    for doc in documents:
        page = read.get(id(doc))
        pieces = chunks(page.text[:400_000]) if page and page.text else []
        if not pieces:
            pieces = [doc.snippet] if len(doc.snippet) >= 80 else []
        # Cheap lexical cut per page; the cross-encoder judges the survivors.
        pieces = sorted(dict.fromkeys(pieces), key=lambda c: -max(_overlap(c, t) for t in facet_terms))[:7]
        candidates += [(doc, piece) for piece in pieces]
    scores = [[0.0] * len(facets) for _ in candidates]
    for column, facet in enumerate(facets):
        chosen = sorted(range(len(candidates)), key=lambda i: -_overlap(candidates[i][1], facet_terms[column]))[: 60 if column == 0 else 18]
        values = engine.helper.rerank(ctx.client, facet, [f"{candidates[i][0].title}\n{candidates[i][1]}" for i in chosen], timeout=20)
        for position, i in enumerate(chosen):
            scores[i][column] = values[position] if values else _overlap(candidates[i][1], facet_terms[column])

    sources = {id(d): Source(d, read.get(id(d))) for d in documents}
    order = sorted(range(len(candidates)), key=lambda i: -max(scores[i]))
    spent = 0
    for i in order:
        doc, piece = candidates[i]
        source = sources[id(doc)]
        if len(source.passages) >= 3 or max(scores[i]) < 0.12 or spent + len(piece) > chars:
            continue
        source.passages.append((max(scores[i]), piece))
        spent += len(piece)

    coverage = []
    for column, facet in enumerate(facets):
        supporting = {id(candidates[i][0]) for i in range(len(candidates)) if scores[i][column] >= 0.45}
        coverage.append({"question": facet, "sources": len(supporting)})
    ranked = sorted(sources.values(), key=lambda s: -(max((p[0] for p in s.passages), default=0) + 0.5 * s.document.score))
    return Report(outcome, ranked, coverage, time.monotonic() - started)


def today() -> str:
    return dt.date.today().isoformat()
