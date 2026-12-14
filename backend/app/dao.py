# -*- coding: utf-8 -*-
"""数据库访问层（DAO）—— 施旭锋负责。

职责：
* 连接管理与 PRAGMA（外键、WAL）
* 运行生命周期：begin_run（快照初始化）→ 录取/结转原语 → finish/fail
* 录取原语 admit_student：单事务内 写录取结果 → 触发器实时同步冗余列 → 写日志
* 结转原语 carry_over_from_batch：一次性结转 + 流水 + 幂等
* 查询与统计（统计口径：最低录取分 / 末位考生 / 完成率）
* 守恒核对报告

投档引擎（林伟翔负责）通过本层提供的原语操作数据库，不直接拼 SQL 写结果表。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_DIR = Path(__file__).resolve().parent.parent / "db"

_SCHEMA_FILES = ["schema.sql", "triggers.sql", "indexes.sql", "views.sql"]


class DAOError(Exception):
    """数据访问层业务错误（消息可直接展示给用户）。"""


def connect(db_path: str | Path) -> sqlite3.Connection:
    """打开连接并设置 PRAGMA。返回 isolation_level=None 的连接（手工事务）。"""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """执行建表/触发器/索引/视图脚本（幂等，可重复执行）。"""
    for name in _SCHEMA_FILES:
        sql = (DB_DIR / name).read_text(encoding="utf-8")
        conn.executescript(sql)


@contextmanager
def transaction(conn: sqlite3.Connection):
    """嵌套调用使用保存点，最外层负责完整提交。"""
    if conn.in_transaction:
        conn.execute("SAVEPOINT dao_operation")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK TO dao_operation")
            raise
        finally:
            conn.execute("RELEASE dao_operation")
        return

    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


# ----------------------------------------------------------------------
# 数据版本
# ----------------------------------------------------------------------

def fingerprint(conn: sqlite3.Connection) -> str:
    """基础数据内容指纹：同一份数据得到同一指纹，用于检测运行后输入是否被改动。"""
    import hashlib

    queries = [
        ("school", "SELECT COUNT(*), COALESCE(SUM(school_id),0) FROM school"),
        ("student", "SELECT COUNT(*), COALESCE(SUM(student_id),0), COALESCE(SUM(total_score),0) FROM student"),
        ("preference", "SELECT COUNT(*), COALESCE(SUM(pref_id),0) FROM preference"),
        ("plan", "SELECT COUNT(*), COALESCE(SUM(plan_id),0), COALESCE(SUM(initial_quota),0) FROM enrollment_plan"),
        ("qual", "SELECT COUNT(*), COALESCE(SUM(rank_no),0) FROM self_recruit_qual"),
        ("syp", "SELECT COUNT(*), COALESCE(SUM(total_quota),0) FROM school_year_plan"),
    ]
    parts = []
    for name, sql in queries:
        c1, c2, *rest = conn.execute(sql).fetchone()
        extra = rest[0] if rest else 0
        parts.append(f"{name}:{c1}:{c2}:{extra}")
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def register_data_version(conn: sqlite3.Connection, year: int, note: str = "") -> str:
    """按当前内容指纹登记版本（同一指纹复用同一版本号）。"""
    fp = fingerprint(conn)
    version = f"v{year}-{fp}"
    conn.execute(
        "INSERT OR IGNORE INTO data_version_registry(version, fingerprint, year, note) "
        "VALUES(?,?,?,?)", (version, fp, year, note))
    return version


# ----------------------------------------------------------------------
# 运行生命周期
# ----------------------------------------------------------------------

def begin_run(conn: sqlite3.Connection, year: int, params: dict,
              mode: str = "full", data_version: str | None = None) -> int:
    """创建运行并初始化两份按运行隔离的冗余状态：
    run_student_status（全体考生未录取）与 run_plan_state（全部计划余额快照）。
    params: {"L":..., "G1":..., "delta":...}，校验 G1 ≥ L、delta > 0。
    """
    L = params.get("L")
    G1 = params.get("G1")
    delta = params.get("delta")
    if not isinstance(L, int) or not isinstance(G1, int) or not isinstance(delta, int):
        raise DAOError("规则参数 L/G1/delta 必须为整数")
    if G1 < L:
        raise DAOError(f"第一梯度线 G1({G1}) 不得低于最低控制线 L({L})")
    if delta <= 0:
        raise DAOError(f"梯度间隔 delta 必须大于 0，当前为 {delta}")
    if not (0 <= L <= 810) or not (0 <= G1 <= 810):
        raise DAOError(f"控制线/梯度线取值必须在 [0, 810] 内（L={L}, G1={G1}）")
    if conn.execute("SELECT 1 FROM student WHERE year=? LIMIT 1", (year,)).fetchone() is None:
        raise DAOError(f"年度 {year} 没有考生数据，不能开启运行")
    if conn.execute("SELECT 1 FROM enrollment_plan WHERE year=? LIMIT 1", (year,)).fetchone() is None:
        raise DAOError(f"年度 {year} 没有招生计划，不能开启运行")
    if data_version is None:
        data_version = register_data_version(conn, year)
    else:
        reg = conn.execute(
            "SELECT fingerprint FROM data_version_registry WHERE version=?",
            (data_version,)).fetchone()
        if reg is None:
            raise DAOError(f"数据版本 {data_version} 未登记，不能开启运行")
        if reg["fingerprint"] != fingerprint(conn):
            raise DAOError(
                f"当前基础数据与数据版本 {data_version} 的指纹不一致，"
                "请重新导入/登记后再运行")

    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO simulation_run(year, data_version, params_json, mode, status) "
            "VALUES(?,?,?,?, '运行中')",
            (year, data_version, json.dumps(params, ensure_ascii=False, sort_keys=True), mode))
        run_id = cur.lastrowid
        # 考生状态冗余表：全体考生初始未录取
        conn.execute(
            "INSERT INTO run_student_status(run_id, student_id) "
            "SELECT ?, student_id FROM student WHERE year = ?", (run_id, year))
        # 计划余额快照（初始名额快照 → 运行期间基础计划被修改也不影响本运行）
        conn.execute(
            "INSERT INTO run_plan_state(run_id, plan_id, batch, school_id, middle_school_id, initial_quota) "
            "SELECT ?, plan_id, batch, school_id, middle_school_id, initial_quota "
            "FROM enrollment_plan WHERE year = ?", (run_id, year))
        conn.execute(
            "INSERT INTO admission_log(run_id, batch, action, reason, balance_snapshot) "
            "VALUES(?, 0, '运行开始', ?, ?)",
            (run_id, f"参数 {json.dumps(params, sort_keys=True)}；数据版本 {data_version}",
             json.dumps({"L": L, "G1": G1, "delta": delta})))
    return run_id


def finish_run(conn: sqlite3.Connection, run_id: int) -> None:
    with transaction(conn):
        row = conn.execute("SELECT status FROM simulation_run WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise DAOError(f"运行 {run_id} 不存在")
        if row["status"] != "运行中":
            raise DAOError(f"运行 {run_id} 状态为 {row['status']}，不能结束")
        conn.execute(
            "UPDATE simulation_run SET status='已完成', finished_at=datetime('now','localtime') "
            "WHERE run_id=?", (run_id,))
        conn.execute("INSERT INTO admission_log(run_id, batch, action, reason) "
                     "VALUES(?, 0, '运行结束', '完整运行结束')", (run_id,))


def fail_run(conn: sqlite3.Connection, run_id: int, reason: str) -> None:
    with transaction(conn):
        conn.execute(
            "UPDATE simulation_run SET status='失败', finished_at=datetime('now','localtime') "
            "WHERE run_id=? AND status='运行中'", (run_id,))
        conn.execute("INSERT INTO admission_log(run_id, batch, action, reason) "
                     "VALUES(?, 0, '运行失败', ?)", (run_id, reason))


def _get_run(conn, run_id):
    row = conn.execute("SELECT * FROM simulation_run WHERE run_id=?", (run_id,)).fetchone()
    if row is None:
        raise DAOError(f"运行 {run_id} 不存在")
    return row


# ----------------------------------------------------------------------
# 录取原语（投档引擎逐条调用；数据库触发器是最终防线）
# ----------------------------------------------------------------------

def admit_student(conn: sqlite3.Connection, run_id: int, student_id: int, plan_id: int,
                  batch: int, pref_no: int | None = None,
                  admit_order: int | None = None,
                  grade_group: int | None = None, reason: str | None = None) -> int:
    """写入一条录取记录。单事务原子完成：
    ① 插入 admission_result（触发器校验：运行开启/未重复录取/不超额/有志愿/资格/控制线/L）
    ② 触发器同步冗余列（计划已录取数+1、考生状态置已录取）
    ③ 写投档日志（含当时余额快照）
    admit_order 缺省时取该计划内下一个投档序号。
    返回录取记录主键（run_id, student_id）。
    """
    with transaction(conn):
        _get_run(conn, run_id)
        st = conn.execute(
            "SELECT initial_quota, transferred_in, transferred_out, admitted_count, remaining_quota "
            "FROM run_plan_state WHERE run_id=? AND plan_id=?", (run_id, plan_id)).fetchone()
        if st is None:
            raise DAOError(f"计划 {plan_id} 未纳入运行 {run_id} 的状态快照")
        # 考生必须属于本次运行（防止跨年度/运行外考生被录取而不更新状态冗余列）
        in_run = conn.execute(
            "SELECT 1 FROM run_student_status WHERE run_id=? AND student_id=?",
            (run_id, student_id)).fetchone()
        if in_run is None:
            raise DAOError(f"考生 {student_id} 未纳入运行 {run_id}，不能录取")
        if admit_order is None:
            admit_order = conn.execute(
                "SELECT COALESCE(MAX(admit_order),0)+1 FROM admission_result "
                "WHERE run_id=? AND plan_id=?", (run_id, plan_id)).fetchone()[0]
        stu = conn.execute(
            "SELECT total_score, tie_no FROM student WHERE student_id=?", (student_id,)).fetchone()
        if stu is None:
            raise DAOError(f"考生 {student_id} 不存在")
        try:
            conn.execute(
                "INSERT INTO admission_result(run_id, student_id, plan_id, batch, pref_no, "
                "total_score, tie_no, admit_order) VALUES(?,?,?,?,?,?,?,?)",
                (run_id, student_id, plan_id, batch, pref_no,
                 stu["total_score"], stu["tie_no"], admit_order))
        except sqlite3.IntegrityError as exc:
            raise DAOError(f"录取被数据库约束拒绝：{exc}") from exc
        # 触发器已同步余额，读取"当时余额"写日志
        st2 = conn.execute(
            "SELECT initial_quota, transferred_in, transferred_out, admitted_count, remaining_quota "
            "FROM run_plan_state WHERE run_id=? AND plan_id=?", (run_id, plan_id)).fetchone()
        conn.execute(
            "INSERT INTO admission_log(run_id, batch, grade_group, pref_no, plan_id, student_id, "
            "action, reason, balance_snapshot) VALUES(?,?,?,?,?,?, '录取', ?, ?)",
            (run_id, batch, grade_group, pref_no, plan_id, student_id,
             reason or "",
             json.dumps({"initial": st2["initial_quota"], "transferred_in": st2["transferred_in"],
                         "transferred_out": st2["transferred_out"],
                         "admitted": st2["admitted_count"], "remaining": st2["remaining_quota"]},
                        ensure_ascii=False)))
    return run_id


# ----------------------------------------------------------------------
# 结转原语（第一批/第二批结束后的剩余名额一次性转入本校第三批）
# ----------------------------------------------------------------------

def carry_over_from_batch(conn: sqlite3.Connection, run_id: int, from_batch: int) -> list[dict]:
    """把 from_batch(1或2) 各高中剩余名额一次性转入该校第三批统招计划。
    幂等：依 carry_over_flow 的 UNIQUE(run_id, from_school_id, from_batch) 防重复结转。
    第二批先按高中汇总各初中余额，明细存 detail_json；流水与状态同事务更新。
    """
    if from_batch not in (1, 2):
        raise DAOError("结转来源批次只能是 1（自主招生）或 2（名额分配）")
    _get_run(conn, run_id)
    flows = []
    with transaction(conn):
        rows = conn.execute(
            "SELECT school_id FROM run_plan_state "
            "WHERE run_id=? AND batch=? "
            "GROUP BY school_id HAVING SUM(remaining_quota) > 0 ORDER BY school_id",
            (run_id, from_batch)).fetchall()
        for row in rows:
            school_id = row["school_id"]
            # 精确到计划：第一批通常一条，第二批按初中拆成多条子计划
            src = conn.execute(
                "SELECT plan_id, middle_school_id, remaining_quota FROM run_plan_state "
                "WHERE run_id=? AND batch=? AND school_id=? AND remaining_quota > 0 "
                "ORDER BY plan_id", (run_id, from_batch, school_id)).fetchall()
            amount = sum(x["remaining_quota"] for x in src)
            if amount <= 0:
                continue
            to_plan = conn.execute(
                "SELECT plan_id, remaining_quota, transferred_in FROM run_plan_state "
                "WHERE run_id=? AND school_id=? AND batch=3", (run_id, school_id)).fetchone()
            if to_plan is None:
                raise DAOError(
                    f"高中 {school_id} 无第三批统招计划，无法承接第 {from_batch} 批结转"
                    "（按约定第一、二批招生高中必须为第三批统招高中）")
            detail = None
            if from_batch == 2:
                detail = json.dumps(
                    {str(x["plan_id"]): {"middle_school_id": x["middle_school_id"],
                                         "amount": x["remaining_quota"]} for x in src},
                    ensure_ascii=False)
            cur = conn.execute(
                "INSERT OR IGNORE INTO carry_over_flow(run_id, from_batch, from_school_id, "
                "to_plan_id, amount, detail_json) VALUES(?,?,?,?,?,?)",
                (run_id, from_batch, school_id, to_plan["plan_id"], amount, detail))
            if cur.rowcount == 0:
                # 已结转过 → 跳过（幂等，不重复增加名额）
                continue
            # 来源计划记转出并清零余额（任务书约束④：初始+转入-转出=已录取+剩余）
            for x in src:
                conn.execute(
                    "UPDATE run_plan_state SET transferred_out = transferred_out + ? "
                    "WHERE run_id=? AND plan_id=?",
                    (x["remaining_quota"], run_id, x["plan_id"]))
            # 目标第三批计划记转入
            conn.execute(
                "UPDATE run_plan_state SET transferred_in = transferred_in + ? "
                "WHERE run_id=? AND plan_id=?", (amount, run_id, to_plan["plan_id"]))
            st2 = conn.execute(
                "SELECT initial_quota, transferred_in, transferred_out, admitted_count, remaining_quota "
                "FROM run_plan_state WHERE run_id=? AND plan_id=?",
                (run_id, to_plan["plan_id"])).fetchone()
            conn.execute(
                "INSERT INTO admission_log(run_id, batch, plan_id, action, reason, balance_snapshot) "
                "VALUES(?,?,?, '结转', ?, ?)",
                (run_id, from_batch, to_plan["plan_id"],
                 f"第{from_batch}批剩余名额 {amount} 人一次性转入高中 {school_id} 第三批计划"
                 f"（计划 {to_plan['plan_id']}）",
                 json.dumps({"initial": st2["initial_quota"], "transferred_in": st2["transferred_in"],
                             "transferred_out": st2["transferred_out"],
                             "admitted": st2["admitted_count"], "remaining": st2["remaining_quota"]},
                            ensure_ascii=False)))
            flows.append({"school_id": school_id, "from_batch": from_batch,
                          "to_plan_id": to_plan["plan_id"], "amount": amount})
    return flows


def carry_over_state(conn: sqlite3.Connection, run_id: int) -> list[dict]:
    """查询结转流水（含按初中明细），供展示与核对。"""
    rows = conn.execute(
        "SELECT f.flow_id, f.from_batch, f.from_school_id, s.school_name, "
        "       f.to_plan_id, f.amount, f.detail_json, f.created_at "
        "FROM carry_over_flow f JOIN school s ON s.school_id=f.from_school_id "
        "WHERE f.run_id=? ORDER BY f.from_batch, f.from_school_id", (run_id,)).fetchall()
    return [dict(r) for r in rows]


# ----------------------------------------------------------------------
# 查询与统计（FR-09/FR-10/FR-11 数据层支撑）
# ----------------------------------------------------------------------

def student_status(conn: sqlite3.Connection, run_id: int, student_id: int) -> dict:
    """考生录取状态（冗余列）+ 录取明细。"""
    s = conn.execute(
        "SELECT ss.*, st.student_name, st.total_score, st.tie_no, sc.school_name AS middle_school_name "
        "FROM run_student_status ss "
        "JOIN student st ON st.student_id = ss.student_id "
        "JOIN school sc  ON sc.school_id  = st.middle_school_id "
        "WHERE ss.run_id=? AND ss.student_id=?", (run_id, student_id)).fetchone()
    if s is None:
        raise DAOError(f"考生 {student_id} 不属于本次运行的考生集合")
    r = conn.execute(
        "SELECT ar.*, p.school_id, sc.school_name AS admitted_school_name, p.category "
        "FROM admission_result ar "
        "JOIN enrollment_plan p ON p.plan_id = ar.plan_id "
        "JOIN school sc ON sc.school_id = p.school_id "
        "WHERE ar.run_id=? AND ar.student_id=?", (run_id, student_id)).fetchone()
    return {"status": dict(s), "admission": dict(r) if r else None}


def plan_balance(conn: sqlite3.Connection, run_id: int, plan_id: int) -> dict:
    r = conn.execute(
        "SELECT st.*, p.year, p.category, s.school_name, m.school_name AS middle_school_name "
        "FROM run_plan_state st "
        "JOIN enrollment_plan p ON p.plan_id = st.plan_id "
        "JOIN school s ON s.school_id = p.school_id "
        "LEFT JOIN school m ON m.school_id = p.middle_school_id "
        "WHERE st.run_id=? AND st.plan_id=?", (run_id, plan_id)).fetchone()
    if r is None:
        raise DAOError(f"计划 {plan_id} 未纳入运行 {run_id}")
    return dict(r)


def batch_view(conn: sqlite3.Connection, run_id: int, batch: int) -> list[dict]:
    """按批次返回该批招生计划表（对应视图 v_plan_batch1~4）。"""
    if batch not in (1, 2, 3, 4):
        raise DAOError("批次必须是 1~4")
    rows = conn.execute(
        f"SELECT * FROM v_plan_batch{batch} WHERE run_id=? ORDER BY school_id, plan_id",
        (run_id,)).fetchall()
    return [dict(r) for r in rows]


def stats_for_run(conn: sqlite3.Connection, run_id: int) -> list[dict]:
    """每条计划的统计（FR-10/FR-11 口径）：
    有效计划数 = 初始 + 转入；完成率 = 录取人数 / 有效计划数（分母为 0 显示 不适用）；
    最低录取分 = 已录取考生总分最小值；末位考生 = 计划内投档顺序最后一名。
    无人录取时最低分/末位为 None（展示层显示"无"，不得用 0 代替）。
    """
    rows = conn.execute(
        """
        SELECT p.plan_id, p.year, p.batch, p.category, p.school_id, s.school_name, p.middle_school_id,
               m.school_name AS middle_school_name,
               st.initial_quota, st.transferred_in, st.transferred_out,
               st.initial_quota + st.transferred_in AS effective_quota,
               st.admitted_count,
               st.remaining_quota,
               CASE WHEN st.initial_quota + st.transferred_in = 0 THEN NULL
                    ELSE ROUND(100.0 * st.admitted_count /
                               (st.initial_quota + st.transferred_in), 2) END AS completion_rate,
               (SELECT MIN(ar.total_score) FROM admission_result ar
                 WHERE ar.run_id = st.run_id AND ar.plan_id = st.plan_id) AS min_score,
               last.ar_student_id   AS last_student_id,
               last.ar_student_name AS last_student_name,
               last.ar_total_score  AS last_score,
               last.ar_pref_no      AS last_pref_no,
               last.ar_tie_no       AS last_tie_no,
               last.ar_admit_order  AS last_admit_order
        FROM run_plan_state st
        JOIN enrollment_plan p ON p.plan_id = st.plan_id
        JOIN school s  ON s.school_id = p.school_id
        LEFT JOIN school m ON m.school_id = p.middle_school_id
        LEFT JOIN (
            SELECT r.run_id, r.plan_id,
                   r.student_id AS ar_student_id, st2.student_name AS ar_student_name,
                   r.total_score AS ar_total_score, r.pref_no AS ar_pref_no,
                   r.tie_no AS ar_tie_no, r.admit_order AS ar_admit_order
            FROM admission_result r JOIN student st2 ON st2.student_id = r.student_id
            WHERE r.run_id = ?
              AND r.admit_order = (SELECT MAX(r2.admit_order) FROM admission_result r2
                                    WHERE r2.run_id = r.run_id AND r2.plan_id = r.plan_id)
        ) last ON last.run_id = st.run_id AND last.plan_id = st.plan_id
        WHERE st.run_id = ?
        ORDER BY p.batch, p.school_id, p.plan_id
        """, (run_id, run_id)).fetchall()
    return [dict(r) for r in rows]


def run_summary(conn: sqlite3.Connection, run_id: int) -> dict:
    """运行汇总：各批录取人数、未录取人数，以及不重复计算结转的总体计划口径。
    总体完成率分母使用 Σ初始名额（结转只是校内转移，转入/转出相抵），
    避免把第二、三批之间的转入名额重复计入总计划。"""
    run = _get_run(conn, run_id)
    by_batch = conn.execute(
        "SELECT batch, COUNT(*) AS admitted FROM admission_result "
        "WHERE run_id=? GROUP BY batch ORDER BY batch", (run_id,)).fetchall()
    total_students = conn.execute(
        "SELECT COUNT(*) FROM run_student_status WHERE run_id=?", (run_id,)).fetchone()[0]
    admitted_total = conn.execute(
        "SELECT COUNT(*) FROM run_student_status WHERE run_id=? AND admitted=1",
        (run_id,)).fetchone()[0]
    totals = conn.execute(
        "SELECT COUNT(*) AS plans, COALESCE(SUM(initial_quota),0) AS initial_total, "
        "       COALESCE(SUM(transferred_in),0) AS in_total, "
        "       COALESCE(SUM(transferred_out),0) AS out_total, "
        "       COALESCE(SUM(remaining_quota),0) AS remaining_total "
        "FROM run_plan_state WHERE run_id=?", (run_id,)).fetchone()
    initial = totals["initial_total"]
    return {
        "run": dict(run),
        "admitted_by_batch": {r["batch"]: r["admitted"] for r in by_batch},
        "admitted_total": admitted_total,
        "unadmitted_total": total_students - admitted_total,
        "plan_count": totals["plans"],
        "initial_quota_total": initial,
        "transferred_in_total": totals["in_total"],
        "transferred_out_total": totals["out_total"],
        "remaining_total": totals["remaining_total"],
        "completion_rate": (round(100.0 * admitted_total / initial, 2)
                            if initial else None),
    }


def score_distribution(conn: sqlite3.Connection, run_id: int, width: int = 40) -> list[dict]:
    """全体考生分数分布（按梯度间隔分段，含录取/未录取人数），供统计导出。
    分桶用向下取整公式（兼容 SQLite 对负数除法向零截断的语义）。"""
    L = json.loads(_get_run(conn, run_id)["params_json"])["L"]
    rows = conn.execute(
        """
        SELECT ((st.total_score - :L) - (((st.total_score - :L) % :w) + :w) % :w) / :w
               AS bucket_low_offset,
               COUNT(*) AS students,
               SUM(ss.admitted) AS admitted
        FROM run_student_status ss
        JOIN student st ON st.student_id = ss.student_id
        WHERE ss.run_id = :rid
        GROUP BY bucket_low_offset
        ORDER BY bucket_low_offset DESC
        """, {"L": L, "w": width, "rid": run_id}).fetchall()
    out = []
    for r in rows:
        low = L + r["bucket_low_offset"] * width
        out.append({"score_range": f"[{low}, {low + width - 1}]", "students": r["students"],
                    "admitted": r["admitted"], "unadmitted": r["students"] - r["admitted"]})
    return out


def student_trace(conn: sqlite3.Connection, run_id: int, student_id: int) -> dict:
    """考生志愿处理过程追溯（FR-09）：志愿、录取、跳过/结转相关日志。"""
    prefs = conn.execute(
        "SELECT batch, pref_no, target_school_id, sc.school_name AS target_school "
        "FROM preference f JOIN school sc ON sc.school_id=f.target_school_id "
        "WHERE year=(SELECT year FROM simulation_run WHERE run_id=?) AND student_id=? "
        "ORDER BY batch, pref_no", (run_id, student_id)).fetchall()
    logs = conn.execute(
        "SELECT batch, grade_group, pref_no, plan_id, action, reason, balance_snapshot, created_at "
        "FROM admission_log WHERE run_id=? AND student_id=? ORDER BY log_id",
        (run_id, student_id)).fetchall()
    return {"prefs": [dict(r) for r in prefs],
            "logs": [dict(r) for r in logs],
            **student_status(conn, run_id, student_id)}


# ----------------------------------------------------------------------
# 守恒核对（施旭锋：数据一致性与大规模验证）
# ----------------------------------------------------------------------

def conservation_report(conn: sqlite3.Connection, run_id: int | None = None) -> dict:
    """全面核对不变量。任何一项非空即视为违反（测试与 15 万验证共用）。"""
    params = {"rid": run_id} if run_id is not None else {}

    def view_rows(view: str) -> list[dict]:
        sql = f"SELECT * FROM {view}"
        if run_id is not None:
            sql += " WHERE run_id = :rid"
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    plan_sql = (
        "SELECT run_id, COUNT(*) AS plans, SUM(initial_quota) AS initial_total, "
        "SUM(transferred_in) AS transferred_total, SUM(transferred_out) AS transferred_out_total, "
        "SUM(admitted_count) AS admitted_total, SUM(remaining_quota) AS remaining_total "
        "FROM run_plan_state")
    if run_id is not None:
        plan_sql += " WHERE run_id = :rid"
    plan_sql += " GROUP BY run_id"

    dup_sql = (
        "SELECT run_id, student_id, COUNT(*) AS cnt FROM admission_result "
        "GROUP BY run_id, student_id HAVING cnt > 1")

    report = {
        "run_id": run_id,
        "conservation_by_run": [dict(r) for r in conn.execute(plan_sql, params).fetchall()],
        "plan_admitted_mismatch": view_rows("v_chk_plan_admitted_mismatch"),
        "status_flag_mismatch": view_rows("v_chk_status_flag_mismatch"),
        "status_detail_mismatch": view_rows("v_chk_status_detail_mismatch"),
        "transfer_mismatch": view_rows("v_chk_transfer_mismatch"),
        "transfer_out_mismatch": view_rows("v_chk_transfer_out_mismatch"),
        "transfer_balance": view_rows("v_chk_transfer_balance"),
        "conservation_violation": view_rows("v_chk_conservation"),
        "plan_total_mismatch": [dict(r) for r in conn.execute(
            "SELECT * FROM v_chk_plan_total_mismatch").fetchall()],
        "duplicate_admission": [dict(r) for r in conn.execute(dup_sql).fetchall()],
    }
    report["ok"] = all(
        not report[k] for k in ("plan_admitted_mismatch", "status_flag_mismatch",
                                "status_detail_mismatch", "transfer_mismatch",
                                "transfer_out_mismatch", "transfer_balance",
                                "conservation_violation", "plan_total_mismatch",
                                "duplicate_admission"))
    return report
