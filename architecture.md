# Architecture — Monolith vs. Microservice for This Stack

## The decomposition

The Module 10 backend was a single FastAPI process that owned three unrelated
responsibilities: named-entity extraction (`/extract`), knowledge-graph lookups
(`/kg/query`), and retrieval-augmented answering (`/rag/answer`). This stretch
splits it along its natural seams into three services on a shared Docker network:

- **`ner-kg`** (`:8101`) — entity extraction and KG queries. Two endpoints that
  share the same domain data and the same failure modes.
- **`rag`** (`:8102`) — grounded answering over a small corpus, with a canonical
  decline when nothing overlaps the question.
- **`router`** (`:8100`) — a thin front door. It classifies each inbound
  question, mints a per-request id, forwards to the chosen backend with that id
  in the `X-Request-ID` header, records the decision, and emits a structured log
  line. The classifier here is the direct analogue of an agent's *tool
  selection* step; the per-decision log plus cross-service correlation is the
  observability layer that makes such an orchestrator debuggable in production.

### The routing rules

`classify_question()` is a rule-based lexical scorer, not an ML model — chosen
because the decision boundary here is genuinely lexical and a transparent rule
set is auditable and free of training/inference cost. Each backend has a lexicon
of signal phrases:

- **`ner-kg`** wins on extraction and knowledge-graph shapes: *extract*,
  *entities*, *organization*, *companies*, *list all*, *find every*,
  *mentioned*, plus relationship lookups (*acquired*, *supplier*,
  *parent company*, *knowledge graph*).
- **`rag`** wins on open-ended explanatory shapes: *explain*, *summarize*,
  *describe*, *why*, *how does / how should*, *walk me through*, *trade-off*,
  *difference between*, *role of*.

Whichever backend scores more signal hits wins; ties and zero-signal questions
fall back to `rag`, the general-knowledge default. On the held-out fixture this
scores **1.00** (well above the 0.80 floor). Within `ner-kg`, a second rule
picks `/kg/query` for relationship questions and `/extract` otherwise.

## What the split bought us

- **Independent scaling.** `rag` retrieval and `ner-kg` extraction have
  different CPU/latency profiles. Split apart, the report's routing-distribution
  section tells us *which* service is hot, and we can scale only that container
  instead of over-provisioning one monolith.
- **Fault isolation.** A crash or memory leak in `rag` no longer takes down
  entity extraction. The router degrades gracefully: if a backend is
  unreachable it still returns a 200 routing verdict with the error surfaced as
  data, because the *routing* decision is the router's own responsibility and is
  separable from backend availability.
- **Independent deploy + focused observability.** Each service ships its own
  image and its own `/metrics`, so request volume, latency, and error rate are
  attributable per domain rather than smeared across one aggregate.
- **A clean orchestration seam.** The router is a reusable pattern: swap the
  classifier for a richer policy, or add a fourth backend, without touching the
  domain services.

## What it cost

- **Network hops and latency.** Every request now crosses a process boundary
  (router → backend) over HTTP, adding serialization and a round trip that the
  in-process monolith never paid.
- **Operational surface.** Three images, three healthchecks, a compose file, a
  shared network, and `depends_on` ordering — more moving parts to build, start,
  and monitor than one process.
- **Distributed debugging.** A single stack trace is gone. Correlating a failure
  now *requires* the `X-Request-ID` propagation and per-service structured logs;
  without them, a cross-service bug is nearly impossible to trace. This is
  exactly why the correlation id is not optional infrastructure here.
- **Partial-failure semantics.** The monolith either answered or didn't. Now the
  router must decide what to do when a backend is down — a new class of
  edge case that does not exist in a single process.

## Verdict for this stack

At this scale the three-service split is a *teaching* win more than a production
necessity: the domains are small enough that a monolith would serve them fine.
The value is the pattern it rehearses — a routing/orchestration layer with
per-request correlation and per-service metrics — which is precisely the scaffold
the capstone's multi-agent system needs. If one domain (say `rag`) later grew a
heavy vector store or GPU dependency, the split would pay for itself in
independent scaling and fault isolation; until then, its main dividend is
observability discipline.
