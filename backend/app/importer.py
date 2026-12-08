# -*- coding: utf-8 -*-
"""CSV 批量导入（基础数据管理 FR-01）—— 施旭锋负责。

数据目录约定（由 datagen/generate.py 产出，也可按同格式手工准备）：
    manifest.json            —— 元信息（含 params.L）
    schools.csv              —— school_id,school_name,school_type,accept_batch
    school_year_plans.csv    —— year,school_id,total_quota,has_self_recruit
    plans.csv                —— plan_id,year,school_id,batch,category,initial_quota,
                                plan_control_line,middle_school_id
    students.csv             —— student_id,year,student_name,middle_school_id,
                                total_score,tie_no
    qualifications.csv       —— year,school_id,student_id,status,rank_no
    preferences.csv          —— pref_id,year,student_id,batch,pref_no,target_school_id

导入策略（全有或全无）：
  单事务内按外键依赖顺序 executemany 批量写入，然后对"事务内最终状态"做
  行级校验 + 集合级校验（切分一致性、志愿序号连续性、库级完整性体检）；
  任何一处失败 → 整体回滚（不留部分数据）。成功后登记数据版本（NFR-01）。
"""
from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

from . import dao, validators

# CSV 文件名 → (目标表, 列清单, 行校验函数名)
_FILE_MAP = [
    ("schools.csv",             "school",            ["school_id", "school_name", "school_type", "accept_batch"], "validate_school"),
    ("school_year_plans.csv",   "school_year_plan",  ["year", "school_id", "total_quota", "has_self_recruit"],    "validate_school_year_plan"),
    ("plans.csv",               "enrollment_plan",   ["plan_id", "year", "school_id", "batch", "category", "initial_quota", "plan_control_line", "middle_school_id"], "validate_plan"),
    ("students.csv",            "student",           ["student_id", "year", "student_name", "middle_school_id", "total_score", "tie_no"], "validate_student"),
    ("qualifications.csv",      "self_recruit_qual", ["year", "school_id", "student_id", "status", "rank_no"],    "validate_qualification"),
    ("preferences.csv",         "preference",        ["pref_id", "year", "student_id", "batch", "pref_no", "target_school_id"], "validate_preference"),
]

_INT_COLS = {"school_id", "accept_batch", "year", "total_quota", "has_self_recruit",
             "plan_id", "batch", "initial_quota", "plan_control_line", "middle_school_id",
             "student_id", "total_score", "tie_no", "rank_no", "pref_id", "pref_no",
             "target_school_id"}


def _to_row(cols: list[str], raw: list[str], where: str) -> dict:
    if len(raw) != len(cols):
        raise validators.ValidationError(
            f"[{where}] 列数不符：期望 {len(cols)} 列，实际 {len(raw)} 列")
    row = {}
    for col, val in zip(cols, raw):
        if col in _INT_COLS:
            if val == "" and col in ("accept_batch", "plan_control_line", "middle_school_id"):
                row[col] = None
            else:
                try:
                    row[col] = int(val)
                except ValueError as exc:
                    raise validators.ValidationError(
                        f"[{where}] 字段 {col} 需要整数，当前为 {val!r}") from exc
        else:
            row[col] = val
    return row


def _read_csv(path: Path, cols: list[str], where: str) -> list[list[str]]:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header is None:
            raise validators.ValidationError(f"{path.name} 是空文件")
        actual = [h.strip() for h in header]
        if actual != cols:
            raise validators.ValidationError(
                f"[{where}] 表头不符：期望 {cols}，实际 {actual}")
        return list(reader)


