# -*- coding: utf-8 -*-
"""数据一致性与异常测试（施旭锋验收项：录取唯一、不超额、名额守恒、
结转一次、中断回滚、重复运行、冗余列同步、统计口径一致）。

投档引擎（林伟翔负责）最终通过 dao.admit_student / dao.carry_over_from_batch
操作数据库，本测试以相同方式驱动数据层，验证不变量。
"""
import json

import pytest

from app import dao
from tests.conftest import eligible_admits, plan_with_overflow

pytestmark = pytest.mark.usefixtures("db_small")


def _admit_all_eligible(conn, run_id, batch: int, limit: int | None = None) -> int:
    """按分数降序录取该批全部（或前 limit 个）合格考生，返回录取数。"""
    admitted = 0
    while True:
        cands = [c for c in eligible_admits(conn, run_id, batch)
                 if limit is None or admitted < limit]
        if not cands:
            break
        c = cands[0]  # 已按总分降序排列
        dao.admit_student(conn, run_id, c["student_id"], c["plan_id"], c["batch"],
                          admit_order=None, grade_group=None)
        admitted += 1
        if limit is not None and admitted >= limit:
            break
    return admitted


# ----------------------------------------------------------------------
# 名额守恒与冗余列同步
# ----------------------------------------------------------------------

def test_conservation_after_admissions(conn, run):
    """录取若干人后：初始+转入 = 已录取+余额；冗余列与明细完全同步（约束④⑤）。"""
    total = _admit_all_eligible(conn, run, batch=3)
    total += _admit_all_eligible(conn, run, batch=4)
    total += _admit_all_eligible(conn, run, batch=2)
    assert total > 0, "应至少产生一条录取"
    rep = dao.conservation_report(conn, run)
    assert rep["ok"], f"守恒/同步核对失败：{json.dumps(rep, ensure_ascii=False)}"
    row = rep["conservation_by_run"][0]
    assert row["initial_total"] + row["transferred_total"] == \
        row["admitted_total"] + row["remaining_total"]
    assert row["admitted_total"] == total


def test_redundant_columns_real_time_sync(conn, run):
    """设计讨论提示的冗余列：录取后考生状态与计划余额即时更新、可查询。"""
    c = eligible_admits(conn, run, batch=3)[0]
    dao.admit_student(conn, run, c["student_id"], c["plan_id"], 3)
    # 学生录取表冗余列（是否已录取/录取批次/录取学校）
    s = conn.execute("SELECT admitted, admitted_batch, admitted_school_id "
                     "FROM run_student_status WHERE run_id=? AND student_id=?",
                     (run, c["student_id"])).fetchone()
    school = conn.execute("SELECT school_id FROM enrollment_plan WHERE plan_id=?",
                          (c["plan_id"],)).fetchone()["school_id"]
    assert (s["admitted"], s["admitted_batch"], s["admitted_school_id"]) == (1, 3, school)
    # 批次计划余额冗余列（剩余名额即时扣减）
    st = dao.plan_balance(conn, run, c["plan_id"])
    assert st["admitted_count"] == 1
    assert st["remaining_quota"] == st["initial_quota"] - 1


def test_stats_consistent_with_details(conn, run):
    """统计口径与明细一致（约束⑤）：完成率、最低录取分、末位考生。
    选一个名额 ≥2 且合格候选 ≥2 的计划，按投档顺序录 2 人核对统计。"""
    by_plan: dict[int, list[dict]] = {}
    for c in eligible_admits(conn, run, batch=3):
        by_plan.setdefault(c["plan_id"], []).append(c)
    plan_id = None
    for pid, cands in by_plan.items():
        if len(cands) >= 2:
            st = dao.plan_balance(conn, run, pid)
            if st["initial_quota"] >= 2:
                plan_id = pid
                cands = cands[:2]
                break
    assert plan_id is not None, "小数据集中应存在名额≥2且候选≥2的第三批计划"
    # 按分数降序（即实际投档顺序）录取两人
    for i, c in enumerate(cands, start=1):
        dao.admit_student(conn, run, c["student_id"], plan_id, 3, admit_order=i)
    stats = {s["plan_id"]: s for s in dao.stats_for_run(conn, run)}[plan_id]
    details = conn.execute(
        "SELECT student_id, total_score, admit_order FROM admission_result "
        "WHERE run_id=? AND plan_id=? ORDER BY admit_order", (run, plan_id)).fetchall()
    assert len(details) == 2
    assert stats["admitted_count"] == 2
    assert stats["min_score"] == min(r["total_score"] for r in details)
    last = details[-1]
    assert stats["last_student_id"] == last["student_id"]
    assert stats["last_score"] == last["total_score"]
    assert stats["last_admit_order"] == 2
    assert stats["completion_rate"] == 100.0


