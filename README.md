# Auction Service — Slice 0 (Minimal Auction Skeleton)

Minimal FastAPI + PostgreSQL auction skeleton with `lots` and `bids` tables and intentionally naive bid placement (no row locking, no auto-extend, no caching).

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
