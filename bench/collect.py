"""Run every system on a query set and store raw rows. Usage: collect.py <dev|test> <out.json>  (inside Hermes' Python)

Systems: each index alone exactly as Hermes calls it natively (bare query), the same index called with this
project's objective, a plain round-robin concatenation, and the hybrid engine.
"""
import datetime as dt
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from metasearch.engine import Engine  # noqa: E402
from metasearch.helper import Helper  # noqa: E402
from metasearch.ledger import Ledger  # noqa: E402
from metasearch.models import ProviderError, Request  # noqa: E402
from metasearch.planner import make_plan  # noqa: E402
from metasearch.providers import SPECS, Context  # noqa: E402
from tools.managed_tool_gateway import resolve_free_search_gateway  # noqa: E402

split, out = sys.argv[1], Path(sys.argv[2])
queries = json.loads((ROOT / "bench/queries.json").read_text())[split]
gateway = resolve_free_search_gateway()
ctx = Context(httpx.Client(), {}, "http://127.0.0.1:8888", gateway.gateway_origin, gateway.nous_user_token)
engine = Engine(Ledger(out.with_suffix(".db")), Helper(), cache_minutes=0)
rows = []
for item in queries:
    record = {**item, "systems": {}}
    plan = make_plan(item["q"], limit=10)
    for name in ("exa", "parallel", "perplexity", "keenable", "searxng"):
        for suffix, objective in (("", ""), ("+obj", plan.objective)):
            if suffix and name in ("perplexity", "searxng"):
                continue
            started = time.monotonic()
            for attempt in range(2):
                try:
                    reply = SPECS[name].run(Request(item["q"], objective=objective, limit=10, lang=plan.lang, timeout=20), ctx)
                    entry = {"hits": [asdict(h) for h in reply.hits[:10]], "s": time.monotonic() - started, "calls": 1}
                    break
                except ProviderError as exc:
                    entry = {"hits": [], "error": f"{exc.kind}: {exc}", "s": time.monotonic() - started, "calls": 1}
                    time.sleep(5)
            record["systems"][name + suffix] = entry
            time.sleep(0.4)
    captured = []
    original = engine.rank
    engine.rank = lambda p, hits, limit, client: (captured.clear(), captured.extend(hits), original(p, hits, limit, client))[2]
    outcome = engine.search(item["q"], ctx, limit=10)
    engine.rank = original
    record["hybrid"] = {
        "hits": [asdict(h) for h in captured], "s": outcome.elapsed, "calls": outcome.calls, "rounds": outcome.rounds, "notes": outcome.notes,
        "reports": outcome.reports, "tier": outcome.plan.tier,
        "top": [{"url": d.url, "title": d.title, "snippet": d.snippet[:1500], "published": d.published, "type": d.source_type,
                 "providers": d.providers, "score": round(d.score, 3), "rel": round(d.relevance, 3)} for d in outcome.documents],
    }
    rows.append(record)
    print(item["id"], {k: (len(v["hits"]), round(v["s"], 1), v.get("error", "")[:60]) for k, v in record["systems"].items()},
          "HYBRID", outcome.calls, "calls", round(outcome.elapsed, 1), "s", outcome.notes, flush=True)
    time.sleep(1)
out.write_text(json.dumps({"date": dt.date.today().isoformat(), "rows": rows}, ensure_ascii=False))
