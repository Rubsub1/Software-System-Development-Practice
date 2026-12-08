# -*- coding: utf-8 -*-
"""数据库约束层测试：schema/触发器最终防线（T-08 异常输入、必测场景表）。

这些测试直接向数据库写入违规数据（绕过应用校验），验证约束层会拒绝。
"""
import sqlite3

import pytest

from app import dao
from tests.conftest import eligible_admits, plan_with_overflow

pytestmark = pytest.mark.usefixtures("db_small")


# ----------------------------------------------------------------------
# 录取结果表防线
# ----------------------------------------------------------------------

def test_admit_twice_rejected(conn, run):
    """每名考生每次运行至多录取一次（主键 + trg_admit_validate）。"""
    cand = eligible_admits(conn, run, batch=3)[0]
    dao.admit_student(conn, run, cand["student_id"], cand["plan_id"], 3, admit_order=1)
    with pytest.raises(dao.DAOError, match="已录取"):
        dao.admit_student(conn, run, cand["student_id"], cand["plan_id"], 3, admit_order=2)


def test_over_quota_rejected(conn, run):
    """每条计划录取人数不超过有效名额（trg_admit_validate + CHECK）。"""
    info = plan_with_overflow(conn, run)
    assert info is not None, "小数据集中应存在候选人数超过名额的计划"
    cands = eligible_admits(conn, run, batch=info["batch"])
    cands = [c for c in cands if c["plan_id"] == info["plan_id"]]
    # 录满
    for i, c in enumerate(cands[:info["effective"]], start=1):
        dao.admit_student(conn, run, c["student_id"], c["plan_id"], c["batch"], admit_order=i)
    # 名额已满后再录取 → 拒绝
    nxt = cands[info["effective"]]
    with pytest.raises(dao.DAOError, match="超额"):
        dao.admit_student(conn, run, nxt["student_id"], nxt["plan_id"],
                          nxt["batch"], admit_order=info["effective"] + 1)


def test_admit_without_preference_rejected(conn, run):
    """录取必须对应有效志愿（trg_admit_validate）。
    找一个未录取、且未填报某统招计划所属高中的考生，直接录取 → 拒绝。"""
    row = conn.execute(
        """SELECT ss.student_id, p.plan_id, p.batch
             FROM run_student_status ss
             JOIN enrollment_plan p ON p.year=(SELECT year FROM simulation_run WHERE run_id=?)
                                   AND p.batch IN (3, 4)
            WHERE ss.run_id=? AND ss.admitted=0
              AND p.school_id NOT IN (
                  SELECT target_school_id FROM preference
                   WHERE year=p.year AND student_id=ss.student_id AND batch=p.batch)
            LIMIT 1""", (run, run)).fetchone()
    assert row is not None, "小数据集中应存在未填报某统招高中的未录取考生"
    with pytest.raises(dao.DAOError, match="无对应有效志愿"):
        dao.admit_student(conn, run, row["student_id"], row["plan_id"], row["batch"], admit_order=1)


def test_admit_without_qualification_rejected(conn, run):
    """第一批自主招生必须有有效资格（trg_admit_validate，T-04）。"""
    # 选一个"没有任何第一批志愿"且对高中3无有效资格的考生，构造志愿后录取 → 应报资格错误
    rows = conn.execute(
        """SELECT ss.student_id FROM run_student_status ss
            WHERE ss.run_id=? AND ss.admitted=0
              AND ss.student_id NOT IN (SELECT student_id FROM preference
                                         WHERE year=2026 AND batch=1)
              AND ss.student_id NOT IN (SELECT student_id FROM self_recruit_qual
                                         WHERE year=2026 AND school_id=3 AND status='有效')
            ORDER BY ss.student_id""", (run,)).fetchall()
    assert rows, "小数据集中应存在未填第一批志愿且无高中3资格的考生"
    plan1 = conn.execute(
        "SELECT plan_id, school_id FROM enrollment_plan WHERE batch=1 AND school_id=3").fetchone()
    conn.execute("INSERT INTO preference(year, student_id, batch, pref_no, target_school_id) "
                 "VALUES(2026, ?, 1, 1, ?)", (rows[0]["student_id"], plan1["school_id"]))
    with pytest.raises(dao.DAOError, match="资格"):
        dao.admit_student(conn, run, rows[0]["student_id"], plan1["plan_id"], 1, admit_order=1)


