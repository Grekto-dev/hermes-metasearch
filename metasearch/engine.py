"""Fan out, wait sensibly, fuse, and search again when the first round is thin."""

from __future__ import annotations

import concurrent.futures as cf
import contextvars
import datetime as dt
import logging
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

import httpx

from . import fusion
from .fusion import Document, Weights
from .helper import Helper
from .ledger import Ledger
from .models import Hit, ProviderError, ProviderReply, Request
from .planner import Plan, _STOP, content_words, fold, make_plan, tokens
from .providers import SPECS, Context, Spec

logger = logging.getLogger(__name__)

# Seconds a round may take: a soft limit that applies once enough indexes answered, and a hard one.
_BUDGET = {"quick": (1.6, 6.0), "standard": (3.0, 9.0), "deep": (6.0, 14.0)}
_ENOUGH = {"quick": 2, "standard": 4, "deep": 6}


@dataclass
class Task:
    spec: Spec
    request: Request
    label: str = ""


@dataclass
class Outcome:
    plan: Plan
    documents: list[Document]  # diversified, best first
    pool: list[Document]  # everything that was scored
    reports: dict[str, dict]  # provider -> {results, ms} or {error}
    skipped: dict[str, str]
    calls: int = 0
    rounds: int = 1
    elapsed: float = 0.0
    reranked: bool = False
    notes: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)  # what is still missing after the last round


