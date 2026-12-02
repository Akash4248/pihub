# PIHUB Microservices Architecture, Communication & MSA Concepts Guide

**Branch:** `feature/microservices-architecture`  
**Last Verified:** 2026-12-02

This document provides a complete reference for the **PIHUB Distributed Educational AI** backend architecture: its microservices, how they communicate, and the Microservices Architecture (MSA) patterns implemented in the codebase.

---

## 1. Service Inventory & Bounded Contexts

The backend (`pihub/backend/`) is decomposed into **6 domain microservices** plus supporting infrastructure stores:

| Service | Port | Primary Responsibility | Owned Datastore(s) | Entrypoint |
|---|---:|---|---|---|
| **API Gateway** (`gateway`) | `8000` | Public entry point, auth, rate limiting, circuit breakers, discovery, saga control plane, canonical pack catalog aggregation | `gateway_audit.sqlite3` | [gateway/app/main.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/gateway/app/main.py) |
| **Content Pipeline** (`content-pipeline`) | `8001` | Textbook/PDF ingestion, `EducationalChunkerV2`, `SectionParser`, `repair_chunks()`, hybrid RAG search, curriculum graph | `content_pipeline.sqlite3`, Qdrant (`educational_chunks_bge_m3`), `HybridChunkStore` | [content-pipeline/app/main.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/content-pipeline/app/main.py) |
| **Inference Service** (`inference-service`) | `8010` | Local LLM tutor (`llama.cpp` / GGUF), RAG-augmented prompt building, streaming & evaluation | `inference_service.sqlite3` | [inference-service/app/main.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/inference-service/app/main.py) |
| **PiHub Edge Node** (`pihub`) | `8020` | Classroom Raspberry Pi hub: device discovery, rosters, offline pack caching, student progress, sync reporting | `pihub.sqlite3` | [pihub/api/main.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/pihub/api/main.py) |
| **Pack Service** (`pack-service`) | `8030` | Learning pack generation, SQLite registry, Event Sourcing & CQRS lifecycle tracking, HTTP `Range` downloads, PDF catalog | `pack_index.sqlite3`, `pack_events.sqlite3`, `pack_service.sqlite3` | [pack-service/app/main.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/pack-service/app/main.py) |
| **Voice Service** (`voice-service`) | `8050` | STT, TTS, audio manifests, WebSocket/HTTP audio streaming, voice tutor orchestration | `voice_service.sqlite3` | [voice-service/app.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/voice-service/app.py) |

**Supporting Infrastructure:**
- **Nginx (`:80`)**: Reverse proxy in Docker Compose (`docker-compose.yml`).
- **Qdrant (`:6333`)**: Vector database for dense retrieval (`content-pipeline`).
- **MongoDB (`:27017`)**: Media/artifact metadata store.
- **RabbitMQ (`:5672`, optional)**: Async event broker with automatic in-memory fallback when offline.

---

## 2. Architecture & Communication Topology

```mermaid
flowchart LR
    Client["Mentora App / Classroom Client"] -->|"HTTP :8000 (or Nginx :80)"| GW["API Gateway (:8000)"]

    subgraph "Gateway Governance Layer"
        RL["RateLimitMiddleware"]
        TR["TracingMiddleware (W3C traceparent)"]
        AU["InternalAuthMiddleware"]
        CB["Circuit Breakers"]
        SD["ServiceRegistry"]
    end

    GW -->|"httpx + X-Internal-Service-Key + X-Service-Token + traceparent"| CP["content-pipeline (:8001)"]
    GW -->|"httpx (JSON / Stream)"| INF["inference-service (:8010)"]
    GW -->|"httpx (JSON / Range Stream)"| PS["pack-service (:8030)"]
    GW -->|"httpx (JSON)"| PH["pihub (:8020)"]
    GW -.->|"httpx (when enabled)"| VS["voice-service (:8050)"]

    INF -->|"POST /rag/search"| CP
    VS -->|"HTTP Tutor Query"| INF
    PH -->|"POST /internal/packs/{id}/synchronization"| PS

    CP --> Qdrant[("Qdrant (:6333)")]
    PS --> ES[("pack_events.sqlite3\n(Event Store + CQRS)")]
    PS -.->|"Async Events (fallback: in-memory)"| RMQ[["RabbitMQ (:5672)\npihub.events / pihub.dlq"]]
```

---

## 3. How the Microservices Communicate

### A. Client $\rightarrow$ Gateway $\rightarrow$ Downstream (Synchronous HTTP/REST & Streaming)
External clients (such as the Mentora Flutter app) communicate exclusively with the **API Gateway** (`:8000`).
- **Connection Pooling:** `gateway/app/main.py` initializes a shared `httpx.AsyncClient` (`max_connections=200`, `max_keepalive_connections=50`) on `app.state.http`.
- **Proxy Layer:** [upstream.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/gateway/app/services/upstream.py) exposes `proxy_request()` (JSON) and `proxy_stream()` (chunked binary streaming, e.g., `.tar.gz` pack downloads).
- **Target Resolution & Resilience:** Every proxied call resolves its destination URL via `get_service_registry().resolve(service_name, default_url=base_url)` and executes inside a per-service circuit breaker (`get_circuit_breaker_registry().get_breaker(service_name)`).
- **Header Propagation:** `prepare_proxy_headers()` injects:
  - `X-Internal-Service-Key`: Shared internal service secret ([security.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/shared/security.py)).
  - `X-Service-Token`: Short-lived signed JWT (`issue_service_token("gateway", audience=target_service)`).
  - `X-Request-ID`: Per-request correlation ID.
  - `traceparent`: W3C Distributed Tracing context header.
