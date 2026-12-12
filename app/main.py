from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.staticfiles import StaticFiles
from psycopg.errors import LockNotAvailable

from app.cache import BidHistoryCache, get_bid_history_cache
from app.clock import Clock, get_clock
from app.config import (
    AutoExtendConfig,
    CacheConfig,
    LockingConfig,
    get_auto_extend_config,
    get_cache_config,
    get_locking_config,
)
from app.db import get_conn, init_db
from app.schemas import (
    BidHistoryPageResponse,
    BidResponse,
    CreateLotRequest,
    LotResponse,
    LotTimelineResponse,
    PlaceBidRequest,
)
from app.tracing import get_current_trace_id, get_tracer, init_tracing

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Initialize database schema on application startup."""
    init_db()
    yield


app = FastAPI(title="Auction Service (Slice 4)", lifespan=lifespan)


@app.middleware("http")
async def add_trace_id_header(request: Request, call_next: Any) -> Response:
    """Attach the active OpenTelemetry trace ID to every HTTP response."""
    response = await call_next(request)
    trace_id = get_current_trace_id()
    if trace_id is not None:
        response.headers["X-Trace-Id"] = trace_id
    return response


init_tracing(app)
if FRONTEND_DIR.is_dir():
    app.mount("/support", StaticFiles(directory=FRONTEND_DIR, html=True), name="support-ui")


def _record_bid_event(
    cur: Any,
    *,
    lot_id: int,
    bid_id: int | None,
    bidder_id: str,
    amount: int,
    outcome: Literal["ACCEPTED", "REJECTED"],
    reason: str | None,
    extended: bool,
    previous_close_time: datetime | None,
    new_close_time: datetime | None,
    trace_id: str | None,
    created_at: datetime,
) -> None:
    """Append an audit event row to bid_events."""
    cur.execute(
        """
        INSERT INTO bid_events (
            lot_id, bid_id, bidder_id, amount, outcome, reason,
            extended, previous_close_time, new_close_time, trace_id, created_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            lot_id,
            bid_id,
            bidder_id,
            amount,
            outcome,
            reason,
            extended,
            previous_close_time,
            new_close_time,
            trace_id,
            created_at,
        ),
    )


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


@app.get("/lots/{lot_id}/bids", response_model=BidHistoryPageResponse)
def get_lot_bids(
    lot_id: int,
    response: Response,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    cache_config: CacheConfig = Depends(get_cache_config),
    cache: BidHistoryCache = Depends(get_bid_history_cache),
) -> BidHistoryPageResponse | dict:
    """Fetch paginated bid history for a lot, served from Redis when cached."""
    if cache_config.enabled:
        cached = cache.get_page(lot_id, page, page_size)
        if cached is not None:
            response.headers["X-Cache"] = "HIT"
            return cached

    offset = (page - 1) * page_size
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM lots WHERE id = %s", (lot_id,))
            if cur.fetchone() is None:
                raise HTTPException(status_code=404, detail="Lot not found")

            cur.execute(
                "SELECT COUNT(*) AS total FROM bids WHERE lot_id = %s",
                (lot_id,),
            )
            total = cur.fetchone()["total"]

            cur.execute(
                """
                SELECT id, lot_id, bidder_id, amount, created_at
                FROM bids
                WHERE lot_id = %s
                ORDER BY created_at DESC, id DESC
                LIMIT %s OFFSET %s
                """,
                (lot_id, page_size, offset),
            )
            items = cur.fetchall()

    result = BidHistoryPageResponse(
        lot_id=lot_id,
        page=page,
        page_size=page_size,
        total=total,
        has_next=(page * page_size) < total,
        items=items,
    )
    if cache_config.enabled:
        cache.set_page(
            lot_id,
            page,
            page_size,
            result.model_dump(mode="json"),
            cache_config.ttl_seconds,
        )
        response.headers["X-Cache"] = "MISS"
    else:
        response.headers["X-Cache"] = "BYPASS"
    return result


