"""输入边界回归。每个场景使用独立的生成目录或内存库。"""

import csv
import hashlib
import json
from pathlib import Path

import pytest

from app import dao, data_manager, importer, validators
from backend.app.run_store import SQLiteRunStore
from backend.contracts import RuleParameters, RunRequest
from backend.runs import AdmissionService
from datagen.generate import generate, load_profile

PROFILE = Path(__file__).resolve().parents[1] / "backend/datagen/profiles/small.json"


def test_empty_third_batch_can_receive_leftovers(tmp_path_factory):
    work = tmp_path_factory.mktemp("b3")
    profile = load_profile(PROFILE)
    profile["school_totals"] = [7, 6, 1, 3]
    generate(profile, work / "src")
    store = SQLiteRunStore(work / "db")
    version = store.publish_snapshot(work / "src")
    store.create_run(RunRequest("carry", version, RuleParameters(492, 700)))
    service = AdmissionService(store)
    batches = service.execute_full("carry")
    assert len(batches) == 4
    assert service.execute_full("carry") == batches
    with store.open_run("carry") as (conn, run_id):
        row = conn.execute(
            "SELECT initial_quota, transferred_in FROM run_plan_state "
            "WHERE run_id=? AND school_id=5 AND batch=3", (run_id,),
        ).fetchone()
        assert tuple(row) == (0, 1)
        assert dao.conservation_report(conn, run_id)["ok"]


def test_no_qualification_for_zero_self_recruit_quota(tmp_path):
    profile = load_profile(PROFILE)
    profile["school_totals"] = [4, 6, 6, 3]
    generate(profile, tmp_path)
    with (tmp_path / "qualifications.csv").open(encoding="utf-8-sig", newline="") as f:
        assert all(row["school_id"] != "3" for row in csv.DictReader(f))


def test_plan_needs_annual_total(tmp_path, conn):
    generate(load_profile(PROFILE), tmp_path)
    path = tmp_path / "school_year_plans.csv"
    rows = path.read_bytes().splitlines(keepends=True)
    removed = b"2026,5,6,0\n"
    rows.remove(removed)
    path.write_bytes(b"".join(rows))
    # 同步文件清单，避免用摘要错误替代年度计划关联校验。
    manifest = tmp_path / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["sha256"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    data["row_counts"]["school_year_plans"] -= 1
    data["row_counts"]["total_quota_supply"] -= 6
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(validators.ValidationError):
        importer.import_dir(conn, tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM school").fetchone()[0] == 0


@pytest.mark.parametrize("field", ["row_counts", "sha256"])
def test_reject_stale_file_manifest(tmp_path, conn, field):
    generate(load_profile(PROFILE), tmp_path)
    path = tmp_path / "preferences.csv"
    manifest = tmp_path / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    rows = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(rows[:-1]))
    # 每次只让一个声明过期，确认两个校验都能独立发现问题。
    if field == "row_counts":
        data["sha256"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    else:
        data["row_counts"]["preferences"] -= 1
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(validators.ValidationError, match="preferences"):
        importer.import_dir(conn, tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM student").fetchone()[0] == 0


def test_changed_qualification_invalidates_draft_version(db_small):
    old = dao.register_data_version(db_small, 2026)
    key = {"year": 2026, "school_id": 3, "student_id": 5}
    data_manager.update_row(db_small, "self_recruit_qual", key, {"status": "无效"})
    with pytest.raises(dao.DAOError):
        dao.begin_run(db_small, 2026, {"L": 492, "G1": 700, "delta": 40}, data_version=old)
    assert dao.register_data_version(db_small, 2026) != old


def test_school_batch_change_must_preserve_existing_plans(db_small):
    with pytest.raises(validators.ValidationError):
        data_manager.update_row(db_small, "school", {"school_id": 3}, {"accept_batch": 4})
    assert db_small.execute("SELECT accept_batch FROM school WHERE school_id=3").fetchone()[0] == 3


def test_student_id_must_be_queryable(db_small):
    student = dict(student_id=0, year=2026, student_name="测试", middle_school_id=1,
                   total_score=600, tie_no=1)
    with pytest.raises(validators.ValidationError):
        data_manager.insert_row(db_small, "student", student)
    assert db_small.execute("SELECT 1 FROM student WHERE student_id=0").fetchone() is None
