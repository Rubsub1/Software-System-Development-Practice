import csv
import json

import pytest

from backend.app import dao
from backend.app.run_store import SQLiteRunStore
from backend.contracts import RuleParameters, RunRequest
from backend.runs import AdmissionService


def _write_csv(root, name, header, rows):
    with (root / (name + ".csv")).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header.split())
        writer.writerows(rows)


@pytest.mark.parametrize("fourth_batch_competitor", [False, True], ids=["batch-slip", "final-slip"])
def test_high_score_slip_before_and_after_only_changing_target_preferences(tmp_path_factory, fourth_batch_competitor):
    root = tmp_path_factory.mktemp("slip")
    data = root / "input"
    data.mkdir()
    (data / "manifest.json").write_text(json.dumps({
        "year": 2026, "params": {"L": 600, "G1": 720, "delta": 40},
    }), encoding="utf-8")
    _write_csv(data, "schools", "school_id school_name school_type accept_batch", [
        (1, "虚构初中", "middle", None), (11, "高中 A", "high", 3),
        (12, "高中 B", "high", 3), (13, "高中 F", "high", 4),
    ])
    _write_csv(data, "school_year_plans", "year school_id total_quota has_self_recruit", [
        (2026, school_id, 1, 0) for school_id in (11, 12, 13)
    ])
    _write_csv(data, "plans", "plan_id year school_id batch category initial_quota plan_control_line middle_school_id", [
        (1, 2026, 11, 2, "名额分配", 1, None, 1), (2, 2026, 11, 3, "统招", 0, None, None),
        (3, 2026, 12, 2, "名额分配", 1, None, 1), (4, 2026, 12, 3, "统招", 0, None, None),
        (5, 2026, 13, 4, "统招", 1, None, None),
    ])
    _write_csv(data, "qualifications", "year school_id student_id status rank_no", [])
    _write_csv(data, "students", "student_id year student_name middle_school_id total_score tie_no", [
        (student_id, 2026, f"虚构考生{student_id}", 1, score, 1)
        for student_id, score in ((1, 690), (2, 710), (3, 730), (4, 660))
    ])
    header = "pref_id year student_id batch pref_no target_school_id"
    unchanged = [(1, 2026, 1, 3, 1, 11), (4, 2026, 2, 4, 1, 13), (5, 2026, 4, 2, 1, 12)]
    if fourth_batch_competitor:
        unchanged.append((6, 2026, 3, 4, 1, 13))
    store = SQLiteRunStore(root / "db")
    rules = RuleParameters(600, 720)
    service = AdmissionService(store)

    _write_csv(data, "preferences", header, unchanged + [(2, 2026, 2, 3, 1, 12), (3, 2026, 2, 3, 2, 11)])
    initial = store.publish_snapshot(data)
    store.create_run(RunRequest("baseline", initial, rules))
    assert [b.admitted_count for b in service.execute_full("baseline")] == [0, 1, 1, 1]
    with store.open_run("baseline") as (conn, run_id):
        before = dao.student_trace(conn, run_id, 2)
        assert [(log["batch"], log["pref_no"], log["plan_id"], log["reason"]) for log in before["logs"]] == [
            (3, 1, 4, "plan_full"), (3, 2, 2, "plan_full"),
            (4, 1, 5, "plan_full" if fourth_batch_competitor else "admitted"),
        ]
        if fourth_batch_competitor:
            assert before["admission"] is None
        else:
            assert before["admission"]["batch"] == 4

    _write_csv(data, "preferences", header, unchanged + [(2, 2026, 2, 3, 1, 11), (3, 2026, 2, 3, 2, 12)])
    adjusted = store.publish_snapshot(data)
    assert adjusted != initial
    store.create_run(RunRequest("adjusted", adjusted, rules))
    changed_batches = service.execute_full("adjusted")
    assert [b.admitted_count for b in changed_batches] == [0, 1, 1, int(fourth_batch_competitor)]
    with store.open_run("adjusted") as (conn, run_id):
        after = dao.student_trace(conn, run_id, 2)
        assert (after["admission"]["batch"], after["admission"]["plan_id"], after["admission"]["pref_no"]) == (3, 2, 1)
        assert len(after["logs"]) == 1
        assert dao.student_status(conn, run_id, 1)["admission"] is None
        assert dao.conservation_report(conn, run_id)["ok"]
