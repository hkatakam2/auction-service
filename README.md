# Auction Service — Slice 4 (OpenTelemetry Tracing + Read-Only Bid Timeline UI)

Minimal FastAPI + PostgreSQL + Redis auction service implementing **Slice 4** on top of Slices 0–3:
- **OpenTelemetry Request Tracing (`app/tracing.py`):** Instruments FastAPI and wraps bid placement in `bid.lock_lot`, `bid.validate`, and `bid.commit` spans, returning `X-Trace-Id` on every response.
- **Append-Only Bid Audit Log (`bid_events`):** Records both `ACCEPTED` and `REJECTED` bid attempts (`LOT_CLOSED`, `BELOW_STARTING_PRICE`, `NOT_HIGHER_THAN_CURRENT`, `LOCK_TIMEOUT`), auto-extend close-time shifts, and `trace_id`.
- **Self-Serve Bid Timeline API & UI (`/support`):** `GET /lots/{lot_id}/timeline` powers a lightweight read-only TypeScript/HTML/CSS timeline UI at `http://localhost:8000/support/` for support dispute investigation.
- **Slices 1–3 Foundation:** Strongly consistent `lots` summary columns, Redis cache-aside paginated bid history with post-commit invalidation, bounded `SELECT ... FOR UPDATE` row locking, and atomic auto-extend behind feature flags tested with an injectable `Clock`.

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
