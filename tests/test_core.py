"""Offline tests: no network, no local services."""
import datetime as dt
import time

import httpx
import pytest

from metasearch import engine as engine_module
from metasearch import fusion, providers
from metasearch.engine import Engine
from metasearch.extract import Extractor, Page, usable_text
from metasearch.helper import Helper
from metasearch.ledger import Ledger
from metasearch.models import Hit, ProviderError, ProviderReply
from metasearch.planner import detect_lang, make_plan
from metasearch.providers import SPECS, Context, Spec
from metasearch.research import chunks, with_facets

TODAY = dt.date(2026, 12, 24)


class NoHelper(Helper):
    def _post(self, *args, **kwargs):
        return None


def hit(url, provider="exa", rank=1, title="", snippet="", published=None, **extra):
    return Hit(url, title or url, snippet, published, provider, rank=rank, extra=extra)


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "l.db")


@pytest.fixture
def fake(monkeypatch, ledger):
    """An engine whose providers are plain functions; records every request."""
    calls = []

    def build(**answers):
        specs = {}
        for name, spec in SPECS.items():
            def run(request, ctx, name=name):
                calls.append((name, request))
                answer = answers.get(name, [])
                if isinstance(answer, Exception):
                    raise answer
                return ProviderReply(answer(request) if callable(answer) else [Hit(**vars(h)) for h in answer])
            specs[name] = Spec(**{**vars(spec), "run": run})
        monkeypatch.setattr(engine_module, "SPECS", specs)
        built = Engine(ledger, NoHelper(""), cache_minutes=0)
        built.calls = calls
        return built
    return build


def ctx(**keys):
    return Context(httpx.Client(), keys, "http://127.0.0.1:1", "https://gateway.invalid", "t")


# ── planning ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("query, lang, intent, tier", [
    ("STF tese responsabilidade civil das plataformas digitais", "pt", "legal", "standard"),
    ("revisão da literatura sobre evasão escolar no ensino médio brasileiro", "pt", "academic", "deep"),
    ("sqlite WAL database is locked error", "en", "tech", "standard"),
    ("últimas notícias reforma tributária", "pt", "news", "standard"),
    ("site oficial anvisa", "pt", "medical", "quick"),
    ("receita pão queijo", "pt", "", "standard"),
])
def test_plan(query, lang, intent, tier):
    plan = make_plan(query, today=TODAY)
    assert (plan.lang, plan.tier) == (lang, tier)
    assert intent in plan.intents or not intent


def test_operators_reach_providers():
    plan = make_plan('"dano moral" site:stj.jus.br -site:jusbrasil.com.br', today=TODAY)
    assert plan.include_domains == ["stj.jus.br"] and plan.exclude_domains == ["jusbrasil.com.br"] and plan.phrases == ["dano moral"]
    assert "site:" not in plan.query and "openalex" not in plan.providers


def test_scholarly_indexes_only_for_scholarly_questions():
    assert "openalex" in make_plan("estudos sobre cotas raciais", today=TODAY).providers
    assert "openalex" not in make_plan("melhor pizzaria de Salvador", today=TODAY).providers


def test_language():
    assert detect_lang("qual o prazo de prescrição") == "pt"
    assert detect_lang("why did the empire fall") == "en"


# ── fusion ───────────────────────────────────────────────────────────────────

def test_same_page_from_two_indexes_is_one_document():
    docs = fusion.merge([hit("https://www.a.com/x/?utm_source=z"), hit("http://a.com/x", "parallel", 2)], TODAY)
    assert len(docs) == 1 and docs[0].providers == ["exa", "parallel"] and "utm_" not in docs[0].url


def test_doi_and_arxiv_identity():
    docs = fusion.merge([hit("https://arxiv.org/abs/2401.00001"), hit("https://arxiv.org/pdf/2401.00001v2", "parallel"),
                         hit("https://journal.org/p", "openalex", doi="10.1/ab"), hit("https://doi.org/10.1/ab", "semanticscholar", doi="10.1/AB")], TODAY)
    assert len(docs) == 2


