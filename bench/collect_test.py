"""Collect the sealed test set gently: one fan-out per query feeds both sides of the comparison.

The isolated systems are the lists each index returned for the plain question inside that same fan-out (first 10), so every
system saw the same index at the same moment and the free quotas are spent once. When a core index is throttled the
script waits for its cooldown and asks only that index again (the others come from the cache).
It measures the installed setup: the Exa key is used when Hermes has one, and the Nous login is read again on every attempt
(its token is short-lived; a run that waits an hour with an old one only collects refusals).
Usage: collect_test.py <out.json>  (inside Hermes' Python)
"""
import datetime as dt, json, sys, time
from dataclasses import asdict
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from metasearch.engine import Engine  # noqa: E402
from metasearch.helper import Helper  # noqa: E402
from metasearch.ledger import Ledger  # noqa: E402
from metasearch.providers import Context  # noqa: E402
from hermes_cli.config import get_env_value  # noqa: E402
from tools.managed_tool_gateway import resolve_free_search_gateway  # noqa: E402

CORE = ("exa", "parallel", "perplexity", "keenable", "searxng")
out = Path(sys.argv[1])
queries = json.loads((ROOT / "bench/queries.json").read_text())["test"]
client = httpx.Client()


def context() -> Context:
    gateway, key = resolve_free_search_gateway(), get_env_value("EXA_API_KEY")
    return Context(client, {"EXA_API_KEY": key} if key else {}, "http://127.0.0.1:8888", gateway.gateway_origin, gateway.nous_user_token)


engine = Engine(Ledger(out.with_suffix(".db")), Helper(), cache_minutes=1440)
rows = json.loads(out.read_text())["rows"] if out.exists() else []
for item in queries:
    if any(r["id"] == item["id"] for r in rows):
        continue
    for attempt in range(8):
        captured = []
        original = engine.rank
        engine.rank = lambda p, hits, limit, client: (captured.clear(), captured.extend(hits), original(p, hits, limit, client))[2]
        outcome = engine.search(item["q"], context(), limit=10)
        engine.rank = original
        lists = {n: [h for h in captured if h.provider == n and not h.extra.get("pass")][:10] for n in CORE}
        empty = [n for n in CORE if not lists[n] and (n in outcome.skipped or outcome.reports.get(n, {}).get("error"))]
        if not empty:
            break
        if refused := [n for n in empty if (outcome.reports.get(n, {}).get("error") or "").startswith("auth")]:
            if attempt >= 2:
                sys.exit(f"{item['id']}: {refused} still refuse the login after a fresh token")
            engine.ledger.lift(refused)
            time.sleep(20)
            continue
        waits = [max(0, (engine.ledger.health(n).get("cooldown_until") or 0) - time.time()) for n in empty]
        print(item["id"], "waiting for", empty, [round(w) for w in waits], outcome.reports, flush=True)
        time.sleep(min(3700, max([20, *waits]) + 5))
    rows.append({**item, "systems": {n: {"hits": [asdict(h) for h in lists[n]], "s": outcome.reports.get(n, {}).get("ms", 0) / 1000, "calls": 1} for n in CORE},
                 "hybrid": {"hits": [asdict(h) for h in captured], "s": outcome.elapsed, "calls": outcome.calls, "rounds": outcome.rounds, "notes": outcome.notes,
                            "tier": outcome.plan.tier, "attempts": attempt + 1, "reports": outcome.reports,
                            "top": [{"url": d.url, "title": d.title, "snippet": d.snippet[:1500], "published": d.published, "type": d.source_type, "providers": d.providers}
                                    for d in outcome.documents]}})
    out.write_text(json.dumps({"date": dt.date.today().isoformat(), "rows": rows}, ensure_ascii=False))
    print(item["id"], outcome.plan.tier, {n: len(v) for n, v in lists.items()}, round(outcome.elapsed, 1), "s", outcome.calls, "calls", outcome.notes, flush=True)
    time.sleep(35)
print("DONE")
