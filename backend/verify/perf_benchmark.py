# -*- coding: utf-8 -*-
"""性能基准与规模验证脚本（NFR-05，施旭锋）。

对 15 万考生数据执行完整数据层链路并计时：
  导入 → 开启运行(快照) → 批量录取(触发器链路) → 结转 → 守恒核对 → 典型查询

用法：
    python -m verify.perf_benchmark --data-dir data/large --db data/db/app.db \
        --admits 2000 [--fresh]
输出各步骤耗时，供设计报告"规模测试"一节引用。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import dao, importer  # noqa: E402


def timed(label: str, fn, *args, **kwargs):
    t0 = time.perf_counter()
    result = fn(*args, **kwargs)
    dt = time.perf_counter() - t0
    print(f"[perf] {label}: {dt:.2f}s")
    return result, dt


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="数据层性能基准（15 万考生）")
    ap.add_argument("--data-dir", default="data/large")
    ap.add_argument("--db", default="data/db/app.db")
    ap.add_argument("--admits", type=int, default=2000, help="模拟录取条数")
    ap.add_argument("--fresh", action="store_true", help="删除已有库文件重建")
    args = ap.parse_args(argv)

    db_path = Path(args.db)
    if args.fresh and db_path.exists():
        db_path.unlink()
        for suffix in ("-wal", "-shm"):
            p = Path(str(db_path) + suffix)
            if p.exists():
                p.unlink()

    timings = {}
    conn = dao.connect(db_path)
    dao.init_db(conn)

    # 1. 批量导入（含全部校验）
    def do_import():
        return importer.import_dir(conn, args.data_dir, replace=True)
    (imp, timings["import_150k"]) = timed("批量导入 15 万考生(含校验)", do_import)
    print(f"[perf]   导入结果: {imp['counts']}")

    # 2. 开启运行（快照初始化）
    def do_begin():
        return dao.begin_run(conn, 2026, {"L": 492, "G1": 700, "delta": 40})
    (run_id, timings["begin_run"]) = timed("开启运行(15万考生状态+36k计划快照)", do_begin)

    # 3. 批量录取（走触发器九重校验 + 冗余列同步 + 日志）
    def eligible(batch):
        return [dict(r) for r in conn.execute(
            """
            SELECT ss.student_id, p.plan_id, p.batch
            FROM run_student_status ss
            JOIN student st2 ON st2.student_id = ss.student_id
            JOIN preference f ON f.year=2026 AND f.student_id=ss.student_id AND f.batch=:b
            JOIN enrollment_plan p ON p.year=2026 AND p.school_id=f.target_school_id
                                  AND p.batch=:b
            JOIN run_plan_state st ON st.run_id=:r AND st.plan_id=p.plan_id
            WHERE ss.run_id=:r AND ss.admitted=0 AND st.remaining_quota>0
              AND st2.total_score >= 492
              AND (p.plan_control_line IS NULL OR st2.total_score>=p.plan_control_line)
              AND (:b<>2 OR p.middle_school_id=st2.middle_school_id)
            LIMIT :n
            """, {"r": run_id, "b": batch, "n": args.admits}).fetchall()]

    def do_admits():
        n = 0
        for batch in (3, 4, 2):
            for c in eligible(batch):
                try:
                    dao.admit_student(conn, run_id, c["student_id"], c["plan_id"], c["batch"])
                    n += 1
                    if n >= args.admits:
                        return n
                except dao.DAOError:
                    pass
        return n
    (n_admits, timings["admit_transactions"]) = timed(
        f"逐条录取 {args.admits} 人(单事务/触发器链路)", do_admits)
    print(f"[perf]   实际录取 {n_admits} 条")

    # 4. 结转
    (f1, t) = timed("第一批结转", dao.carry_over_from_batch, conn, run_id, 1)
    timings["carry_over_1"] = t
    (f2, t) = timed("第二批结转(按高中汇总初中余额)", dao.carry_over_from_batch, conn, run_id, 2)
    timings["carry_over_2"] = t
    print(f"[perf]   结转流水: 第一批 {len(f1)} 校, 第二批 {len(f2)} 校")

    # 5. 守恒核对（全量）
    (rep, timings["conservation_check"]) = timed("守恒与唯一性全面核对",
                                                 dao.conservation_report, conn, run_id)
    assert rep["ok"], f"守恒核对失败: {json.dumps(rep, ensure_ascii=False)[:500]}"

    # 6. 典型查询 + 执行计划
    queries = [
        ("按初中查考生(初中1)",
         "SELECT COUNT(*) FROM student WHERE middle_school_id=1", True),
        ("按计划查录取名单(计划1)",
         "SELECT COUNT(*) FROM admission_result WHERE run_id=%d AND plan_id=1" % run_id, True),
        ("某高中某批录取人数",
         "SELECT COUNT(*) FROM admission_result ar JOIN enrollment_plan p "
         "ON p.plan_id=ar.plan_id WHERE ar.run_id=%d AND p.school_id=3 AND p.batch=3" % run_id, True),
        ("分数段统计(全体考生)",
         "SELECT (total_score/40)*40 AS seg, COUNT(*) FROM student WHERE year=2026 "
         "GROUP BY seg ORDER BY seg DESC", True),
        ("未录取考生集合",
         "SELECT COUNT(*) FROM run_student_status WHERE run_id=%d AND admitted=0" % run_id, True),
        ("计划余额视图(第三批)",
         "SELECT COUNT(*) FROM v_plan_batch3 WHERE run_id=%d" % run_id, True),
    ]
    timings["queries"] = {}
    for label, sql, explain in queries:
        t0 = time.perf_counter()
        rows = conn.execute(sql).fetchone()
        dt = time.perf_counter() - t0
        plan = [r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql).fetchall()]
        timings["queries"][label] = {"seconds": round(dt, 4), "result": rows[0]}
        print(f"[perf] 查询 {label}: {dt*1000:.1f}ms  计划: {'; '.join(plan)}")

    conn.close()
    print("\n[perf] === 汇总（秒） ===")
    print(json.dumps(timings, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
