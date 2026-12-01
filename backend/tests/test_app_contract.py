"""Contract wiring checks that do not require PostgreSQL or Redis."""
from src.app import app
from src.enums import Role
from src.routes.ops import workflow


def test_contractor_role_exists():
    assert Role.CONTRACTOR.value == "contractor"
    assert {role.value for role in Role} == {"analyst", "reviewer", "reader", "contractor"}


def test_table_routes_registered():
    methods_by_path: dict[str, set[str]] = {}
    for route in app.routes:
        methods = getattr(route, "methods", None)
        path = getattr(route, "path", None)
        if methods and path:
            methods_by_path.setdefault(path, set()).update(methods)
    assert {"GET", "POST"} <= methods_by_path["/api/tables"]
    assert "GET" in methods_by_path["/api/tables/{table_ref}"]


def test_workflow_manifest_describes_table_issuance():
    manifest = workflow()
    issuance = manifest["table_issuance"]
    assert issuance["endpoint"] == "/api/tables"
    assert "gap_z" in issuance["quantity_definition"] or "F_z" in issuance["quantity_definition"]
    assert "merge_policy" in issuance and "idempotency" in issuance
    schema = issuance["request_schema"]
    assert "run_id" in schema["properties"]
    assert "groups" in schema["properties"]


def test_migration_003_adds_tables_and_role():
    from pathlib import Path

    sql = Path(__file__).resolve().parents[1] / "migrations" / "003_contractor_tables.sql"
    text = sql.read_text(encoding="utf-8")
    assert "CREATE TABLE seat_tables" in text
    assert "contractor" in text
    assert "request_key" in text and "table_sha256" in text
