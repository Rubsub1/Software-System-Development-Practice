# -*- coding: utf-8 -*-
"""数据校验模块测试（FR-01/FR-02：非法或重复数据应提示或拒绝）。"""
import shutil

import pytest

from app import dao, importer, validators


def test_student_bad_middle_school(conn):
    row = {"student_id": 900, "year": 2026, "student_name": "测试", "middle_school_id": 999,
           "total_score": 600, "tie_no": 1}
    with pytest.raises(validators.ValidationError, match="不存在"):
        validators.validate_student(conn, row)


def test_student_bad_score(db_small):
    for bad in (811, -1):
        row = {"student_id": 900, "year": 2026, "student_name": "测试", "middle_school_id": 1,
               "total_score": bad, "tie_no": 1}
        with pytest.raises(validators.ValidationError, match="总分"):
            validators.validate_student(db_small, row)


def test_plan_batch4_school_rejected(db_small):
    row = {"plan_id": 900, "year": 2026, "school_id": 6, "batch": 2, "category": "名额分配",
           "initial_quota": 2, "plan_control_line": 520, "middle_school_id": 1}
    with pytest.raises(validators.ValidationError, match="第四批统招高中"):
        validators.validate_plan(db_small, row, L=492)


def test_plan_batch4_on_batch3_school_rejected(db_small):
    """第三批统招高中只能设第一、二、三批计划，不能设第四批（任务书：二选一）。"""
    row = {"plan_id": 900, "year": 2026, "school_id": 3, "batch": 4, "category": "统招",
           "initial_quota": 2, "plan_control_line": None, "middle_school_id": None}
    with pytest.raises(validators.ValidationError, match="不得设置第四批"):
        validators.validate_plan(db_small, row, L=492)


def test_plan_control_line_below_L(db_small):
    row = {"plan_id": 900, "year": 2026, "school_id": 3, "batch": 1, "category": "自主招生",
           "initial_quota": 1, "plan_control_line": 400, "middle_school_id": None}
    with pytest.raises(validators.ValidationError, match="不得低于全市最低控制线"):
        validators.validate_plan(db_small, row, L=492)


def test_plan_category_mismatch(db_small):
    row = {"plan_id": 900, "year": 2026, "school_id": 3, "batch": 2, "category": "统招",
           "initial_quota": 2, "plan_control_line": 520, "middle_school_id": 1}
    with pytest.raises(validators.ValidationError, match="名额分配"):
        validators.validate_plan(db_small, row, L=492)


def test_plan_batch2_without_middle(db_small):
    row = {"plan_id": 900, "year": 2026, "school_id": 3, "batch": 2, "category": "名额分配",
           "initial_quota": 2, "plan_control_line": 520, "middle_school_id": None}
    with pytest.raises(validators.ValidationError, match="关联初中"):
        validators.validate_plan(db_small, row, L=492)


def test_preference_limit(conn):
    with pytest.raises(validators.ValidationError, match="志愿序号"):
        validators.validate_preference(conn, {"pref_id": 1, "year": 2026, "student_id": 1,
                                              "batch": 2, "pref_no": 4,
                                              "target_school_id": 3})
    with pytest.raises(validators.ValidationError, match="志愿序号"):
        validators.validate_preference(conn, {"pref_id": 1, "year": 2026, "student_id": 1,
                                              "batch": 1, "pref_no": 2,
                                              "target_school_id": 3})


def test_preference_target_middle_rejected(db_small):
    with pytest.raises(validators.ValidationError, match="目标必须是高中"):
        validators.validate_preference(db_small, {"pref_id": 1, "year": 2026, "student_id": 1,
                                                  "batch": 3, "pref_no": 1, "target_school_id": 1})


def test_preference_target_batch4_in_batch3_rejected(db_small):
    with pytest.raises(validators.ValidationError, match="第三批统招高中"):
        validators.validate_preference(db_small, {"pref_id": 1, "year": 2026, "student_id": 1,
                                                  "batch": 3, "pref_no": 1, "target_school_id": 6})


def test_preference_set_gap_rejected(db_small):
    """志愿序号必须从 1 连续：新建无志愿考生，插入 1、3（跳过 2）应被拒绝。"""
    db_small.execute("INSERT INTO student(student_id, year, student_name, middle_school_id, "
                     "total_score, tie_no) VALUES(900, 2026, '无志愿考生', 1, 600, 99)")
    sid = 900
    with dao.transaction(db_small):
        db_small.execute("INSERT INTO preference(year, student_id, batch, pref_no, target_school_id) "
                         "VALUES(2026, ?, 3, 1, 3)", (sid,))
        db_small.execute("INSERT INTO preference(year, student_id, batch, pref_no, target_school_id) "
                         "VALUES(2026, ?, 3, 3, 4)", (sid,))
    with pytest.raises(validators.ValidationError, match="从 1 连续"):
        validators.validate_preference_set(db_small, 2026, sid)


