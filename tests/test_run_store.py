import asyncio
import csv
import json
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import load_workbook

from backend.api import create_app
from backend.app import dao
from backend.app.run_store import SQLiteRunStore
from backend.contracts import RuleParameters, RunRequest
from backend.runs import AdmissionService, RunConflict

SMALL_DATA = Path(__file__).resolve().parents[1] / "data" / "small"
RULES = RuleParameters(492, 700)


@pytest.fixture
def work_dir(tmp_path_factory):
    # Windows 的沙箱临时目录较深，短目录名为版本文件名留出空间。
    return tmp_path_factory.mktemp("run")


@pytest.fixture
def sample_run(work_dir):
    store = SQLiteRunStore(work_dir / "db")
    version = store.publish_snapshot(SMALL_DATA)
    request = RunRequest("sample", version, RULES)
    store.create_run(request)
    return store, AdmissionService(store), request


def test_persisted_full_run_matches_manual_small_sample(sample_run):
    store, service, request = sample_run
    batches = service.execute_full(request.run_id)

    assert [batch.admitted_count for batch in batches] == [2, 8, 3, 0]
    assert [batch.attempt_count for batch in batches] == [3, 19, 3, 0]
    assert [batch.transferred_count for batch in batches] == [0, 2, 0, 0]
    progress = store.get_progress(request.run_id)
    assert progress["status"] == "已完成"
    assert progress["rules"] == {"L": 492, "G1": 700, "delta": 40}
    assert progress["data_version"] == request.data_version
    assert store.create_run(request) == progress
    assert service.execute_full(request.run_id) == batches
    store.create_run(replace(request, run_id="same-version-rerun"))
    assert service.execute_full("same-version-rerun") == batches

    with store.open_run(request.run_id) as (conn, run_id):
        rows = conn.execute("""
            SELECT student_id, plan_id, batch, pref_no, admit_order
            FROM admission_result WHERE run_id=? ORDER BY student_id
        """, (run_id,))
        assert [tuple(row) for row in rows] == [
            (1, 2, 2, 1, 2), (2, 6, 2, 2, 1), (4, 6, 2, 2, 2), (5, 1, 1, 1, 1),
            (7, 5, 1, 1, 1), (8, 2, 2, 1, 1), (9, 8, 3, 1, 2), (10, 10, 2, 1, 1),
            (12, 3, 2, 1, 2), (13, 11, 3, 1, 1), (14, 8, 3, 1, 1), (15, 3, 2, 1, 1),
            (16, 7, 2, 2, 1),
        ]
        summary = dao.run_summary(conn, run_id)
        assert (summary["admitted_total"], summary["unadmitted_total"], summary["remaining_total"]) == (13, 3, 9)
        flows = dao.carry_over_state(conn, run_id)
        assert [(f["from_batch"], f["to_plan_id"], f["amount"]) for f in flows] == [(2, 11, 2)]
        assert dao.plan_balance(conn, run_id, 9)["remaining_quota"] == 0
        assert dao.plan_balance(conn, run_id, 11)["remaining_quota"] == 4
        assert dao.plan_balance(conn, run_id, 12)["remaining_quota"] == 3
        logged_choices = conn.execute(
            "SELECT COUNT(*) FROM admission_log WHERE run_id=? AND action IN ('录取','跳过')", (run_id,),
        ).fetchone()[0]
        assert logged_choices == 25


def test_batch_rollback_retry_and_concurrent_duplicate_requests(sample_run):
    store, service, request = sample_run
    with pytest.raises(RunConflict, match="先完成第 1 批"):
        service.execute_batch(request.run_id, 2)
    service.execute_batch(request.run_id, 1)
    with store.open_run(request.run_id) as (conn, _):
        conn.execute("""
            CREATE TRIGGER reject_batch_completion BEFORE INSERT ON committed_batch
            WHEN NEW.batch = 2 BEGIN SELECT RAISE(ABORT, '测试中断'); END
        """)

    with pytest.raises(sqlite3.IntegrityError, match="测试中断"):
        service.execute_batch(request.run_id, 2)
    assert [batch["batch"] for batch in store.get_progress(request.run_id)["batches"]] == [1]
    with store.open_run(request.run_id) as (conn, run_id):
        assert dao.run_summary(conn, run_id)["admitted_total"] == 2
        assert dao.plan_balance(conn, run_id, 11)["remaining_quota"] == 3
        assert dao.plan_balance(conn, run_id, 9)["remaining_quota"] == 2
        assert dao.carry_over_state(conn, run_id) == []
        assert not conn.execute("SELECT 1 FROM admission_log WHERE run_id=? AND batch=2", (run_id,)).fetchall()
        conn.execute("DROP TRIGGER reject_batch_completion")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(service.execute_batch, request.run_id, 2)
        duplicate = pool.submit(service.execute_batch, request.run_id, 2)
        assert first.result() == duplicate.result()
    with store.open_run(request.run_id) as (conn, run_id):
        assert dao.run_summary(conn, run_id)["admitted_total"] == 10
        assert dao.plan_balance(conn, run_id, 11)["remaining_quota"] == 5
        assert len(dao.carry_over_state(conn, run_id)) == 1
    assert service.execute_full(request.run_id)[2].admitted_count == 3


