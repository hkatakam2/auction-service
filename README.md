# Auction Service — Slice 2 (Bounded Row-Level Locking + `k6` Load Test)

Minimal FastAPI + PostgreSQL auction service implementing **Slice 2** on top of Slice 1:
- **Bounded Row-Level Locking:** `POST /lots/{lot_id}/bids` acquires a row-level lock (`SELECT ... FOR UPDATE`) on the target `lots` row with a transaction-scoped `lock_timeout` (`set_config('lock_timeout', ..., true)`). Contention on one lot never blocks other lots, and requests that exceed the lock timeout fail fast with `503 Service Unavailable` and `Retry-After: 1` instead of piling up connections.
- **Atomic Auto-Extend ("Popcorn Bidding"):** Valid bids arriving inside the closing window extend `lots.close_time` and increment `lots.extension_count` in the same PostgreSQL transaction as the bid insert.
- **Feature Flag:** Controlled via `AUTO_EXTEND_ENABLED`, `AUTO_EXTEND_WINDOW_SECONDS`, and `AUTO_EXTEND_DURATION_SECONDS`.
- **Injectable Clock:** `Clock` protocol (`SystemClock` in production, `FakeClock` in `pytest`) for deterministic timer tests without `sleep()`.

## Prerequisites

- Docker & Docker Compose
- Python 3.13 + `uv`

## Setup & Run

1. Start PostgreSQL:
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

## Run Tests

```bash
uv run pytest -v
```

## Run `k6` Spike Load Test (50 Concurrent Bids on 1 Lot)

With PostgreSQL and `uvicorn` running on port `8000`:

```bash
# Using local k6:
k6 run loadtests/bid_spike.js

# Or using Docker (macOS / Linux):
docker run --rm -i -e BASE_URL=http://host.docker.internal:8000 grafana/k6 run - < loadtests/bid_spike.js
```

## Sample Requests

Create a lot:
```bash
curl -s -X POST http://localhost:8000/lots \
  -H "Content-Type: application/json" \
  -d '{"title": "2022 Honda Accord", "starting_price": 15000, "close_time": "2030-01-01T00:00:00Z"}'
```

Get a lot:
```bash
curl -s http://localhost:8000/lots/1
```

Place a bid:
```bash
curl -s -X POST http://localhost:8000/lots/1/bids \
  -H "Content-Type: application/json" \
  -d '{"bidder_id": "dealer-1", "amount": 15500}'
```