def test_plan_split_mismatch_rejected(db_small):
    """破坏切分一致性后，validate_plan_split 应发现问题。"""
    with dao.transaction(db_small):
        # 把高中 3 的第三批计划多加 1 人 → 与总计划切分约定不符
        db_small.execute("UPDATE enrollment_plan SET initial_quota = initial_quota + 1 "
                         "WHERE year=2026 AND school_id=3 AND batch=3")
    with pytest.raises(validators.ValidationError, match="第三批计划"):
        validators.validate_plan_split(db_small, year=2026, L=492)


def test_import_rejects_bad_data(db_small, small_dir, tmp_path):
    """重复同分序号的数据导入应整体拒绝，且不留下部分数据。"""
    bad = tmp_path / "bad_data"
    shutil.copytree(small_dir, bad)
    # 构造重复：复制一行考生（新 id、同总分同同分序号）
    students = (bad / "students.csv").read_text(encoding="utf-8").splitlines()
    dup = students[1].split(",")
    students.append(f"900,{dup[1]},{dup[2]},{dup[3]},{dup[4]},{dup[5]}")
    (bad / "students.csv").write_text("\n".join(students) + "\n", encoding="utf-8")

    fresh = dao.connect(":memory:")
    dao.init_db(fresh)
    # 重复同分序号触发唯一约束 → 写入被拒 → 整体回滚（无部分数据）
    with pytest.raises(validators.ValidationError, match="约束拒绝"):
        importer.import_dir(fresh, bad)
    # 整体回滚：无任何数据残留
    assert fresh.execute("SELECT COUNT(*) FROM student").fetchone()[0] == 0
    assert fresh.execute("SELECT COUNT(*) FROM school").fetchone()[0] == 0
    fresh.close()


def test_import_rejects_missing_manifest(db_small, small_dir, tmp_path):
    import json
    no_manifest = tmp_path / "no_manifest"
    shutil.copytree(small_dir, no_manifest)
    (no_manifest / "manifest.json").unlink()
    with pytest.raises(validators.ValidationError, match="params.L"):
        importer.import_dir(db_small, no_manifest, replace=True)


def test_import_replace_roundtrip(db_small, small_dir):
    """replace=True 重新导入同一目录：计数一致、数据版本指纹相同（可复现）。"""
    result = importer.import_dir(db_small, small_dir, replace=True)
    assert result["counts"]["student"] == 16
    fp = db_small.execute("SELECT fingerprint FROM data_version_registry").fetchall()
    assert len({r["fingerprint"] for r in fp}) == 1


def test_import_rejects_wrong_header(db_small, small_dir, tmp_path):
    """表头列名/顺序不符应直接拒绝，避免列错位静默入库。"""
    bad = tmp_path / "bad_header"
    shutil.copytree(small_dir, bad)
    lines = (bad / "preferences.csv").read_text(encoding="utf-8").splitlines()
    lines[0] = "pref_id,year,student_id,batch,pref_no,school_id"
    (bad / "preferences.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(validators.ValidationError, match="表头不符"):
        importer.import_dir(db_small, bad, replace=True)


def test_import_rejects_year_mismatch(db_small, small_dir, tmp_path):
    """数据年度与 manifest 不一致应整体拒绝。"""
    bad = tmp_path / "bad_year"
    shutil.copytree(small_dir, bad)
    lines = (bad / "students.csv").read_text(encoding="utf-8").splitlines()
    cols = lines[1].split(",")
    cols[1] = "2025"
    lines[1] = ",".join(cols)
    (bad / "students.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(validators.ValidationError, match="年度"):
        importer.import_dir(db_small, bad, replace=True)


def test_import_replace_clears_runs(db_small, small_dir):
    """已有运行记录时 replace 应先清空运行数据，否则会被外键阻断（回归测试）。"""
    dao.begin_run(db_small, 2026, {"L": 492, "G1": 700, "delta": 40})
    result = importer.import_dir(db_small, small_dir, replace=True)
    assert result["counts"]["student"] == 16
    assert db_small.execute("SELECT COUNT(*) FROM simulation_run").fetchone()[0] == 0


def test_db_invariants_catch_type_and_year_mismatch(db_small):
    """库级体检应发现"考生挂到高中"和"志愿年度与考生年度不一致"这类漂移。"""
    db_small.execute("UPDATE student SET middle_school_id=3 WHERE student_id=1")  # 3 是高中
    pref = db_small.execute("SELECT pref_id FROM preference LIMIT 1").fetchone()
    db_small.execute("UPDATE preference SET year=2025 WHERE pref_id=?", (pref["pref_id"],))
    problems = validators.check_db_invariants(db_small)
    assert any("不是初中" in p for p in problems)
    assert any("年度与考生年度不一致" in p for p in problems)


def test_export_table_whitelist(db_small, tmp_path):
    """导出表名必须来自白名单，避免任意表名拼接；导出文件带 UTF-8 BOM。"""
    out = tmp_path / "student.csv"
    importer.export_table_csv(db_small, "student", out)
    assert out.exists() and out.stat().st_size > 0
    assert out.read_bytes().startswith(b"\xef\xbb\xbf")
    with pytest.raises(validators.ValidationError, match="不允许导出"):
        importer.export_table_csv(db_small, "student; DROP TABLE student", tmp_path / "x.csv")
