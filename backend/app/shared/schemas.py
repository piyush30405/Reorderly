"""Pydantic schemas shared by every module."""

from typing import Any

from pydantic import BaseModel


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any = None


class ErrorResponse(BaseModel):
    """Envelope for every non-2xx API response (NFR-01)."""

    error: ErrorBody
