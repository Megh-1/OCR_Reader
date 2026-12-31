from typing import Literal

from pydantic import BaseModel


class PageRoute(BaseModel):
    classification: Literal["awb", "continuation", "attachment", "uncertain"]
    reason: str
    state: Literal["extracting", "extracted", "skipped"]
    skip_candidate: bool = False
