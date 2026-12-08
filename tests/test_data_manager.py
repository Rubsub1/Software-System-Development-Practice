# -*- coding: utf-8 -*-
"""基础数据单条管理测试（FR-01：录入、修改、删除与校验）。"""
import pytest

from app import data_manager as dm
from app import validators

ValidationError = validators.ValidationError


def test_student_insert_update_delete(db_small):
    sid = dm.insert_row(db_small, "student", {
        "year": 2026, "student_name": "测试考生", "middle_school_id": 1,
        "total_score": 600, "tie_no": 990,
    })
    assert sid > 0
    assert dm.update_row(db_small, "student", {"student_id": sid},
                         {"total_score": 700}) == 1
    assert db_small.execute("SELECT total_score FROM student WHERE student_id=?",
                            (sid,)).fetchone()[0] == 700
    # 非法修改整体回滚，原值不变
    with pytest.raises(ValidationError, match="总分"):
        dm.update_row(db_small, "student", {"student_id": sid}, {"total_score": 811})
    assert db_small.execute("SELECT total_score FROM student WHERE student_id=?",
                            (sid,)).fetchone()[0] == 700
    assert dm.delete_row(db_small, "student", {"student_id": sid}) == 1
    assert db_small.execute("SELECT COUNT(*) FROM student WHERE student_id=?",
                            (sid,)).fetchone()[0] == 0


def test_delete_referenced_school_rejected(db_small):
    with pytest.raises(ValidationError, match="引用"):
        dm.delete_row(db_small, "school", {"school_id": 1})


def test_preference_insert_and_delete_compacts(db_small):
    sid = dm.insert_row(db_small, "student", {
        "year": 2026, "student_name": "志愿考生", "middle_school_id": 1,
        "total_score": 650, "tie_no": 991,
    })
    p1 = dm.insert_row(db_small, "preference", {
        "year": 2026, "student_id": sid, "batch": 3, "pref_no": 1, "target_school_id": 3})
    p2 = dm.insert_row(db_small, "preference", {
        "year": 2026, "student_id": sid, "batch": 3, "pref_no": 2, "target_school_id": 4})
    dm.insert_row(db_small, "preference", {
        "year": 2026, "student_id": sid, "batch": 3, "pref_no": 3, "target_school_id": 5})
    # 删除中间志愿后自动压缩序号：1,2,3 -> 1,2
    assert dm.delete_row(db_small, "preference", {"pref_id": p2}) == 1
    rows = db_small.execute(
        "SELECT pref_no, target_school_id FROM preference "
        "WHERE year=2026 AND student_id=? AND batch=3 ORDER BY pref_no", (sid,)).fetchall()
    assert [(r["pref_no"], r["target_school_id"]) for r in rows] == [(1, 3), (2, 5)]
    validators.validate_preference_set(db_small, 2026, sid)


def test_plan_control_line_requires_and_obeys_L(db_small):
    hsid = dm.insert_row(db_small, "school", {
        "school_name": "测试高中甲", "school_type": "high", "accept_batch": 3})
    plan = {"year": 2026, "school_id": hsid, "batch": 3, "category": "统招",
            "initial_quota": 2, "plan_control_line": 520, "middle_school_id": None}
    # 设置控制线必须同时给出 L
    with pytest.raises(ValidationError, match="L"):
        dm.insert_row(db_small, "enrollment_plan", plan)
    # 控制线低于 L 拒绝
    with pytest.raises(ValidationError, match="不得低于"):
        dm.insert_row(db_small, "enrollment_plan", plan, L=600)
    # 合法录入
    pid = dm.insert_row(db_small, "enrollment_plan", plan, L=492)
    assert pid > 0
