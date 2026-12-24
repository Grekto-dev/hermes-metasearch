"""Quota, health and cache state shared by every Hermes process (SQLite, WAL)."""

from __future__ import annotations

import calendar
import contextlib
import datetime as dt
import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path

from .models import ProviderError, ProviderReply
from .providers import Spec

_SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (provider TEXT, day TEXT, calls INTEGER DEFAULT 0, ok INTEGER DEFAULT 0, hits INTEGER DEFAULT 0,
    PRIMARY KEY (provider, day));
CREATE TABLE IF NOT EXISTS state (provider TEXT PRIMARY KEY, cooldown_until REAL DEFAULT 0, strikes INTEGER DEFAULT 0, latency_ms REAL,
    remaining INTEGER, quota INTEGER, reset_at REAL, last_error TEXT);
CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, expires REAL, payload TEXT);
"""


class Ledger:
    def __init__(self, path: Path | str):
        self._path = str(path)
        self._lock = threading.Lock()
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        Path(self._path).touch(mode=0o600)  # the cache holds search results
        self._db = sqlite3.connect(self._path, timeout=5, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        with contextlib.suppress(sqlite3.OperationalError):
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _run(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        # Accounting must never break a search: a locked or full database degrades to "unknown".
        with self._lock:
            try:
                return self._db.execute(sql, args).fetchall()
            except sqlite3.Error:
                return []

    # ── availability ─────────────────────────────────────────────────────────

    def used(self, provider: str, prefix: str) -> int:
        rows = self._run("SELECT SUM(calls) n FROM usage WHERE provider=? AND day LIKE ?", (provider, prefix + "%"))
        return int(rows[0]["n"] or 0) if rows else 0

    def refusal(self, spec: Spec, now: float | None = None) -> str:
        """Why *spec* must not be called now; empty when it may."""
        now = time.time() if now is None else now
        rows = self._run("SELECT * FROM state WHERE provider=?", (spec.name,))
        if rows:
            state = rows[0]
            if (state["cooldown_until"] or 0) > now:
                return f"cooling down {int(state['cooldown_until'] - now)}s after: {state['last_error'] or 'errors'}"
            if state["remaining"] is not None and state["remaining"] <= 0 and (state["reset_at"] or 0) > now:
                return "free quota used up until reset"
        today = dt.date.fromtimestamp(now)
        if spec.daily and self.used(spec.name, today.isoformat()) >= spec.daily:
            return f"daily free budget ({spec.daily}) used"
        if spec.monthly:
            # Pace the month: spend at most the elapsed share plus a 15% burst.
            days = calendar.monthrange(today.year, today.month)[1]
            allowed = min(spec.monthly, spec.monthly * (today.day / days + 0.15))
            if self.used(spec.name, today.strftime("%Y-%m")) >= allowed:
                return f"monthly free budget ({spec.monthly}) paced out for today"
        return ""

    def health(self, provider: str) -> dict:
        rows = self._run("SELECT * FROM state WHERE provider=?", (provider,))
        return dict(rows[0]) if rows else {}

    # ── recording ────────────────────────────────────────────────────────────

    def _count(self, provider: str, ok: int, hits: int) -> None:
        self._run(
            "INSERT INTO usage(provider, day, calls, ok, hits) VALUES(?,?,1,?,?) ON CONFLICT(provider, day) "
            "DO UPDATE SET calls=calls+1, ok=ok+excluded.ok, hits=hits+excluded.hits",
            (provider, dt.date.today().isoformat(), ok, hits))

    def success(self, provider: str, reply: ProviderReply, elapsed: float) -> None:
        self._count(provider, 1, len(reply.hits))
        previous = self.health(provider).get("latency_ms")
        latency = elapsed * 1000 if previous is None else 0.8 * previous + 0.2 * elapsed * 1000
        self._run(
            "INSERT INTO state(provider, latency_ms, remaining, quota, reset_at) VALUES(?,?,?,?,?) ON CONFLICT(provider) DO UPDATE SET "
            "cooldown_until=0, strikes=0, last_error=NULL, latency_ms=excluded.latency_ms, "
            "remaining=excluded.remaining, quota=excluded.quota, reset_at=excluded.reset_at",
            (provider, latency, reply.quota_remaining, reply.quota_limit, reply.quota_reset))

    def failure(self, provider: str, error: ProviderError, now: float | None = None) -> float:
        """Record a failure; returns the cooldown in seconds."""
        now = time.time() if now is None else now
        self._count(provider, 0, 0)
        strikes = int(self.health(provider).get("strikes") or 0) + 1
        base = {"rate_limit": 60 * 2 ** min(strikes - 1, 5), "quota": 6 * 3600, "auth": 3600, "blocked": 6 * 3600,
                "bad_request": 0}.get(error.kind, 0 if strikes < 2 else 60 * 2 ** min(strikes - 2, 4))
        cooldown = max(base, error.retry_after or 0) if error.kind in ("rate_limit", "quota") else base
        cooldown = min(cooldown, 24 * 3600)
        self._run(
            "INSERT INTO state(provider, cooldown_until, strikes, last_error) VALUES(?,?,?,?) ON CONFLICT(provider) DO UPDATE SET "
            "cooldown_until=excluded.cooldown_until, strikes=excluded.strikes, last_error=excluded.last_error",
            (provider, now + cooldown, strikes, str(error)[:160]))
        return cooldown

    def reset(self) -> None:
        """Clear cooldowns and cached answers; keep the usage history."""
        self._run("UPDATE state SET cooldown_until=0, strikes=0, last_error=NULL")
        self._run("DELETE FROM cache")

    def lift(self, providers: list[str]) -> None:
        """End the pause of these providers only (their cause was fixed); keep the cache and the history."""
        for name in providers:
            self._run("UPDATE state SET cooldown_until=0, strikes=0, last_error=NULL WHERE provider=?", (name,))

    def report(self) -> list[dict]:
        month, today = dt.date.today().strftime("%Y-%m"), dt.date.today().isoformat()
        names = {r["provider"] for r in self._run("SELECT provider FROM usage UNION SELECT provider FROM state")}
        rows = []
        for name in sorted(names):
            total = self._run("SELECT SUM(calls) c, SUM(ok) o FROM usage WHERE provider=? AND day LIKE ?", (name, month + "%"))
            rows.append({"provider": name, "today": self.used(name, today), "month": int((total[0]["c"] if total else 0) or 0),
                         "ok_month": int((total[0]["o"] if total else 0) or 0), **self.health(name)})
        return rows

    # ── cache ────────────────────────────────────────────────────────────────

    @staticmethod
    def key(*parts: object) -> str:
        return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()

    def cache_get(self, key: str) -> object | None:
        rows = self._run("SELECT payload FROM cache WHERE k=? AND expires>?", (key, time.time()))
        return json.loads(rows[0]["payload"]) if rows else None

    def cache_put(self, key: str, value: object, ttl: float) -> None:
        self._run("DELETE FROM cache WHERE expires<?", (time.time(),))
        self._run("INSERT OR REPLACE INTO cache VALUES(?,?,?)", (key, time.time() + ttl, json.dumps(value, ensure_ascii=False)))
