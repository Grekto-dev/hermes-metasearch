"""Final comparison on the sealed set. Usage: report.py <test.json> <judge_dir>   (grades*.tsv = judge A, second*.tsv = judge B)

Adds to score.py: the mean of two judges, a depth-20 pool view, and the hybrid re-ranked without each index.
"""
import datetime as dt, json, statistics as st, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1])); sys.path.insert(0, str(Path(__file__).resolve().parent))
import httpx
import score
from metasearch import fusion
from metasearch.engine import Engine
from metasearch.helper import Helper
from metasearch.ledger import Ledger
from metasearch.models import Hit
from metasearch.planner import make_plan

data, judge = json.loads(Path(sys.argv[1]).read_text()), Path(sys.argv[2])
rows, index = data["rows"], json.loads((judge / "index.json").read_text())


def read(pattern):
    out = {}
    for sheet in judge.glob(pattern):
        for line in sheet.read_text().splitlines():
            if line.strip():
                code, grade = line.split("\t")[:2]
                out.setdefault(code[:3], {})[index[code]] = int(grade)
    return out


judges = [g for g in (read("grades*.tsv"), read("second*.tsv")) if g]
engine, client = Engine(Ledger(judge / "scratch.db"), Helper(), cache_minutes=0), httpx.Client()


def rerank(row, without=()):
    plan = make_plan(row["q"], limit=10, today=dt.date.fromisoformat(data["date"]))
    hits = [Hit(**h) for h in row["hybrid"]["hits"] if h["provider"] not in without]
    return [d.url for d in engine.rank(plan, hits, 10, client)[0]]


systems = {n: {r["id"]: ([h["url"] for h in r["systems"][n]["hits"]], r["systems"][n]["s"], 1) for r in rows} for n in score.ISOLATED}
systems["concatenation"] = {r["id"]: (score.round_robin(r), max(r["systems"][n]["s"] for n in score.ISOLATED), 5) for r in rows}
systems["hybrid"] = {r["id"]: ([d["url"] for d in r["hybrid"]["top"]], r["hybrid"]["s"], r["hybrid"]["calls"]) for r in rows}
for name in ("exa", "parallel", "perplexity", "keenable", "searxng"):
    drop = (name, "searxng_news") if name == "searxng" else (name,)
    systems[f"hybrid -{name}"] = {r["id"]: (rerank(r, drop), 0, 0) for r in rows}

KEYS = ("ndcg", "p10", "best", "junk", "sites", "primary", "unjudged")


def cell(name, qid):
    urls, seconds, calls = systems[name][qid]
    parts = [score.measure(urls, g[qid]) for g in judges]
    return {**{k: st.mean(p[k] for p in parts) for k in KEYS}, "ndcg5": st.mean(score.measure(urls, g[qid], 5)["ndcg"] for g in judges), "s": seconds, "calls": calls}


result = {n: {r["id"]: cell(n, r["id"]) for r in rows} for n in systems}
columns = ("ndcg", "ndcg5", "p10", "best", "junk", "sites", "primary", "s", "calls", "unjudged")


def show(ids, title, names):
    print(f"\n### {title} (n={len(ids)})\n{'':20}" + "".join(f"{c:>9}" for c in columns) + f"{'worst':>9}")
    for name in sorted(names, key=lambda n: -st.mean(result[n][i]["ndcg"] for i in ids)):
        print(f"{name:20}" + "".join(f"{st.mean(result[name][i][c] for i in ids):9.3f}" for c in columns) + f"{min(result[name][i]['ndcg'] for i in ids):9.2f}")


ids = [r["id"] for r in rows]
main = [*score.ISOLATED, "concatenation", "hybrid"]
show(ids, "all queries", systems)
for category in dict.fromkeys(r["cat"] for r in rows):
    show([r["id"] for r in rows if r["cat"] == category], category, main)
print("\nhybrid minus X: mean difference [95% bootstrap] wins/losses")
for metric in ("ndcg", "ndcg5", "p10", "sites", "primary"):
    for name in main[:-1]:
        a, b = [result["hybrid"][i][metric] for i in ids], [result[name][i][metric] for i in ids]
        low, high = score.bootstrap(a, b)
        print(f"  {metric:8}{name:15}{st.mean(a) - st.mean(b):+7.3f} [{low:+.3f}, {high:+.3f}] {sum(x > y + 1e-9 for x, y in zip(a, b))}/{sum(x < y - 1e-9 for x, y in zip(a, b))}")
useful = {n: [] for n in main}
for r in rows:
    good = {k for k, g in judges[0][r["id"]].items() if g >= 2}
    for n in main[:-1]:
        useful[n].append(len({fusion.canonical_url(u) for u in systems[n][r["id"]][0]} & good))
    useful["hybrid"].append(len({fusion.canonical_url(h["url"]) for h in r["hybrid"]["hits"]} & good))
print("\nuseful pages reachable in one search (hybrid: whole pool, needs a complete pool judgment):", {n: round(st.mean(v), 1) for n, v in useful.items()})
if len(judges) == 2:
    pairs = [(judges[0][q][k], judges[1][q][k]) for q in judges[0] for k in judges[0][q] if k in judges[1].get(q, {})]
    n = len(pairs); ca = [sum(a == g for a, _ in pairs) for g in range(4)]; cb = [sum(b == g for _, b in pairs) for g in range(4)]
    seen = sum((a - b) ** 2 for a, b in pairs) / n; chance = sum((i - j) ** 2 * ca[i] * cb[j] for i in range(4) for j in range(4)) / n / n
    print(f"judges: {n} shared documents, same grade {sum(a == b for a, b in pairs) / n:.2f}, weighted kappa {1 - seen / chance:.2f}")