def test_stats_no_admission_returns_none(conn, run):
    """无人录取时最低分/末位考生为 None，由展示层显示“无”，不能用 0 代替。"""
    for s in dao.stats_for_run(conn, run):
        assert s["min_score"] is None
        assert s["last_student_id"] is None
        assert s["last_score"] is None
        assert s["completion_rate"] == 0.0


# ----------------------------------------------------------------------
# 结转：一次性与幂等（T-06）
# ----------------------------------------------------------------------

def test_carry_over_once_and_conservation(conn, run):
    """第一、二批剩余名额一次性转入本校第三批；流水与转入数一致（FR-07）。"""
    # 批次1、2 先录取一部分，制造"部分剩余"
    _admit_all_eligible(conn, run, batch=1, limit=1)
    _admit_all_eligible(conn, run, batch=2, limit=2)
    flows1 = dao.carry_over_from_batch(conn, run, 1)
    flows2 = dao.carry_over_from_batch(conn, run, 2)
    assert flows1 and flows2, "小数据集中第一、二批均应产生结转"
    for f in flows1 + flows2:
        assert f["amount"] >= 0
        # 目标计划均为该校第三批统招计划
        row = conn.execute("SELECT batch FROM enrollment_plan WHERE plan_id=?",
                           (f["to_plan_id"],)).fetchone()
        assert row["batch"] == 3
    # 守恒 + 流水与转入数一致 + 冗余列同步
    rep = dao.conservation_report(conn, run)
    assert rep["ok"], f"结转后守恒失败：{json.dumps(rep, ensure_ascii=False)}"
    # 第三批余额 = 初始 + 转入 - 已录取
    for f in flows1 + flows2:
        st = dao.plan_balance(conn, run, f["to_plan_id"])
        assert st["transferred_in"] >= f["amount"]


def test_carry_over_idempotent(conn, run):
    """重复结转不重复增加名额（T-06 幂等：流水 UNIQUE + 应用层检查）。"""
    _admit_all_eligible(conn, run, batch=1, limit=1)
    first = dao.carry_over_from_batch(conn, run, 1)
    assert first
    snap = {f["to_plan_id"]: dao.plan_balance(conn, run, f["to_plan_id"])["transferred_in"]
            for f in first}
    second = dao.carry_over_from_batch(conn, run, 1)
    assert second == [], "重复结转不应产生新流水"
    for pid, val in snap.items():
        assert dao.plan_balance(conn, run, pid)["transferred_in"] == val
    n = conn.execute("SELECT COUNT(*) FROM carry_over_flow WHERE run_id=? AND from_batch=1",
                     (run,)).fetchone()[0]
    assert n == len(first)
    assert dao.conservation_report(conn, run)["ok"]


def test_carry_over_flow_detail_for_batch2(conn, run):
    """第二批结转流水保存按初中明细（设计讨论提示：结转流水表细节）。"""
    _admit_all_eligible(conn, run, batch=2, limit=2)
    flows = dao.carry_over_from_batch(conn, run, 2)
    assert flows
    rows = conn.execute("SELECT detail_json, amount FROM carry_over_flow "
                        "WHERE run_id=? AND from_batch=2", (run,)).fetchall()
    assert rows
    for r in rows:
        detail = json.loads(r["detail_json"])
        assert sum(v["amount"] for v in detail.values()) == r["amount"]


