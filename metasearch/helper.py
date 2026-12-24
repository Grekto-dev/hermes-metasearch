"""Client for the local helper (sidecar/server.py). Every call degrades to ``None`` when it is down."""

from __future__ import annotations

import base64
import logging
import time

import httpx

logger = logging.getLogger(__name__)


class Helper:
    def __init__(self, url: str = "http://127.0.0.1:8899"):
        self.url = url.rstrip("/")
        self._down_until = 0.0

    def _post(self, client: httpx.Client, path: str, payload: dict, timeout: float) -> dict | None:
        if not self.url or time.monotonic() < self._down_until:
            return None
        try:
            response = client.post(self.url + path, json=payload, timeout=httpx.Timeout(timeout, connect=0.5))
            return response.json() if response.status_code == 200 else None
        except httpx.ConnectError:
            self._down_until = time.monotonic() + 30
            logger.info("metasearch helper is not running; using lexical ranking")
        except (httpx.HTTPError, ValueError) as exc:
            logger.info("metasearch helper %s failed: %s", path, type(exc).__name__)
        return None

    def rerank(self, client: httpx.Client, query: str, documents: list[str], timeout: float = 12) -> list[float] | None:
        data = self._post(client, "/rerank", {"query": query, "documents": documents}, timeout) if documents else None
        scores = (data or {}).get("scores")
        return scores if scores and len(scores) == len(documents) else None

    def embed(self, client: httpx.Client, texts: list[str], timeout: float = 8) -> list[list[float]] | None:
        data = self._post(client, "/embed", {"texts": texts}, timeout) if texts else None
        vectors = (data or {}).get("vectors")
        return vectors if vectors and len(vectors) == len(texts) else None

    def readable(self, client: httpx.Client, url: str, content_type: str, body: bytes, timeout: float = 45) -> dict | None:
        return self._post(client, "/readable", {"url": url, "content_type": content_type, "body_b64": base64.b64encode(body).decode()}, timeout)

    def healthy(self, client: httpx.Client) -> bool:
        try:
            return client.get(self.url + "/health", timeout=1).status_code == 200
        except httpx.HTTPError:
            return False
