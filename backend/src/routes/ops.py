from typing import Annotated

from fastapi import APIRouter, Depends, Query

from src.cache import client
from src.database import pool
from src.domain import contract, decision, seat_table
from src.enums import Role
from src.models import audit
from src.principal import require
from src.schemas.tables import TableIssueInput


router = APIRouter(tags=["Operations"])


@router.get("/healthz")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1").fetchone()
    client.ping()
    return {"status": "healthy", "project": contract.SLUG, "postgres": "ready", "redis": "ready"}


@router.get("/api/workflow")
def workflow():
    return {
        "project": contract.SLUG, "title": contract.TITLE, "method": contract.METHOD,
        "team": contract.TEAM, "workflow": contract.WORKFLOW, "downstream": contract.DOWNSTREAM,
        "resource": f"/api/{contract.RESOURCE}", "sample_file": contract.SAMPLE_FILE,
        "observation": contract.Observation.model_json_schema(),
        "parameters": contract.Parameters.model_json_schema(),
        "handoff_rule": decision.RULE,
        "table_issuance": {
            "endpoint": "/api/tables",
            "read_back": "/api/tables/{table_no_or_code}",
            "roles_allowed": [role.value for role in Role],
            "contractor_data_boundary": "contractor role may only read /api/tables; original fits and release artifacts require analyst/reviewer/reader.",
            "quantity": seat_table.QUANTITY_ID,
            "quantity_definition": "gap_z = F_z(original reverberation baseline) - equal_weight_mean(F_all_zones); group value = equal-weight mean of member zone gaps.",
            "secrecy_line_field": "secrecy_min_zone_size (zones with fewer points are sparse and protected)",
            "privacy_rule": "Pool all tables already issued for the same run with this request's groups; a sparse zone gap must not be uniquely determined by the linear equations.",
            "merge_policy": "Coarsen application groups until safe; choose the safe coarsening with the maximum number of groups; withhold (HTTP 409 table_release_withheld) if merging all groups is still unsafe.",
            "numbering": "Monotonic table_no with table_code T-000001 style; per-run advisory lock accounts for earlier concurrent tables.",
            "idempotency": "Send Idempotency-Key on POST /api/tables; retries return the original table and number (HTTP 200, X-Idempotent-Replay: true).",
            "request_schema": TableIssueInput.model_json_schema(),
        },
    }


@router.get("/api/audit")
def recent_audit(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    _user=Depends(require(Role.REVIEWER)),
):
    with pool.connection() as conn:
        return audit.recent(conn, limit)
