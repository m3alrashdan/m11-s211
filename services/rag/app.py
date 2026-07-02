"""rag service — answers questions over a small grounded corpus.

Exposes:
- POST /rag/answer — RAG answer endpoint
- GET  /metrics    — Prometheus text format

Honors Track — TODO implementations required.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid

from fastapi import FastAPI, Request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel
from starlette.responses import Response

SERVICE = os.environ.get("SERVICE_NAME", "rag")
app = FastAPI()

# Structured logger -- emits one JSON line per request that includes the
# X-Request-ID so cross-service logs can be joined by id (Task 4 in the
# learner guide).
logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(SERVICE)


REQUESTS = Counter(
    "service_requests_total", "Requests per endpoint", ["service", "endpoint", "status"]
)
LATENCY = Histogram(
    "service_request_latency_seconds",
    "Request latency by endpoint",
    ["service", "endpoint"],
)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    LATENCY.labels(SERVICE, request.url.path).observe(elapsed_ms / 1000.0)
    REQUESTS.labels(SERVICE, request.url.path, str(response.status_code)).inc()
    response.headers["x-request-id"] = request_id
    logger.info(json.dumps({
        "service": SERVICE,
        "request_id": request_id,
        "path": request.url.path,
        "status": response.status_code,
        "latency_ms": round(elapsed_ms, 3),
    }))
    return response


class AnswerIn(BaseModel):
    question: str


# Canonical decline string, reused from the M10/M11 grounding discipline: when
# no corpus passage overlaps the question, we refuse rather than hallucinate.
DECLINE = "I don't have a grounded source to answer that."

# Small grounded corpus. Retrieval is bag-of-words overlap — deliberately
# simple so the service is deterministic and needs no model weights or vector
# store in the image. Each doc carries an id used as the citation source.
_CORPUS: list[dict] = [
    {
        "id": "doc-attention",
        "text": (
            "Transformer attention lets every token attend to every other token "
            "in the sequence. Query, key, and value projections produce weights "
            "that score how much each token contributes to the representation of "
            "another, which is how the model captures long-range context."
        ),
    },
    {
        "id": "doc-f1",
        "text": (
            "Micro F1 pools true positives, false positives, and false negatives "
            "across all classes before computing the score, so it is dominated by "
            "frequent classes. Macro F1 averages the per-class F1 equally, so rare "
            "classes count as much as common ones. The trade-off is class balance "
            "versus overall volume."
        ),
    },
    {
        "id": "doc-latency-load",
        "text": (
            "Latency-versus-load profiling means measuring how response time "
            "degrades as concurrent load rises on an inference service. You watch "
            "tail latency (p95/p99) against throughput to find the knee where the "
            "service saturates, rather than trusting a single average."
        ),
    },
    {
        "id": "doc-histograms",
        "text": (
            "Prometheus prefers histograms over summaries for latency because "
            "histogram buckets are aggregatable across instances, letting you "
            "compute quantiles server-side over the whole fleet. Summary quantiles "
            "are computed per instance and cannot be meaningfully averaged."
        ),
    },
    {
        "id": "doc-router",
        "text": (
            "In a multi-agent system the router classifies each incoming request "
            "and dispatches it to the specialised agent or tool best suited to "
            "answer it. It is the orchestration layer that turns a set of narrow "
            "capabilities into one coherent system, analogous to tool selection."
        ),
    },
    {
        "id": "doc-grounding-rate",
        "text": (
            "RAG grounding rate is the fraction of answered questions whose answer "
            "is supported by at least one retrieved source. You divide grounded "
            "answers by total answers; declines to answer are excluded from the "
            "numerator so the metric rewards honest refusals."
        ),
    },
    {
        "id": "doc-retrieval",
        "text": (
            "Vector retrieval embeds text into a dense space and ranks passages by "
            "semantic similarity, catching paraphrases. Keyword retrieval matches "
            "exact terms and is precise on rare tokens but brittle to synonyms. "
            "Hybrid retrieval combines both."
        ),
    },
]

_STOP = {
    "the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is", "are",
    "how", "what", "why", "does", "do", "should", "i", "me", "between", "about",
    "over", "this", "that", "explain", "describe", "summarize", "walk", "through",
}


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP}


def _retrieve(question: str) -> tuple[dict | None, int]:
    """Return the best-overlapping corpus doc and its overlap score."""
    q_tokens = _tokens(question)
    best: dict | None = None
    best_score = 0
    for doc in _CORPUS:
        score = len(q_tokens & _tokens(doc["text"]))
        if score > best_score:
            best, best_score = doc, score
    return best, best_score


@app.post("/rag/answer")
def answer(payload: AnswerIn) -> dict:
    """Answer a question from the grounded corpus, or decline.

    Returns {"answer": ..., "sources": [...], "grounded": bool}. When no passage
    overlaps the question the answer is the canonical decline string with an
    empty sources list.
    """
    doc, score = _retrieve(payload.question)
    if doc is None or score < 2:
        return {"answer": DECLINE, "sources": [], "grounded": False}
    return {"answer": doc["text"], "sources": [doc["id"]], "grounded": True}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
