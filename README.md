# Auction Service

A high-concurrency, observable auction backend and self-serve support investigation UI built with **FastAPI**, **PostgreSQL**, **Redis**, **OpenTelemetry**, and **TypeScript**.

---

## 1. Project Overview & Feature Matrix

The service is organized across five incremental delivery slices:

| Slice | Capability | Implementation Highlights |
| :--- | :--- | :--- |
| **Slice 0** | **Core Auction CRUD & Validation** | `POST /lots`, `GET /lots/{id}`, `POST /lots/{id}/bids`, `GET /health`; enforces starting price, strictly higher bids, and close-time cutoffs. |
| **Slice 1** | **Atomic Popcorn Auto-Extend** | Configurable extension window (`AUTO_EXTEND_WINDOW_SECONDS=30`) and duration (`AUTO_EXTEND_DURATION_SECONDS=30`) behind `AUTO_EXTEND_ENABLED`, tested with an injectable `Clock`. |
| **Slice 2** | **Bounded Row-Level Locking** | `SELECT ... FOR UPDATE` with `lock_timeout` (`BID_LOCK_TIMEOUT_MS=2000`) per lot row; returns HTTP `503` with `Retry-After: 1` on lock timeout without blocking unrelated lots. |
| **Slice 3** | **Redis Cache-Aside & Post-Commit Invalidation** | `GET /lots/{id}/bids` serves paginated history from Redis (`X-Cache: HIT / MISS / BYPASS`), invalidates strictly *after* PostgreSQL `commit()`, and degrades gracefully if Redis is unavailable. |
| **Slice 4** | **OpenTelemetry Tracing, Audit Log & Support UI** | `bid.lock_lot`, `bid.validate`, and `bid.commit` spans; `X-Trace-Id` response header; append-only `bid_events` table; `GET /lots/{id}/timeline` API; read-only TypeScript UI at `/support/`. |

---

## 2. Architecture & Sequence Diagrams

### System Architecture

```mermaid
flowchart LR
    Client["Bidders & Viewers"] -->|HTTP / JSON| API["FastAPI App (app/main.py)"]
    Support["Support Team"] -->|Browser| UI["Support Timeline UI (/support/)"]
    UI -->|GET /lots/id/timeline| API

    API -->|OTel Spans + X-Trace-Id| OTel["OpenTelemetry SDK (app/tracing.py)"]
    API -->|Cache-Aside + Post-Commit Invalidate| Redis[("Redis 7 (Bid History Pages)")]
    API -->|FOR UPDATE + Transactions + bid_events| PG[("PostgreSQL 16 (lots, bids, bid_events)")]
```

### Bid Placement, Locking, Auto-Extend & Cache Invalidation

```mermaid
sequenceDiagram
    autonumber
    participant C as Bidder Client
    participant A as FastAPI (/lots/{id}/bids)
    participant P as PostgreSQL 16
    participant R as Redis 7

    C->>A: POST /lots/1/bids {bidder_id, amount}
    Note over A: Start OTel Trace (X-Trace-Id)

    rect rgb(235, 243, 255)
        Note over A,P: Span: bid.lock_lot
        A->>P: SET LOCAL lock_timeout = '2000ms'
        A->>P: SELECT ... FROM lots WHERE id = 1 FOR UPDATE
        alt Lock Timeout (LockNotAvailable)
            P-->>A: LockNotAvailable
            A->>P: INSERT INTO bid_events (REJECTED, LOCK_TIMEOUT)
            A-->>C: 503 Service Unavailable (Retry-After: 1)
        end
    end

    rect rgb(245, 240, 255)
        Note over A: Span: bid.validate
        A->>A: Check close_time & price >= starting / > current
        alt Invalid Bid
            A->>P: INSERT INTO bid_events (REJECTED, reason) + COMMIT
            A-->>C: 400 Bad Request
        end
    end

    rect rgb(235, 250, 240)
        Note over A,P: Span: bid.commit
        A->>A: Compute auto-extend close_time if inside window
        A->>P: INSERT INTO bids
        A->>P: UPDATE lots (current_price, highest_bidder_id, close_time, extension_count)
        A->>P: INSERT INTO bid_events (ACCEPTED, extended, trace_id)
        A->>P: COMMIT
    end

    A->>R: DEL lot:1:bids:* (post-commit invalidation)
    A-->>C: 201 Created {id, extended, close_time, trace_id} + X-Trace-Id
```

