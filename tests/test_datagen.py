# -*- coding: utf-8 -*-
"""数据生成器测试（FR-03 可复现性、约束唯一性与引用关系）。"""
import json
from pathlib import Path

from datagen.generate import generate, load_profile

from app import dao, importer

SMALL_PROFILE = (Path(__file__).resolve().parent.parent
                 / "backend" / "datagen" / "profiles" / "small.json")


def _write_mini_large_profile(tmp_path, base_profile_path):
    """构造小规模的 large 路径 profile（走与 15 万相同的代码分支）。"""
    p = load_profile(base_profile_path)
    p.update({
        "profile_name": "mini_large",
        "num_middle_schools": 20,
        "num_batch3_high": 8,
        "num_batch4_high": 3,
        "num_self_recruit_high": 3,
        "num_students": 600,
        "school_totals": None,
    })
    p.pop("middle_sizes", None)      # 小数据专用字段，large 路径按均分生成
    p["high_total"] = {"batch3_mu": 60, "batch3_sigma": 10, "batch3_min": 40, "batch3_max": 80,
                       "batch4_mu": 30, "batch4_sigma": 8, "batch4_min": 20, "batch4_max": 45}
    path = tmp_path / "mini_large.json"
    path.write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def test_small_generation_deterministic(tmp_path):
    """同一 profile + seed 生成两次：所有 CSV 的 SHA256 逐一致（NFR-01）。"""
    profile = load_profile(SMALL_PROFILE)
    d1, d2 = tmp_path / "a", tmp_path / "b"
    m1 = generate(profile, d1, check=False)
    m2 = generate(profile, d2, check=False)
    assert m1["sha256"] == m2["sha256"]
    for fname, sha in m1["sha256"].items():
        assert (d1 / fname).read_bytes().hex()[:8]  # 文件非空
    assert m1["seed"] == profile["seed"]


def test_small_dataset_passes_all_validation(tmp_path):
    """小数据集通过导入全部校验 + 空运行守恒核对。"""
    profile = load_profile(SMALL_PROFILE)
    d = tmp_path / "small"
    generate(profile, d, check=False)
    conn = dao.connect(":memory:")
    dao.init_db(conn)
    result = importer.import_dir(conn, d)
    assert result["counts"]["student"] == 16
    assert result["counts"]["preference"] > 0
    run_id = dao.begin_run(conn, 2026, {"L": 492, "G1": 700, "delta": 40})
    assert dao.conservation_report(conn, run_id)["ok"]
    conn.close()


def test_mini_large_pipeline(tmp_path):
    """large 生成路径（含名额分配拆分、资格池、分数段志愿）全链路可用。"""
    profile_path = _write_mini_large_profile(tmp_path, SMALL_PROFILE)
    d = tmp_path / "mini"
    manifest = generate(load_profile(profile_path), d, check=False)
    assert manifest["row_counts"]["students"] == 600
    conn = dao.connect(":memory:")
    dao.init_db(conn)
    importer.import_dir(conn, d)
    # 切分一致性由导入校验保证（validate_plan_split）；再验证名额分配表非空
    b2 = conn.execute("SELECT COUNT(*) FROM enrollment_plan WHERE batch=2").fetchone()[0]
    assert b2 > 0
    run_id = dao.begin_run(conn, 2026, {"L": 492, "G1": 700, "delta": 40})
    assert dao.conservation_report(conn, run_id)["ok"]
    conn.close()


def test_different_seed_changes_data(tmp_path):
    """不同 seed 产生不同数据（防止"可复现"退化为"恒定"）。"""
    p1 = load_profile(SMALL_PROFILE)
    p2 = dict(p1, seed=p1["seed"] + 1)
    m1 = generate(p1, tmp_path / "s1", check=False)
    m2 = generate(p2, tmp_path / "s2", check=False)
    assert m1["sha256"]["students.csv"] != m2["sha256"]["students.csv"]


def test_csv_uses_utf8_bom(tmp_path):
    """所有 CSV 写入 UTF-8 BOM，Excel 双击打开中文姓名不乱码。"""
    d = tmp_path / "bom"
    generate(load_profile(SMALL_PROFILE), d, check=False)
    for name in ("schools.csv", "school_year_plans.csv", "plans.csv",
                 "students.csv", "qualifications.csv", "preferences.csv"):
        assert (d / name).read_bytes().startswith(b"\xef\xbb\xbf"), name


def test_manifest_records_rule_params(tmp_path):
    """manifest 必须记录小数据使用的规则参数 L/G1/delta。"""
    m = generate(load_profile(SMALL_PROFILE), tmp_path / "params", check=False)
    assert m["params"] == {"L": 492, "G1": 700, "delta": 40}
