"""Contractor table issuance: numbering, idempotent replay and privacy gate.

The critical section runs in one PostgreSQL transaction holding a per-run
advisory lock.  Concurrent issuances for the same approved fit therefore
serialize, and every decision sees the tables committed by earlier requests
("并发领表要算上先发的表").  Retries carrying the same ``Idempotency-Key``
return the originally numbered table instead of issuing a new number
("重试不重复发号，凭号回读原表").
"""
from __future__ import annotations

import hashlib
import json

from src.database import pool
from src.domain import seat_table
from src.errors import Problem
from src.models import audit, reviews, runs, tables as table_model
from src.schemas.tables import TableIssueInput


def canonical_json(document: dict) -> str:
    return json.dumps(document, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False, default=str)


def document_sha256(document: dict) -> str:
    return hashlib.sha256(canonical_json(document).encode("utf-8")).hexdigest()


def _request_payload(data: TableIssueInput, line: int) -> dict:
    return {
        "secrecy_min_zone_size": line,
        "groups": [{"code": group.code, "zones": list(group.zones)} for group in data.groups],
    }


def _load_approved_run(conn, run_id):
    run = runs.retrieve(conn, run_id)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    if run["state"] != "succeeded" or not run["report"]:
        raise Problem(409, "run_not_succeeded", "Table issuance requires a succeeded calculation run.")
    review = reviews.retrieve(conn, run_id)
    if review is None or review["verdict"] != "approve":
        raise Problem(409, "release_not_approved", "Table issuance requires reviewer approval.")
    return run


def _build_snapshot(*, number_row, run, actor, decision: seat_table.ReleaseDecision,
                    requested: list[seat_table.RequestedGroup], line: int) -> dict:
    report = run["report"]
    diagnostics = report["diagnostics"]
    zones = tuple(diagnostics.get("zone_order") or seat_table.SEAT_ZONES)
    issued_groups = [
        {
            "code": group.code,
            "source_codes": list(group.source_codes),
            "zones": list(group.zones),
            "mean_gap_db": group.mean_gap_db,
        }
        for group in decision.issued_groups
    ]
    document = {
        "table_no": number_row["table_no"],
        "table_code": number_row["table_code"],
        "kind": "seat_zone_clarity_table",
        "issued_at": number_row["created_at"].isoformat() if hasattr(number_row["created_at"], "isoformat") else str(number_row["created_at"]),
        "run_id": str(run["id"]),
        "dataset_id": str(run["dataset_id"]),
        "dataset_sha256": report["dataset_sha256"],
        "issuer": {"user_id": str(actor["id"]), "username": actor["username"], "role": actor["role"]},
        "secrecy_min_zone_size": line,
        "quantity": seat_table.QUANTITY_ID,
        "zone_order": list(zones),
        "application_groups": [{"code": group.code, "zones": list(group.zones)} for group in requested],
        "groups": issued_groups,
        "merge": {
            "merged": decision.merged,
            "requested_group_count": decision.requested_group_count,
            "issued_group_count": decision.issued_group_count,
            "partition": list(decision.partition),
        },
        "privacy": decision.to_public(),
    }
    document["table_sha256"] = document_sha256(document)
    return document


def _record_withhold_audit(actor, data: TableIssueInput, details: dict) -> None:
    """Audit a refusal in its own transaction (the issuance tx was rolled back)."""
    try:
        with pool.connection() as conn:
            audit.record(
                conn, actor["id"], "table.withheld", str(data.run_id),
                {
                    "reason": details.get("decision", {}).get("withhold_reason"),
                    "sensitive_zones": details.get("decision", {}).get("sensitive_zones"),
                    "identifiable_zones": details.get("decision", {}).get("identifiable_zones"),
                    "requested_groups": [g.model_dump() for g in data.groups],
                },
            )
    except Exception:  # audit must not mask the business refusal
        import logging

        logging.getLogger(__name__).exception("Failed to record table.withheld audit")