---

## 3. Visual Walkthrough

### 3.1 Support Bid Timeline UI — Full Chronological View

The self-serve read-only Support UI (`/support/`) displays the live lot summary alongside every accepted and rejected bid attempt, auto-extend timestamps, and correlated OpenTelemetry `Trace ID`s (with one-click copy):

![SmartAuction Support Bid Timeline — Full View](./docs/showcase/screenshots/01-support-ui-full-timeline.png)

### 3.2 Support Bid Timeline UI — Filtering Rejected Bids

Support engineers can filter by `Outcome: REJECTED` to isolate failed bid attempts and inspect exact rejection reasons (`BELOW_STARTING_PRICE`, `NOT_HIGHER_THAN_CURRENT`):

![SmartAuction Support Bid Timeline — Filtered by REJECTED](./docs/showcase/screenshots/02-support-ui-filtered-rejected.png)

### 3.3 Support Bid Timeline UI — Filtering by Bidder ID

Filtering by `Bidder ID: dealer-alpha` narrows the timeline to a single bidder's activity (`Showing 2 of 7 events`) while preserving the full lot summary and auto-extension history:

![SmartAuction Support Bid Timeline — Filtered by Bidder ID](./docs/showcase/screenshots/03-support-ui-filtered-bidder.png)

### 3.4 Interactive OpenAPI / Swagger Documentation

FastAPI exposes interactive OpenAPI 3.1 documentation at `/docs` covering all 6 endpoints (`/health`, `/lots`, `/lots/{lot_id}`, `/lots/{lot_id}/bids`, `/lots/{lot_id}/timeline`):

![FastAPI Swagger UI](./docs/showcase/screenshots/04-swagger-api-docs.png)

---

## 4. Live API & Redis Cache Walkthrough

The following responses were captured live against the running service for Lot `#1` (`2022 Porsche 911 Carrera S — Wholesale Lot`, starting price `$95,000`, initial close time 25 seconds out—inside the 30-second auto-extend window).

### Rejected Bid (`BELOW_STARTING_PRICE`)

```http
POST /lots/1/bids
{"bidder_id": "dealer-west", "amount": 92000}

HTTP/1.1 400 Bad Request
x-trace-id: f8cfe92c9fd1c1b0327bdc2bc3eb896d
```
```json
{
  "detail": "Bid must be at least the starting price"
}
```

### Accepted Bid with Popcorn Auto-Extend

```http
POST /lots/1/bids
{"bidder_id": "dealer-alpha", "amount": 95000}

HTTP/1.1 201 Created
x-trace-id: 37c32348b786b2cbbc9bceab7e3e10d2
```
```json
{
  "id": 1,
  "lot_id": 1,
  "bidder_id": "dealer-alpha",
  "amount": 95000,
  "created_at": "2026-12-12T17:57:55.917289Z",
  "extended": true,
  "close_time": "2026-12-12T17:58:25.917289Z",
  "trace_id": "37c32348b786b2cbbc9bceab7e3e10d2"
}
```

### Redis Cache-Aside & Post-Commit Invalidation (`X-Cache`)

1. **First read** (`GET /lots/1/bids?page=1&page_size=10`) queries PostgreSQL and populates Redis:
   - Status: `200 OK` | `X-Cache: MISS` | `X-Trace-Id: a0558de108c4a58317581310010eab3b`
2. **Second read** (`GET /lots/1/bids?page=1&page_size=10`) serves directly from Redis:
   - Status: `200 OK` | `X-Cache: HIT` | `X-Trace-Id: 36a724579120bdeaadc84e615b91b0c9`
3. **New accepted bid** (`POST /lots/1/bids` for `dealer-delta` at `$105,000`) commits to PostgreSQL and invalidates `lot:1:bids:*`:
   - Status: `201 Created` | `X-Trace-Id: 170e6ba10365c734457bbefa15af7588`
4. **Next read** (`GET /lots/1/bids?page=1&page_size=10`) observes the post-commit invalidation and refreshes the cache:
   - Status: `200 OK` | `X-Cache: MISS` | `X-Trace-Id: 3ddd75e6ef0286e36d73c2a628aa2514`

---

## 5. OpenTelemetry Tracing Sample

