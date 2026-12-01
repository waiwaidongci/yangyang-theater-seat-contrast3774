"""Persistence for numbered contractor seat-zone tables."""
from psycopg.types.json import Jsonb


COLUMNS = (
    "table_no, table_code, run_id, actor_id, request_key, "
    "secrecy_min_zone_size, application, snapshot, safety, table_sha256, created_at"
)


def insert_pending(conn, *, run_id, actor_id, request_key, secrecy_line, application, safety):
    """Insert the row; the identity number and stored code are assigned here.

    The snapshot and checksum are finalized by :func:`finalize_snapshot` once
    the assigned table number and issuance timestamp are known.
    """
    return conn.execute(
        """INSERT INTO seat_tables
               (run_id, actor_id, request_key, secrecy_min_zone_size, application, snapshot, safety)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           RETURNING table_no, table_code, created_at""",
        (run_id, actor_id, request_key, secrecy_line,
         Jsonb(application), Jsonb({}), Jsonb(safety)),
    ).fetchone()


def finalize_snapshot(conn, table_no, snapshot, table_sha256):
    conn.execute(
        "UPDATE seat_tables SET snapshot=%s, table_sha256=%s WHERE table_no=%s",
        (Jsonb(snapshot), table_sha256, table_no),
    )


def by_no(conn, table_no):
    return conn.execute(
        f"SELECT {COLUMNS} FROM seat_tables WHERE table_no=%s", (table_no,)
    ).fetchone()


def by_code(conn, table_code):
    return conn.execute(
        f"SELECT {COLUMNS} FROM seat_tables WHERE table_code=%s", (table_code,)
    ).fetchone()


def by_request_key(conn, actor_id, request_key):
    return conn.execute(
        f"SELECT {COLUMNS} FROM seat_tables WHERE actor_id=%s AND request_key=%s",
        (actor_id, request_key),
    ).fetchone()


def list_for_run(conn, run_id):
    """All tables issued for one fit, in issuance-number order."""
    return conn.execute(
        f"SELECT {COLUMNS} FROM seat_tables WHERE run_id=%s ORDER BY table_no", (run_id,)
    ).fetchall()


def list_tables(conn, run_id=None, limit=30, offset=0):
    if run_id is None:
        return conn.execute(
            f"SELECT {COLUMNS} FROM seat_tables ORDER BY table_no DESC LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
    return conn.execute(
        f"SELECT {COLUMNS} FROM seat_tables WHERE run_id=%s "
        f"ORDER BY table_no DESC LIMIT %s OFFSET %s",
        (run_id, limit, offset),
    ).fetchall()


def count_for_run(conn, run_id):
    return conn.execute("SELECT count(*) AS n FROM seat_tables WHERE run_id=%s", (run_id,)).fetchone()["n"]
