from collections.abc import Iterator
from contextlib import contextmanager
import os

import psycopg
from psycopg.rows import dict_row

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://auction:auction@localhost:5432/auction",
)


@contextmanager
def get_conn() -> Iterator[psycopg.Connection]:
    """Yield a psycopg connection with dict rows and close it on exit."""
    conn = psycopg.connect(DATABASE_URL, row_factory=dict_row)
    try:
        yield conn
    finally:
        conn.close()


def init_db() -> None:
    """Create the lots and bids tables and indexes if they do not exist."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS lots (
                    id SERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    starting_price INTEGER NOT NULL CHECK (starting_price > 0),
                    current_price INTEGER NOT NULL CHECK (current_price > 0),
                    highest_bidder_id TEXT NULL,
                    close_time TIMESTAMPTZ NOT NULL,
                    extension_count INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                ALTER TABLE lots
                    ADD COLUMN IF NOT EXISTS extension_count INTEGER NOT NULL DEFAULT 0;

                CREATE TABLE IF NOT EXISTS bids (
                    id SERIAL PRIMARY KEY,
                    lot_id INTEGER NOT NULL REFERENCES lots(id) ON DELETE CASCADE,
                    bidder_id TEXT NOT NULL,
                    amount INTEGER NOT NULL CHECK (amount > 0),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE INDEX IF NOT EXISTS idx_bids_lot_id_created_at
                    ON bids (lot_id, created_at DESC);

                CREATE INDEX IF NOT EXISTS idx_bids_lot_id_created_at_id
                    ON bids (lot_id, created_at DESC, id DESC);
                """
            )
        conn.commit()
