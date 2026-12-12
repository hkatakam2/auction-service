# Auction Service — Slice 3 (SQL Summary Column + Redis Bid History Cache)

Minimal FastAPI + PostgreSQL + Redis auction service implementing **Slice 3** on top of Slices 0–2:
- **Strongly Consistent Live Reads:** `GET /lots/{lot_id}` reads `current_price` and `highest_bidder_id` directly from the `lots` summary columns updated inside the bid transaction (no `MAX()`/`ORDER BY` scan over `bids`).
- **Cached Paginated Bid History:** `GET /lots/{lot_id}/bids?page=1&page_size=20` uses Redis cache-aside with versioned keys (`lot:{id}:bids:ver`) and `X-Cache` (`HIT` / `MISS` / `BYPASS`) response headers.
- **Post-Commit Invalidation:** `POST /lots/{lot_id}/bids` bumps the lot's cache version in O(1) **only after** `conn.commit()` succeeds, preventing uncommitted reads from re-populating stale cache pages. Redis errors degrade gracefully to PostgreSQL.
- **Bounded Row-Level Locking & Atomic Auto-Extend:** `SELECT ... FOR UPDATE` with transaction-scoped `lock_timeout` and atomic popcorn auto-extend behind feature flags, tested with an injectable `Clock`.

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

3. Start the API server:
   ```bash
   uv run uvicorn app.main:app --reload
   ```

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
