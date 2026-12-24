"""Read whole pages: this machine first (no quota), then the free readers, best text wins."""

from __future__ import annotations

import concurrent.futures as cf
import contextvars
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from . import providers
from .helper import Helper
from .ledger import Ledger
from .models import ProviderError, ProviderReply
from .providers import Context, Spec, clean, iso_date

logger = logging.getLogger(__name__)
_WALL = re.compile(
    r"(enable javascript|javascript (is )?(required|disabled)|just a moment|checking your browser|verify(ing)? you are (a )?human|captcha|access denied|"
    r"verifica[cç][aã]o de seguran[cç]a|habilite o javascript|ative o javascript|acesso negado|request blocked|unusual traffic|are you a robot)", re.I)
GOOD_LENGTH = 600


@dataclass
class Page:
    url: str
    title: str = ""
    text: str = ""
    published: str | None = None
    via: str = ""
    error: str = ""


def usable_text(text: str) -> bool:
    return len(text) >= GOOD_LENGTH and not (len(text) < 2500 and _WALL.search(text))


# ── remote readers ───────────────────────────────────────────────────────────

def _parallel(url: str, ctx: Context, timeout: float) -> Page:
    import json

    text = providers.mcp_call(ctx, "https://search.parallel.ai/mcp", "web_fetch", {
        "urls": [url], "full_content": True, "objective": "Full page content", "session_id": providers._SESSION_ID}, timeout)
    data = json.loads(text)
    for row in data.get("results") or []:
        return Page(row.get("url") or url, clean(row.get("title")), row.get("full_content") or "\n\n".join(row.get("excerpts") or []),
                    iso_date(row.get("publish_date")), "parallel")
    reason = next((clean(e.get("error_type") or e.get("content")) for e in data.get("errors") or []), "no content")
    raise ProviderError(reason, "bad_request")


def _keenable(url: str, ctx: Context, timeout: float) -> Page:
    key = ctx.keys.get("KEENABLE_API_KEY")
    headers = {"X-API-Key": key} if key else {"X-Keenable-Title": providers.USER_AGENT}
    data = providers._json(providers._call(ctx, "GET", "https://api.keenable.ai/v1/fetch" + ("" if key else "/public"), timeout=timeout,
                                           headers=headers, params={"url": url}))
    return Page(data.get("url") or url, clean(data.get("title")), data.get("content") or "", iso_date(data.get("published_at")), "keenable")


def _exa(url: str, ctx: Context, timeout: float) -> Page:
    text = providers.mcp_call(ctx, "https://mcp.exa.ai/mcp", "web_fetch_exa", {"urls": [url], "maxCharacters": 40000}, timeout)
    title = re.search(r"^(?:# |Title: ?)(.+)$", text, re.M)
    return Page(url, clean(title.group(1)) if title else "", text, None, "exa")


def _tinyfish(url: str, ctx: Context, timeout: float) -> Page:
    data = providers._json(providers._call(ctx, "POST", "https://api.fetch.tinyfish.ai", timeout=timeout,
                                           headers={"X-API-Key": ctx.keys["TINYFISH_API_KEY"]}, json={"urls": [url], "format": "markdown"}))
    for row in data.get("results") or []:
        return Page(row.get("final_url") or url, clean(row.get("title")), str(row.get("text") or row.get("content") or ""), iso_date(row.get("published_date")), "tinyfish")
    raise ProviderError("no content", "bad_request")


@dataclass(frozen=True)
class Reader:
    name: str
    run: Callable[[str, Context, float], Page]
    key: str = ""


# Parallel and Exa share one small free allowance between reading and searching, where they are worth more: they come last.
READERS = (Reader("tinyfish", _tinyfish, "TINYFISH_API_KEY"), Reader("keenable", _keenable), Reader("parallel", _parallel), Reader("exa", _exa))