def test_admit_below_plan_line_rejected(conn, run):
    """低于计划控制线不得录取（trg_admit_validate，T-03 边界）。"""
    row = conn.execute(
        """SELECT f.student_id, p.plan_id, p.batch, p.plan_control_line
             FROM enrollment_plan p
             JOIN preference f ON f.year=p.year AND f.batch=p.batch
                              AND f.target_school_id=p.school_id
             JOIN run_student_status ss ON ss.run_id=? AND ss.student_id=f.student_id
                                       AND ss.admitted=0
            WHERE p.plan_control_line IS NOT NULL
              AND (SELECT total_score FROM student WHERE student_id=f.student_id)
                  < p.plan_control_line
            LIMIT 1""", (run,)).fetchone()
    assert row is not None, "小数据集中应存在低于某计划控制线的志愿考生"
    with pytest.raises(dao.DAOError, match="低于该计划控制线"):
        dao.admit_student(conn, run, row["student_id"], row["plan_id"], row["batch"], admit_order=1)


def test_admit_below_city_line_rejected(conn, run):
    """低于全市最低控制线 L 不得投档（trg_admit_validate，任务书：低于 L 不参与录取）。
    仅对无计划控制线的第三/四批统招计划构造场景，确保 C7 是首先失败的防线。"""
    row = conn.execute(
        """SELECT f.student_id, p.plan_id, p.batch
             FROM enrollment_plan p
             JOIN preference f ON f.year=p.year AND f.batch=p.batch
                              AND f.target_school_id=p.school_id
            WHERE p.batch IN (3, 4)
              AND (SELECT total_score FROM student WHERE student_id=f.student_id) < 492
            LIMIT 1""").fetchone()
    assert row is not None, "小数据集中应存在低于控制线且填了统招志愿的考生"
    with pytest.raises(dao.DAOError, match="低于全市"):
        dao.admit_student(conn, run, row["student_id"], row["plan_id"], row["batch"], admit_order=1)


def test_batch2_quota_isolation_rejected(conn, run):
    """第二批名额隔离：考生只能使用所属初中获得的名额（trg_admit_validate，T-05）。"""
    row = conn.execute(
        """SELECT f.student_id, p.plan_id, st2.middle_school_id AS stu_mid,
                  p.middle_school_id AS plan_mid
             FROM enrollment_plan p
             JOIN preference f ON f.year=p.year AND f.batch=2
                              AND f.target_school_id=p.school_id
             JOIN student st2 ON st2.student_id=f.student_id
            WHERE p.middle_school_id <> st2.middle_school_id
            LIMIT 1""").fetchone()
    assert row is not None, "小数据集中应存在跨初中填报名额分配志愿的考生"
    with pytest.raises(dao.DAOError, match="名额"):
        dao.admit_student(conn, run, row["student_id"], row["plan_id"], 2, admit_order=1)


def test_admit_after_run_closed_rejected(conn, run):
    """运行结束后禁止写入录取（trg_admit_validate，防止重跑叠加旧结果）。"""
    cand = eligible_admits(conn, run, batch=3)[0]
    dao.finish_run(conn, run)
    with pytest.raises(dao.DAOError, match="运行已结束"):
        dao.admit_student(conn, run, cand["student_id"], cand["plan_id"], 3, admit_order=1)


def test_admit_batch_mismatch_rejected(conn, run):
    """录取批次必须与计划批次一致（trg_admit_validate）。"""
    cand = eligible_admits(conn, run, batch=3)[0]
    with pytest.raises(dao.DAOError, match="批次"):
        dao.admit_student(conn, run, cand["student_id"], cand["plan_id"], 4, admit_order=1)


# ----------------------------------------------------------------------
# 志愿 / 考生 / 资格 / 计划约束
# ----------------------------------------------------------------------

@pytest.mark.parametrize("batch,pref_no,fragment", [
    (1, 2, "上限"),   # 第一批志愿上限 1
    (2, 4, "上限"),   # 第二批志愿上限 3
    (3, 7, "上限"),   # 第三批志愿上限 6
])
def test_preference_limit_rejected(conn, batch, pref_no, fragment):
    with pytest.raises(sqlite3.IntegrityError, match=fragment):
        conn.execute("INSERT INTO preference(year, student_id, batch, pref_no, target_school_id) "
                     "VALUES(2026, 1, ?, ?, 3)", (batch, pref_no))


