# -*- coding: utf-8 -*-
"""pytest 公共夹具（施旭锋测试套件）。"""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import dao, importer  # noqa: E402
from datagen.generate import generate, load_profile  # noqa: E402

SMALL_PROFILE = BACKEND_DIR / "datagen" / "profiles" / "small.json"
PARAMS = {"L": 492, "G1": 700, "delta": 40}


@pytest.fixture()
def conn():
    """内存库（已建表/触发器/索引/视图）。"""
    c = dao.connect(":memory:")
    dao.init_db(c)
    yield c
    c.close()


@pytest.fixture(scope="session")
def small_dir(tmp_path_factory):
    """生成一次小数据集（会话级共享）。"""
    d = tmp_path_factory.mktemp("small_data")
    generate(load_profile(SMALL_PROFILE), d)
    return d


@pytest.fixture()
def db_small(conn, small_dir):
    """已导入小数据集的内存库。"""
    importer.import_dir(conn, small_dir)
    return conn


@pytest.fixture()
def run(db_small):
    """在已导入小数据的库上开启一个运行。"""
    return dao.begin_run(db_small, 2026, PARAMS)


# ----------------------------------------------------------------------
# 测试辅助：模拟投档引擎选取"可录取组合"
# ----------------------------------------------------------------------

def eligible_admits(conn, run_id, batch: int) -> list[dict]:
    """列出当前可通过全部数据库校验的 (student, plan) 组合：
    未录取、有该批志愿、计划有余量、分数达全市控制线 L 与计划控制线、
    （第二批）初中名额匹配。"""
    rows = conn.execute(
        """
        SELECT ss.student_id, p.plan_id, p.batch, st2.total_score,
               st.remaining_quota, p.middle_school_id, st2.middle_school_id AS stu_mid
        FROM run_student_status ss
        JOIN student st2 ON st2.student_id = ss.student_id
        JOIN preference f ON f.year = (SELECT year FROM simulation_run WHERE run_id = :r)
                         AND f.student_id = ss.student_id AND f.batch = :b
        JOIN enrollment_plan p ON p.year = f.year AND p.school_id = f.target_school_id
                              AND p.batch = :b
        JOIN run_plan_state st ON st.run_id = :r AND st.plan_id = p.plan_id
        WHERE ss.run_id = :r AND ss.admitted = 0 AND st.remaining_quota > 0
          AND st2.total_score >= (SELECT CAST(json_extract(params_json, '$.L') AS INTEGER)
                                   FROM simulation_run WHERE run_id = :r)
          AND (p.plan_control_line IS NULL OR st2.total_score >= p.plan_control_line)
          AND (:b <> 2 OR p.middle_school_id = st2.middle_school_id)
        ORDER BY p.plan_id, st2.total_score DESC
        """, {"r": run_id, "b": batch}).fetchall()
    return [dict(r) for r in rows]


def plan_with_overflow(conn, run_id: int):
    """找一个"合格候选人数 > 有效名额"的计划，用于超额测试；
    找不到返回 None。"""
    for batch in (3, 2, 1):
        rows = conn.execute(
            """
            SELECT st.plan_id, p.batch, st.initial_quota + st.transferred_in AS effective,
                   COUNT(DISTINCT ss.student_id) AS cands
            FROM run_plan_state st
            JOIN enrollment_plan p ON p.plan_id = st.plan_id
            JOIN preference f ON f.year = (SELECT year FROM simulation_run WHERE run_id = :r)
                             AND f.batch = p.batch AND f.target_school_id = p.school_id
            JOIN run_student_status ss ON ss.run_id = :r AND ss.student_id = f.student_id
                                      AND ss.admitted = 0
            JOIN student st2 ON st2.student_id = f.student_id
            WHERE st.run_id = :r AND st.remaining_quota > 0
              AND st2.total_score >= (SELECT CAST(json_extract(params_json, '$.L') AS INTEGER)
                                       FROM simulation_run WHERE run_id = :r)
              AND (p.plan_control_line IS NULL OR st2.total_score >= p.plan_control_line)
              AND (p.batch <> 2 OR p.middle_school_id = st2.middle_school_id)
            GROUP BY st.plan_id
            HAVING cands > effective
            """, {"r": run_id}).fetchall()
        if rows:
            r = rows[0]
            return {"plan_id": r["plan_id"], "batch": r["batch"],
                    "effective": r["effective"], "cands": r["cands"]}
    return None
