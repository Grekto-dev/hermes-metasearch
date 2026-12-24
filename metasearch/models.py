"""Plain data types shared by every module."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Hit:
    """One row returned by one provider for one query."""

    url: str
    title: str = ""
    snippet: str = ""
    published: str | None = None  # ISO date (YYYY-MM-DD) as the provider reported it
    provider: str = ""
    engine: str = ""  # underlying engine, when the provider aggregates others (SearXNG)
    rank: int = 0  # 1-based position in the provider's own list
    query: str = ""
    extra: dict = field(default_factory=dict)  # citations, authors, venue, doi, oa_url...


@dataclass
class Request:
    """What one provider is asked. Adapters use the parts their API understands."""

    query: str
    variants: list[str] = field(default_factory=list)  # extra phrasings of the same need
    objective: str = ""
    limit: int = 10
    lang: str = ""  # "pt", "en", "es" or "" (unknown)
    include_domains: list[str] = field(default_factory=list)
    exclude_domains: list[str] = field(default_factory=list)
    after: str | None = None  # ISO date lower bound
    news: bool = False
    timeout: float = 12.0


class ProviderError(RuntimeError):
    """A provider call failed. ``kind`` drives the cooldown."""

    def __init__(self, message: str, kind: str = "error", retry_after: float | None = None):
        super().__init__(message)
        self.kind = kind  # rate_limit | quota | auth | blocked | timeout | bad_request | error
        self.retry_after = retry_after


@dataclass
class ProviderReply:
    hits: list[Hit]
    quota_remaining: int | None = None
    quota_limit: int | None = None
    quota_reset: float | None = None  # epoch seconds