def test_carry_over_records_transfer_out_and_clears_source(conn, run):
    """结转必须显式记转出并清零来源余额（任务书约束④：初始+转入-转出=已录+余额）。"""
    _admit_all_eligible(conn, run, batch=1, limit=1)
    flows = dao.carry_over_from_batch(conn, run, 1)
    assert flows
    for f in flows:
        src = conn.execute(
            "SELECT COALESCE(SUM(remaining_quota),0) AS rem, "
            "       COALESCE(SUM(transferred_out),0) AS out_sum "
            "FROM run_plan_state WHERE run_id=? AND batch=1 AND school_id=?",
            (run, f["school_id"])).fetchone()
        assert src["out_sum"] == f["amount"]
        assert src["rem"] == 0
        target = dao.plan_balance(conn, run, f["to_plan_id"])
        assert target["transferred_in"] >= f["amount"]
    rep = dao.conservation_report(conn, run)
    assert rep["ok"], f"结转后守恒失败：{json.dumps(rep, ensure_ascii=False)}"
    assert not rep["transfer_out_mismatch"]


def test_run_summary_overall_totals_no_double_count(conn, run):
    """总体统计以 Σ初始名额 为分母，结转转入/转出相抵，不重复计算名额。"""
    _admit_all_eligible(conn, run, batch=3, limit=2)
    dao.carry_over_from_batch(conn, run, 1)
    dao.carry_over_from_batch(conn, run, 2)
    s = dao.run_summary(conn, run)
    assert s["plan_count"] > 0
    assert s["initial_quota_total"] == s["admitted_total"] + s["remaining_total"]
    assert s["transferred_in_total"] == s["transferred_out_total"]
    assert s["completion_rate"] == round(
        100.0 * s["admitted_total"] / s["initial_quota_total"], 2)


def test_begin_run_validates_data_version_and_year(db_small):
    """运行前校验：数据版本必须已登记且与当前数据一致；年度必须有考生/计划。"""
    params = {"L": 492, "G1": 700, "delta": 40}
    with pytest.raises(dao.DAOError, match="未登记"):
        dao.begin_run(db_small, 2026, params, data_version="v2026-deadbeef")
    ver = dao.register_data_version(db_small, 2026)
    db_small.execute("DELETE FROM preference WHERE pref_id=(SELECT MAX(pref_id) FROM preference)")
    with pytest.raises(dao.DAOError, match="不一致"):
        dao.begin_run(db_small, 2026, params, data_version=ver)
    with pytest.raises(dao.DAOError, match="没有考生"):
        dao.begin_run(db_small, 1999, params)


# ----------------------------------------------------------------------
# 中断回滚：无部分更新（NFR-02）
# ----------------------------------------------------------------------

def test_transaction_rollback_no_partial_update(conn, run):
    """事务中途故障 → 录取结果、冗余列、日志全部回滚（人为制造失败）。"""
    c = eligible_admits(conn, run, batch=3)[0]
    before = dao.plan_balance(conn, run, c["plan_id"])
    with pytest.raises(RuntimeError):
        with dao.transaction(conn):
            conn.execute(
                "INSERT INTO admission_result(run_id, student_id, plan_id, batch, pref_no, "
                "total_score, tie_no, admit_order) VALUES(?,?,?,?,?,?,?,1)",
                (run, c["student_id"], c["plan_id"], 3, 1, c["total_score"], 1))
            raise RuntimeError("人为故障：模拟进程中断")
    after = dao.plan_balance(conn, run, c["plan_id"])
    assert (after["admitted_count"], after["remaining_quota"]) == \
        (before["admitted_count"], before["remaining_quota"])
    n = conn.execute("SELECT COUNT(*) FROM admission_result WHERE run_id=? AND student_id=?",
                     (run, c["student_id"])).fetchone()[0]
    s = conn.execute("SELECT admitted FROM run_student_status WHERE run_id=? AND student_id=?",
                     (run, c["student_id"])).fetchone()
    assert n == 0 and s["admitted"] == 0


def test_failed_admit_leaves_no_trace(conn, run):
    """被约束拒绝的录取（超额）不产生任何痕迹。"""
    info = plan_with_overflow(conn, run)
    assert info is not None
    cands = [c for c in eligible_admits(conn, run, batch=info["batch"])
             if c["plan_id"] == info["plan_id"]]
    for i, c in enumerate(cands[:info["effective"]], start=1):
        dao.admit_student(conn, run, c["student_id"], c["plan_id"], c["batch"], admit_order=i)
    nxt = cands[info["effective"]]
    with pytest.raises(dao.DAOError):
        dao.admit_student(conn, run, nxt["student_id"], nxt["plan_id"], nxt["batch"],
                          admit_order=info["effective"] + 1)
    logs = conn.execute("SELECT COUNT(*) FROM admission_log WHERE run_id=? AND student_id=?",
                        (run, nxt["student_id"])).fetchone()[0]
    assert logs == 0