def test_copies_fold_but_quotes_do_not():
    text = " ".join(f"palavra{i}" for i in range(80))
    copy = fusion.merge([hit("https://a.gov.br/1", snippet=text), hit("https://b.com/1", "parallel", snippet=text)], TODAY)
    assert len(copy) == 1 and copy[0].also_at
    quoting = text + " " + " ".join(f"analise{i}" for i in range(200))
    assert len(fusion.merge([hit("https://a.gov.br/1", snippet=text), hit("https://b.com/1", "parallel", snippet=quoting)], TODAY)) == 2


def test_agreement_beats_a_single_vote():
    docs = fusion.merge([hit("https://solo.com/", "parallel", 1), hit("https://both.com/", "parallel", 2), hit("https://both.com/", "perplexity", 2)], TODAY)
    fusion.rrf(docs, {n: s.weight for n, s in SPECS.items()}, {n: s.family for n, s in SPECS.items()})
    assert max(docs, key=lambda d: d.fusion).host == "both.com"


def test_one_family_votes_once():
    """searxng and searxng_news read the same index: together they count less than two independent ones."""
    docs = fusion.merge([hit("https://a.com/", "searxng"), hit("https://a.com/", "searxng_news"), hit("https://b.com/", "searxng"), hit("https://b.com/", "keenable")], TODAY)
    fusion.rrf(docs, dict.fromkeys(SPECS, 1.0), {n: s.family for n, s in SPECS.items()})
    assert max(docs, key=lambda d: d.fusion).host == "b.com"


def test_meaning_fold_keeps_the_primary_source():
    copy, original = fusion.merge([hit("https://blog.com/tese", title="Tese do tema 987 do STF", snippet="x"),
                                   hit("https://portal.stf.jus.br/tese", title="Tese do tema 987 STF", snippet="y")], TODAY)[::-1]
    copy.vector = original.vector = [1.0, 0.0]
    copy.score, original.score = 0.9, 0.2
    kept = fusion.fold_same_meaning([copy, original])
    assert [d.host for d in kept] == ["portal.stf.jus.br"] and kept[0].score == 0.9 and "https://blog.com/tese" in kept[0].also_at


def test_dates():
    assert fusion.infer_date("https://g1.globo.com/economia/noticia/2026/12/10/copom.ghtml", "", TODAY) == "2026-12-10"
    assert fusion.infer_date("https://x.com/a", "12 de março de 2025 — texto", TODAY) == "2025-03-12"
    assert fusion.infer_date("https://x.com/2030/01/01/a", "", TODAY) is None


# ── engine under failure ─────────────────────────────────────────────────────

def pages(prefix, n=8):
    return [hit(f"https://{prefix}{i}.com/", rank=i, title=f"{prefix} pergunta teste {i}", snippet="pergunta teste resposta") for i in range(1, n + 1)]


def test_one_dead_index_does_not_stop_the_search(fake):
    engine = fake(exa=ProviderError("HTTP 429", "rate_limit"), parallel=pages("p"), keenable=pages("k"))
    outcome = engine.search("pergunta teste", ctx(), limit=10)
    assert len(outcome.documents) == 10 and "rate_limit" in outcome.reports["exa"]["error"]
    before = sum(name == "exa" for name, _ in engine.calls)
    again = engine.search("outra pergunta teste", ctx(), limit=10)
    assert sum(name == "exa" for name, _ in engine.calls) == before and "cooling down" in again.skipped["exa"]


def test_adapter_bug_costs_one_provider(fake):
    outcome = fake(exa=KeyError("boom"), parallel=pages("p")).search("pergunta teste", ctx(), limit=5)
    assert outcome.documents and "unexpected answer" in outcome.reports["exa"]["error"]


def test_everything_down_returns_empty(fake):
    outcome = fake(**{n: ProviderError("x", "timeout") for n in SPECS}).search("pergunta teste", ctx(), limit=5)
    assert outcome.documents == []


