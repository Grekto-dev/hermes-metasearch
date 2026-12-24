"""Search provider adapters. Free routes only, unless a key's own plan is free or ``allow_paid`` is set.

Every adapter is a plain synchronous function ``(Request, Context) -> ProviderReply`` that raises
``ProviderError``. They only touch fixed vendor hosts and loopback (SearXNG).
"""

from __future__ import annotations

import datetime as dt
import email.utils
import html
import json
import re
import time
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx

from .models import Hit, ProviderError, ProviderReply, Request

USER_AGENT = "hermes-agent"
_SESSION_ID = uuid.uuid4().hex  # Parallel's free tier wants one; random per process, never stored


@dataclass
class Context:
    """Per-search credentials and endpoints, resolved on the caller's thread."""

    client: httpx.Client
    keys: dict[str, str] = field(default_factory=dict)
    searxng_url: str = ""
    nous_origin: str = ""
    nous_token: str = ""


# ── shared helpers ───────────────────────────────────────────────────────────

_TAG = re.compile(r"<[^>]+>")


def clean(text: object) -> str:
    """Collapse whitespace and drop markup that search snippets carry."""
    value = html.unescape(_TAG.sub(" ", str(text or "")))
    return re.sub(r"\s+", " ", value).strip()


def iso_date(value: object) -> str | None:
    text = str(value or "").strip()
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", text)
    if not match and text:
        try:
            parsed = email.utils.parsedate_to_datetime(text)
            return parsed.date().isoformat()
        except (TypeError, ValueError):
            return f"{text}-01-01" if re.fullmatch(r"(19|20)\d{2}", text) else None
    if not match:
        return None
    try:
        return dt.date(*map(int, match.groups())).isoformat()
    except ValueError:
        return None


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("retry-after", "")
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        return max(0.0, email.utils.parsedate_to_datetime(raw).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def _raise_for(response: httpx.Response) -> None:
    code = response.status_code
    if code < 400:
        return
    kind = {401: "auth", 402: "quota", 403: "blocked", 408: "timeout", 429: "rate_limit"}.get(
        code, "bad_request" if code < 500 else "error"
    )
    detail = clean(response.text)[:200]
    raise ProviderError(f"HTTP {code}: {detail}", kind, _retry_after(response))


def _call(ctx: Context, method: str, url: str, *, timeout: float, **kwargs) -> httpx.Response:
    headers = {"User-Agent": USER_AGENT, **(kwargs.pop("headers", None) or {})}
    try:
        response = ctx.client.request(method, url, headers=headers, timeout=timeout, **kwargs)
    except httpx.TimeoutException as exc:
        raise ProviderError(f"timed out after {timeout:.0f}s", "timeout") from exc
    except httpx.HTTPError as exc:
        raise ProviderError(f"request failed: {type(exc).__name__}", "error") from exc
    _raise_for(response)
    return response


def _json(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderError("response was not JSON", "error") from exc
    return data if isinstance(data, dict) else {"results": data}


_RATE_WORDS = ("rate limit", "too many requests", "quota", "free tier limit", "429")


def mcp_call(ctx: Context, url: str, tool: str, arguments: dict, timeout: float) -> str:
    """One MCP ``tools/call`` over plain JSON or SSE; returns the first text item."""
    response = _call(
        ctx, "POST", url, timeout=timeout,
        headers={"Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
    )
    body = response.content.decode("utf-8", "replace")
    candidates = [body.strip()] + [line[5:].strip() for line in re.split(r"\r\n|\r|\n", body) if line.startswith("data:")]
    for candidate in candidates:
        if not candidate.startswith("{"):
            continue
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if data.get("error"):
            message = str((data["error"] or {}).get("message") or data["error"])
            raise ProviderError(message[:200], "rate_limit" if any(w in message.lower() for w in _RATE_WORDS) else "error")
        result = data.get("result") or {}
        text = "\n".join(c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict))
        if result.get("isError"):
            raise ProviderError(clean(text)[:200], "rate_limit" if any(w in text.lower() for w in _RATE_WORDS) else "error")
        if text:
            return text
    raise ProviderError("empty MCP answer", "error")


def _host_filter_text(req: Request) -> str:
    return " Only pages hosted on: " + ", ".join(req.include_domains) + "." if req.include_domains else ""


# ── general web indexes ──────────────────────────────────────────────────────

_EXA_FIELD = re.compile(r"^(Title|URL|Published|Author|Highlights):\s?(.*)$")


def parse_exa_text(text: str) -> list[dict]:
    rows = []
    for block in re.split(r"\n---\n", text):
        row: dict[str, str] = {}
        lines: list[str] = []
        body = False
        for line in block.splitlines():
            match = None if body else _EXA_FIELD.match(line.strip())
            if match:
                name, value = match.groups()
                if name == "Highlights":
                    body = True
                    if value:
                        lines.append(value)
                else:
                    row[name.lower()] = "" if value.strip() == "N/A" else value.strip()
            elif body:
                lines.append(line)
        if row.get("url"):
            row["highlights"] = "\n".join(lines).strip()
            rows.append(row)
    return rows


def exa(req: Request, ctx: Context) -> ProviderReply:
    key = ctx.keys.get("EXA_API_KEY")
    if key:
        payload: dict = {
            "query": req.query, "numResults": 10, "type": "auto",  # results beyond 10 are billed apart
            "contents": {"highlights": True},
        }
        if req.include_domains:
            payload["includeDomains"] = req.include_domains
        if req.exclude_domains:
            payload["excludeDomains"] = req.exclude_domains
        if req.after:
            payload["startPublishedDate"] = f"{req.after}T00:00:00.000Z"
        data = _json(_call(ctx, "POST", "https://api.exa.ai/search", timeout=req.timeout, headers={"x-api-key": key}, json=payload))
        rows = [
            {"url": r.get("url", ""), "title": r.get("title") or "", "published": r.get("publishedDate"),
             "highlights": " … ".join(r.get("highlights") or [])}
            for r in data.get("results") or []
        ]
    else:
        # The bare query ranks best; an objective trades relevance for more primary sources (docs/RESULTADOS.md).
        text = mcp_call(ctx, "https://mcp.exa.ai/mcp", "web_search_exa", {
            "query": req.query, "objective": ((req.objective or req.query) + _host_filter_text(req))[:4000],
            "numResults": min(max(req.limit, 10), 25),
        }, req.timeout)
        rows = parse_exa_text(text)
    return ProviderReply([
        Hit(r["url"], clean(r.get("title")), clean(r.get("highlights")), iso_date(r.get("published")), "exa", "exa", i, req.query)
        for i, r in enumerate(rows, 1)
    ])


def parallel(req: Request, ctx: Context) -> ProviderReply:
    # Its queries accept bare "site:" but never quoted phrases; related phrasings share one call.
    queries = [q.replace('"', "") for q in [req.query, *req.variants][:3]]
    if req.include_domains:
        queries = [f"{queries[0]} site:{d}" for d in req.include_domains[:3]]
    text = mcp_call(ctx, "https://search.parallel.ai/mcp", "web_search", {
        "objective": (req.objective or req.query) + _host_filter_text(req), "search_queries": queries, "session_id": _SESSION_ID,
    }, req.timeout)
    try:
        rows = json.loads(text).get("results") or []
    except (json.JSONDecodeError, AttributeError) as exc:
        raise ProviderError("unexpected payload", "error") from exc
    return ProviderReply([
        Hit(r.get("url") or "", clean(r.get("title")), clean(" … ".join(r.get("excerpts") or [])), iso_date(r.get("publish_date")),
            "parallel", "parallel", i, req.query)
        for i, r in enumerate(rows, 1)
    ])


def perplexity(req: Request, ctx: Context) -> ProviderReply:
    """Search API. Default route: the free fast search Nous serves to any signed-in Hermes profile."""
    payload: dict = {
        "query": [req.query, *req.variants][:4] if req.variants else req.query,
        "max_results": min(max(req.limit, 10), 20), "search_context_size": "low",
    }
    if req.include_domains:
        payload["search_domain_filter"] = req.include_domains[:20]
    elif req.exclude_domains:
        payload["search_domain_filter"] = [f"-{d}" for d in req.exclude_domains[:20]]
    if req.after:
        year, month, day = req.after.split("-")
        payload["search_after_date_filter"] = f"{int(month)}/{int(day)}/{year}"
    if ctx.nous_origin:
        url, token = f"{ctx.nous_origin.rstrip('/')}/search", ctx.nous_token
        payload["search_type"] = "fast"
    else:
        url, token = "https://api.perplexity.ai/search", ctx.keys["PERPLEXITY_API_KEY"]
    response = _call(ctx, "POST", url, timeout=req.timeout, headers={"Authorization": f"Bearer {token}"}, json=payload)
    rows = _json(response).get("results") or []
    reply = ProviderReply([
        Hit(r.get("url") or "", clean(r.get("title")), clean(r.get("snippet")), iso_date(r.get("date")), "perplexity", "perplexity",
            i, req.query, {"updated": iso_date(r.get("last_updated"))})
        for i, r in enumerate(rows, 1)
    ])
    _quota_headers(response, reply, reset_ms=True)
    return reply


def _quota_headers(response: httpx.Response, reply: ProviderReply, *, cost: int = 1, reset_ms: bool = False, reset_relative: bool = False) -> None:
    def number(name: str) -> int | None:
        try:
            return int(float(response.headers[name]))
        except (KeyError, ValueError):
            return None

    remaining, limit, reset = (number(f"x-ratelimit-{part}") for part in ("remaining", "limit", "reset"))
    if remaining is not None:
        reply.quota_remaining = remaining // cost
    if limit is not None:
        reply.quota_limit = limit // cost
    if reset is not None:
        reply.quota_reset = time.time() + reset if reset_relative else reset / 1000 if reset_ms else float(reset)


def keenable(req: Request, ctx: Context) -> ProviderReply:
    payload: dict = {"query": req.query, "max_results": min(max(req.limit, 10), 20), "snippet_max_length": 1200}
    if req.objective:
        payload["objective"] = req.objective[:1000]
    if req.after:
        payload["published_after"] = req.after
    if len(req.include_domains) == 1:
        payload["site"] = req.include_domains[0]
    elif req.exclude_domains:
        payload["exclude_domains"] = req.exclude_domains[:20]
    key = ctx.keys.get("KEENABLE_API_KEY")
    url = "https://api.keenable.ai/v1/search" + ("" if key else "/public")
    headers = {"X-API-Key": key} if key else {"X-Keenable-Title": USER_AGENT}
    rows = _json(_call(ctx, "POST", url, timeout=req.timeout, headers=headers, json=payload)).get("results") or []
    return ProviderReply([
        Hit(r.get("url") or "", clean(r.get("title")), clean(r.get("snippet") or r.get("description")), iso_date(r.get("published_at")),
            "keenable", "keenable", i, req.query)
        for i, r in enumerate(rows, 1)
    ])


def tinyfish(req: Request, ctx: Context) -> ProviderReply:
    query = req.query
    if req.include_domains:
        query += " " + " OR ".join(f"site:{d}" for d in req.include_domains[:4])
    params = {"query": query}
    if req.lang == "pt":
        params.update(location="BR", language="pt")
    rows = _json(_call(ctx, "GET", "https://api.search.tinyfish.ai", timeout=req.timeout,
                       headers={"X-API-Key": ctx.keys["TINYFISH_API_KEY"]}, params=params)).get("results") or []
    return ProviderReply([
        Hit(r.get("url") or "", clean(r.get("title")), clean(r.get("snippet")), iso_date(r.get("date")), "tinyfish", "tinyfish", i, req.query)
        for i, r in enumerate(rows, 1)
    ])


def tavily(req: Request, ctx: Context) -> ProviderReply:
    payload: dict = {"query": req.query[:400], "max_results": min(max(req.limit, 10), 20), "search_depth": "basic"}
    if req.include_domains:
        payload["include_domains"] = req.include_domains
    if req.exclude_domains:
        payload["exclude_domains"] = req.exclude_domains
    if req.after:
        payload["start_date"] = req.after
    if req.news:
        payload["topic"] = "news"
    key = ctx.keys.get("TAVILY_API_KEY")
    headers = {"Authorization": f"Bearer {key}"} if key else {"X-Tavily-Access-Mode": "keyless", "X-Client-Name": USER_AGENT}
    rows = _json(_call(ctx, "POST", "https://api.tavily.com/search", timeout=req.timeout, headers=headers, json=payload)).get("results") or []
    return ProviderReply([
        Hit(r.get("url") or "", clean(r.get("title")), clean(r.get("content")), iso_date(r.get("published_date")), "tavily", "tavily", i, req.query)
        for i, r in enumerate(rows, 1)
    ])


def brave(req: Request, ctx: Context) -> ProviderReply:
    query = req.query + (" " + " OR ".join(f"site:{d}" for d in req.include_domains[:4]) if req.include_domains else "")
    params: dict = {"q": query[:400], "count": min(max(req.limit, 10), 20)}
    if req.lang == "pt":
        params.update(country="BR", search_lang="pt-br")
    if req.after:
        params["freshness"] = f"{req.after}to{dt.date.today().isoformat()}"
    data = _json(_call(ctx, "GET", "https://api.search.brave.com/res/v1/web/search", timeout=req.timeout,
                       headers={"X-Subscription-Token": ctx.keys["BRAVE_SEARCH_API_KEY"], "Accept": "application/json"}, params=params))
    return ProviderReply([
        Hit(r.get("url") or "", clean(r.get("title")), clean(r.get("description")), iso_date(r.get("page_age")), "brave", "brave", i, req.query)
        for i, r in enumerate((data.get("web") or {}).get("results") or [], 1)
    ])


def _searxng(req: Request, ctx: Context, engines: str, name: str) -> ProviderReply:
    query = req.query
    if req.include_domains:
        query += " " + " OR ".join(f"site:{d}" for d in req.include_domains[:3])
    params = {"q": query, "format": "json", "engines": engines, "language": {"pt": "pt-BR", "en": "en", "es": "es"}.get(req.lang, "all")}
    data = _json(_call(ctx, "GET", f"{ctx.searxng_url.rstrip('/')}/search", timeout=req.timeout, params=params))
    rows = data.get("results") or []
    dead = [entry[0] for entry in data.get("unresponsive_engines") or [] if entry]
    if not rows and dead:
        raise ProviderError("engines unavailable: " + ", ".join(dead), "rate_limit", 900)
    return ProviderReply([
        Hit(r.get("url") or "", clean(r.get("title")), clean(r.get("content")), iso_date(r.get("publishedDate")), name,
            "+".join(sorted(r.get("engines") or [r.get("engine") or name])), i, req.query)
        for i, r in enumerate(rows, 1)
    ])


def searxng(req: Request, ctx: Context) -> ProviderReply:
    return _searxng(req, ctx, "duckduckgo,yahoo", "searxng")


def searxng_news(req: Request, ctx: Context) -> ProviderReply:
    return _searxng(req, ctx, "duckduckgo news,bing news", "searxng_news")


# ── vertical indexes ─────────────────────────────────────────────────────────

def _abstract(index: dict | None, cap: int = 1200) -> str:
    """OpenAlex ships abstracts as an inverted index."""
    if not index:
        return ""
    words = sorted((pos, word) for word, positions in index.items() for pos in positions)
    return " ".join(word for _, word in words)[:cap]


def openalex(req: Request, ctx: Context) -> ProviderReply:
    filters = ["has_abstract:true"]
    if req.after:
        filters.append(f"from_publication_date:{req.after}")
    params = {
        "search": req.query, "filter": ",".join(filters), "per-page": min(max(req.limit, 10), 25),
        "select": "id,doi,title,publication_date,cited_by_count,type,language,primary_location,best_oa_location,abstract_inverted_index,authorships",
    }
    if key := ctx.keys.get("OPENALEX_API_KEY"):
        params["api_key"] = key
    response = _call(ctx, "GET", "https://api.openalex.org/works", timeout=req.timeout, params=params)
    hits = []
    for i, r in enumerate(_json(response).get("results") or [], 1):
        location = r.get("primary_location") or {}
        open_copy = r.get("best_oa_location") or {}
        url = location.get("landing_page_url") or r.get("doi") or r.get("id") or ""
        authors = [((a.get("author") or {}).get("display_name") or "") for a in (r.get("authorships") or [])[:3]]
        hits.append(Hit(url, clean(r.get("title")), clean(_abstract(r.get("abstract_inverted_index"))), iso_date(r.get("publication_date")),
                        "openalex", "openalex", i, req.query, {
                            "doi": (r.get("doi") or "").removeprefix("https://doi.org/") or None, "citations": r.get("cited_by_count"),
                            "venue": ((location.get("source") or {}).get("display_name")), "authors": [a for a in authors if a],
                            "oa_url": open_copy.get("pdf_url") or open_copy.get("landing_page_url"), "scholarly": True}))
    reply = ProviderReply(hits)
    _quota_headers(response, reply, cost=10, reset_relative=True)
    return reply


def semanticscholar(req: Request, ctx: Context) -> ProviderReply:
    params = {"query": re.sub(r"[-\"]", " ", req.query), "limit": min(max(req.limit, 10), 25),
              "fields": "title,url,abstract,publicationDate,year,citationCount,venue,externalIds,openAccessPdf"}
    if req.after:
        params["publicationDateOrYear"] = f"{req.after}:"
    key = ctx.keys.get("SEMANTIC_SCHOLAR_API_KEY")
    rows = _json(_call(ctx, "GET", "https://api.semanticscholar.org/graph/v1/paper/search", timeout=req.timeout,
                       headers={"x-api-key": key} if key else {}, params=params)).get("data") or []
    hits = []
    for i, r in enumerate(rows, 1):
        ids = r.get("externalIds") or {}
        url = f"https://arxiv.org/abs/{ids['ArXiv']}" if ids.get("ArXiv") else f"https://doi.org/{ids['DOI']}" if ids.get("DOI") else r.get("url") or ""
        hits.append(Hit(url, clean(r.get("title")), clean(r.get("abstract"))[:1200], iso_date(r.get("publicationDate") or r.get("year")),
                        "semanticscholar", "semanticscholar", i, req.query,
                        {"doi": ids.get("DOI"), "citations": r.get("citationCount"), "venue": r.get("venue") or None,
                         "oa_url": (r.get("openAccessPdf") or {}).get("url") or None, "scholarly": True}))
    return ProviderReply(hits)


def europepmc(req: Request, ctx: Context) -> ProviderReply:
    query = req.query + (f" AND FIRST_PDATE:[{req.after} TO 2100-01-01]" if req.after else "")
    data = _json(_call(ctx, "GET", "https://www.ebi.ac.uk/europepmc/webservices/rest/search", timeout=req.timeout,
                       params={"query": query, "format": "json", "resultType": "core", "pageSize": min(max(req.limit, 10), 25)}))
    hits = []
    for i, r in enumerate((data.get("resultList") or {}).get("result") or [], 1):
        doi, pmid = r.get("doi"), r.get("pmid")
        url = f"https://doi.org/{doi}" if doi else f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else f"https://europepmc.org/article/{r.get('source')}/{r.get('id')}"
        hits.append(Hit(url, clean(r.get("title")), clean(r.get("abstractText"))[:1200], iso_date(r.get("firstPublicationDate")), "europepmc",
                        "europepmc", i, req.query, {
                            "doi": doi, "citations": r.get("citedByCount"), "venue": ((r.get("journalInfo") or {}).get("journal") or {}).get("title"),
                            "oa_url": f"https://europepmc.org/articles/{r['pmcid']}" if r.get("pmcid") else None, "scholarly": True}))
    return ProviderReply(hits)


def arxiv(req: Request, ctx: Context) -> ProviderReply:
    words = re.findall(r"\w+", req.query)[:10]
    body = _call(ctx, "GET", "https://export.arxiv.org/api/query", timeout=req.timeout,
                 params={"search_query": " AND ".join(f"all:{w}" for w in words), "max_results": min(req.limit, 15)}).content
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise ProviderError("invalid Atom feed", "error") from exc
    ns = {"a": "http://www.w3.org/2005/Atom"}
    return ProviderReply([
        Hit(re.sub(r"v\d+$", "", (e.findtext("a:id", "", ns)).replace("http://", "https://")), clean(e.findtext("a:title", "", ns)),
            clean(e.findtext("a:summary", "", ns))[:1200], iso_date(e.findtext("a:published", "", ns)), "arxiv", "arxiv", i, req.query,
            {"venue": "arXiv", "scholarly": True})
        for i, e in enumerate(root.findall("a:entry", ns), 1)
    ])


def stackexchange(req: Request, ctx: Context) -> ProviderReply:
    site = "pt.stackoverflow" if req.lang == "pt" else "stackoverflow"
    data = _json(_call(ctx, "GET", "https://api.stackexchange.com/2.3/search/advanced", timeout=req.timeout,
                       params={"order": "desc", "sort": "relevance", "q": req.query, "site": site, "pagesize": min(req.limit, 10), "filter": "withbody"}))
    reply = ProviderReply([
        Hit(r.get("link") or "", clean(r.get("title")), clean(r.get("body"))[:900],
            dt.datetime.fromtimestamp(r["creation_date"], dt.UTC).date().isoformat() if r.get("creation_date") else None,
            "stackexchange", "stackexchange", i, req.query, {"votes": r.get("score"), "answered": r.get("is_answered")})
        for i, r in enumerate(data.get("items") or [], 1)
    ])
    reply.quota_remaining, reply.quota_limit = data.get("quota_remaining"), data.get("quota_max")
    return reply


def github(req: Request, ctx: Context) -> ProviderReply:
    response = _call(ctx, "GET", "https://api.github.com/search/repositories", timeout=req.timeout,
                     headers={"Accept": "application/vnd.github+json"}, params={"q": req.query[:250], "per_page": min(req.limit, 10)})
    return ProviderReply([
        Hit(r.get("html_url") or "", clean(r.get("full_name")), clean(r.get("description")), iso_date(r.get("pushed_at")), "github", "github", i,
            req.query, {"stars": r.get("stargazers_count")})
        for i, r in enumerate(_json(response).get("items") or [], 1)
    ])


def wikipedia(req: Request, ctx: Context) -> ProviderReply:
    lang = req.lang or "en"
    data = _json(_call(ctx, "GET", f"https://{lang}.wikipedia.org/w/api.php", timeout=req.timeout, params={
        "action": "query", "list": "search", "srsearch": req.query, "format": "json", "srlimit": min(req.limit, 6)}))
    return ProviderReply([
        Hit(f"https://{lang}.wikipedia.org/wiki/{quote(r['title'].replace(' ', '_'))}", r["title"], clean(r.get("snippet")), None,
            "wikipedia", "wikipedia", i, req.query)
        for i, r in enumerate((data.get("query") or {}).get("search") or [], 1)
    ])


# ── registry ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Spec:
    """Static facts about one provider; live state is in the ledger."""

    name: str
    run: Callable[[Request, Context], ProviderReply]
    family: str  # index family, so correlated engines do not count as independent votes
    weight: float  # prior trust in its ranking (tuned on the dev set)
    free: str  # human description of the free allowance
    key: str = ""  # env var that raises limits or enables it
    needs_key: bool = False
    daily: int | None = None  # soft budget per day when the API reports none
    monthly: int | None = None
    vertical: str = ""  # "", academic, medical, tech, news, reference
    multi_query: bool = False  # accepts several phrasings in one call
    timeout: float = 10.0


SPECS: dict[str, Spec] = {s.name: s for s in (
    Spec("exa", exa, "exa", 2.0, "anonymous MCP tier; US$10/month (about 1 400 searches) with a free key", "EXA_API_KEY"),
    Spec("parallel", parallel, "parallel", 1.0, "anonymous MCP tier", multi_query=True),
    Spec("perplexity", perplexity, "perplexity", 1.0, "free fast search through the Nous login", multi_query=True),
    Spec("keenable", keenable, "keenable", 0.8, "anonymous per-IP tier; 100 000/month with a free key", "KEENABLE_API_KEY"),
    Spec("searxng", searxng, "bing", 0.4, "self-hosted, no quota", timeout=7.0),
    Spec("tinyfish", tinyfish, "tinyfish", 0.8, "free with a key", "TINYFISH_API_KEY", needs_key=True),
    Spec("tavily", tavily, "tavily", 0.8, "1 000 credits/month with a free key", "TAVILY_API_KEY", needs_key=True, monthly=1000),
    Spec("brave", brave, "brave", 0.8, "monthly credit with a key (card required)", "BRAVE_SEARCH_API_KEY", needs_key=True, monthly=1000),
    Spec("searxng_news", searxng_news, "bing", 0.4, "self-hosted, no quota", vertical="news", timeout=7.0),
    Spec("openalex", openalex, "openalex", 0.6, "about 100 searches/day; 1 000/day with a free key", "OPENALEX_API_KEY", daily=95, vertical="academic"),
    Spec("semanticscholar", semanticscholar, "s2", 0.5, "shared anonymous pool", "SEMANTIC_SCHOLAR_API_KEY", vertical="academic"),
    Spec("europepmc", europepmc, "epmc", 0.5, "open", vertical="medical"),
    Spec("arxiv", arxiv, "arxiv", 0.5, "open, slow", vertical="academic", timeout=9.0),
    Spec("stackexchange", stackexchange, "se", 0.5, "300 requests/day", daily=280, vertical="tech"),
    Spec("github", github, "github", 0.4, "10 searches/minute", vertical="tech"),
    Spec("wikipedia", wikipedia, "wikipedia", 0.4, "open", vertical="reference"),
)}