# ----------------------------------------------------------------------
# 重复运行：结果相互隔离、不叠加（T-09 / NFR-01）
# ----------------------------------------------------------------------

def test_repeat_run_isolated(db_small):
    """同一快照开启两个运行：互不影响，守恒各自成立；重试不重复录取。"""
    run1 = dao.begin_run(db_small, 2026, {"L": 492, "G1": 700, "delta": 40})
    run2 = dao.begin_run(db_small, 2026, {"L": 492, "G1": 700, "delta": 40})
    c1 = eligible_admits(db_small, run1, batch=3)[0]
    dao.admit_student(db_small, run1, c1["student_id"], c1["plan_id"], 3)
    # run2 中同一考生仍可被录取（运行隔离）；run1 状态不变
    c2 = [c for c in eligible_admits(db_small, run2, batch=3)
          if c["student_id"] == c1["student_id"] and c["plan_id"] == c1["plan_id"]]
    assert c2, "新运行中同一考生应可再次被录取（隔离运行）"
    dao.admit_student(db_small, run2, c2[0]["student_id"], c2[0]["plan_id"], 3)
    b1 = dao.plan_balance(db_small, run1, c1["plan_id"])
    b2 = dao.plan_balance(db_small, run2, c2[0]["plan_id"])
    assert b1["admitted_count"] == 1 and b2["admitted_count"] == 1
    assert dao.conservation_report(db_small, run1)["ok"]
    assert dao.conservation_report(db_small, run2)["ok"]
    # run1 中该考生重试录取 → 拒绝（重试不叠加）
    with pytest.raises(dao.DAOError, match="已录取"):
        dao.admit_student(db_small, run1, c1["student_id"], c1["plan_id"], 3, admit_order=2)


def test_repeat_run_same_snapshot_same_result(db_small):
    """可复现：对同一数据快照、相同操作序列，两次运行结果一致。"""
    def run_sequence(run_id):
        seq = []
        for batch in (1, 2, 3, 4):
            while True:
                cands = eligible_admits(db_small, run_id, batch)
                if not cands:
                    break
                c = cands[0]  # 恒取当前合格集合中总分最高者 → 确定性序列
                dao.admit_student(db_small, run_id, c["student_id"], c["plan_id"], c["batch"])
                seq.append((c["plan_id"], c["student_id"]))
        return seq

    run1 = dao.begin_run(db_small, 2026, {"L": 492, "G1": 700, "delta": 40})
    seq1 = run_sequence(run1)
    run2 = dao.begin_run(db_small, 2026, {"L": 492, "G1": 700, "delta": 40})
    seq2 = run_sequence(run2)
    assert seq1 == seq2
    s1 = {(s["plan_id"]): (s["admitted_count"], s["remaining_quota"])
          for s in dao.stats_for_run(db_small, run1)}
    s2 = {(s["plan_id"]): (s["admitted_count"], s["remaining_quota"])
          for s in dao.stats_for_run(db_small, run2)}
    assert s1 == s2


def test_carry_over_not_double_counted_across_runs(db_small):
    """结转按运行隔离：run1 结转不影响 run2 的初始余额。"""
    run1 = dao.begin_run(db_small, 2026, {"L": 492, "G1": 700, "delta": 40})
    run2 = dao.begin_run(db_small, 2026, {"L": 492, "G1": 700, "delta": 40})
    plan3 = db_small.execute(
        "SELECT plan_id FROM enrollment_plan WHERE batch=3 AND school_id=3").fetchone()["plan_id"]
    before2 = dao.plan_balance(db_small, run2, plan3)["transferred_in"]
    dao.carry_over_from_batch(db_small, run1, 1)
    dao.carry_over_from_batch(db_small, run1, 2)
    assert dao.plan_balance(db_small, run2, plan3)["transferred_in"] == before2 == 0
