"""End-to-end verification of the contractor table-issuance workflow.

Drives the real HTTP API plus one direct Postgres fixture (a legacy table
standing in for tables already collected by other households).  Defaults match
``docker compose`` on the loopback ports (backend 19276, Postgres 17776 with
the compose password); override with environment variables:

    E2E_BASE_URL       default http://127.0.0.1:19276
    DEMO_PASSWORD      default Local-theater-2026!
    E2E_PG_DSN         default postgresql://lab:local-lab-only@127.0.0.1:17776/lab
    E2E_RESULTS_DIR    default <repo>/deliverables

The script is a host-side verifier (needs httpx and psycopg); the application
container itself only needs the backend requirements.  It uses fixed
Idempotency-Key suffixes and asserts the pristine numbering sequence, so run
it against a freshly migrated/seeded database (or reset seat_tables and
audit_events first).
"""
import concurrent.futures as cf
import hashlib
import json
import os
import random
import sys
import time
from pathlib import Path

import httpx
import psycopg
from psycopg.types.json import Jsonb

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
from src.domain.seat_table import centered_gaps, SEAT_ZONES  # noqa: E402

BASE = os.getenv("E2E_BASE_URL", "http://127.0.0.1:19276")
PW = os.getenv("DEMO_PASSWORD", "Local-theater-2026!")
PG_DSN = os.getenv("E2E_PG_DSN", "postgresql://lab:local-lab-only@127.0.0.1:17776/lab")
OUT = Path(os.getenv("E2E_RESULTS_DIR", str(BACKEND_DIR.parent / "deliverables")))
OUT.mkdir(parents=True, exist_ok=True)

results = {"checks": [], "tables": [], "withholds": []}


def check(name, ok, **detail):
    results["checks"].append({"name": name, "ok": bool(ok), **detail})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail if detail and not ok else ''}")
    if not ok:
        raise AssertionError(f"check failed: {name} {detail}")


def wait_health():
    for _ in range(120):
        try:
            r = httpx.get(f"{BASE}/healthz", timeout=2)
            if r.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError("API never became healthy")