class Extractor:
    """*fetch* is the host's guarded GET: ``fetch(url, timeout) -> (status, headers, body)``; it refuses private
    addresses and never follows redirects, so every hop comes back here and is checked again."""

    def __init__(self, ledger: Ledger, helper: Helper, fetch: Callable[[str, float], tuple[int, dict, bytes]] | None, disabled: set[str] = frozenset(),
                 cache_minutes: float = 60):
        self.ledger, self.helper, self.fetch, self.disabled, self.cache_minutes = ledger, helper, fetch, set(disabled), cache_minutes

    def _local(self, url: str, ctx: Context) -> Page:
        if self.fetch is None:
            return Page(url, error="no local fetch")
        current = url
        for _ in range(6):
            status, headers, body = self.fetch(current, 15)
            headers = {k.lower(): v for k, v in headers.items()}
            if status in (301, 302, 303, 307, 308) and headers.get("location"):
                current = urljoin(current, headers["location"])
                if not current.startswith(("http://", "https://")):
                    return Page(url, error="redirect to a non-web address")
                continue
            if status >= 400:
                return Page(url, error=f"HTTP {status}")
            kind = headers.get("content-type", "")
            if kind.startswith(("text/plain", "text/markdown", "application/json")):
                return Page(current, "", body.decode("utf-8", "replace"), None, "local")
            data = self.helper.readable(ctx.client, current, kind, body)
            if data is None:
                return Page(url, error="local reader unavailable")
            return Page(current, data.get("title") or "", data.get("text") or "", iso_date(data.get("published")), "local")
        return Page(url, error="too many redirects")

    def read(self, url: str, ctx: Context, deadline: float) -> Page:
        key = self.ledger.key("page-v1", url)
        if self.cache_minutes and (stored := self.ledger.cache_get(key)):
            return Page(**stored)
        errors: list[str] = []
        best = Page(url)
        try:
            page = self._local(url, ctx)
        except Exception as exc:  # refused address, TLS failure, reset: the remote readers may still manage
            page = Page(url, error=str(exc)[:140] or type(exc).__name__)
        if page.error:
            errors.append(f"local: {page.error}")
        if usable_text(page.text):
            best = page
        else:
            if page.text and not _WALL.search(page.text):
                best = page
            for reader in (r for r in READERS if (not r.key or ctx.keys.get(r.key)) and r.name not in self.disabled):
                left = deadline - time.monotonic()
                if left < 2:
                    errors.append("time budget used")
                    break
                spec = Spec(f"{reader.name}_read", lambda *_: ProviderReply([]), reader.name, 0, "")
                if self.ledger.refusal(spec):
                    continue
                began = time.monotonic()
                try:
                    page = reader.run(url, ctx, min(25.0, left))
                    self.ledger.success(spec.name, ProviderReply([]), time.monotonic() - began)
                except ProviderError as exc:
                    # 4xx here is normally the page's own answer; only throttling says anything about the reader.
                    self.ledger.failure(spec.name, exc if exc.kind in ("rate_limit", "quota", "auth") else ProviderError(str(exc), "bad_request"))
                    errors.append(f"{reader.name}: {exc}"[:120])
                    continue
                except (KeyError, ValueError, TypeError) as exc:
                    errors.append(f"{reader.name}: unexpected answer ({type(exc).__name__})")
                    continue
                if len(page.text) > len(best.text) and not (len(page.text) < 2500 and _WALL.search(page.text)):
                    best = page
                if usable_text(page.text):
                    break
        if not best.text:
            best.error = "; ".join(errors) or "no readable content"
            return best
        best.error = ""
        if self.cache_minutes:
            self.ledger.cache_put(key, best.__dict__, self.cache_minutes * 60)
        return best

    def read_many(self, urls: list[str], ctx: Context, budget: float = 60) -> list[Page]:
        deadline = time.monotonic() + budget
        with cf.ThreadPoolExecutor(max_workers=min(8, max(1, len(urls))), thread_name_prefix="metasearch-read") as executor:
            futures = [executor.submit(contextvars.copy_context().run, self.read, u, ctx, deadline) for u in urls]
            pages = []
            for url, future in zip(urls, futures, strict=True):
                try:
                    pages.append(future.result(timeout=max(1.0, deadline + 8 - time.monotonic())))
                except Exception as exc:
                    pages.append(Page(url, error=f"{type(exc).__name__}: {exc}"[:140]))
        return pages