Every bid placement emits three child spans—`bid.lock_lot`, `bid.validate`, and `bid.commit`—under the request's trace ID. Below are the exact console-exported spans for `dealer-alpha`'s first `$95,000` bid (`trace_id: 0x37c32348b786b2cbbc9bceab7e3e10d2`, matching the `37c32348b786...` row in the Support UI screenshot above):

```json
{
    "name": "bid.lock_lot",
    "context": {
        "trace_id": "0x37c32348b786b2cbbc9bceab7e3e10d2",
        "span_id": "0xccb4b462d0cf1e7a"
    },
    "start_time": "2026-12-12T17:57:55.915365Z",
    "end_time": "2026-12-12T17:57:55.917117Z",
    "attributes": {
        "lot.id": 1,
        "lock.timeout_ms": 2000,
        "lock.acquired": true
    }
}
{
    "name": "bid.validate",
    "context": {
        "trace_id": "0x37c32348b786b2cbbc9bceab7e3e10d2",
        "span_id": "0x02ce30a9b2819398"
    },
    "start_time": "2026-12-12T17:57:55.917311Z",
    "end_time": "2026-12-12T17:57:55.917323Z",
    "attributes": {
        "lot.id": 1,
        "bid.bidder_id": "dealer-alpha",
        "bid.amount": 95000,
        "bid.outcome": "ACCEPTED"
    }
}
{
    "name": "bid.commit",
    "context": {
        "trace_id": "0x37c32348b786b2cbbc9bceab7e3e10d2",
        "span_id": "0x6380e649a953dc6a"
    },
    "start_time": "2026-12-12T17:57:55.917378Z",
    "end_time": "2026-12-12T17:57:55.921797Z",
    "attributes": {
        "bid.id": 1,
        "lot.extended": true,
        "lot.new_close_time": "2026-12-12T17:58:25.917289+00:00"
    }
}
```

---

## 6. Concurrency & Load Test Benchmarks (`k6`)

Benchmarks were executed with `grafana/k6` against `uvicorn` (`OTEL_CONSOLE_EXPORT=false`) backed by PostgreSQL 16 and Redis 7.

### 6.1 Spike Test — 50 Concurrent Bids on 1 Lot (`loadtests/bid_spike.js`)

| Metric | Result |
| :--- | :--- |
| Virtual Users | 50 VUs (1 iteration each, single lot) |
| Checks Passed | **50 / 50 (100.00%)** (`status is 201, 400, or 503 (never 500)`) |
| `accepted_201` | 2 |
| `rejected_400` | 48 |
| `busy_503` / `unexpected_errors` | 0 / 0 |
| `http_req_duration` | avg `186.44ms` \| p(90) `231.59ms` \| p(95) `236.03ms` |
| Final Lot State | `lot_id=2 current_price=15000 highest_bidder_id=dealer-50 extension_count=2` |

### 6.2 Mixed Read/Write Benchmark — Cache OFF vs. Cache ON (`loadtests/read_write_mix.js`)

25 concurrent viewer VUs polling `GET /lots/{id}` + `GET /lots/{id}/bids` alongside 2 concurrent bidder VUs placing bids for 15 seconds:

| Metric | Cache OFF (`BID_HISTORY_CACHE_ENABLED=false`) | Cache ON (`BID_HISTORY_CACHE_ENABLED=true`) | Impact |
| :--- | :--- | :--- | :--- |
| Checks Passed | 5,284 / 5,284 (100.00%) | 6,376 / 6,376 (100.00%) | Zero errors |
| Total HTTP Requests | 5,310 (`324.19 req/s`) | 6,402 (`395.28 req/s`) | **+21.9% throughput** |
| `http_req_duration` (avg / p95) | `45.89ms` / `78.96ms` | `33.68ms` / `72.05ms` | **-26.6% avg latency** |
| Cache Hits / Misses / Bypass | 0 / 0 / 2,627 | **3,008** / 165 / 0 | **94.8% cache hit rate** |
| PostgreSQL `bids` `idx_scan` Delta | **+5,254** (`428` -> `5,682`) | **+165** (`263` -> `428`) | **96.9% fewer DB index scans** |

---

## 7. Automated Test Suite Results

All 29 integration and unit tests pass via `uv run pytest -v`:

| Test Module | Scope | Result |
| :--- | :--- | :--- |
| `tests/test_slice0.py` | Lot CRUD, bid validation, closed lot & 404 handling | **6 passed** |
| `tests/test_slice1.py` | Popcorn auto-extend window, clock injection, atomic rollback, feature flag | **7 passed** |
| `tests/test_slice2.py` | 50-bid concurrency serialization, `lock_timeout` 503, lot isolation | **3 passed** |
| `tests/test_slice3.py` | Pagination, Redis cache hit/invalidation, post-commit ordering, graceful Redis outage | **7 passed** |
| `tests/test_slice4.py` | `bid_events` audit log, timeline filters, OTel spans & `X-Trace-Id`, `/support/` UI | **6 passed** |
| **Total** | `uv run pytest -v` | **29 passed in 3.30s** |

---

## Prerequisites

- Docker & Docker Compose
- Python 3.13 + `uv`

## Setup & Run

1. Start PostgreSQL and Redis:
   ```bash
   docker compose up -d --wait
   ```

2. Install Python dependencies:
   ```bash
   uv sync --python 3.13
   ```

3. Build the TypeScript Support Timeline UI (pre-built `frontend/timeline.js` is already included):
   ```bash
   cd frontend && npm install && npm run build && cd ..
   ```

4. Start the API server (optional `OTEL_CONSOLE_EXPORT=true` prints spans to stdout):
   ```bash
   OTEL_CONSOLE_EXPORT=true uv run uvicorn app.main:app --reload
   ```
   Open the read-only Support Bid Timeline UI at `http://localhost:8000/support/`.

### Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `AUTO_EXTEND_ENABLED` | `true` | Enable/disable auto-extend (`1`, `true`, `yes`, `on`) |
| `AUTO_EXTEND_WINDOW_SECONDS` | `30` | Final window before `close_time` that triggers extension |
| `AUTO_EXTEND_DURATION_SECONDS` | `30` | Seconds from bid time to extend `close_time` to |
| `BID_LOCK_TIMEOUT_MS` | `2000` | Max milliseconds to wait on a `FOR UPDATE` row lock before returning `503` |
| `BID_HISTORY_CACHE_ENABLED` | `true` | Enable/disable Redis caching for `GET /lots/{id}/bids` |
| `BID_HISTORY_CACHE_TTL_SECONDS` | `30` | TTL in seconds for cached bid history pages |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis connection URL |
| `OTEL_CONSOLE_EXPORT` | `false` | Export OpenTelemetry spans to stdout (`1`, `true`, `yes`, `on`) |

## Run Tests

```bash
uv run pytest -v
```

## Run `k6` Load Tests

### 1. Mixed Read/Write Benchmark (Cache Off vs. On)

Start `uvicorn` bound to `0.0.0.0:8000`, then run `loadtests/read_write_mix.js` once with `BID_HISTORY_CACHE_ENABLED=false` and once with `BID_HISTORY_CACHE_ENABLED=true`:

```bash
# Run with Docker k6 (macOS / Linux):
docker run --rm -i -e BASE_URL=http://host.docker.internal:8000 grafana/k6 run - < loadtests/read_write_mix.js
```

Check PostgreSQL index scans on `bids` before and after each run:
```bash
docker exec -i auction-postgres psql -U auction -d auction -c "SELECT idx_scan, seq_scan FROM pg_stat_user_tables WHERE relname = 'bids';"
```

### 2. Spike Load Test (50 Concurrent Bids on 1 Lot)

```bash
docker run --rm -i -e BASE_URL=http://host.docker.internal:8000 grafana/k6 run - < loadtests/bid_spike.js
```

## Sample Requests

Create a lot:
```bash
curl -s -X POST http://localhost:8000/lots \
  -H "Content-Type: application/json" \
  -d '{"title": "2022 Honda Accord", "starting_price": 15000, "close_time": "2030-01-01T00:00:00Z"}'
```

Get live lot summary:
```bash
curl -s http://localhost:8000/lots/1
```

Place a bid:
```bash
curl -s -X POST http://localhost:8000/lots/1/bids \
  -H "Content-Type: application/json" \
  -d '{"bidder_id": "dealer-1", "amount": 15500}'
```

Get paginated bid history (check `X-Cache` header):
```bash
curl -i -s "http://localhost:8000/lots/1/bids?page=1&page_size=10"
```

Get chronological support bid timeline (accepted + rejected bids + trace IDs):
```bash
curl -s "http://localhost:8000/lots/1/timeline"
```
