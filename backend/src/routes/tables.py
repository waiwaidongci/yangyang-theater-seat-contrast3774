"""Contractor table pickup endpoints (领表 / 凭号回读)."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response

from src.cache import write_allowed
from src.errors import Problem
from src.principal import current_user
from src.schemas.tables import TableIssueInput
from src.services import tables as table_service

router = APIRouter(prefix="/tables", tags=["Contractor tables"])


@router.post("")
def issue_table(
    data: TableIssueInput,
    response: Response,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(current_user),
):
    """Issue (or idempotently replay) the privacy-gated seat-zone table."""
    if not write_allowed(f"table-issue:{user['id']}", 30):
        raise Problem(429, "table_limited", "Table pickup quota reached.")
    snapshot, replayed = table_service.issue(data, user, key)
    response.status_code = 200 if replayed else 201
    response.headers["X-Table-Number"] = str(snapshot["table_no"])
    response.headers["X-Table-Code"] = snapshot["table_code"]
    response.headers["X-Idempotent-Replay"] = "true" if replayed else "false"
    return snapshot


@router.get("")
def list_tables(
    run_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return table_service.list_tables(run_id, limit, offset)


@router.get("/{table_ref}")
def read_table(table_ref: str, _user=Depends(current_user)):
    """Read back the exact original table by its number or code."""
    return table_service.read_table(table_ref)
