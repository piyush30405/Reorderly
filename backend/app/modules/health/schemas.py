"""Response schemas for health endpoints."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

CheckStatus = Literal["ok", "error"]


class LivenessResponse(BaseModel):
    status: Literal["ok"]
    service: str
    version: str
    environment: str
    timestamp: datetime


class DatabaseCheck(BaseModel):
    status: CheckStatus
    latency_ms: float | None = None
    error: str | None = None


class MigrationCheck(BaseModel):
    status: CheckStatus
    current: list[str]
    expected: list[str]
    error: str | None = None


class ReadinessChecks(BaseModel):
    database: DatabaseCheck
    migrations: MigrationCheck


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: ReadinessChecks
    timestamp: datetime