def test_duplicate_tie_no_rejected(conn):
    """同一总分内同分序号唯一（唯一约束）。"""
    score = conn.execute("SELECT total_score FROM student WHERE student_id=1").fetchone()[0]
    # 先插入一个合法的新 (总分, 同分序号) 组合，再插入与之重复的 → 唯一约束拒绝
    conn.execute("INSERT INTO student(student_id, year, student_name, middle_school_id, "
                 "total_score, tie_no) VALUES(999, 2026, '重复考生', 1, ?, 2)", (score,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO student(student_id, year, student_name, middle_school_id, "
                     "total_score, tie_no) VALUES(998, 2026, '重复考生2', 1, ?, 2)", (score,))


def test_duplicate_qual_rank_rejected(conn):
    """自主招生考核排名校内唯一（唯一约束）。"""
    conn.execute("INSERT INTO self_recruit_qual(year, school_id, student_id, status, rank_no) "
                 "VALUES(2026, 3, 1, '有效', 9)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO self_recruit_qual(year, school_id, student_id, status, rank_no) "
                     "VALUES(2026, 3, 2, '有效', 9)")


def test_batch4_school_cannot_have_batch1_plan(conn):
    """第四批统招高中不得设置第一、二、三批计划（触发器 B）。"""
    with pytest.raises(sqlite3.IntegrityError, match="第四批统招高中"):
        conn.execute("INSERT INTO enrollment_plan(year, school_id, batch, category, initial_quota) "
                     "VALUES(2026, 6, 1, '自主招生', 1)")


def test_batch3_school_cannot_have_batch4_plan(conn):
    """第三批统招高中不得设置第四批计划（触发器 B）。"""
    with pytest.raises(sqlite3.IntegrityError, match="第三批统招高中"):
        conn.execute("INSERT INTO enrollment_plan(year, school_id, batch, category, initial_quota) "
                     "VALUES(2026, 3, 4, '统招', 1)")


def test_preference_limit_update_rejected(conn):
    """修改志愿序号同样受批次上限约束（触发器 F）。"""
    row = conn.execute("SELECT pref_id FROM preference WHERE batch IN (3, 4) LIMIT 1").fetchone()
    assert row is not None
    with pytest.raises(sqlite3.IntegrityError, match="上限"):
        conn.execute("UPDATE preference SET pref_no=7 WHERE pref_id=?", (row["pref_id"],))


def test_batch4_school_plan_update_rejected(conn):
    """把第三批计划改到第四批高中同样被拒绝（触发器 F）。"""
    row = conn.execute("SELECT plan_id FROM enrollment_plan WHERE batch=3 LIMIT 1").fetchone()
    assert row is not None
    with pytest.raises(sqlite3.IntegrityError, match="第四批统招高中"):
        conn.execute("UPDATE enrollment_plan SET school_id=6 WHERE plan_id=?", (row["plan_id"],))


def test_transfer_in_only_increase(conn, run):
    """结转转入数只增不减（触发器 E，防回退/重复结转）。"""
    plan3 = conn.execute("SELECT plan_id FROM enrollment_plan WHERE batch=3 LIMIT 1").fetchone()
    with pytest.raises(sqlite3.IntegrityError, match="只增不减"):
        conn.execute("UPDATE run_plan_state SET transferred_in = transferred_in - 1 "
                     "WHERE run_id=? AND plan_id=?", (run, plan3["plan_id"]))


def test_negative_balance_rejected(conn, run):
    """计划余额不能为负（run_plan_state CHECK）。"""
    plan3 = conn.execute("SELECT plan_id FROM enrollment_plan WHERE batch=3 LIMIT 1").fetchone()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE run_plan_state SET admitted_count = 999 "
                     "WHERE run_id=? AND plan_id=?", (run, plan3["plan_id"]))


def test_run_param_validation(db_small):
    """规则参数校验：G1 ≥ L、delta > 0（FR-04）。"""
    with pytest.raises(dao.DAOError, match="G1"):
        dao.begin_run(db_small, 2026, {"L": 492, "G1": 400, "delta": 40})
    with pytest.raises(dao.DAOError, match="delta"):
        dao.begin_run(db_small, 2026, {"L": 492, "G1": 700, "delta": 0})
