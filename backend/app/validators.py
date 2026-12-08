# -*- coding: utf-8 -*-
"""数据校验模块（FR-01/FR-02 验收项）—— 施旭锋负责。

所有校验函数在数据入库前调用（importer / 手工录入均经由本模块），
违反规则抛 ValidationError（消息可直接定位到具体行/字段）。

切分与取整约定（团队约定，生成器与校验使用同一口径）：
* 第一批计划数 = round(total × 10%)（四舍五入，int(x+0.5)），仅获批自招学校
* 第二批计划数 = round(total × 50%)，并按各初中毕业生占比"最大余数法"拆分到初中
* 第三批计划数 = total − 第一批 − 第二批（第三批统招高中）
* 第四批高中：第四批统招计划 = total，无第一、二、三批计划
* 计划控制线（若设置）≥ 全市最低控制线 L
"""
from __future__ import annotations

import sqlite3

MAX_SCORE = 810
BATCH_PREF_LIMIT = {1: 1, 2: 3, 3: 6, 4: 6}


class ValidationError(Exception):
    """校验失败（消息可直接展示并定位问题）。"""


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ValidationError(msg)


def round_half_up(x: float) -> int:
    """四舍五入取整（团队约定口径）。"""
    return int(x + 0.5)


# ----------------------------------------------------------------------
# 单行校验
# ----------------------------------------------------------------------

def validate_school(conn: sqlite3.Connection, row: dict, where: str = "") -> None:
    tag = f"[school {where}] "
    _require(row.get("school_name"), tag + "学校名称不能为空")
    _require(row.get("school_type") in ("high", "middle"),
             tag + f"学校类型必须是 high/middle，当前为 {row.get('school_type')!r}")
    if row["school_type"] == "high":
        _require(row.get("accept_batch") in (3, 4),
                 tag + "高中统招接收批次必须是 3 或 4")
    else:
        _require(row.get("accept_batch") is None, tag + "初中不得设置统招接收批次")
    # 学校名称重复由库级完整性体检（check_db_invariants）统一诊断


def validate_school_year_plan(conn: sqlite3.Connection, row: dict, where: str = "") -> None:
    tag = f"[school_year_plan {where}] "
    sch = conn.execute("SELECT school_type, accept_batch FROM school WHERE school_id=?",
                       (row["school_id"],)).fetchone()
    _require(sch is not None, tag + f"高中 {row.get('school_id')} 不存在")
    _require(sch["school_type"] == "high", tag + "年度总计划只能设置给高中")
    _require(isinstance(row.get("total_quota"), int) and row["total_quota"] > 0,
             tag + "总计划数必须为正整数")
    _require(row.get("has_self_recruit") in (0, 1), tag + "自招标记必须是 0/1")
    _require(not (row["has_self_recruit"] and sch["accept_batch"] == 4),
             tag + "第四批统招高中不得获批自主招生")


def validate_student(conn: sqlite3.Connection, row: dict, where: str = "") -> None:
    tag = f"[student {where}] "
    _require(row.get("student_name"), tag + "考生姓名不能为空")
    ms = conn.execute("SELECT school_type FROM school WHERE school_id=?",
                      (row.get("middle_school_id"),)).fetchone()
    _require(ms is not None, tag + f"所属初中 {row.get('middle_school_id')} 不存在")
    _require(ms["school_type"] == "middle", tag + "考生所属学校必须是初中")
    score = row.get("total_score")
    _require(isinstance(score, int) and 0 <= score <= MAX_SCORE,
             tag + f"总分必须为 0~{MAX_SCORE} 的整数，当前为 {score!r}")
    _require(isinstance(row.get("tie_no"), int) and row["tie_no"] >= 1,
             tag + "同分序号必须为正整数")
    # "同一总分内同分序号唯一"由唯一约束与库级体检（check_db_invariants）统一诊断