class Engine:
    def __init__(self, ledger: Ledger, helper: Helper, *, weights: Weights = Weights(), disabled: set[str] = frozenset(),
                 interrupted: Callable[[], bool] = lambda: False, cache_minutes: float = 30):
        self.ledger, self.helper, self.weights = ledger, helper, weights
        self.disabled, self.interrupted, self.cache_minutes = set(disabled), interrupted, cache_minutes

    # ── provider calls ───────────────────────────────────────────────────────

    def usable(self, name: str, ctx: Context) -> str:
        """Reason *name* cannot serve this search, or ``""``."""
        spec = SPECS[name]
        if name in self.disabled:
            return "disabled in settings"
        if spec.needs_key and not ctx.keys.get(spec.key):
            return f"needs {spec.key}"
        if name.startswith("searxng") and not ctx.searxng_url:
            return "no SearXNG address"
        if name == "perplexity" and not (ctx.nous_origin or ctx.keys.get("PERPLEXITY_API_KEY")):
            return "needs a Nous login"
        return self.ledger.refusal(spec)

    def _execute(self, task: Task, ctx: Context) -> tuple[ProviderReply, float, bool]:
        request, spec = task.request, task.spec
        cached = {k: v for k, v in asdict(request).items() if k != "timeout"}
        key = self.ledger.key("v1", spec.name, cached, dt.date.today().isoformat())
        if self.cache_minutes and (stored := self.ledger.cache_get(key)) is not None:
            return ProviderReply([Hit(**row) for row in stored]), 0.0, True
        started = time.monotonic()
        try:
            reply = spec.run(request, ctx)
        except ProviderError as exc:
            self.ledger.failure(spec.name, exc)
            raise
        except Exception as exc:  # an unexpected payload must cost one provider, not the search
            logger.warning("metasearch: %s adapter failed", spec.name, exc_info=True)
            error = ProviderError(f"unexpected answer ({type(exc).__name__})", "error")
            self.ledger.failure(spec.name, error)
            raise error from exc
        elapsed = time.monotonic() - started
        self.ledger.success(spec.name, reply, elapsed)
        if self.cache_minutes and reply.hits:
            minutes = min(self.cache_minutes, 10) if request.news else self.cache_minutes
            self.ledger.cache_put(key, [asdict(h) for h in reply.hits], minutes * 60)
        return reply, elapsed, False

    def _fan_out(self, tasks: list[Task], ctx: Context, tier: str, reports: dict[str, dict]) -> tuple[list[Hit], int]:
        soft, hard = _BUDGET[tier]
        started, calls, answered = time.monotonic(), 0, set()
        lists: dict[int, list[Hit]] = {}
        executor = cf.ThreadPoolExecutor(max_workers=max(1, len(tasks)), thread_name_prefix="metasearch")
        pending = {executor.submit(contextvars.copy_context().run, self._execute, t, ctx): t for t in tasks}
        order = {id(task): n for n, task in enumerate(tasks)}
        try:
            while pending:
                done, _ = cf.wait(pending, timeout=0.15, return_when=cf.FIRST_COMPLETED)
                for future in done:
                    task = pending.pop(future)
                    entry = reports.setdefault(task.spec.name, {"results": 0, "ms": 0})
                    try:
                        reply, elapsed, from_cache = future.result()
                    except ProviderError as exc:
                        calls += 1
                        entry.setdefault("error", f"{exc.kind}: {exc}"[:140])
                        continue
                    calls += not from_cache
                    entry["results"] += len(reply.hits)
                    entry["ms"] = max(entry["ms"], round(elapsed * 1000))
                    if reply.hits:
                        answered.add(SPECS[task.spec.name].family)
                    for hit in reply.hits:
                        hit.extra["pass"] = task.label
                    lists[order[id(task)]] = reply.hits
                waited = time.monotonic() - started
                if self.interrupted() or waited > hard or (waited > soft and len(answered) >= _ENOUGH[tier]):
                    break
        finally:
            for future, task in pending.items():
                future.cancel()
                reports.setdefault(task.spec.name, {"results": 0, "ms": 0}).setdefault("error", "slow: left out of this answer")
            executor.shutdown(wait=False, cancel_futures=True)
        return [hit for n in sorted(lists) for hit in lists[n]], calls  # arrival order must not change the answer

    def _tasks(self, plan: Plan, limit: int, ctx: Context, skipped: dict[str, str]) -> list[Task]:
        per_provider = {"quick": 10, "standard": 12, "deep": 20}[plan.tier]
        common = {"limit": max(per_provider, min(limit, 20)), "lang": plan.lang, "after": plan.after,
                  "exclude_domains": plan.exclude_domains, "news": "news" in plan.intents}
        tasks: list[Task] = []
        extra = plan.variants
        usable = []
        for name in plan.providers:
            if reason := self.usable(name, ctx):
                if not reason.startswith(("needs", "no SearXNG", "disabled")):
                    skipped[name] = reason
            else:
                usable.append(name)
        if plan.tier == "quick":
            # Two or three indexes are enough for a trivial lookup: take the ones with most quota left and lowest latency.
            usable = sorted(usable, key=lambda n: (self.ledger.health(n).get("latency_ms") or 900))[:3]
        for name in usable:
            spec = SPECS[name]
            query = plan.query if spec.vertical in ("", "news") else " ".join(content_words(plan.query, plan.lang)[:10])
            tasks.append(Task(spec, Request(query, include_domains=plan.include_domains, timeout=spec.timeout, **common)))
        if plan.official and "perplexity" in usable:
            tasks.append(Task(SPECS["perplexity"], Request(plan.query, include_domains=plan.official, timeout=8, **common), "official"))
        def ask(name: str, query: str, label: str, variants: list[str] | None = None) -> None:
            tasks.append(Task(SPECS[name], Request(query, variants or [], include_domains=plan.include_domains, timeout=SPECS[name].timeout, **common), label))

        # Rephrasings blended into the main call lower its ranking, so they always travel apart.
        singles = [n for n in ("keenable", "exa" if ctx.keys.get("EXA_API_KEY") else "", "searxng", "openalex") if n in usable]
        if plan.facets:  # each sub-question is a search of its own, so its results can be told apart
            for i, variant in enumerate(extra):
                for name in dict.fromkeys([*(["perplexity"] if "perplexity" in usable else []), *(singles[(i + j) % len(singles)] for j in range(2) if singles)]):
                    ask(name, variant, "variant")
            if "parallel" in usable and extra:
                ask("parallel", extra[0], "variant", extra[1:3])
        elif plan.tier == "deep":
            for name in ("parallel", "perplexity"):
                if extra and name in usable:
                    ask(name, extra[0], "variant", extra[1:4])
            for i, variant in enumerate(extra):
                for name in dict.fromkeys(singles[(i + j) % len(singles)] for j in range(2) if singles):
                    ask(name, variant, "variant")
        if plan.tier == "deep":
            if "exa" in usable:  # asked by goal, Exa ranks lower overall but surfaces more primary sources
                tasks.append(Task(SPECS["exa"], Request(plan.query, objective=plan.objective, timeout=SPECS["exa"].timeout, **common), "goal"))
        return tasks

    # ── ranking ──────────────────────────────────────────────────────────────

    def rank(self, plan: Plan, hits: list[Hit], limit: int, client: httpx.Client) -> tuple[list[Document], list[Document], bool]:
        today = dt.date.today()
        subjects = {w.lower() for w in content_words(plan.query, plan.lang)} if "tech" in plan.intents else set()
        documents = fusion.merge(hits, today, subjects)
        if plan.include_domains:
            documents = [d for d in documents if any(d.host == dom or d.host.endswith("." + dom) for dom in plan.include_domains)]
        documents = [d for d in documents if not any(d.host == dom or d.host.endswith("." + dom) for dom in plan.exclude_domains)]
        if not documents:
            return [], [], False
        fusion.rrf(documents, {n: s.weight for n, s in SPECS.items()}, {n: s.family for n, s in SPECS.items()})
        fusion.lexical_relevance(plan, documents)
        fusion.freshness(plan, documents, today)
        fusion.score(plan, documents, self.weights)
        documents.sort(key=lambda d: -d.score)
        terms = {t for t in tokens(fold(plan.query)) if len(t) > 2}
        if limit > 3:
            best = documents[: limit + 8]
            if vectors := self.helper.embed(client, [f"{d.title}. {fusion.best_passage(d.snippet, terms, 300)}" for d in best]):
                for doc, vector in zip(best, vectors, strict=True):
                    doc.vector = vector
                documents = fusion.fold_same_meaning(best) + documents[len(best):]
        chosen = fusion.diversify(plan, documents, limit, self.weights)
        # The cross-encoder orders nothing. It only tells gaps() whether results a single index vouches for are on the
        # subject, so it stays idle (and leaves the CPU to parallel searches) when enough results are corroborated.
        scores = None
        if sum(len(d.providers) >= 2 for d in chosen) < min(4, limit):
            scores = self.helper.rerank(client, plan.query, [f"{d.title}\n{fusion.best_passage(d.snippet, terms, 400)}" for d in chosen[:12]])
        if scores:
            for doc, value in zip(chosen, scores, strict=False):
                doc.relevance = value
        return chosen, documents, bool(scores)

    # ── sufficiency and follow-up ────────────────────────────────────────────

    def gaps(self, plan: Plan, chosen: list[Document], reranked: bool, limit: int) -> list[str]:
        """What a second round should fix; empty when the answer looks sufficient."""
        found: list[str] = []
        # The model misjudges some good pages, so agreement between indexes also counts as evidence.
        threshold = 0.15 if reranked else 0.35
        good = [d for d in chosen if d.relevance >= threshold or len(d.providers) >= 2]
        if len(good) < min(4, limit):
            found.append("few relevant results")
        if len({d.site for d in good}) < min(3, limit) and not plan.include_domains:
            found.append("few independent sources")
        if plan.fresh and good and not any(d.freshness > 0.4 for d in good):
            found.append("no recent source")
        if plan.official and good and not any(d.source_type in fusion.authority.PRIMARY_TYPES for d in good):
            found.append("no primary source")
        return found

    @staticmethod
    def feedback_terms(plan: Plan, chosen: list[Document], n: int = 4) -> list[str]:
        """Terms the best results share that the query lacks (pseudo-relevance feedback)."""
        known = set(tokens(fold(plan.raw)))
        stop = set().union(*(set(map(fold, s)) for s in _STOP.values()))
        counts: Counter = Counter()
        for doc in chosen[:6]:
            words = {w for w in re.findall(r"\b[A-Za-zÀ-ÿ][\wÀ-ÿ-]{3,}\b", f"{doc.title} {doc.snippet[:600]}")}
            counts.update({w.lower() for w in words if fold(w) not in known and fold(w) not in stop})
        return [w for w, c in counts.most_common(n * 3) if c >= 2][:n]

    # ── entry point ──────────────────────────────────────────────────────────

    def search(self, query: str, ctx: Context, *, limit: int = 5, depth: str = "auto", variants: list[str] | None = None,
               after: str | None = None, domains: list[str] | None = None, max_rounds: int | None = None) -> Outcome:
        started = time.monotonic()
        plan = make_plan(query, limit=limit, depth=depth, variants=variants, after=after, domains=domains)
        wanted, limit = limit, max(limit, 10)  # sufficiency is judged on a full page, however few rows are asked for
        reports: dict[str, dict] = {}
        skipped: dict[str, str] = {}
        hits, calls = self._fan_out(self._tasks(plan, limit, ctx, skipped), ctx, plan.tier, reports)
        chosen, pool, reranked = self.rank(plan, hits, limit, ctx.client)
        outcome = Outcome(plan, chosen, pool, reports, skipped, calls, reranked=reranked)
        rounds = max_rounds if max_rounds is not None else {"quick": 1, "standard": 2, "deep": 3}[plan.tier]
        while outcome.rounds < rounds and not self.interrupted():
            missing = self.gaps(plan, chosen, reranked, limit)
            if not missing:
                break
            follow_up = self._follow_up(plan, chosen, missing, ctx, outcome.rounds)
            if not follow_up:
                break
            more, extra_calls = self._fan_out(follow_up, ctx, "standard", reports)
            outcome.calls += extra_calls
            outcome.rounds += 1
            outcome.notes.append(f"round {outcome.rounds}: {', '.join(missing)}")
            if not more:
                break
            hits += more
            chosen, pool, reranked = self.rank(plan, hits, limit, ctx.client)
            outcome.documents, outcome.pool, outcome.reranked = chosen, pool, reranked
        outcome.gaps = self.gaps(plan, chosen, reranked, limit)
        outcome.documents = chosen[:wanted]
        outcome.elapsed = time.monotonic() - started
        return outcome

    def _follow_up(self, plan: Plan, chosen: list[Document], missing: list[str], ctx: Context, round_no: int) -> list[Task]:
        usable = [n for n in ("perplexity", "keenable", "parallel", "exa", "searxng") if not self.usable(n, ctx)]
        if not usable:
            return []
        core = " ".join(content_words(plan.query, plan.lang)[:8])
        after = plan.after
        phrasings: list[str] = []
        if "no recent source" in missing:
            after = after or (dt.date.today() - dt.timedelta(days=60)).isoformat()
            phrasings.append(plan.query)
        relevant = [d for d in chosen if d.relevance >= 0.35]
        if relevant and (terms := self.feedback_terms(plan, relevant)):
            phrasings.append(f"{core} {' '.join(terms)}")
        phrasings += [v for v in plan.variants if v not in phrasings]
        if round_no >= 2 or not phrasings:  # relax: drop the least specific half of a long query
            phrasings.insert(0, " ".join(content_words(plan.query, plan.lang)[:4]))
        tasks = []
        for i, phrasing in enumerate(dict.fromkeys(phrasings[:3])):
            for name in dict.fromkeys(usable[(i + j) % len(usable)] for j in range(2)):
                tasks.append(Task(SPECS[name], Request(phrasing, limit=15, lang=plan.lang, after=after,
                                                       include_domains=plan.include_domains, exclude_domains=plan.exclude_domains,
                                                       news="news" in plan.intents, timeout=SPECS[name].timeout), "follow-up"))
        return tasks
