# Routing Analysis Report

Consolidated multi-service evaluation: routing accuracy on the held-out fixture, per-service request volume and error rates scraped from each `/metrics` endpoint, the distribution of routing decisions across backends, and cross-service correlation via the shared request-id.

## Routing Accuracy

- Accuracy: **1.000** (15/15 correct) against the fixture's `expected` labels.
- Floor required by the rubric: 0.80 — PASS.

| Question | Expected | Routed | Match |
| --- | --- | --- | --- |
| Extract the company names mentioned in this earnings report. | ner-kg | ner-kg | ✓ |
| List all people and organizations in this article. | ner-kg | ner-kg | ✓ |
| What entities appear in the following text? | ner-kg | ner-kg | ✓ |
| Find every product mentioned in this paragraph. | ner-kg | ner-kg | ✓ |
| Which companies has Microsoft acquired since 2020? | ner-kg | ner-kg | ✓ |
| Who are the suppliers of TSMC according to the knowledge graph? | ner-kg | ner-kg | ✓ |
| What is the parent company of Anthropic? | ner-kg | ner-kg | ✓ |
| Return the entities of type ORGANIZATION in this passage. | ner-kg | ner-kg | ✓ |
| Summarize how transformer attention works. | rag | rag | ✓ |
| Explain the trade-off between micro and macro F1. | rag | rag | ✓ |
| How should I think about latency-vs-load profiling for an inference service? | rag | rag | ✓ |
| Why does prometheus prefer histograms over summaries for latency? | rag | rag | ✓ |
| What is the role of a router in a multi-agent system? | rag | rag | ✓ |
| Walk me through how RAG grounding rate is computed. | rag | rag | ✓ |
| Describe the difference between vector and keyword retrieval. | rag | rag | ✓ |

## Per-Service Metrics

| Service | Requests | Errors | Error Rate |
| --- | --- | --- | --- |
| router | 18 | 0 | 0.0% |
| ner-kg | 10 | 0 | 0.0% |
| rag | 9 | 0 | 0.0% |

## Routing Pattern

- `ner-kg`: 8/15 decisions (53%).
- `rag`: 7/15 decisions (47%).

The dominant backend is `ner-kg` (53% of traffic). A persistent imbalance like this is the signal you would use to decide which service to scale independently — the payoff of the microservice split.

## Cross-Service Correlation

The router mints a `uuid4` request-id per inbound `/route` call and forwards it as the `X-Request-ID` header on its downstream httpx call. Each backend's middleware reads that header and echoes it on every log line it emits, so a single `docker compose logs | grep <request-id>` yields a continuous trace across the router and whichever backend handled the request. The same id is returned on the `/route` response header and stored in the router's in-memory decision log, letting this report join a routing verdict to its downstream service activity.

- Example request-id captured this run: `1b91cd1d-1c48-45b5-8886-dd3e9b9386ad`
