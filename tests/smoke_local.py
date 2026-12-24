"""Install the local services for real in a temporary folder, use them, repair, remove. Downloads about 400 MB.

Run by hand or in CI: python tests/smoke_local.py [--keep-systemd]. Without the flag systemd is ignored, so an installation already
on this computer is not touched.
"""
import base64
import shutil
import sys
import tempfile
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from metasearch import local  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")  # a redirected Windows console is still cp1252
if "--keep-systemd" not in sys.argv:
    local._systemd = lambda: False


def pdf(text: str) -> bytes:
    """A one-page PDF, small enough to read here."""
    stream = f"BT /F1 24 Tf 72 700 Td ({text}) Tj ET".encode()
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
               b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
               b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj%s endobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"xref\n0 6\n0000000000 65535 f \n" + table + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out)


base = Path(tempfile.mkdtemp()) / "pasta com espaço"
service = local.Local(base)
try:
    began = time.time()
    problems = service.install()
    print(f"installed in {time.time() - began:.0f} s", problems or "without problems")
    assert not problems, problems
    url = service.urls()["helper"]

    def ask(path, payload):
        reply = httpx.post(url + path, json=payload, timeout=120, trust_env=False)
        reply.raise_for_status()
        return reply.json()

    good, bad = ask("/rerank", {"query": "prazo do aviso prévio", "documents": ["O aviso prévio é de trinta dias.", "Receita de bolo de cenoura."]})["scores"]
    assert good > bad, (good, bad)
    assert len(ask("/embed", {"texts": ["olá"]})["vectors"][0]) == 384
    page = {"url": "x", "content_type": "application/pdf", "body_b64": base64.b64encode(pdf("Hello metasearch")).decode()}
    assert "Hello metasearch" in ask("/readable", page)["text"]
    page = {"url": "https://example.org/", "content_type": "text/html", "body_b64": base64.b64encode(("<html><body><article><h1>Título</h1><p>" + "Ação e reação. " * 40 + "</p></article></body></html>").encode()).decode()}
    assert "Ação e reação" in ask("/readable", page)["text"]
    found = httpx.get(service.urls()["searxng"] + "/search", params={"q": "sqlite", "format": "json"}, timeout=30, trust_env=False)
    print("SearXNG:", found.status_code, len(found.json()["results"]), "results", found.json()["unresponsive_engines"])
    assert "SSL" not in found.text.partition('"unresponsive_engines"')[2], "SearXNG cannot read its certificates"
    before = service.urls()
    began = time.time()
    assert not service.install()  # repair: nothing to download again
    assert service.urls() == before, "the old services were still holding their ports"
    print(f"repaired in {time.time() - began:.0f} s")
    assert time.time() - began < 60
    if local.WINDOWS:  # what the next logon will do: run the command stored in the registry
        import subprocess
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, local.RUN_KEY) as key:
            command = winreg.QueryValueEx(key, local.RUN_NAME)[0]
        service.stop()
        assert not service.answers("helper"), "stop did not stop"
        subprocess.Popen(command)
        deadline = time.time() + 60
        while not all(service.answers(n) for n in local.PORTS):
            assert time.time() < deadline, "the logon command did not bring the services back"
            time.sleep(1)
        print("logon command works")
    ports = service.ports().values()  # forgotten by the removal
    service.remove(purge=True)
    time.sleep(2)
    assert all(local._free(p) for p in ports), "still running after removal"
    assert not list(base.iterdir()), list(base.iterdir())
    print("removed")
finally:
    service.remove(purge=True)
    shutil.rmtree(base.parent, ignore_errors=True)
