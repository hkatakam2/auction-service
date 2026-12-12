# Auction Service — Slice 1 (Auto-Extend Timer + Feature Flag + Injectable Clock)

Minimal FastAPI + PostgreSQL auction service implementing **Slice 1** on top of the Slice 0 skeleton:
- **Atomic Auto-Extend ("Popcorn Bidding"):** Valid bids arriving inside the closing window extend `lots.close_time` and increment `lots.extension_count` in the same PostgreSQL transaction as the bid insert.
- **Feature Flag:** Controlled via `AUTO_EXTEND_ENABLED`, `AUTO_EXTEND_WINDOW_SECONDS`, and `AUTO_EXTEND_DURATION_SECONDS`.
- **Injectable Clock:** `Clock` protocol (`SystemClock` in production, `FakeClock` in `pytest`) for deterministic timer tests without `sleep()`.

*(Row-level locking for concurrent bids is intentionally deferred to Slice 2.)*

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

### Feature Flag Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `AUTO_EXTEND_ENABLED` | `true` | Enable/disable auto-extend (`1`, `true`, `yes`, `on`) |
| `AUTO_EXTEND_WINDOW_SECONDS` | `30` | Final window before `close_time` that triggers extension |
| `AUTO_EXTEND_DURATION_SECONDS` | `30` | Seconds from bid time to extend `close_time` to |

## Run Tests

```bash
uv run pytest -v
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