def test_thin_answers_trigger_a_second_round(fake):
    first = {"done": False}

    def late(request):
        if not first["done"]:
            first["done"] = True
            return pages("k", 1)
        return pages("n", 6)
    outcome = fake(keenable=late).search("pergunta teste resposta longa", ctx(), limit=10)
    assert outcome.rounds >= 2 and len(outcome.documents) > 1


def test_answer_does_not_depend_on_arrival_order(fake):
    def slow(delay, rows):
        return lambda request: (time.sleep(delay), rows)[1]
    a = fake(parallel=slow(0.2, pages("p")), keenable=pages("k")).search("pergunta teste", ctx(), limit=10)
    b = fake(parallel=pages("p"), keenable=slow(0.2, pages("k"))).search("pergunta teste", ctx(), limit=10)
    assert [d.url for d in a.documents] == [d.url for d in b.documents]


def test_keyed_providers_stay_out_without_a_key(fake):
    engine = fake(parallel=pages("p"))
    engine.search("pergunta teste resposta completa", ctx(), limit=5)
    assert not {"tavily", "tinyfish", "brave"} & {name for name, _ in engine.calls}
    engine.search("pergunta teste resposta completa", ctx(TAVILY_API_KEY="k"), limit=5)
    assert "tavily" in {name for name, _ in engine.calls}


def test_domain_filter_is_enforced_locally(fake):
    outcome = fake(parallel=[hit("https://stj.jus.br/a"), hit("https://evil-stj.jus.br.com/a", rank=2)]).search("dano moral site:stj.jus.br", ctx(), limit=5)
    assert [d.host for d in outcome.documents] == ["stj.jus.br"]


# ── quotas ───────────────────────────────────────────────────────────────────

def test_daily_budget_and_backoff(ledger):
    spec = Spec("demo", None, "demo", 1, "", daily=2)
    for _ in range(2):
        ledger.success("demo", ProviderReply([]), 0.1)
    assert "daily" in ledger.refusal(spec)
    other = Spec("other", None, "o", 1, "")
    first = ledger.failure("other", ProviderError("429", "rate_limit"))
    assert ledger.failure("other", ProviderError("429", "rate_limit")) == 2 * first and ledger.refusal(other)
    ledger.reset()
    assert not ledger.refusal(other)


def test_exhausted_quota_waits_for_the_reset(ledger):
    spec = Spec("demo", None, "demo", 1, "")
    ledger.success("demo", ProviderReply([], 0, 100, time.time() + 60), 0.1)
    assert "quota" in ledger.refusal(spec)


def test_cache_saves_calls(fake, ledger):
    engine = fake(parallel=pages("p"), keenable=pages("k"))
    engine.cache_minutes = 5
    engine.search("pergunta teste", ctx(), limit=10)
    n = len([c for c in engine.calls if c[0] in ("parallel", "keenable")])
    assert engine.search("pergunta teste", ctx(), limit=10).documents
    assert len([c for c in engine.calls if c[0] in ("parallel", "keenable")]) == n


# ── reading pages ────────────────────────────────────────────────────────────

def test_redirects_go_back_through_the_guard(ledger, monkeypatch):
    seen = []

    def fetch(url, timeout):
        seen.append(url)
        if url.endswith("/a"):
            return 302, {"Location": "http://169.254.169.254/latest"}, b""
        raise RuntimeError("refused: private address")
    monkeypatch.setattr("metasearch.extract.READERS", ())
    page = Extractor(ledger, NoHelper(""), fetch, cache_minutes=0).read("https://x.com/a", ctx(), time.monotonic() + 5)
    assert seen == ["https://x.com/a", "http://169.254.169.254/latest"] and page.error and not page.text


def test_bot_wall_is_not_content():
    assert not usable_text("Just a moment... checking your browser " * 20)
    assert usable_text("Conteúdo jurídico relevante. " * 60)


