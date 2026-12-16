from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.schemas.batch import DocumentStatus

# What the client acts on. `processing_status` keeps the worker's finer state beside it.
#   processing       queued, being read, or waiting to retry
#   failed           could not be read, for good (`error` says why)
#   awaiting_review  read, but some value is not settled: in the strict result it is null, with the read as `suggested`
#   completed        every value is settled (confirmed or accepted by a person, or approved automatically)
AwbStatus = Literal["processing", "failed", "awaiting_review", "completed"]

# Whether a person has checked the result; null until it is read (status processing or failed). Decides `status`:
# needs_review <-> awaiting_review, reviewed and auto_complete <-> completed.
#   needs_review   some field is held (spot_check or review) and no person has settled it yet, or a page could not be
#                  placed, or nothing was read at all
#   reviewed       nothing is held, and a person settled at least one field (confirmed it, or accepted it in a group)
#   auto_complete  every field was approved automatically; no person was needed and none looked
ReviewState = Literal["needs_review", "reviewed", "auto_complete"]


class AwbSubmitResponse(BaseModel):
    awb_id: str
    status: AwbStatus
    status_url: str
    result_url: str


class AwbReviewSummary(BaseModel):
    fields: int
    settled: int  # confirmed + accepted + auto
    awaiting_review: int  # unverified: withheld in the strict result
    unrecognised_pages: int  # pages no reader could place; a person must look at them


class AwbStatusResponse(BaseModel):
    awb_id: str
    filename: str
    status: AwbStatus
    review_state: ReviewState | None = None
    processing_status: DocumentStatus
    attempts: int  # times a worker has started it; 2 means it was retried once
    error: str | None = (
        None  # the last failure, kept while retrying and after giving up
    )
    pages_done: int = 0
    page_count: int | None = None
    review: AwbReviewSummary | None = None  # once it has been read
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result_url: str | None = (
        None  # present once there is a result to fetch (awaiting_review or completed)
    )
