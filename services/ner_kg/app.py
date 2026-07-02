"""ner-kg service — extracts entities and answers KG queries.

Exposes:
- POST /extract   — entity extraction from a text
- POST /kg/query  — small KG lookup
- GET  /metrics   — Prometheus text format

Honors Track — TODO implementations required. The starter wires the FastAPI
surface, instrumentation, and the request-id header echo; learners implement
the actual extraction + KG logic.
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

SERVICE = os.environ.get("SERVICE_NAME", "ner-kg")
app = FastAPI()

# Structured logger -- emits one JSON line per request that includes the
# X-Request-ID so cross-service logs can be joined by id (Task 4 in the
# learner guide). The handler ships configured at INFO; the middleware
# below writes one log line per response.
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


class ExtractIn(BaseModel):
    text: str


class KgQueryIn(BaseModel):
    cypher: str


# --- entity extraction -------------------------------------------------------
# Dependency-light NER: no spaCy in the service image (only fastapi / pydantic /
# prometheus-client), so we lean on orthographic cues. Capitalised token runs
# are candidate entities; a small suffix/keyword table assigns a coarse label.
# The point of the stretch is the topology and observability, not SOTA NER, so a
# deterministic rule-based extractor keeps the service fast and reproducible.

_ORG_SUFFIXES = (
    "Inc", "Inc.", "Corp", "Corp.", "Corporation", "Ltd", "Ltd.", "LLC",
    "PLC", "Co", "Co.", "Company", "Group", "Holdings", "Technologies",
    "Systems", "Labs", "AI",
)
_STOPWORD_CAPS = {
    "The", "A", "An", "This", "That", "These", "Those", "What", "Which",
    "Who", "Where", "When", "Why", "How", "List", "Find", "Extract",
    "Return", "Summarize", "Explain", "Describe",
}
_CANDIDATE_RE = re.compile(r"[A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*)*")


def _label_for(span: str) -> str:
    """Assign a coarse entity label from surface cues."""
    tokens = span.split()
    if any(tok.rstrip(".") in {s.rstrip(".") for s in _ORG_SUFFIXES} for tok in tokens):
        return "ORG"
    if span.isupper() and len(span) <= 6:
        # Short all-caps token, e.g. TSMC / IBM — treat as an organisation.
        return "ORG"
    if len(tokens) >= 2:
        return "PERSON"
    return "ENTITY"


def _extract_entities(text: str) -> list[dict]:
    entities: list[dict] = []
    seen: set[str] = set()
    for match in _CANDIDATE_RE.finditer(text):
        span = match.group(0).strip(" .,")
        if not span or span in seen:
            continue
        # Drop leading sentence-initial stopwords ("What entities ...").
        head, _, rest = span.partition(" ")
        if head in _STOPWORD_CAPS:
            span = rest.strip()
        if not span or span in seen:
            continue
        seen.add(span)
        entities.append({"text": span, "label": _label_for(span)})
    return entities


@app.post("/extract")
def extract(payload: ExtractIn) -> dict:
    """Extract candidate named entities from free text.

    Returns {"entities": [{"text": ..., "label": ...}, ...], "count": N}.
    """
    entities = _extract_entities(payload.text)
    return {"entities": entities, "count": len(entities)}


# --- tiny knowledge graph ----------------------------------------------------
# A handful of triples stands in for the M10 KG. `/kg/query` accepts a Cypher-ish
# string but matches it heuristically: any triple whose subject, relation, or
# object appears (case-insensitively) in the query is returned.

_TRIPLES: list[dict] = [
    {"subject": "Microsoft", "relation": "acquired", "object": "Activision Blizzard"},
    {"subject": "Microsoft", "relation": "acquired", "object": "GitHub"},
    {"subject": "Microsoft", "relation": "acquired", "object": "Nuance"},
    {"subject": "Google", "relation": "acquired", "object": "DeepMind"},
    {"subject": "Google", "relation": "acquired", "object": "Fitbit"},
    {"subject": "TSMC", "relation": "supplier", "object": "ASML"},
    {"subject": "TSMC", "relation": "customer", "object": "Apple"},
    {"subject": "TSMC", "relation": "customer", "object": "Nvidia"},
    {"subject": "Nvidia", "relation": "produces", "object": "GPU"},
    {"subject": "OpenAI", "relation": "backed_by", "object": "Microsoft"},
]


@app.post("/kg/query")
def kg_query(payload: KgQueryIn) -> dict:
    """Return knowledge-graph triples matching the query.

    Naive matcher: a triple is returned if any of its subject/relation/object
    tokens appears (case-insensitively) in the query string.
    """
    q = payload.cypher.lower()
    rows = [
        t for t in _TRIPLES
        if t["subject"].lower() in q
        or t["relation"].lower() in q
        or t["object"].lower() in q
    ]
    return {"rows": rows, "count": len(rows)}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