def test_plain_text_read_locally_without_remote_calls(ledger, monkeypatch):
    monkeypatch.setattr("metasearch.extract.READERS", ())
    body = ("Texto da lei. " * 100).encode()
    page = Extractor(ledger, NoHelper(""), lambda u, t: (200, {"Content-Type": "text/plain"}, body), cache_minutes=0).read("https://x.com/a", ctx(), time.monotonic() + 5)
    assert page.via == "local" and len(page.text) > 1000 and not page.error


def test_chunks_cover_the_text():
    text = "\n\n".join(f"Parágrafo {i}. " + "frase longa aqui. " * 12 for i in range(20))
    parts = chunks(text)
    assert all(80 <= len(p) <= 1400 for p in parts) and "Parágrafo 19" in parts[-1]


def test_mcp_error_text_is_an_error():
    class Client:
        def request(self, *a, **k):
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"isError": True, "content": [{"type": "text", "text": "You've hit the free MCP rate limit"}]}},
                                  request=httpx.Request("POST", "https://x"))
    with pytest.raises(ProviderError) as caught:
        providers.mcp_call(Context(Client(), {}, "", "", ""), "https://x", "t", {}, 5)
    assert caught.value.kind == "rate_limit"


# ── research ─────────────────────────────────────────────────────────────────

def test_every_sub_question_keeps_a_place():
    main = fusion.merge([hit(f"https://m{i}.com/", rank=i) for i in range(1, 11)], TODAY)
    side = [hit(f"https://s{i}.com/", "keenable", i) for i in range(1, 6)]
    for h in side:
        h.query = "parte dois"
    pool = main + fusion.merge(side, TODAY)
    out = with_facets(main, pool, ["parte dois"], 10)
    assert len(out) == 10 and [d.host for d in out[-2:]] == ["s1.com", "s2.com"]


def test_agent_queries_travel_apart(fake):
    engine = fake(parallel=pages("p"), keenable=pages("k"))
    engine.search("pergunta teste resposta completa", ctx(), limit=10, depth="deep", variants=["parte um", "parte dois"])
    assert {"parte um", "parte dois"} <= {r.query for n, r in engine.calls if n == "perplexity"}


# ── local services ───────────────────────────────────────────────────────────

def test_setup_moves_a_service_whose_port_is_taken(tmp_path, monkeypatch):
    import socket

    from metasearch import local

    monkeypatch.setattr(local, "_systemd", lambda: False)
    service, started = local.Local(tmp_path / "x", echo=lambda _: None), []
    monkeypatch.setattr(service, "_install_helper", lambda: None)
    monkeypatch.setattr(service, "_install_searxng", lambda port: started.append(port))
    monkeypatch.setattr(service, "start", lambda: "launcher")
    monkeypatch.setattr(service, "answers", lambda name: True)
    with socket.create_server(("127.0.0.1", 0)) as taken:
        monkeypatch.setitem(local.PORTS, "searxng", taken.getsockname()[1])
        monkeypatch.setattr(local, "_free", lambda port: port != taken.getsockname()[1])
        assert service.install() == {}
    assert started == [local.PORTS["searxng"] + 10000] == [service.ports()["searxng"]]


def test_setup_reports_a_failed_part_and_goes_on(tmp_path, monkeypatch):
    from metasearch import local

    def broken():
        raise local.SetupError("sem rede")

    monkeypatch.setattr(local, "_systemd", lambda: False)
    service = local.Local(tmp_path, echo=lambda _: None)
    monkeypatch.setattr(service, "_install_helper", broken)
    monkeypatch.setattr(service, "_install_searxng", lambda port: None)
    monkeypatch.setattr(service, "start", lambda: "launcher")
    monkeypatch.setattr(service, "answers", lambda name: name == "searxng")
    assert service.install() == {"helper": "sem rede"}


def test_stop_leaves_a_reused_process_number_alone(tmp_path, monkeypatch):
    import os

    from metasearch import local

    monkeypatch.setattr(local, "_systemd", lambda: False)
    service = local.Local(tmp_path)
    service.etc.mkdir()
    service.pid_file.write_text(str(os.getpid()))
    service.stop()  # would end this very test run
    assert not service.pid_file.exists()
