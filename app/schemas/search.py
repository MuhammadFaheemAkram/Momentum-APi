"""Response shape of GET /search (Phase 3)."""

import uuid
from typing import Literal

from pydantic import Field

from app.schemas.common import CamelModel


class SearchResult(CamelModel):
    kind: Literal["HABIT", "GOAL", "ROUTINE", "ROUTINE_ITEM"]
    id: uuid.UUID
    title: str
    routine_id: uuid.UUID | None = Field(description="ROUTINE_ITEM only: the routine to open.")
    matched_in: Literal["TITLE", "DESCRIPTION"]
