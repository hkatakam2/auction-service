from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException

from app.db import get_conn, init_db
from app.schemas import BidResponse, CreateLotRequest, LotResponse, PlaceBidRequest


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Initialize database schema on application startup."""
    init_db()
    yield


app = FastAPI(title="Auction Service (Slice 0)", lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    """Return service health status."""
    return {"status": "ok"}


@app.post("/lots", status_code=201, response_model=LotResponse)
def create_lot(payload: CreateLotRequest) -> dict:
    """Create a new auction lot."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO lots (title, starting_price, current_price, close_time)
                VALUES (%s, %s, %s, %s)
                RETURNING id, title, starting_price, current_price,
                          highest_bidder_id, close_time, created_at
                """,
                (
                    payload.title,
                    payload.starting_price,
                    payload.starting_price,
                    payload.close_time,
                ),
            )
            lot = cur.fetchone()
        conn.commit()
    return lot


@app.get("/lots/{lot_id}", response_model=LotResponse)
def get_lot(lot_id: int) -> dict:
    """Fetch a single auction lot by ID."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, title, starting_price, current_price,
                       highest_bidder_id, close_time, created_at
                FROM lots
                WHERE id = %s
                """,
                (lot_id,),
            )
            lot = cur.fetchone()
    if lot is None:
        raise HTTPException(status_code=404, detail="Lot not found")
    return lot


@app.post("/lots/{lot_id}/bids", status_code=201, response_model=BidResponse)
def place_bid(lot_id: int, payload: PlaceBidRequest) -> dict:
    """Place a bid on a lot (intentionally naive: no row locking)."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, current_price, highest_bidder_id, close_time
                FROM lots
                WHERE id = %s
                """,
                (lot_id,),
            )
            lot = cur.fetchone()
            if lot is None:
                raise HTTPException(status_code=404, detail="Lot not found")

            if datetime.now(timezone.utc) >= lot["close_time"]:
                raise HTTPException(status_code=400, detail="Auction lot is closed")

            if lot["highest_bidder_id"] is None:
                if payload.amount < lot["current_price"]:
                    raise HTTPException(
                        status_code=400,
                        detail="Bid must be at least the starting price",
                    )
            elif payload.amount <= lot["current_price"]:
                raise HTTPException(
                    status_code=400,
                    detail="Bid must be higher than the current price",
                )

            cur.execute(
                """
                INSERT INTO bids (lot_id, bidder_id, amount)
                VALUES (%s, %s, %s)
                RETURNING id, lot_id, bidder_id, amount, created_at
                """,
                (lot_id, payload.bidder_id, payload.amount),
            )
            bid = cur.fetchone()

            cur.execute(
                """
                UPDATE lots
                SET current_price = %s, highest_bidder_id = %s
                WHERE id = %s
                """,
                (payload.amount, payload.bidder_id, lot_id),
            )
        conn.commit()
    return bid