def login(client, username):
    r = client.post(f"{BASE}/api/auth/login", json={"username": username, "password": PW}, timeout=10)
    assert r.status_code == 200, (username, r.status_code, r.text)
    return r.json()["access_token"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def make_sparse_rows(seed, counts):
    rng = random.Random(seed)
    zone_index = {"front": 0, "center": 1, "rear": 2, "balcony": 3}
    rows = []
    i = 0
    for zone, n in counts.items():
        z = zone_index[zone]
        for _ in range(n):
            i += 1
            decay = round(rng.uniform(0.7, 2.25), 3)
            clarity = 13.1 - z * 2.7 - (1.8 + 0.35 * z) * decay + rng.gauss(0, 0.58)
            rows.append({
                "id": f"sp{seed}-{i:04d}",
                "seat_zone": zone,
                "decay_s": decay,
                "clarity_db": round(clarity, 3),
            })
    return rows


def import_dataset(name, rows):
    r = c.post(f"{BASE}/api/seat-speech-probes", headers=A,
               json={"name": name, "rows": rows}, timeout=30)
    assert r.status_code in (200, 201), (r.status_code, r.text)
    return r.json()["id"]


def sha_doc(doc):
    body = {k: v for k, v in doc.items() if k != "table_sha256"}
    blob = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


wait_health()
c = httpx.Client(timeout=30)
analyst_token = login(c, "analyst")
reviewer_token = login(c, "reviewer")
contractor_token = login(c, "contractor")
reader_token = login(c, "reader")

A = {"Authorization": f"Bearer {analyst_token}"}
R = {"Authorization": f"Bearer {reviewer_token}"}
C = {"Authorization": f"Bearer {contractor_token}"}
Rd = {"Authorization": f"Bearer {reader_token}"}

me = c.get(f"{BASE}/api/auth/me", headers=C).json()
contractor_uid = me["id"]
check("contractor account seeded", me["role"] == "contractor", username=me["username"])

# ---- role boundary: contractor may only reach /api/tables --------------------
for method, path, label in [
    ("GET", "/api/seat-speech-probes", "datasets list"),
    ("GET", "/api/runs", "runs list"),
    ("GET", "/api/audit", "audit"),
]:
    r = c.request(method, BASE + path, headers=C, timeout=10)
    check(f"contractor blocked from {label} ({path})", r.status_code == 403, status=r.status_code)

r = c.get(f"{BASE}/api/tables", headers=C, timeout=10)
check("contractor can list tables channel", r.status_code == 200, status=r.status_code)
r = c.get(f"{BASE}/api/tables/1", timeout=10)
check("unauthenticated table read rejected", httpx.get(f"{BASE}/api/tables/1", timeout=10).status_code == 401)
r = c.get(f"{BASE}/api/workflow", timeout=10)
check("workflow advertises table_issuance contract", "table_issuance" in r.json())

# ---- Run D: the seeded balanced demo run -> ordinary table, no merge --------
r = c.get(f"{BASE}/api/seat-speech-probes", headers=A, params={"limit": 100}, timeout=10)
demo_ds = next(d for d in r.json() if d["name"] == "tour-venue-speech-v25.csv")

def approve_flow(dataset_id, parameters, note, key_suffix):
    r = c.post(f"{BASE}/api/runs", json={"dataset_id": dataset_id, "parameters": parameters},
               headers={**A, "Idempotency-Key": f"e2e-run-{key_suffix}"}, timeout=15)
    assert r.status_code == 202, (r.status_code, r.text)
    run_id = r.json()["id"]
    detail = None
    for _ in range(120):
        d = c.get(f"{BASE}/api/runs/{run_id}", headers=A, timeout=10).json()
        if d["state"] in ("succeeded", "failed"):
            detail = d
            break
        time.sleep(0.5)
    assert detail and detail["state"] == "succeeded", detail
    rev = c.put(f"{BASE}/api/runs/{run_id}/review", headers=R,
                json={"verdict": "approve", "note": note}, timeout=10)
    assert rev.status_code == 200, (rev.status_code, rev.text)
    return run_id, detail

demo_run, demo_detail = approve_flow(
    demo_ds["id"], {"minimum_zone_size": 8},
    "E2E 复核：演示批次拟合与门槛核对通过，同意发表座区清晰度表。", "demo")
check("demo run approved and gate eligible",
      demo_detail["report"]["handoff"]["eligible"] is True,
      share=demo_detail["report"]["metrics"]["supported_zone_share"])

# contractor blocked from the original fit of the approved run
r = c.get(f"{BASE}/api/runs/{demo_run}", headers=C, timeout=10)
check("contractor blocked from run detail/fit", r.status_code == 403, status=r.status_code)
r = c.get(f"{BASE}/api/runs/{demo_run}/release/seating-contrasts", headers=C, timeout=10)
check("contractor blocked from release artifact", r.status_code == 403, status=r.status_code)
r = c.get(f"{BASE}/api/runs/{demo_run}", headers=Rd, timeout=10)
check("reader still may read run summary", r.status_code == 200, status=r.status_code)

r = c.post(f"{BASE}/api/tables", headers={**C, "Idempotency-Key": "e2e-demo-t1"},
           json={"run_id": demo_run,
                 "groups": [{"code": "FC", "zones": ["front", "center"]},
                            {"code": "RB", "zones": ["rear", "balcony"]}]}, timeout=15)
check("demo table issued", r.status_code == 201, status=r.status_code, body=r.text[:300])
demo_table = r.json()
results["tables"].append(demo_table)
check("demo table number is 1", demo_table["table_no"] == 1, no=demo_table["table_no"])
check("demo table not merged (all zones well measured)", demo_table["merge"]["merged"] is False
      and demo_table["groups"] and len(demo_table["groups"]) == 2)
check("demo table hash verifies", sha_doc(demo_table) == demo_table["table_sha256"])
rb_row = next(g for g in demo_table["groups"] if g["code"] == "RB")
expected_rb = round((demo_detail["report"]["diagnostics"]["reference_clarity_by_zone"]["rear"]
                      + demo_detail["report"]["diagnostics"]["reference_clarity_by_zone"]["balcony"]) / 2
                     - sum(demo_detail["report"]["diagnostics"]["reference_clarity_by_zone"].values()) / 4, 6)
# note: gap already centers each zone; group mean of gaps equals mean(B group) - mean(all B)
check("demo RB mean matches original fit", abs(rb_row["mean_gap_db"] - expected_rb) < 1e-5,
      got=rb_row["mean_gap_db"], expected=expected_rb)

# ---- Run S: sparse zones, history pooling + optimal merge + concurrency ----
sparse_rows = make_sparse_rows(20261201, {"front": 40, "center": 35, "rear": 6, "balcony": 3})
sparse_ds = import_dataset("sparse-tour-v25-e2e", sparse_rows)
s_run, s_detail = approve_flow(
    sparse_ds, {"minimum_zone_size": 3},
    "E2E 复核：稀疏批次按最低点数线 3 通过交接门槛；保密点数线另设 10。", "sparse-S")
counts = s_detail["report"]["diagnostics"]["zone_counts"]
check("sparse counts as designed", counts == {"front": 40, "center": 35, "rear": 6, "balcony": 3}, counts=counts)
check("sparse run gate eligible at min_size 3", s_detail["report"]["handoff"]["eligible"] is True)
gaps = centered_gaps(s_detail["report"]["diagnostics"]["reference_clarity_by_zone"])

def issue_table(token_headers, body, key=None, client=None):
    headers = dict(token_headers)
    if key:
        headers["Idempotency-Key"] = key
    return (client or c).post(f"{BASE}/api/tables", headers=headers, json=body, timeout=20)

body_p1 = {"run_id": s_run, "secrecy_min_zone_size": 10,
           "groups": [{"code": "FC", "zones": ["front", "center"]},
                     {"code": "RB", "zones": ["rear", "balcony"]}]}
r = issue_table(C, body_p1, "e2e-s-t1")
check("S T1 (partition P1) issued", r.status_code == 201, status=r.status_code, body=r.text[:300])
t1 = r.json(); results["tables"].append(t1)
check("S T1 number 2", t1["table_no"] == 2, no=t1["table_no"])
check("S T1 safe without merge", t1["privacy"]["safe"] and not t1["merge"]["merged"],
      privacy=t1["privacy"])

body_p2 = {"run_id": s_run, "secrecy_min_zone_size": 10,
           "groups": [{"code": "FR", "zones": ["front", "rear"]},
                     {"code": "CB", "zones": ["center", "balcony"]}]}
r = issue_table(C, body_p2, "e2e-s-t2")
check("S T2 (cross partition P2) issued", r.status_code == 201, status=r.status_code, body=r.text[:300])
t2 = r.json(); results["tables"].append(t2)
check("S T2 number 3 and pools T1", t2["table_no"] == 3
      and t2["privacy"]["history_table_nos"] == [2], hist=t2["privacy"]["history_table_nos"])

body_singletons = {"run_id": s_run, "secrecy_min_zone_size": 10,
                   "groups": [{"code": "F", "zones": ["front"]}, {"code": "C", "zones": ["center"]},
                              {"code": "R", "zones": ["rear"]}, {"code": "B", "zones": ["balcony"]}]}
r = issue_table(C, body_singletons, "e2e-s-t3")
check("S T3 singleton request triggers merge", r.status_code == 201, status=r.status_code, body=r.text[:400])
t3 = r.json(); results["tables"].append(t3)
check("S T3 number 4", t3["table_no"] == 4, no=t3["table_no"])
# Dense history (T1=P1, T2=P2) already spans 3 of 4 dimensions; any 3-group
# coarsening of four singletons still emits two singleton equations that kill
# the remaining nullspace. The max safe coarsening is therefore 2 groups, and
# the canonical tie-break lands on the P1 split [FC]|[RB] (no new directions).
check("S T3 max-safe coarsening under dense history is 2 groups [0,0,1,1]",
      t3["merge"]["issued_group_count"] == 2 and t3["merge"]["merged"] is True
      and t3["merge"]["partition"] == [0, 0, 1, 1], partition=t3["merge"]["partition"])
issued_zone_sets = [set(g["zones"]) for g in t3["groups"]]
check("S T3 groups are FC and rear+balcony",
      issued_zone_sets == [{"front", "center"}, {"rear", "balcony"}], groups=issued_zone_sets)
rb_merged = next(g for g in t3["groups"] if set(g["zones"]) == {"rear", "balcony"})
check("S T3 merged mean equals centered fit mean",
      abs(rb_merged["mean_gap_db"] - round((gaps["rear"] + gaps["balcony"]) / 2, 6)) < 1e-9,
      got=rb_merged["mean_gap_db"])
check("S T3 privacy says no sparse coordinate identifiable",
      t3["privacy"]["identifiable_zones"] == [] and set(t3["privacy"]["sensitive_zones"]) == {"rear", "balcony"},
      privacy=t3["privacy"])
check("S T3 hash verifies", sha_doc(t3) == t3["table_sha256"])

# retry with same key -> same number, replay marker, no new issuance
r = issue_table(C, body_singletons, "e2e-s-t3")
check("retry same key returns 200 replay", r.status_code == 200
      and r.headers.get("X-Idempotent-Replay") == "true", status=r.status_code, hdr=r.headers.get("X-Idempotent-Replay"))
replay = r.json()
check("retry returns identical original table/number", replay["table_no"] == 4 and replay == t3)

# concurrent distinct safe requests (single all-zone group adds only centering)
def one_concurrent(i):
    with httpx.Client(timeout=30) as cc:
        headers = {**C, "Idempotency-Key": f"e2e-conc-{i}"}
        body = {"run_id": s_run, "secrecy_min_zone_size": 10,
                "groups": [{"code": "ALL", "zones": ["front", "center", "rear", "balcony"]}]}
        rr = cc.post(f"{BASE}/api/tables", headers=headers, json=body)
        return rr.status_code, rr.json() if rr.status_code < 300 else rr.text, rr.headers.get("X-Table-Number")

with cf.ThreadPoolExecutor(max_workers=6) as ex:
    conc = list(ex.map(one_concurrent, range(6)))
conc_nos = sorted(int(item[2]) for item in conc if item[0] == 201)
check("6 concurrent issuances all created", all(status == 201 for status, _, _ in conc),
      statuses=[x[0] for x in conc])
check("concurrent numbers are distinct and sequential 5..10", conc_nos == [5, 6, 7, 8, 9, 10], nos=conc_nos)
for status, doc, no in conc:
    results["tables"].append(doc)
    check(f"concurrent table {no} hash + readback by number/code",
          sha_doc(doc) == doc["table_sha256"]
          and c.get(f"{BASE}/api/tables/{no}", headers=C).json() == doc
          and c.get(f"{BASE}/api/tables/{doc['table_code']}", headers=C).json() == doc)
    # each serialized decision must have counted every earlier committed table
    hist = doc["privacy"]["history_table_nos"]
    check(f"concurrent table {no} history accounts for all earlier S tables",
          hist == [n for n in range(2, int(no))], hist=hist, no=no)

# concurrent retries of the T3 key must all resolve to table 4
def one_retry(_):
    with httpx.Client(timeout=30) as cc:
        rr = cc.post(f"{BASE}/api/tables", headers={**C, "Idempotency-Key": "e2e-s-t3"},
                      json=body_singletons)
        return rr.status_code, rr.headers.get("X-Table-Number"), rr.headers.get("X-Idempotent-Replay")
with cf.ThreadPoolExecutor(max_workers=4) as ex:
    retries = list(ex.map(one_retry, range(4)))
check("concurrent same-key retries all return table 4 replay",
      all(s == 200 and no == "4" and rep == "true" for s, no, rep in retries), retries=retries)

r = c.get(f"{BASE}/api/tables", headers=C, params={"run_id": s_run, "limit": 100}, timeout=10)
s_tables = r.json()
check("S run has exactly 9 issued tables (3 + 6; retries no numbers)", len(s_tables) == 9, n=len(s_tables))

# ---- Run W: dense history P1+P2 then an innocuous single-zone request ------
w_run, w_detail = approve_flow(
    sparse_ds, {"minimum_zone_size": 3},
    "E2E 复核：第二稀疏批次用于全并仍暴露场景。", "sparse-W")
r = issue_table(C, body_p1 | {"run_id": w_run}, "e2e-w-h1")
check("W H1 issued", r.status_code == 201, status=r.status_code, body=r.text[:200]); results["tables"].append(r.json())
r = issue_table(C, body_p2 | {"run_id": w_run}, "e2e-w-h2")
check("W H2 issued", r.status_code == 201, status=r.status_code, body=r.text[:200]); results["tables"].append(r.json())
innocuous = {"run_id": w_run, "secrecy_min_zone_size": 10,
             "groups": [{"code": "F", "zones": ["front"]}]}
r = issue_table(C, innocuous, "e2e-w-block")
check("W single front group after P1+P2 is withheld 409", r.status_code == 409
      and r.json()["code"] == "table_release_withheld", status=r.status_code, body=r.text[:500])
w_err = r.json()
results["withholds"].append({"run": "W", "response": w_err})
check("W withhold reason all_merges_still_expose",
      w_err["details"]["decision"]["withhold_reason"] == "all_merges_still_expose_sparse_zone",
      decision=w_err["details"]["decision"])
check("W withhold names rear+balcony identifiable",
      set(w_err["details"]["decision"]["identifiable_zones"]) == {"rear", "balcony"},
      ident=w_err["details"]["decision"]["identifiable_zones"])
r = c.get(f"{BASE}/api/tables", headers=C, params={"run_id": w_run, "limit": 100}, timeout=10)
check("W run still has only the 2 history tables (withheld issued nothing)", len(r.json()) == 2, n=len(r.json()))

# invalid application: unknown zone -> 422
r = issue_table(C, {"run_id": w_run, "groups": [{"code": "X", "zones": ["attic"]}]}, "e2e-bad-zone")
check("unknown zone rejected 422", r.status_code == 422 and r.json()["code"] == "invalid_table_application",
      status=r.status_code, body=r.text[:200])
# overlapping groups -> 422
r = issue_table(C, {"run_id": w_run, "groups": [{"code": "A", "zones": ["front", "rear"]},
                                                {"code": "B", "zones": ["rear", "center"]}]}, "e2e-bad-overlap")
check("overlapping groups rejected 422", r.status_code == 422, status=r.status_code, body=r.text[:200])
# unapproved run cannot issue tables: create run but do not approve
r = c.post(f"{BASE}/api/runs", headers={**A, "Idempotency-Key": "e2e-unapproved"},
           json={"dataset_id": sparse_ds, "parameters": {"minimum_zone_size": 3}}, timeout=15)
unapproved_run = r.json()["id"]
for _ in range(120):
    d = c.get(f"{BASE}/api/runs/{unapproved_run}", headers=A).json()
    if d["state"] == "succeeded":
        break
    time.sleep(0.5)
r = issue_table(C, {"run_id": unapproved_run, "groups": [{"code": "ALL", "zones": list(SEAT_ZONES)}]},
                "e2e-unapproved-table")
check("table on unapproved run rejected 409", r.status_code == 409 and r.json()["code"] == "release_not_approved",
      status=r.status_code, body=r.text[:200])

# ---- Run X: legacy pre-existing isolating table -> history-alone withhold ---
x_run, x_detail = approve_flow(
    sparse_ds, {"minimum_zone_size": 3},
    "E2E 复核：第三稀疏批次用于历史已暴露场景（模拟各家旧表）。", "sparse-X")
db = psycopg.connect(PG_DSN)
legacy_snapshot = {
    "table_no": None, "table_code": None, "kind": "seat_zone_clarity_table",
    "run_id": x_run, "groups": [{"code": "R", "source_codes": ["R"], "zones": ["rear"],
                                 "mean_gap_db": gaps["rear"]}],
    "privacy": {"legacy": True},
}
cur = db.execute(
    """INSERT INTO seat_tables (run_id, actor_id, request_key, secrecy_min_zone_size,
                                application, snapshot, safety)
       VALUES (%s, %s, NULL, 10, %s, %s, %s) RETURNING table_no, table_code""",
    (x_run, contractor_uid, Jsonb({"legacy": True}),
     Jsonb(legacy_snapshot), Jsonb({"legacy": True})),
)
legacy_no, legacy_code = cur.fetchone()
db.commit()
db.close()
check("legacy isolating history table inserted", legacy_no is not None, no=legacy_no, code=legacy_code)
r = issue_table(C, {"run_id": x_run, "secrecy_min_zone_size": 10,
                    "groups": [{"code": "ALL", "zones": ["front", "center", "rear", "balcony"]}]},
                "e2e-x-block")
check("X request withheld because prior table already isolates sparse zone",
      r.status_code == 409 and r.json()["code"] == "table_release_withheld"
      and r.json()["details"]["decision"]["withhold_reason"] == "history_alone_exposes_sparse_zone",
      status=r.status_code, body=r.text[:500])
results["withholds"].append({"run": "X", "response": r.json()})
r = c.get(f"{BASE}/api/tables", headers=C, params={"run_id": x_run, "limit": 100}, timeout=10)
check("X run has only the legacy table (withheld issued nothing)", len(r.json()) == 1, n=len(r.json()))

# ---- Run M: fresh fit history -> maximum 3-group merge (only sparse pair) --
m_run, m_detail = approve_flow(
    sparse_ds, {"minimum_zone_size": 3},
    "E2E 复核：空历史批次验证保留最多申请组（仅合并稀疏座区）。", "merge-M")
r = issue_table(C, {"run_id": m_run, "secrecy_min_zone_size": 10,
                    "groups": [{"code": "F", "zones": ["front"]}, {"code": "C", "zones": ["center"]},
                               {"code": "R", "zones": ["rear"]}, {"code": "B", "zones": ["balcony"]}]},
                "e2e-m-merge3")
check("M singleton request on fresh history issued", r.status_code == 201, status=r.status_code, body=r.text[:400])
m_doc = r.json(); results["tables"].append(m_doc)
check("M chooses the max-safe 3-group coarsening [0,1,2,2]",
      m_doc["merge"]["issued_group_count"] == 3 and m_doc["merge"]["partition"] == [0, 1, 2, 2],
      partition=m_doc["merge"]["partition"])
check("M keeps healthy singleton groups and merges sparse pair",
      {g["code"] for g in m_doc["groups"]} == {"F", "C", "R__B"}
      and next(g for g in m_doc["groups"] if g["code"] == "R__B")["zones"] == ["rear", "balcony"],
      groups=m_doc["groups"])
check("M privacy safe with no identifiable sparse zone",
      m_doc["privacy"]["safe"] and m_doc["privacy"]["identifiable_zones"] == [], privacy=m_doc["privacy"])
check("M readback by number is identical",
      c.get(f"{BASE}/api/tables/{m_doc['table_no']}", headers=C).json() == m_doc)

# ---- audit trail ------------------------------------------------------------
r = c.get(f"{BASE}/api/audit", headers=R, params={"limit": 100}, timeout=10)
actions = [e["action"] for e in r.json()]
check("audit records table.issued and table.withheld",
      actions.count("table.issued") == 13 and actions.count("table.withheld") == 2,
      issued=actions.count("table.issued"), withheld=actions.count("table.withheld"))

results["summary"] = {
    "checks_total": len(results["checks"]),
    "checks_passed": sum(1 for ch in results["checks"] if ch["ok"]),
    "tables_issued": len(results["tables"]),
    "withholds": len(results["withholds"]),
}
OUT.joinpath("e2e_results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
print("\n=== SUMMARY ===")
print(json.dumps(results["summary"], ensure_ascii=False))
failed = [ch["name"] for ch in results["checks"] if not ch["ok"]]
if failed:
    print("FAILED:", failed)
    sys.exit(1)
print("ALL E2E CHECKS PASSED")
