"""Request contract for contractor table issuance."""
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class TableGroupInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    zones: list[str] = Field(min_length=1, max_length=4)


class TableIssueInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: UUID
    groups: list[TableGroupInput] = Field(min_length=1, max_length=12)
    # Confidential point line: zones with fewer observations are sparse and
    # protected. Omit to inherit the approved run's minimum_zone_size.
    secrecy_min_zone_size: int | None = Field(default=None, ge=1, le=10000)


class TableGroupOut(BaseModel):
    code: str
    source_codes: list[str]
    zones: list[str]
    mean_gap_db: float


class TableSafetyOut(BaseModel):
    safe: bool
    merged: bool
    requested_group_count: int
    issued_group_count: int
    partition: list[int]
    sensitive_zones: list[str]
    identifiable_zones: list[str]
    history_table_nos: list[int]
    equation_rank: int
    candidates_evaluated: int
    withhold_reason: str | None = None


class TableSnapshotOut(BaseModel):
    table_no: int
    table_code: str
    kind: str
    issued_at: str
    run_id: UUID
    dataset_id: UUID
    dataset_sha256: str
    issuer: dict
    secrecy_min_zone_size: int
    quantity: str
    zone_order: list[str]
    application_groups: list[dict]
    groups: list[TableGroupOut]
    merge: dict
    privacy: TableSafetyOut
    table_sha256: str