@app.get("/lots/{lot_id}/timeline", response_model=LotTimelineResponse)
def get_lot_timeline(
    lot_id: int,
    outcome: Literal["ACCEPTED", "REJECTED"] | None = Query(default=None),
    bidder_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """Return lot summary and chronological bid attempt timeline for support teams."""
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

            cur.execute(
                """
                SELECT
                    COUNT(*) AS total_events,
                    COUNT(*) FILTER (WHERE outcome = 'ACCEPTED') AS accepted_count,
                    COUNT(*) FILTER (WHERE outcome = 'REJECTED') AS rejected_count
                FROM bid_events
                WHERE lot_id = %s
                """,
                (lot_id,),
            )
            counts = cur.fetchone()

            clauses = ["lot_id = %s"]
            params: list[Any] = [lot_id]
            if outcome is not None:
                clauses.append("outcome = %s")
                params.append(outcome)
            if bidder_id is not None and bidder_id.strip():
                clauses.append("bidder_id = %s")
                params.append(bidder_id.strip())

            where_sql = " AND ".join(clauses)
            cur.execute(
                f"""
                SELECT id, lot_id, bid_id, bidder_id, amount, outcome, reason,
                       extended, previous_close_time, new_close_time, trace_id, created_at
                FROM bid_events
                WHERE {where_sql}
                ORDER BY created_at ASC, id ASC
                """,
                params,
            )
            events = cur.fetchall()

    return {
        "lot": lot,
        "total_events": counts["total_events"],
        "accepted_count": counts["accepted_count"],
        "rejected_count": counts["rejected_count"],
        "events": events,
    }


@app.post("/lots/{lot_id}/bids", status_code=201, response_model=BidResponse)
def place_bid(
    lot_id: int,
    payload: PlaceBidRequest,
    clock: Clock = Depends(get_clock),
    config: AutoExtendConfig = Depends(get_auto_extend_config),
    lock_config: LockingConfig = Depends(get_locking_config),
    cache_config: CacheConfig = Depends(get_cache_config),
    cache: BidHistoryCache = Depends(get_bid_history_cache),
) -> dict:
    """Place a bid on a lot using bounded row-level locking, atomic auto-extend, and OTel tracing."""
    tracer = get_tracer()
    trace_id = get_current_trace_id()

    with get_conn() as conn:
        with conn.cursor() as cur:
            with tracer.start_as_current_span("bid.lock_lot") as lock_span:
                lock_span.set_attribute("lot.id", lot_id)
                lock_span.set_attribute("lock.timeout_ms", lock_config.lock_timeout_ms)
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
                    lock_span.set_attribute("lock.acquired", False)
                    lock_span.set_attribute("bid.outcome", "REJECTED")
                    lock_span.set_attribute("bid.rejection_reason", "LOCK_TIMEOUT")
                    conn.rollback()
                    try:
                        _record_bid_event(
                            cur,
                            lot_id=lot_id,
                            bid_id=None,
                            bidder_id=payload.bidder_id,
                            amount=payload.amount,
                            outcome="REJECTED",
                            reason="LOCK_TIMEOUT",
                            extended=False,
                            previous_close_time=None,
                            new_close_time=None,
                            trace_id=trace_id,
                            created_at=clock.now(),
                        )
                        conn.commit()
                    except Exception:
                        conn.rollback()
                    raise HTTPException(
                        status_code=503,
                        detail="Lot is currently busy; please retry your bid",
                        headers={"Retry-After": "1"},
                    ) from exc
                lock_span.set_attribute("lock.acquired", True)

            lot = cur.fetchone()
            now = clock.now()

            with tracer.start_as_current_span("bid.validate") as validate_span:
                validate_span.set_attribute("lot.id", lot_id)
                validate_span.set_attribute("bid.bidder_id", payload.bidder_id)
                validate_span.set_attribute("bid.amount", payload.amount)

                if lot is None:
                    validate_span.set_attribute("bid.outcome", "REJECTED")
                    validate_span.set_attribute("bid.rejection_reason", "LOT_NOT_FOUND")
                    raise HTTPException(status_code=404, detail="Lot not found")

                if now >= lot["close_time"]:
                    validate_span.set_attribute("bid.outcome", "REJECTED")
                    validate_span.set_attribute("bid.rejection_reason", "LOT_CLOSED")
                    _record_bid_event(
                        cur,
                        lot_id=lot_id,
                        bid_id=None,
                        bidder_id=payload.bidder_id,
                        amount=payload.amount,
                        outcome="REJECTED",
                        reason="LOT_CLOSED",
                        extended=False,
                        previous_close_time=lot["close_time"],
                        new_close_time=lot["close_time"],
                        trace_id=trace_id,
                        created_at=now,
                    )
                    conn.commit()
                    raise HTTPException(status_code=400, detail="Auction lot is closed")

                if lot["highest_bidder_id"] is None:
                    if payload.amount < lot["current_price"]:
                        validate_span.set_attribute("bid.outcome", "REJECTED")
                        validate_span.set_attribute("bid.rejection_reason", "BELOW_STARTING_PRICE")
                        _record_bid_event(
                            cur,
                            lot_id=lot_id,
                            bid_id=None,
                            bidder_id=payload.bidder_id,
                            amount=payload.amount,
                            outcome="REJECTED",
                            reason="BELOW_STARTING_PRICE",
                            extended=False,
                            previous_close_time=lot["close_time"],
                            new_close_time=lot["close_time"],
                            trace_id=trace_id,
                            created_at=now,
                        )
                        conn.commit()
                        raise HTTPException(
                            status_code=400,
                            detail="Bid must be at least the starting price",
                        )
                elif payload.amount <= lot["current_price"]:
                    validate_span.set_attribute("bid.outcome", "REJECTED")
                    validate_span.set_attribute("bid.rejection_reason", "NOT_HIGHER_THAN_CURRENT")
                    _record_bid_event(
                        cur,
                        lot_id=lot_id,
                        bid_id=None,
                        bidder_id=payload.bidder_id,
                        amount=payload.amount,
                        outcome="REJECTED",
                        reason="NOT_HIGHER_THAN_CURRENT",
                        extended=False,
                        previous_close_time=lot["close_time"],
                        new_close_time=lot["close_time"],
                        trace_id=trace_id,
                        created_at=now,
                    )
                    conn.commit()
                    raise HTTPException(
                        status_code=400,
                        detail="Bid must be higher than the current price",
                    )

                validate_span.set_attribute("bid.outcome", "ACCEPTED")

            with tracer.start_as_current_span("bid.commit") as commit_span:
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
                _record_bid_event(
                    cur,
                    lot_id=lot_id,
                    bid_id=bid["id"],
                    bidder_id=payload.bidder_id,
                    amount=payload.amount,
                    outcome="ACCEPTED",
                    reason=None,
                    extended=extended,
                    previous_close_time=lot["close_time"],
                    new_close_time=new_close_time,
                    trace_id=trace_id,
                    created_at=now,
                )
                conn.commit()
                commit_span.set_attribute("bid.id", bid["id"])
                commit_span.set_attribute("lot.extended", extended)
                commit_span.set_attribute("lot.new_close_time", new_close_time.isoformat())

    # Invalidate only after PostgreSQL commit succeeds so readers never re-cache stale history.
    if cache_config.enabled:
        cache.invalidate_lot(lot_id)

    return {**bid, "extended": extended, "close_time": new_close_time, "trace_id": trace_id}
