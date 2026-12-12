from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import Depends, FastAPI, HTTPException
from psycopg.errors import LockNotAvailable

from app.clock import Clock, get_clock
from app.config import (
    AutoExtendConfig,
    LockingConfig,
    get_auto_extend_config,
    get_locking_config,
)
from app.db import get_conn, init_db
from app.schemas import BidResponse, CreateLotRequest, LotResponse, PlaceBidRequest


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Initialize database schema on application startup."""
    init_db()
    yield


app = FastAPI(title="Auction Service (Slice 2)", lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    """Return service health status."""
    return {"status": "ok"}


@app.post("/lots", status_code=201, response_model=LotResponse)
def create_lot(
    payload: CreateLotRequest,
    clock: Clock = Depends(get_clock),
) -> dict:
    """Create a new auction lot."""
    created_at = clock.now()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO lots (title, starting_price, current_price, close_time, created_at)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, title, starting_price, current_price,
                          highest_bidder_id, close_time, extension_count, created_at
                """,
                (
                    payload.title,
                    payload.starting_price,
                    payload.starting_price,
                    payload.close_time,
                    created_at,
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
                       highest_bidder_id, close_time, extension_count, created_at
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
def place_bid(
    lot_id: int,
    payload: PlaceBidRequest,
    clock: Clock = Depends(get_clock),
    config: AutoExtendConfig = Depends(get_auto_extend_config),
    lock_config: LockingConfig = Depends(get_locking_config),
) -> dict:
    """Place a bid on a lot using bounded row-level locking and atomic auto-extend."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    (f"{lock_config.lock_timeout_ms}ms",),
                )
                cur.execute(
                    """
                    SELECT id, current_price, highest_bidder_id, close_time, extension_count
                    FROM lots
                    WHERE id = %s
                    FOR UPDATE
                    """,
                    (lot_id,),
                )
            except LockNotAvailable as exc:
                conn.rollback()
                raise HTTPException(
                    status_code=503,
                    detail="Lot is currently busy; please retry your bid",
                    headers={"Retry-After": "1"},
                ) from exc

            lot = cur.fetchone()
            if lot is None:
                raise HTTPException(status_code=404, detail="Lot not found")

            now = clock.now()
            if now >= lot["close_time"]:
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

            new_close_time = lot["close_time"]
            extended = False
            if config.enabled and (lot["close_time"] - now) <= timedelta(
                seconds=config.window_seconds
            ):
                candidate = now + timedelta(seconds=config.extension_seconds)
                if candidate > lot["close_time"]:
                    new_close_time = candidate
                    extended = True

            cur.execute(
                """
                INSERT INTO bids (lot_id, bidder_id, amount, created_at)
                VALUES (%s, %s, %s, %s)
                RETURNING id, lot_id, bidder_id, amount, created_at
                """,
                (lot_id, payload.bidder_id, payload.amount, now),
            )
            bid = cur.fetchone()

            cur.execute(
                """
                UPDATE lots
                SET current_price = %s,
                    highest_bidder_id = %s,
                    close_time = %s,
                    extension_count = extension_count + %s
                WHERE id = %s
                """,
                (
                    payload.amount,
                    payload.bidder_id,
                    new_close_time,
                    1 if extended else 0,
                    lot_id,
                ),
            )
        conn.commit()
    return {**bid, "extended": extended, "close_time": new_close_time}
