"""router service — classifies a question and forwards to the right backend.

Exposes:
- POST /route      — classify + forward; returns the backend's response plus the routing decision
- GET  /metrics    — Prometheus text format
- GET  /decisions  — recent routing decisions (in-memory log, for analyze_routing.py)

Honors Track — TODO implementations required. The starter wires the FastAPI
surface, instrumentation, the shared request-id header, and the in-memory
decision log; learners implement the classifier and the backend call.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from collections import deque
from typing import Literal

import httpx
from fastapi import FastAPI, Request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel
from starlette.responses import Response

SERVICE = os.environ.get("SERVICE_NAME", "router")
NER_KG_URL = os.environ.get("NER_KG_URL", "http://ner-kg:8000")
RAG_URL = os.environ.get("RAG_URL", "http://rag:8000")

# Structured logger — one JSON line per routing decision, carrying the shared
# X-Request-ID so the router's log correlates with the backend's log for the
# same request (Task 4). Backends echo the same id in their own middleware.
logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(SERVICE)

app = FastAPI()

REQUESTS = Counter(
    "service_requests_total", "Requests per endpoint", ["service", "endpoint", "status"]
)
LATENCY = Histogram(
    "service_request_latency_seconds",
    "Request latency by endpoint",
    ["service", "endpoint"],
)
ROUTING_DECISIONS = Counter(
    "router_decisions_total", "Routing decisions by target backend", ["target"]
)

# In-memory routing decision log. Bounded to keep memory predictable in CI.
_DECISIONS: deque[dict] = deque(maxlen=1000)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    request.state.request_id = request_id
    start = time.perf_counter()
    response = await call_next(request)
    LATENCY.labels(SERVICE, request.url.path).observe(time.perf_counter() - start)
    REQUESTS.labels(SERVICE, request.url.path, str(response.status_code)).inc()
    response.headers["x-request-id"] = request_id
    return response


class RouteIn(BaseModel):
    question: str


Target = Literal["ner-kg", "rag"]


# --- routing classifier ------------------------------------------------------
# Rule-based scorer. Each backend has a lexicon of signal phrases; the class
# with the higher score wins. `ner-kg` owns extraction- and knowledge-graph-
# shaped questions (named entities, "list/find/extract", relationship lookups
# like acquisitions/suppliers/parent company). `rag` owns open-ended explanatory
# questions ("explain", "why", "how does X work", "describe the difference").
# On a tie or zero signal we default to `rag`, the general-knowledge fallback.
# Rationale is documented in architecture.md.

_NER_KG_SIGNALS = (
    "extract", "entities", "entity", "named entit", "organization",
    "people and organization", "companies", "company", "product",
    "supplier", "knowledge graph", "acquired", "acquire", "parent company",
    "mentioned", "list all", "return the", "find every", "type organization",
)
_RAG_SIGNALS = (
    "explain", "summarize", "describe", "why ", "why does", "how does",
    "how should", "walk me through", "trade-off", "tradeoff",
    "difference between", "role of", " works", "think about",
)


def _count_signals(text: str, signals: tuple[str, ...]) -> int:
    return sum(1 for s in signals if s in text)


def classify_question(question: str) -> Target:
    """Return the backend ('ner-kg' or 'rag') that should answer this question.

    Rule-based lexical scorer: whichever backend accumulates more signal-phrase
    hits wins; ties and zero-signal questions fall back to 'rag'.
    """
    q = question.lower()
    ner_kg_score = _count_signals(q, _NER_KG_SIGNALS)
    rag_score = _count_signals(q, _RAG_SIGNALS)
    if ner_kg_score > rag_score:
        return "ner-kg"
    return "rag"


# KG-shaped questions ask about relationships between named things; plain
# extraction questions ask to pull entities out of a supplied text.
_KG_SIGNALS = (
    "companies", "acquired", "acquire", "supplier", "parent company",
    "knowledge graph", "who are", "which companies",
)


def _ner_kg_endpoint(question: str) -> str:
    q = question.lower()
    if _count_signals(q, _KG_SIGNALS):
        return "/kg/query"
    return "/extract"


async def forward_to_backend(target: Target, question: str, request_id: str) -> dict:
    """Forward the question to the chosen backend and return its JSON.

    The shared request-id is propagated as the X-Request-ID header so the
    backend echoes it in its own logs/metrics and the trace stays continuous.
    """
    headers = {"X-Request-ID": request_id}
    async with httpx.AsyncClient(timeout=10.0) as client:
        if target == "ner-kg":
            endpoint = _ner_kg_endpoint(question)
            if endpoint == "/kg/query":
                payload = {"cypher": question}
            else:
                payload = {"text": question}
            resp = await client.post(
                f"{NER_KG_URL}{endpoint}", json=payload, headers=headers
            )
        else:
            resp = await client.post(
                f"{RAG_URL}/rag/answer", json={"question": question}, headers=headers
            )
        resp.raise_for_status()
        return resp.json()


@app.post("/route")
async def route(payload: RouteIn, request: Request) -> dict:
    request_id = request.state.request_id
    target = classify_question(payload.question)
    ROUTING_DECISIONS.labels(target).inc()

    # The backend may be unreachable (e.g. in-process unit tests with no live
    # backend). We still return a 200 routing decision — the routing verdict is
    # the router's own responsibility; backend availability is a separate error.
    backend_ok = True
    try:
        backend_response = await forward_to_backend(
            target, payload.question, request_id
        )
    except Exception as exc:  # noqa: BLE001 — surface any backend failure as data
        backend_ok = False
        backend_response = {"error": type(exc).__name__, "detail": str(exc)}

    decision = {
        "request_id": request_id,
        "question": payload.question,
        "target": target,
        "backend_ok": backend_ok,
        "ts": time.time(),
    }
    _DECISIONS.append(decision)
    logger.info(json.dumps({"service": SERVICE, **decision}))

    return {
        "decision": decision,
        "target": target,
        "request_id": request_id,
        "backend_response": backend_response,
    }


@app.get("/decisions")
def decisions(limit: int = 1000) -> dict:
    return {"decisions": list(_DECISIONS)[-limit:]}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