def test_snapshots_are_sealed_and_new_versions_keep_earlier_results(sample_run, work_dir):
    store, service, request = sample_run
    service.execute_full(request.run_id)
    assert store.publish_snapshot(SMALL_DATA) == request.data_version
    original = store.get_progress(request.run_id)
    with store.open_run(request.run_id) as (conn, _):
        with pytest.raises(sqlite3.IntegrityError, match="不可修改"):
            conn.execute("UPDATE student SET student_name = '另一个名字' WHERE student_id = 1")

    modified = shutil.copytree(SMALL_DATA, work_dir / "changed")
    path = modified / "students.csv"
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        columns, students = reader.fieldnames, list(reader)
    students[0]["student_name"] = "模拟考生甲"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(students)
    new_version = store.publish_snapshot(modified)
    assert new_version != request.data_version

    with pytest.raises(RunConflict):
        store.create_run(replace(request, data_version=new_version))
    with pytest.raises(RunConflict):
        store.create_run(replace(request, rules=RuleParameters(600, 690)))
    with pytest.raises(ValueError, match="控制线低于本次最低控制线"):
        store.create_run(replace(request, run_id="rerun", rules=RuleParameters(600, 690)))
    restarted = replace(request, run_id="rerun", data_version=new_version)
    store.create_run(restarted)
    assert store.get_progress(restarted.run_id)["batches"] == []
    assert service.execute_full(restarted.run_id) == service.execute_full(request.run_id)
    assert store.get_progress(request.run_id) == original
    with store.open_run(restarted.run_id) as (conn, _):
        assert conn.execute("SELECT student_name FROM student WHERE student_id=1").fetchone()[0] == "模拟考生甲"


def test_unified_batch_uses_city_line_when_legacy_csv_contains_a_higher_plan_line(work_dir):
    data = shutil.copytree(SMALL_DATA, work_dir / "data")
    plans = data / "plans.csv"
    with plans.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        columns, rows = reader.fieldnames, list(reader)
    for row in rows:
        if row["plan_id"] == "8":
            row["plan_control_line"] = "700"
    with plans.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)

    store = SQLiteRunStore(work_dir / "db")
    request = RunRequest("legacy-line", store.publish_snapshot(data), RULES)
    store.create_run(request)
    batches = AdmissionService(store).execute_full(request.run_id)
    assert batches[2].admitted_count == 3


def _request(app, method, url, payload=None):
    path, _, query = url.partition("?")
    response = []

    async def receive():
        return {"type": "http.request", "body": b"" if payload is None else json.dumps(payload).encode()}

    async def send(message):
        response.append(message)

    asyncio.run(app({
        "type": "http", "asgi": {"version": "3.0"}, "method": method, "scheme": "http",
        "path": path, "query_string": query.encode(), "headers": [(b"content-type", b"application/json")],
    }, receive, send))
    status = response[0]["status"]
    raw = b"".join(message.get("body", b"") for message in response[1:])
    if dict(response[0]["headers"])[b"content-type"].startswith(b"application/json"):
        return status, json.loads(raw)
    return status, raw


