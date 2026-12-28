"""Limit/offset pagination (Phase 2 specification, section 4)."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Query
from pydantic import BaseModel

DEFAULT_PAGE_LIMIT = 25
MAX_PAGE_LIMIT = 100
# Keeps a huge offset a 422 rather than a database error.
MAX_PAGE_OFFSET = 2_147_483_647


@dataclass(frozen=True)
class PaginationParams:
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT
    offset: Annotated[int, Query(ge=0, le=MAX_PAGE_OFFSET)] = 0


PaginationDep = Annotated[PaginationParams, Depends()]


class Page[T](BaseModel):
    items: list[T]
    total: int
    limit: int
    offset: int
