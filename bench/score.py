"""Score a judged collection. Usage: score.py <collected.json> <judge_dir> [--by-category]

nDCG@10 uses gains 2^grade-1 against the best ordering of everything judged for the query; "useful" is grade >= 2.
"""
import json, math, random, statistics as st, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from metasearch import authority, fusion

ISOLATED = ["exa", "parallel", "perplexity", "keenable", "searxng"]


def load(collected, judge_dir):
    data, judge = json.loads(Path(collected).read_text()), Path(judge_dir)
    index = json.loads((judge / "index.json").read_text())
    grades = {}
    for sheet in sorted(judge.glob("grades*.tsv")):
        for line in sheet.read_text().splitlines():
            code, grade = line.split("\t")[:2]
            grades.setdefault(code[:3], {})[index[code]] = int(grade)
    return data["rows"], grades


def dcg(values):
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(values))


def measure(urls, judged, k=10):
    seen, got, missing = set(), [], 0
    for url in urls[:k]:
        key = fusion.canonical_url(url)
        if key not in judged:
            missing += 1
        got.append(0 if key in seen else judged.get(key, 0))
        seen.add(key)
    ideal = dcg(sorted(judged.values(), reverse=True)[:k])
    useful = [u for u, g in zip(urls, got) if g >= 2]
    return {"ndcg": dcg(got) / ideal if ideal else 0, "p10": sum(g >= 2 for g in got) / k, "best": sum(g == 3 for g in got),
            "junk": sum(g == 0 for g in got), "sites": len({authority.site_of(u) for u in useful}),
            "primary": sum(authority.classify(u, False)[0] in authority.PRIMARY_TYPES for u in useful), "unjudged": missing}


def round_robin(row, names=ISOLATED, k=10):
    """What plain concatenation gives: one from each index in turn, exact duplicates removed."""
    lists, out, seen = [[h["url"] for h in row["systems"][n]["hits"]] for n in names], [], set()
    for i in range(10):
        for urls in lists:
            if i < len(urls) and (key := fusion.canonical_url(urls[i])) not in seen:
                seen.add(key); out.append(urls[i])
    return out[:k]


def table(rows, grades):
    result = {}
    for row in rows:
        judged = grades[row["id"]]
        systems = {n: ([h["url"] for h in e["hits"]], e["s"], e["calls"]) for n, e in row["systems"].items()}
        systems["concatenation"] = (round_robin(row), max(row["systems"][n]["s"] for n in ISOLATED), 5)
        systems["hybrid"] = ([d["url"] for d in row["hybrid"]["top"]], row["hybrid"]["s"], row["hybrid"]["calls"])
        for name, (urls, seconds, calls) in systems.items():
            result.setdefault(name, {})[row["id"]] = {**measure(urls, judged), "s": seconds, "calls": calls}
    return result


def bootstrap(a, b, n=5000):
    """95% interval of the mean paired difference a-b."""
    diff, rng = [x - y for x, y in zip(a, b)], random.Random(3)
    means = sorted(st.mean(rng.choices(diff, k=len(diff))) for _ in range(n))
    return means[int(n * .025)], means[int(n * .975)]


if __name__ == "__main__":
    rows, grades = load(sys.argv[1], sys.argv[2])
    result = table(rows, grades)
    keys = ["ndcg", "p10", "best", "junk", "sites", "primary", "s", "calls", "unjudged"]

    def show(ids, title):
        print(f"\n### {title} (n={len(ids)})\n{'':15}" + "".join(f"{k:>9}" for k in keys))
        for name, per in sorted(result.items(), key=lambda kv: -st.mean(kv[1][i]["ndcg"] for i in ids)):
            print(f"{name:15}" + "".join(f"{st.mean(per[i][k] for i in ids):9.3f}" for k in keys))

    ids = [r["id"] for r in rows]
    show(ids, "all")
    if "--by-category" in sys.argv:
        for category in dict.fromkeys(r["cat"] for r in rows):
            show([r["id"] for r in rows if r["cat"] == category], category)
    print("\npaired nDCG difference, hybrid minus X (95% bootstrap interval; queries won/lost)")
    hybrid = [result["hybrid"][i]["ndcg"] for i in ids]
    for name, per in result.items():
        if name != "hybrid":
            other = [per[i]["ndcg"] for i in ids]
            low, high = bootstrap(hybrid, other)
            print(f"  {name:14} {st.mean(hybrid) - st.mean(other):+.3f}  [{low:+.3f}, {high:+.3f}]  {sum(h > o for h, o in zip(hybrid, other))}/{sum(h < o for h, o in zip(hybrid, other))}")