- **Domain Header Forwarding:** `GET /packs/{pack_id}/download` in [packs.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/gateway/app/routes/packs.py) forwards `X-Classroom-ID`, `X-Device-ID`, `X-User-ID`, and `Range` so `pack-service` can record `PackDownloaded` attribution and serve `206 Partial Content`.

### B. Direct Service-to-Service HTTP Calls
Certain workflows communicate directly between internal services:
1. **`inference-service` $\rightarrow$ `content-pipeline`:** During RAG chat/tutoring, `_search_context()` ([inference-service/app/main.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/inference-service/app/main.py)) posts to `POST /rag/search` to retrieve curriculum-ranked textbook chunks.
2. **`pihub` $\rightarrow$ `pack-service`:** `PackSyncReporter` ([pack_sync_reporter.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/pihub/sync/pack_sync_reporter.py)) posts synchronization acknowledgments to `POST /internal/packs/{pack_id}/synchronization` with `X-Internal-Service-Key`, `X-Service-Token`, `X-Request-ID`, and `traceparent`.
3. **`voice-service` $\rightarrow$ `inference-service`:** `tutor_adapter.py` and `tutor_engine.py` forward transcribed voice queries to `inference-service` over `httpx.AsyncClient`.

### C. Asynchronous & Event-Driven Communication
1. **Pack Lifecycle Event Store (SQLite):** `pack-service` records every lifecycle transition (`PackCreated`, `PackPublished`, `PackDownloaded`, `PackSynchronized`, `PackUpdated`, `PackDeleted`) in an append-only SQLite event store (`pack_events.sqlite3`) without needing an external broker.
2. **RabbitMQ EventBus & Outbox (`shared/events/`):** [bus.py](file:///home/akash/Desktop/NOTIMP/pihub/backend/shared/events/bus.py) connects via `aio_pika` to topic exchange `pihub.events` (with DLX `pihub.dlx` and DLQ `pihub.dlq`), and falls back automatically to an in-memory pub/sub bus if RabbitMQ is unreachable.

---

## 4. MSA Concepts Implemented in This Project

| # | MSA Concept | Where Implemented | How It Works in PIHUB |
|---|---|---|---|
| 1 | **API Gateway** | `gateway/app/main.py`, `upstream.py`, `routes/` | Single public entry point (`:8000`) handling routing, `GZipMiddleware`, canonical pack catalog aggregation, and request/response translation. |
| 2 | **Database-per-Service** | `shared/db/ownership.py` (`DATA_OWNERSHIP_CATALOG`) | Strict domain ownership: each service owns isolated SQLite DBs (`pihub.sqlite3`, `pack_index.sqlite3` + `pack_events.sqlite3`, `content_pipeline.sqlite3`, `inference_service.sqlite3`, `voice_service.sqlite3`, `gateway_audit.sqlite3`). Cross-service DB queries are prohibited. |
| 3 | **Event Sourcing (ES)** | `pack-service/app/events/event_store.py`, `event_service.py` | Immutable append-only `pack_events` log with optimistic concurrency (`UNIQUE(aggregate_id, aggregate_version)`), `idempotency_key` deduplication, and full state replay (`POST /packs/events/replay`). |
| 4 | **CQRS** | `pack-service/app/events/event_routes.py`, `projections.py` | Separates write commands (`publish`, `synchronization`, `delete`) from denormalized read projections (`pack_state`, `classroom_pack_state`, `/history`, `/status`, `/classrooms/{id}/packs`, `/distribution/analytics`). |
| 5 | **Orchestrated Saga (with Compensation)** | `shared/saga/orchestrator.py`, `pack_saga.py`, `POST /api/v1/sagas/pack-publication` | Coordinates multi-service pack publication (`pack-service` $\rightarrow$ `content-pipeline` $\rightarrow$ `pihub`) and runs backward compensating actions on failure. |
| 6 | **Circuit Breaker** | `shared/resilience/circuit_breaker.py`, `upstream.py` | Per-service Closed/Open/Half-Open breakers isolate downstream outages; inspectable/resettable via `/api/v1/system/circuit-breakers`. |
| 7 | **Rate Limiting** | `shared/resilience/` (`RateLimitMiddleware`) | Token-bucket rate limiting applied at the API Gateway. |
| 8 | **Dynamic Service Discovery & Load Balancing** | `shared/discovery/registry.py` (`ServiceRegistry`) | Tracks service instances, health status, and round-robin selection; bootstrapped on gateway startup and managed via `/api/v1/discovery/*`. |
| 9 | **Zero-Trust Inter-Service Security** | `shared/security.py`, `shared/auth/service_auth.py` | `InternalAuthMiddleware`, `require_admin` on mutating/control-plane routes, and signed `X-Service-Token` JWTs scoped by `SERVICE_PERMISSIONS`. |
| 10 | **Distributed Tracing & Correlation** | `shared/tracing/`, `TracingMiddleware` | Active on all 6 services; propagates W3C `traceparent` and `X-Request-ID` headers across hops, inspectable via `GET /api/v1/system/traces`. |
| 11 | **Transactional Outbox & Idempotent Consumer** | `shared/events/outbox.py`, `consumer.py` | Stages domain events alongside local DB writes and deduplicates consumed events by `event_id`. |
| 12 | **Graceful Degradation (Offline-First)** | `HybridChunkStore`, `EventBus`, `PackDownloadService` | `content-pipeline` falls back to local `HybridChunkStore` if Qdrant is down; `EventBus` falls back to in-memory if RabbitMQ is down; `pack-service` supports HTTP `Range` (`206`) resumable downloads for unreliable rural links. |