def import_dir(conn: sqlite3.Connection, data_dir: str | Path, *,
               replace: bool = False, validate_split: bool = True) -> dict:
    """导入一个数据目录。任何校验失败抛 ValidationError（整体回滚）。

    replace=False：仅允许导入到空库（防叠加旧数据）；
    replace=True：先清空基础数据表（重新导入同一目录或新数据时使用）。
    """
    d = Path(data_dir)
    manifest_path = d / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    L = manifest.get("params", {}).get("L")
    if L is None:
        raise validators.ValidationError(
            "manifest.json 缺少 params.L（全市最低控制线），计划控制线校验无法进行")
    year = manifest.get("year", 2026)

    has_data = conn.execute(
        "SELECT (SELECT COUNT(*) FROM school)+(SELECT COUNT(*) FROM student)").fetchone()[0]
    if has_data and not replace:
        raise validators.ValidationError(
            "数据库已有基础数据。如需重新导入请使用 replace=True（将清空后重导）")

    # ---- 读取 CSV 并做纯结构解析（列数、整数解析）----
    tables: dict[str, list[dict]] = {}
    parse_errors: list[str] = []
    for fname, table, cols, _vfn in _FILE_MAP:
        path = d / fname
        if not path.exists():
            parse_errors.append(f"缺少数据文件 {fname}")
            continue
        rows = []
        for i, raw in enumerate(_read_csv(path, cols, fname), start=2):  # 第 1 行是表头
            try:
                rows.append(_to_row(cols, raw, f"{fname} 第{i}行"))
            except validators.ValidationError as exc:
                parse_errors.append(str(exc))
        tables[table] = rows
    # 年度一致性：所有带 year 的表必须与 manifest 年度一致（防止混入他年数据）
    for fname, table, cols, _vfn in _FILE_MAP:
        if "year" not in cols:
            continue
        for i, row in enumerate(tables.get(table, []), start=2):
            if row.get("year") != year:
                parse_errors.append(
                    f"[{fname} 第{i}行] 年度 {row.get('year')!r} 与 manifest 年度 {year} 不一致")
    if parse_errors:
        raise validators.ValidationError(
            f"导入被拒绝，共 {len(parse_errors)} 条解析错误：\n" + "\n".join(parse_errors[:10]))

    # ---- 单事务：先批量写入，再对事务内最终状态全面校验，失败整体回滚 ----
    with dao.transaction(conn):
        if replace:
            # 基础数据变更会使旧运行失效：先清空运行相关表，避免外键阻断
            for table in ("admission_log", "admission_result", "carry_over_flow",
                          "run_student_status", "run_plan_state", "simulation_run"):
                conn.execute(f"DELETE FROM {table}")
            # 按外键依赖的逆序删除（志愿→资格→考生→计划→总计划→学校）
            for _fname, table, _cols, _vfn in reversed(_FILE_MAP):
                conn.execute(f"DELETE FROM {table}")
        counts = {}
        write_error: str | None = None
        # 顺序：学校 → 总计划 → 计划 → 考生 → 资格 → 志愿（满足外键依赖）
        for fname, table, cols, _vfn in _FILE_MAP:
            rows = tables.get(table, [])
            try:
                if rows:
                    sql = (f"INSERT INTO {table}({','.join(cols)}) "
                           f"VALUES({','.join('?' * len(cols))})")
                    conn.executemany(sql, [tuple(r[c] for c in cols) for r in rows])
            except sqlite3.IntegrityError as exc:
                # 约束（主键/唯一/外键）拦截：记录后继续走行级诊断，给出可定位提示
                write_error = f"{fname} 写入被数据库约束拒绝：{exc}"
            counts[table] = len(rows)

        errors: list[str] = list(parse_errors)
        if write_error:
            errors.append(write_error)

        # ---- 行级校验（对事务内最终状态：引用关系、批次规则、控制线等）----
        for fname, table, cols, vfn in _FILE_MAP:
            vfunc = getattr(validators, vfn)
            for i, row in enumerate(tables.get(table, []), start=2):
                where = f"{fname} 第{i}行"
                try:
                    if vfn == "validate_plan":
                        vfunc(conn, row, L, where=where)
                    else:
                        vfunc(conn, row, where=where)
                except validators.ValidationError as exc:
                    errors.append(str(exc))

        # ---- 集合级校验 ----
        if validate_split:
            try:
                validators.validate_plan_split(conn, year=year, L=L)
            except validators.ValidationError as exc:
                errors.append(str(exc))
        try:
            for sid in conn.execute("SELECT DISTINCT year, student_id FROM preference"):
                validators.validate_preference_set(conn, sid["year"], sid["student_id"])
        except validators.ValidationError as exc:
            errors.append(str(exc))
        problems = validators.check_db_invariants(conn)
        if problems:
            errors.append("库级完整性检查失败：" + "；".join(problems))

        if errors:
            head = errors[:10]
            more = f"\n（另有 {len(errors) - 10} 条错误未显示）" if len(errors) > 10 else ""
            raise validators.ValidationError(
                f"导入被拒绝，共 {len(errors)} 条校验错误：\n" + "\n".join(head) + more)

        version = dao.register_data_version(conn, year, note=f"import {d.name}")

    return {"counts": counts, "data_version": version, "L": L,
            "profile_name": manifest.get("profile_name", "")}


def export_table_csv(conn: sqlite3.Connection, table: str, out_path: str | Path) -> None:
    """把表导出为 CSV（调试/核对用）。表名使用白名单，避免拼接任意 SQL。"""
    allowed = {"school", "school_year_plan", "enrollment_plan", "student",
               "self_recruit_qual", "preference", "simulation_run",
               "run_student_status", "run_plan_state", "admission_result",
               "admission_log", "carry_over_flow", "data_version_registry"}
    if table not in allowed:
        raise validators.ValidationError(f"不允许导出表 {table!r}")
    cur = conn.execute(f"SELECT * FROM {table}")
    cols = [c[0] for c in cur.description]
    # utf-8-sig：导出文件带 BOM，Excel 直接打开中文不乱码
    with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(cols)
        writer.writerows(cur.fetchall())
