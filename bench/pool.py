"""Build blind judging sheets from a collection. Usage: pool.py <collected.json> <out_dir> [parts] [--top-only]"""
import datetime as dt, json, random, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from metasearch import fusion
from metasearch.models import Hit
from metasearch.planner import fold, tokens

data, out, parts = json.loads(Path(sys.argv[1]).read_text()), Path(sys.argv[2]), int(sys.argv[3])
top_only = "--top-only" in sys.argv
out.mkdir(parents=True, exist_ok=True)
rng = random.Random(7)
sheets = [[] for _ in range(parts)]
index, total = {}, 0
for n, row in enumerate(data["rows"]):
    pool = {}
    def add(url, title, snippet, published):
        key = fusion.canonical_url(url)
        old = pool.get(key)
        if not old or len(snippet) > len(old[2]):
            pool[key] = (url, title or (old and old[1]) or "", snippet, published or (old and old[3]))
    for entry in row["systems"].values():
        for h in entry["hits"]:
            add(h["url"], h["title"], h["snippet"], h["published"])
    for h in row["hybrid"]["top"] + ([] if top_only else row["hybrid"]["hits"]):
        add(h["url"], h["title"], h["snippet"], h["published"])
    items = list(pool.items()); rng.shuffle(items)
    terms = {t for t in tokens(fold(row["q"])) if len(t) > 2}
    lines = [f"\n## {row['id']}\nCONSULTA: {row['q']}\nNECESSIDADE: {row['need']}\n"]
    for i, (key, (url, title, snippet, published)) in enumerate(items, 1):
        code = f"{row['id']}-{i:03d}"
        index[code] = key
        lines.append(f"[{code}] {title[:140]}\n  {url[:160]} | data: {published or '?'}\n  {fusion.best_passage(snippet, terms, 420)}")
    total += len(items)
    sheets[n % parts].append("\n".join(lines))
for i, sheet in enumerate(sheets):
    (out / f"sheet{i + 1}.md").write_text("\n".join(sheet))
(out / "index.json").write_text(json.dumps(index))
print("documents to judge:", total, [len("".join(s)) for s in sheets])
