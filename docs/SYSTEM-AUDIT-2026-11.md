# PIHUB Backend System Re-Audit — 2026-11-27

**Scope:** Full re-audit of all active microservices in `pihub/backend/` (`gateway`, `content-pipeline`, `inference-service`, `pihub`, `pack-service`, `voice-service`, `shared`) and cross-service MSA integration tests.

---

## 1. Test Suite Verification Summary

All unit, hardening, and architecture test suites were executed directly on 2026-11-27:

| Service / Suite | Command Target | Passed | Skipped | Notes |
|---|---|---:|---:|---|
| **Gateway** | `gateway/tests` | 13 | 0 | Auth, upload limits (`413`), proxy hardening |
| **Content-Pipeline** | `content-pipeline/tests` | 54 | 1 | Includes `test_rag_pipeline_e2e.py`; 1 skip (`sqlite-vec` ext) |
| **Inference-Service** | `inference-service/tests` | 7 | 0 | Prompt/request hardening |
| **PiHub** | `pihub/tests` | 10 | 0 | Sync/cache/device hardening |
| **Pack-Service** | `pack-service/tests` | 17 | 0 | Storage, manifests, validation, sync, PDF reader |
| **Voice-Service** | `voice-service/tests` | 16 | 0 | STT/TTS fallback, chunking, pipeline |
| **Shared** | `shared/tests` | 24 | 0 | Security, chapter naming, resilience |
| **MSA Integration** | `backend/tests/test_microservices_architecture.py` | 14 | 0 | EventBus, Outbox, Discovery, CircuitBreaker, Tracing, Saga |
| **Total** | | **155** | **1** | **All executed suites passing** |

Additional end-to-end verification:
- `python3 backend/scripts/demo_event_sourcing_cqrs.py`: **100% PASS** (Event Store optimistic concurrency, idempotency, multi-classroom sync projections, analytics, and full CQRS replay).

---

## 2. Service-by-Service Audit Status

### A. API Gateway (`backend/gateway`, `:8000`)
- **Communication & Security:** `upstream.py` injects `X-Internal-Service-Key`, signed `X-Service-Token` JWTs (`shared/auth/service_auth.py`), `X-Request-ID`, and W3C trace headers, wrapped in per-service circuit breakers (`get_circuit_breaker_registry()`).
- **Recent Fixes Verified:**
  - Fixed `TypeError` in `proxy_stream()` (`httpx.AsyncClient.send(..., timeout=...)` moved to `build_request(..., timeout=...)`).
  - Propagated `X-Classroom-ID`, `X-Device-ID`, `X-User-ID`, and `Range` headers on `GET /packs/{pack_id}/download`.
  - Wired Event Sourcing / CQRS proxy routes in `gateway/app/routes/packs.py`.
- **Minor Remaining Item:** `gateway/app/routes/ingest.py` still references deprecated `HTTP_413_REQUEST_ENTITY_TOO_LARGE` (Starlette deprecation warning; replace with `HTTP_413_CONTENT_TOO_LARGE`).

### B. Pack Service (`backend/pack-service`, `:8030`)
- **Event Sourcing & CQRS (`app/events/`):**
  - Append-only SQLite Event Store (`pack_events.sqlite3`) with optimistic concurrency (`UNIQUE(aggregate_id, aggregate_version)`) and `idempotency_key` deduplication.
  - Lifecycle events: `PackCreated`, `PackPublished`, `PackDownloaded`, `PackSynchronized`, `PackUpdated`, `PackDeleted`.
  - CQRS read projections (`pack_state`, `classroom_pack_state`) with full `rebuild_projections()` replay.
  - Admin-only commands (`POST /packs/{id}/publish`, `POST /packs/events/replay`, `DELETE /packs/{id}`) guarded by `Depends(require_admin)`.
- **Storage, Performance & Portability:**
  - Migrated `PackMetadataStore` from `pack_index.json` full-file rewrites to SQLite (`pack_index.sqlite3` in WAL mode) with automatic one-time migration from `pack_index.json`.
  - Stores storage-relative paths on `save_pack()` and resolves `/shared/packs` container prefixes via `_resolve_storage_path()`.
  - Added `limit` / `offset` pagination to `/packs`, `/packs/list`, and `/packs/search`.
  - Added HTTP `Range` (`206 Partial Content`, `416`, `Accept-Ranges: bytes`, `ETag`, `Content-Length`) resumable downloads in `PackDownloadService` and `is_relative_to(storage_root)` guards in `_load_artifacts()` and `remove_pack()`.
  - Migrated `@app.on_event("startup")` to FastAPI `lifespan` with background `asyncio.to_thread` PDF catalog rebuild and legacy `PackCreated` backfill.

### C. Content Pipeline (`backend/content-pipeline`, `:8001`)
- **Chunking & Formula Preservation (`app/content_pipeline/`):**
  - `EducationalChunkerV2` (`min_chunk_chars=180`, `max_chunk_chars=1100`, `overlap_chars=140`, `ParagraphMerger(min_chars=120)`, `repair_chunks(..., target_max_words=150)`).
  - Fixed silent formula drop in `repair_chunks()` for long documents ($\ge 100$ words) by retaining `FORMULA_ONLY` and `chunk_type == "formula"` chunks, adding `→` / `->` detection to `is_formula_only()`, and keeping atomic formula blocks isolated in `_merge_chunk_group()`.
  - Fixed mid-word `overlap_tail` slicing via `_snap_overlap_tail()` and cleared stale overlap across `force_atomic` boundaries.
- **Retrieval & Reranking (`app/retrieval_engine/`):**
  - Fixed dead `topic_score` in `EducationalRetrievalEngine._topic_scores()` by matching `payload["keywords"]` and `payload["topic"]` alongside `payload["topics"]`.
  - Added adaptive recall floor in `EducationalRetrievalEngine.rank()`: keeps `score >= 0.25` and backfills up to `min(limit, 3)` down to `max(0.18, 0.50 * top_score)` so multi-passage queries don't collapse to a single chunk.
- **Minor Remaining Item:** `shared/pack_schemas.py:41` uses Pydantic v1 `class Config:` (deprecation warning).

### D. PiHub Node (`backend/pihub`, `:8020`)
- Integrated `PackSyncReporter` (`pihub/sync/pack_sync_reporter.py`) into `sync_engine.py` to dispatch `PackSynchronized` acknowledgments to `pack-service` (`POST /internal/packs/{id}/synchronization`).

### E. Inference Service (`:8010`), Voice Service (`:8050`), & Shared (`shared/`)
- All hardening tests pass (`7`, `16`, `24`).
- `run_backend.sh` (`pihub/run_backend.sh` and `pihub/backend/run_backend.sh`) updated to exclude `backend/shared` from `PYTHONPATH` (preventing stdlib `logging` shadowing), use `nohup` for reliable PID tracking, and clean up ports on `stop`.
- **Note on `experiment-service`:** `experiment-service` is no longer part of `pihub/backend/` (`docker-compose.yml` and `run_backend.sh`).
