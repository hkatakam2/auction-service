from datetime import datetime, timezone

from pydantic import BaseModel, Field, field_validator


class CreateLotRequest(BaseModel):
    """Request payload for creating a new auction lot."""

    title: str = Field(min_length=1)
    starting_price: int = Field(gt=0)
    close_time: datetime

    @field_validator("close_time")
    @classmethod
    def ensure_utc_timezone(cls, value: datetime) -> datetime:
        """Attach UTC timezone if a naive datetime is provided."""
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class LotResponse(BaseModel):
    """Response model representing an auction lot."""

    id: int
    title: str
    starting_price: int
    current_price: int
    highest_bidder_id: str | None
    close_time: datetime
    extension_count: int
    created_at: datetime


class PlaceBidRequest(BaseModel):
    """Request payload for placing a bid on an auction lot."""

    bidder_id: str = Field(min_length=1)
    amount: int = Field(gt=0)


class BidResponse(BaseModel):
    """Response model representing a recorded bid."""

    id: int
    lot_id: int
    bidder_id: str
    amount: int
    created_at: datetime
    extended: bool
    close_time: datetime


class BidHistoryItem(BaseModel):
    """Single bid entry in paginated bid history."""

    id: int
    lot_id: int
    bidder_id: str
    amount: int
    created_at: datetime


class BidHistoryPageResponse(BaseModel):
    """Paginated bid history response for a lot."""

    lot_id: int
    page: int
    page_size: int
    total: int
    has_next: bool
    items: list[BidHistoryItem]