def validate_plan(conn: sqlite3.Connection, row: dict, L: int, where: str = "") -> None:
    tag = f"[plan {where}] "
    sch = conn.execute("SELECT school_type, accept_batch FROM school WHERE school_id=?",
                       (row.get("school_id"),)).fetchone()
    _require(sch is not None, tag + f"高中 {row.get('school_id')} 不存在")
    _require(sch["school_type"] == "high", tag + "招生计划只能设置给高中")
    batch = row.get("batch")
    _require(batch in (1, 2, 3, 4), tag + f"批次必须是 1~4，当前为 {batch!r}")
    if sch["accept_batch"] == 4:
        _require(batch == 4, tag + "第四批统招高中不得设置第一、二、三批计划")
    else:
        _require(batch in (1, 2, 3), tag + "第三批统招高中不得设置第四批计划")
    category = row.get("category")
    expect = {1: "自主招生", 2: "名额分配", 3: "统招", 4: "统招"}[batch]
    _require(category == expect, tag + f"第 {batch} 批计划类别必须是「{expect}」")
    _require(isinstance(row.get("initial_quota"), int) and row["initial_quota"] >= 0,
             tag + "初始名额必须为非负整数")
    if batch == 2:
        ms = conn.execute("SELECT school_type FROM school WHERE school_id=?",
                          (row.get("middle_school_id"),)).fetchone()
        _require(ms is not None and ms["school_type"] == "middle",
                 tag + "名额分配子计划必须关联初中")
    else:
        _require(row.get("middle_school_id") is None, tag + "仅第二批计划关联初中")
    line = row.get("plan_control_line")
    if line is not None:
        _require(isinstance(line, int) and 0 <= line <= MAX_SCORE,
                 tag + f"计划控制线必须为 0~{MAX_SCORE} 的整数，当前为 {line!r}")
        _require(line >= L, tag + f"计划控制线 {line} 不得低于全市最低控制线 L={L}")


def validate_qualification(conn: sqlite3.Connection, row: dict, where: str = "") -> None:
    tag = f"[qual {where}] "
    sch = conn.execute("SELECT 1 FROM enrollment_plan WHERE year=? AND school_id=? AND batch=1",
                       (row.get("year"), row.get("school_id"))).fetchone()
    _require(sch is not None,
             tag + f"高中 {row.get('school_id')} 当年无第一批自主招生计划，不能发资格")
    stu = conn.execute("SELECT 1 FROM student WHERE student_id=? AND year=?",
                       (row.get("student_id"), row.get("year"))).fetchone()
    _require(stu is not None, tag + f"考生 {row.get('student_id')} 不存在或年度不符")
    _require(row.get("status") in ("有效", "无效"), tag + "资格状态必须是 有效/无效")
    _require(isinstance(row.get("rank_no"), int) and row["rank_no"] >= 1,
             tag + "考核排名必须为正整数")
    # "考核排名校内唯一"由唯一约束与库级体检（check_db_invariants）统一诊断


def validate_preference(conn: sqlite3.Connection, row: dict, where: str = "") -> None:
    tag = f"[pref {where}] "
    batch = row.get("batch")
    _require(batch in (1, 2, 3, 4), tag + f"批次必须是 1~4，当前为 {batch!r}")
    pref_no = row.get("pref_no")
    _require(isinstance(pref_no, int) and 1 <= pref_no <= BATCH_PREF_LIMIT[batch],
             tag + f"第 {batch} 批志愿序号必须为 1~{BATCH_PREF_LIMIT[batch]}，当前为 {pref_no!r}")
    sch = conn.execute("SELECT school_type, accept_batch FROM school WHERE school_id=?",
                       (row.get("target_school_id"),)).fetchone()
    _require(sch is not None, tag + f"志愿目标高中 {row.get('target_school_id')} 不存在")
    _require(sch["school_type"] == "high", tag + "志愿目标必须是高中")
    if batch in (1, 2, 3):
        _require(sch["accept_batch"] == 3, tag + f"第 {batch} 批志愿只能填报第三批统招高中")
    else:
        _require(sch["accept_batch"] == 4, tag + "第四批志愿只能填报第四批统招高中")
    stu = conn.execute("SELECT 1 FROM student WHERE student_id=? AND year=?",
                       (row.get("student_id"), row.get("year"))).fetchone()
    _require(stu is not None, tag + f"考生 {row.get('student_id')} 不存在或年度不符")


# ----------------------------------------------------------------------
# 集合级校验（跨行/跨表规则）
# ----------------------------------------------------------------------