def issue(data: TableIssueInput, actor, key: str | None) -> tuple[dict, bool]:
    requested = [
        seat_table.RequestedGroup(code=group.code, zones=tuple(group.zones))
        for group in data.groups
    ]
    try:
        with pool.connection() as conn:
            with conn.transaction():
                # Serialize all issuances for this fit; the lock releases at commit.
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(data.run_id),))

                if key:
                    replay = table_model.by_request_key(conn, actor["id"], key)
                    if replay is not None:
                        run = _load_approved_run(conn, data.run_id)
                        line = data.secrecy_min_zone_size or int(
                            run["parameters"].get("minimum_zone_size", seat_table.DEFAULT_SECRECY_MIN_POINTS)
                        )
                        payload = _request_payload(data, line)
                        if str(replay["run_id"]) != str(data.run_id) or replay["application"] != payload:
                            raise Problem(
                                409, "request_key_conflict",
                                "This Idempotency-Key was used for a different table request.",
                            )
                        return dict(replay["snapshot"]), True

                run = _load_approved_run(conn, data.run_id)
                report = run["report"]
                diagnostics = report["diagnostics"]
                zones = tuple(diagnostics.get("zone_order") or seat_table.SEAT_ZONES)
                try:
                    seat_table.assert_application_valid(zones, requested)
                    gaps = seat_table.centered_gaps(diagnostics["reference_clarity_by_zone"], zones)
                except ValueError as error:
                    raise Problem(422, "invalid_table_application", str(error)) from error

                line = data.secrecy_min_zone_size or int(
                    run["parameters"].get("minimum_zone_size", seat_table.DEFAULT_SECRECY_MIN_POINTS)
                )
                payload = _request_payload(data, line)

                history_rows = table_model.list_for_run(conn, data.run_id)
                history = [
                    (row["table_no"], [tuple(group["zones"]) for group in row["snapshot"]["groups"]])
                    for row in history_rows
                ]
                decision = seat_table.decide_release(
                    zones=zones,
                    gaps=gaps,
                    counts=diagnostics["zone_counts"],
                    secrecy_min_points=line,
                    requested=requested,
                    history=history,
                )

                if not decision.safe:
                    raise Problem(
                        409,
                        "table_release_withheld",
                        "Pooled tables can uniquely determine a sparse seat-zone gap even after "
                        "merging every application group; no table number is issued.",
                        details={"run_id": str(data.run_id), "secrecy_min_zone_size": line,
                                 "decision": decision.to_public()},
                    )

                safety = decision.to_public()
                pending = table_model.insert_pending(
                    conn,
                    run_id=data.run_id,
                    actor_id=actor["id"],
                    request_key=key,
                    secrecy_line=line,
                    application=payload,
                    safety=safety,
                )
                snapshot = _build_snapshot(
                    number_row=pending, run=run, actor=actor, decision=decision,
                    requested=requested, line=line,
                )
                table_model.finalize_snapshot(conn, pending["table_no"], snapshot, snapshot["table_sha256"])
                audit.record(
                    conn, actor["id"], "table.issued", str(pending["table_no"]),
                    {"run_id": str(data.run_id), "table_code": pending["table_code"],
                     "group_count": len(snapshot["groups"]), "merged": decision.merged,
                     "sensitive_zones": decision.sensitive_zones},
                )
                return snapshot, False
    except Problem as problem:
        if problem.code == "table_release_withheld" and problem.details:
            _record_withhold_audit(actor, data, problem.details)
        raise


def read_table(table_ref: str) -> dict:
    with pool.connection() as conn:
        if table_ref.isdigit():
            row = table_model.by_no(conn, int(table_ref))
        else:
            row = table_model.by_code(conn, table_ref)
        if row is None:
            raise Problem(404, "table_missing", "No issued table has that number.")
        return dict(row["snapshot"])


def list_tables(run_id: UUID | None, limit: int, offset: int) -> list[dict]:
    with pool.connection() as conn:
        rows = table_model.list_tables(conn, run_id, limit, offset)
    return [dict(row["snapshot"]) for row in rows]