def test_http_run_and_result_endpoints(sample_run):
    store, _, request = sample_run
    app = create_app(store)
    path = "/api/runs/http-test"
    assert _request(app, "GET", "/api/health") == (200, {"status": "ok"})
    assert _request(app, "GET", path)[0] == 404
    assert _request(app, "GET", "/api/data-versions") == (
        200, [{"data_version": request.data_version, "year": 2026}],
    )
    payload = {"run_id": "http-test", "data_version": request.data_version, "rules": {"L": 492, "G1": 700}}
    status, created = _request(app, "POST", "/api/runs", payload)
    assert status == 200 and created["batches"] == []
    assert _request(app, "POST", f"{path}/batches/2")[0] == 409
    assert _request(app, "POST", f"{path}/batches/5")[0] == 422
    assert _request(app, "POST", f"{path}/batches/1")[1]["admitted_count"] == 2
    status, completed = _request(app, "POST", f"{path}/execute")
    assert status == 200 and completed["status"] == "已完成"
    assert _request(app, "GET", path) == (200, completed)
    assert _request(app, "POST", f"{path}/execute") == (200, completed)

    status, records = _request(app, "GET", f"{path}/admissions?batch=3&school_id=4&plan_id=8&limit=1")
    assert status == 200 and records["next_offset"] == 1
    assert [item["student_id"] for item in records["items"]] == [14]
    assert _request(app, "GET", f"{path}/admissions?batch=3&middle_school_id=1")[1]["items"] == []
    status, exported = _request(app, "GET", f"{path}/admissions.csv?batch=3")
    assert status == 200
    assert [row["student_id"] for row in csv.DictReader(exported.decode("utf-8-sig").splitlines())] == [
        "14", "9", "13",
    ]
    _, trace = _request(app, "GET", f"{path}/students/11")
    assert trace["unadmitted_reason"] == "below_city_line"
    assert _request(app, "GET", f"{path}/students/999")[0] == 404
    _, flows = _request(app, "GET", f"{path}/transfers")
    assert flows[0]["details"] == {"9": {"middle_school_id": 1, "amount": 2}}
    _, plans = _request(app, "GET", f"{path}/plans?plan_id=8&school_id=4&batch=3")
    (plan8,) = plans
    assert (plan8["min_score"], plan8["last_student_id"]) == (546, 9)
    _, totals = _request(app, "GET", f"{path}/statistics")
    assert (totals["admitted_total"], totals["unadmitted_total"], totals["remaining_total"]) == (13, 3, 9)
    assert sum(school["initial_quota"] for school in totals["schools"]) == 22
    assert sum(bucket["students"] for bucket in totals["score_distribution"]) == 16


def test_excel_requires_completed_run(sample_run):
    store, service, request = sample_run
    app = create_app(store)
    assert _request(app, "GET", "/api/runs/missing/statistics.xlsx")[0] == 404
    path = "/api/runs/sample/statistics.xlsx"
    assert _request(app, "GET", path)[0] == 409
    service.execute_batch(request.run_id, 1)
    assert _request(app, "GET", path)[0] == 409


def test_excel_matches_manual_results(sample_run):
    store, service, request = sample_run
    service.execute_full(request.run_id)
    status, body = _request(create_app(store), "GET", "/api/runs/sample/statistics.xlsx")
    assert status == 200
    book = load_workbook(BytesIO(body))
    assert book.sheetnames == ["总体统计", "学校统计", "批次统计", "计划明细", "分数分布"]
    for sheet in book:
        assert sheet.freeze_panes == "A2" and sheet.auto_filter.ref == sheet.dimensions
    summary = book["总体统计"]
    assert list(summary.values)[1] == (
        "sample", request.data_version, 492, 700, 40, 12, 22, 16, 13, 3, pytest.approx(0.5909), 9,
    )
    assert summary["K2"].number_format == "0.00%"
    schools = list(book["学校统计"].values)[1:]
    assert sum(s[2] for s in schools) == 22 and sum(s[3] for s in schools) == 13
    batches = list(book["批次统计"].values)[1:]
    assert [b[5] for b in batches] == [2, 8, 3, 0]
    assert batches[1][3] == batches[2][2] == 2
    plans = {p[0]: p for p in list(book["计划明细"].values)[1:]}
    assert plans[9][7] == plans[11][6] == 2
    assert plans[8][12:] == (546, 9, "孙雪梅", 546, 1, 1)
    assert plans[12][12:] == ("无",) * 6
    assert all(p[5] + p[6] - p[7] == p[9] + p[11] for p in plans.values())
    buckets = list(book["分数分布"].values)[1:]
    assert tuple(map(sum, zip(*(b[1:] for b in buckets)))) == (16, 13, 3)


def test_excel_writes_untrusted_labels_as_text(sample_run):
    from backend.app.run_queries import statistics
    from backend.statistics_export import statistics_workbook

    store, service, request = sample_run
    service.execute_full(request.run_id)
    with store.open_run(request.run_id) as (conn, internal_id):
        totals = statistics(conn, internal_id)
        plans = dao.stats_for_run(conn, internal_id)
    plan = next(p for p in plans if p["plan_id"] == 8)
    plan.update(last_student_name="=1+1", school_name="#REF!")
    body = statistics_workbook("=1+2", request.data_version, {"L": 492, "G1": 700, "delta": 40}, totals, plans)
    book = load_workbook(BytesIO(body))
    assert book["总体统计"]["A2"].data_type == "s"
    details = {p[0].value: p for p in list(book["计划明细"].rows)[1:]}
    assert details[8][1].data_type == details[8][14].data_type == "s"
    assert details[8][14].value == "=1+1"