def validate_preference_set(conn: sqlite3.Connection, year: int, student_id: int) -> None:
    """同一考生同一批次：志愿序号必须从 1 连续，且不得重复填报同一高中。
    （志愿空缺与序号连续性约定：序号必须连续，录入时即拒绝跳号。）"""
    rows = conn.execute(
        "SELECT batch, pref_no, target_school_id FROM preference "
        "WHERE year=? AND student_id=? ORDER BY batch, pref_no",
        (year, student_id)).fetchall()
    seen_by_batch: dict[int, set[int]] = {}
    for r in rows:
        b = r["batch"]
        nos = seen_by_batch.setdefault(b, set())
        _require(r["pref_no"] not in nos,
                 f"[考生 {student_id} 第 {b} 批] 志愿序号 {r['pref_no']} 重复")
        nos.add(r["pref_no"])
    for b, nos in seen_by_batch.items():
        expect = set(range(1, len(nos) + 1))
        _require(nos == expect,
                 f"[考生 {student_id} 第 {b} 批] 志愿序号必须从 1 连续，当前为 {sorted(nos)}")


def validate_plan_split(conn: sqlite3.Connection, year: int, L: int) -> dict:
    """核对每所高中当年计划切分与总计划一致（FR-02）：
    * 第三批高中：第一批合计 = round(total×10%)（获批自招时，否则 0）；
                  第二批各初中分配之和 = round(total×50%)；第三批 = 差额
    * 第四批高中：只有第四批统招 = total
    返回核对摘要；失败抛 ValidationError。
    """
    summary = {"checked_schools": 0, "problems": []}
    for syp in conn.execute(
            "SELECT syp.*, s.accept_batch FROM school_year_plan syp "
            "JOIN school s ON s.school_id = syp.school_id WHERE syp.year=?", (year,)).fetchall():
        sid = syp["school_id"]
        total = syp["total_quota"]
        got = {b: 0 for b in (1, 2, 3, 4)}
        for row in conn.execute(
                "SELECT batch, initial_quota FROM enrollment_plan "
                "WHERE year=? AND school_id=?", (year, sid)).fetchall():
            got[row["batch"]] += row["initial_quota"]
        problems = []
        if syp["accept_batch"] == 4:
            if got[4] != total:
                problems.append(f"第四批计划 {got[4]} ≠ 总计划 {total}")
            for b in (1, 2, 3):
                if got[b]:
                    problems.append(f"第四批高中出现了第 {b} 批计划")
        else:
            want_b1 = round_half_up(total * 0.10) if syp["has_self_recruit"] else 0
            want_b2 = round_half_up(total * 0.50)
            want_b3 = total - want_b1 - want_b2
            if got[1] != want_b1:
                problems.append(f"第一批计划 {got[1]} ≠ 约定 {want_b1}（总计划×10%）")
            if got[2] != want_b2:
                problems.append(f"第二批分配之和 {got[2]} ≠ 约定 {want_b2}（总计划×50%）")
            if got[3] != want_b3:
                problems.append(f"第三批计划 {got[3]} ≠ 约定 {want_b3}（总计划扣除一、二批）")
            if got[4]:
                problems.append(f"第三批高中出现了第四批计划 {got[4]} 人")
        summary["checked_schools"] += 1
        for pmsg in problems:
            summary["problems"].append(f"高中 {sid}（year={year}）：{pmsg}")
    if summary["problems"]:
        raise ValidationError("；".join(summary["problems"]))
    return summary


