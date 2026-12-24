"""Local ranking and reading helper for Hermes Metasearch. Loopback only, standard-library HTTP.

POST /rerank   {"query", "documents": [str]}        -> {"scores": [float 0..1]}
POST /embed    {"texts": [str]}                     -> {"vectors": [[float]]}   (unit length)
POST /readable {"url", "content_type", "body_b64"}  -> {"title", "text", "published"}
GET  /health
Models load on first use and are dropped after IDLE_SECONDS, so an idle helper stays small.
"""

from __future__ import annotations

import base64
import gc
import io
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

os.environ["ORT_DISABLE_TELEMETRY"] = "1"  # official onnxruntime builds report to Microsoft unless told not to; read at import

HOST, PORT = "127.0.0.1", int(os.environ.get("METASEARCH_HELPER_PORT", "8899"))
MODELS = Path(os.environ.get("METASEARCH_MODELS", Path(__file__).resolve().parent / "models"))
RERANKER = os.environ.get("METASEARCH_RERANKER", "mminilm")
THREADS = int(os.environ.get("METASEARCH_THREADS") or max(1, min(6, (os.cpu_count() or 2) // 2)))
IDLE_SECONDS = 1800
CALIBRATION = {"mminilm": (3.0, 3.0), "bge-m3": (0.0, 3.0), "gte": (0.0, 1.0)}  # (centre, spread) of the logits
MAX_BODY = 40_000_000
log = logging.getLogger("metasearch-helper")


class Model:
    """One ONNX encoder with its tokenizer."""

    def __init__(self, name: str, max_tokens: int):
        self.name, self.max_tokens = name, max_tokens
        self._session = self._tokenizer = None
        self._lock = threading.Lock()
        self.last_used = 0.0

    def _load(self) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = THREADS
        options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False  # give memory back between searches
        self._tokenizer = Tokenizer.from_file(str(MODELS / self.name / "tokenizer.json"))
        self._tokenizer.enable_truncation(self.max_tokens)
        self._session = ort.InferenceSession(str(MODELS / self.name / "model.onnx"), options, providers=["CPUExecutionProvider"])

    def run(self, items: list, batch: int = 16) -> list[tuple[np.ndarray, np.ndarray]]:
        """``(output row, attention row)`` per item. Items are batched by length to avoid padding waste."""
        with self._lock:
            if self._session is None:
                self._load()
            self.last_used = time.monotonic()
            encoded = self._tokenizer.encode_batch(items)
            order = sorted(range(len(items)), key=lambda i: len(encoded[i].ids))
            names = {i.name for i in self._session.get_inputs()}
            out: list = [None] * len(items)
            for start in range(0, len(order), batch):
                chunk = order[start:start + batch]
                width = max(len(encoded[i].ids) for i in chunk)
                ids = np.ones((len(chunk), width), dtype=np.int64)  # XLM-R pad id is 1
                mask = np.zeros((len(chunk), width), dtype=np.int64)
                for row, i in enumerate(chunk):
                    n = len(encoded[i].ids)
                    ids[row, :n], mask[row, :n] = encoded[i].ids, 1
                feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
                result = self._session.run(None, {k: v for k, v in feed.items() if k in names})[0]
                for row, i in enumerate(chunk):
                    out[i] = (result[row], mask[row])
            return out

    def unload_if_idle(self) -> None:
        with self._lock:
            if self._session is not None and time.monotonic() - self.last_used > IDLE_SECONDS:
                self._session = self._tokenizer = None
                gc.collect()


reranker = Model(RERANKER, 320)
embedder = Model("e5", 128)


def rerank(payload: dict) -> dict:
    query, documents = str(payload["query"])[:1000], [str(d)[:4000] for d in payload["documents"][:200]]
    if not documents:
        return {"scores": []}
    rows = reranker.run([(query, d) for d in documents])
    logits = np.array([float(np.ravel(r)[0]) for r, _ in rows])
    # These models saturate: a plain sigmoid calls every decent page 1.0. Soften so good and best stay apart.
    centre, spread = CALIBRATION.get(RERANKER, (0.0, 1.0))
    return {"scores": [round(float(x), 5) for x in 1 / (1 + np.exp(-(logits - centre) / spread))], "logits": logits.round(3).tolist(),
            "model": RERANKER}


def embed(payload: dict) -> dict:
    texts = ["passage: " + str(t)[:2000] for t in payload["texts"][:200]]
    if not texts:
        return {"vectors": []}
    vectors = []
    for hidden, mask in embedder.run(texts):
        hidden = hidden[: len(mask)]
        mean = (hidden * mask[:, None]).sum(0) / max(1, mask.sum())
        vectors.append((mean / (np.linalg.norm(mean) or 1)).round(5).tolist())
    return {"vectors": vectors}


_pdfium = threading.Lock()


def _pdf(body: bytes) -> dict:
    text = ""
    if shutil.which("pdftotext"):  # poppler keeps columns and tables better; not every computer has it
        done = subprocess.run(["pdftotext", "-layout", "-nopgbrk", "-enc", "UTF-8", "-", "-"], input=body, capture_output=True, timeout=40, check=False)
        text = done.stdout.decode("utf-8", "replace")
    if not text.strip():
        import pypdfium2

        with _pdfium:  # PDFium is not thread-safe
            document = pypdfium2.PdfDocument(body)
            try:
                text = "\n\n".join(page.get_textpage().get_text_bounded() for page in document)
            finally:
                document.close()
    title = ""
    try:
        from pypdf import PdfReader

        info = PdfReader(io.BytesIO(body)).metadata
        title = str((info and info.title) or "")
    except Exception:  # a damaged info dictionary must not lose the text
        log.debug("no PDF metadata")
    return {"title": title, "text": "\n".join(line.rstrip() for line in text.splitlines()), "published": None}


def readable(payload: dict) -> dict:
    body, kind = base64.b64decode(payload["body_b64"]), str(payload.get("content_type") or "").lower()
    if body[:5] == b"%PDF-" or "pdf" in kind:
        return _pdf(body)
    import trafilatura

    text = trafilatura.extract(body, url=payload.get("url"), output_format="markdown", include_links=False, include_tables=True,
                               include_comments=False, favor_recall=True) or ""
    meta = trafilatura.extract_metadata(body, default_url=payload.get("url"))
    return {"title": (meta and meta.title) or "", "text": text, "published": meta and meta.date}


ROUTES = {"/rerank": rerank, "/embed": embed, "/readable": readable}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send(200, {"ok": True, "reranker": RERANKER, "loaded": reranker._session is not None})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        route = ROUTES.get(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        # A browser page could post here cross-origin; JSON content type forces a preflight we never grant.
        if route is None or not 0 < length <= MAX_BODY or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            self.close_connection = True
            return self._send(404 if route is None else 400, {"error": "bad request"})
        try:
            self._send(200, route(json.loads(self.rfile.read(length))))
        except Exception as exc:
            log.warning("%s failed: %s", self.path, exc)
            self._send(500, {"error": type(exc).__name__})

    def log_message(self, *args) -> None:
        """Queries are private; no access log."""


def _reaper() -> None:
    while True:
        time.sleep(120)
        reranker.unload_if_idle()
        embedder.unload_if_idle()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
    threading.Thread(target=_reaper, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    log.info("listening on http://%s:%s with reranker %s", HOST, PORT, RERANKER)
    server.serve_forever()