def check_db_invariants(conn: sqlite3.Connection) -> list[str]:
    """库级完整性快速体检（导入后/运行前均可调用），返回问题列表（空列表=通过）。
    重复类检查会列出最多 5 组重复值，便于定位。"""
    problems: list[str] = []

    # 计数类：引用完整性与字段合法性
    count_checks = [
        ("所属初中不存在", "SELECT COUNT(*) FROM student s LEFT JOIN school sc "
                          "ON sc.school_id=s.middle_school_id WHERE sc.school_id IS NULL"),
        ("考生所属学校不是初中", "SELECT COUNT(*) FROM student s JOIN school sc "
                                "ON sc.school_id=s.middle_school_id WHERE sc.school_type<>'middle'"),
        ("志愿目标不存在", "SELECT COUNT(*) FROM preference f LEFT JOIN school sc "
                          "ON sc.school_id=f.target_school_id WHERE sc.school_id IS NULL"),
        ("志愿目标不是高中", "SELECT COUNT(*) FROM preference f JOIN school sc "
                            "ON sc.school_id=f.target_school_id WHERE sc.school_type<>'high'"),
        ("资格引用的考生不存在", "SELECT COUNT(*) FROM self_recruit_qual q LEFT JOIN student st "
                                "ON st.student_id=q.student_id WHERE st.student_id IS NULL"),
        ("计划引用的高中不存在", "SELECT COUNT(*) FROM enrollment_plan p LEFT JOIN school sc "
                                "ON sc.school_id=p.school_id WHERE sc.school_id IS NULL"),
        ("计划所属学校不是高中", "SELECT COUNT(*) FROM enrollment_plan p JOIN school sc "
                                "ON sc.school_id=p.school_id WHERE sc.school_type<>'high'"),
        ("第四批高中存在非第四批计划", "SELECT COUNT(*) FROM enrollment_plan p JOIN school sc "
                                      "ON sc.school_id=p.school_id "
                                      "WHERE sc.accept_batch=4 AND p.batch<>4"),
        ("第三批高中存在第四批计划", "SELECT COUNT(*) FROM enrollment_plan p JOIN school sc "
                                    "ON sc.school_id=p.school_id "
                                    "WHERE sc.accept_batch=3 AND p.batch=4"),
        ("志愿年度与考生年度不一致", "SELECT COUNT(*) FROM preference f JOIN student s "
                                    "ON s.student_id=f.student_id WHERE f.year<>s.year"),
        ("资格年度与考生年度不一致", "SELECT COUNT(*) FROM self_recruit_qual q JOIN student s "
                                    "ON s.student_id=q.student_id WHERE q.year<>s.year"),
        ("志愿序号越界", "SELECT COUNT(*) FROM preference WHERE (batch=1 AND pref_no>1) "
                        "OR (batch=2 AND pref_no>3) OR (batch IN (3,4) AND pref_no>6)"),
        ("非法计划控制线", "SELECT COUNT(*) FROM enrollment_plan WHERE plan_control_line IS NOT NULL "
                          "AND (plan_control_line<0 OR plan_control_line>810)"),
    ]
    for name, sql in count_checks:
        cnt = conn.execute(sql).fetchone()[0]
        if cnt:
            problems.append(f"{name}: {cnt} 条")

    # 重复类：列出样本值
    dup_checks = [
        ("学校名称重复", "school_name",
         "SELECT school_name, COUNT(*) AS c FROM school GROUP BY school_name HAVING c>1"),
        ("同分同序重复（同一年度同一总分内同分序号不唯一）", "year|total_score|tie_no",
         "SELECT year, total_score, tie_no, COUNT(*) AS c FROM student "
         "GROUP BY year, total_score, tie_no HAVING c>1"),
        ("自主招生考核排名重复（校内排名不唯一）", "year|school_id|rank_no",
         "SELECT year, school_id, rank_no, COUNT(*) AS c FROM self_recruit_qual "
         "GROUP BY year, school_id, rank_no HAVING c>1"),
        ("同一考生同批次同志愿序号重复", "year|student_id|batch|pref_no",
         "SELECT year, student_id, batch, pref_no, COUNT(*) AS c FROM preference "
         "GROUP BY year, student_id, batch, pref_no HAVING c>1"),
        ("同一考生同批次重复填报同一高中", "year|student_id|batch|target_school_id",
         "SELECT year, student_id, batch, target_school_id, COUNT(*) AS c FROM preference "
         "GROUP BY year, student_id, batch, target_school_id HAVING c>1"),
        ("招生计划唯一键重复（年度+高中+批次+类别+初中）", "year|school_id|batch|category|middle",
         "SELECT year, school_id, batch, category, middle_school_id, COUNT(*) AS c "
         "FROM enrollment_plan GROUP BY year, school_id, batch, category, middle_school_id HAVING c>1"),
    ]
    for name, key_label, sql in dup_checks:
        rows = conn.execute(sql).fetchall()
        if rows:
            sample = "；".join(str(tuple(r)) for r in rows[:5])
            more = f"（共 {len(rows)} 组）" if len(rows) > 5 else ""
            problems.append(f"{name} [{key_label}]：{sample}{more}")
    return problems
