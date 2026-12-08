# -*- coding: utf-8 -*-
"""基础数据单条管理（FR-01：录入、修改、删除 + 校验）—— 施旭锋负责。

批量导入见 importer.py；本模块补齐"修改"路径，供界面/命令行逐条维护：
    insert_row / update_row / delete_row

所有写操作均：
* 复用 validators 的逐行校验（非法引用、分数越界、批次规则、控制线等）；
* 在 dao.transaction 内完成，失败整体回滚（不留半条脏数据）；
* 唯一/外键等数据库约束错误转换为可直接展示的 ValidationError；
* 志愿变动后校验"同一考生同批次序号从 1 连续"，删除志愿时自动压缩序号。
"""
from __future__ import annotations

import sqlite3

from . import dao, validators

ValidationError = validators.ValidationError

# 表 → (可写列, 行校验函数, 主键列)
_SPECS: dict[str, dict] = {
    "school": {
        "columns": ["school_id", "school_name", "school_type", "accept_batch"],
        "validator": "validate_school",
        "key": ("school_id",),
    },
    "school_year_plan": {
        "columns": ["year", "school_id", "total_quota", "has_self_recruit"],
        "validator": "validate_school_year_plan",
        "key": ("year", "school_id"),
    },
    "enrollment_plan": {
        "columns": ["plan_id", "year", "school_id", "batch", "category",
                    "initial_quota", "plan_control_line", "middle_school_id"],
        "validator": "validate_plan",
        "key": ("plan_id",),
    },
    "student": {
        "columns": ["student_id", "year", "student_name", "middle_school_id",
                    "total_score", "tie_no"],
        "validator": "validate_student",
        "key": ("student_id",),
    },
    "self_recruit_qual": {
        "columns": ["year", "school_id", "student_id", "status", "rank_no"],
        "validator": "validate_qualification",
        "key": ("year", "school_id", "student_id"),
    },
    "preference": {
        "columns": ["pref_id", "year", "student_id", "batch", "pref_no", "target_school_id"],
        "validator": "validate_preference",
        "key": ("pref_id",),
    },
}


def _spec(table: str) -> dict:
    if table not in _SPECS:
        raise ValidationError(f"不支持的数据表 {table!r}；可管理：{', '.join(_SPECS)}")
    return _SPECS[table]


def _validate(conn: sqlite3.Connection, table: str, row: dict, L: int | None) -> None:
    spec = _spec(table)
    unknown = set(row) - set(spec["columns"])
    if unknown:
        raise ValidationError(f"[{table}] 未知字段：{', '.join(sorted(unknown))}")
    func = getattr(validators, spec["validator"])
    if table == "enrollment_plan":
        if L is None and row.get("plan_control_line") is not None:
            raise ValidationError(
                "[enrollment_plan] 设置计划控制线必须同时提供全市最低控制线 L，"
                "以校验“计划控制线不得低于 L”")
        func(conn, row, L if L is not None else 0)
    else:
        func(conn, row)


def _insert_sql(table: str, row: dict) -> tuple[str, list]:
    cols = [c for c in _spec(table)["columns"] if c in row]
    if not cols:
        raise ValidationError(f"[{table}] 没有可写入的字段")
    sql = (f"INSERT INTO {table}({','.join(cols)}) "
           f"VALUES({','.join('?' * len(cols))})")
    return sql, [row[c] for c in cols]


def insert_row(conn: sqlite3.Connection, table: str, row: dict, *,
               L: int | None = None, check_split: bool = False) -> int:
    """录入一条基础数据；校验失败或约束冲突整体拒绝。返回主键（自增时为 lastrowid）。"""
    _validate(conn, table, row, L)
    sql, values = _insert_sql(table, row)
    with dao.transaction(conn):
        try:
            cur = conn.execute(sql, values)
        except sqlite3.IntegrityError as exc:
            raise ValidationError(f"[{table}] 写入被数据库约束拒绝：{exc}") from exc
        if table == "preference":
            validators.validate_preference_set(conn, row["year"], row["student_id"])
        if table == "enrollment_plan" and check_split:
            if L is None:
                raise ValidationError("[enrollment_plan] 切分核对需要提供全市最低控制线 L")
            validators.validate_plan_split(conn, row["year"], L)
        return cur.lastrowid if cur.lastrowid is not None else 0


def _fetch(conn: sqlite3.Connection, table: str, keys: dict) -> dict:
    spec = _spec(table)
    key_cols = spec["key"]
    missing = [k for k in key_cols if k not in keys]
    if missing:
        raise ValidationError(f"[{table}] 缺少定位主键：{', '.join(missing)}")
    where = " AND ".join(f"{k}=?" for k in key_cols)
    row = conn.execute(f"SELECT * FROM {table} WHERE {where}",
                       [keys[k] for k in key_cols]).fetchone()
    if row is None:
        raise ValidationError(f"[{table}] 记录不存在：{keys}")
    data = dict(row)
    # 只保留可写列（自增 id 等内部列不参与整行校验）
    return {k: data[k] for k in spec["columns"] if k in data}


def update_row(conn: sqlite3.Connection, table: str, keys: dict, changes: dict, *,
               L: int | None = None, check_split: bool = False) -> int:
    """修改一条基础数据：以"合并后的整行"重新校验，非法修改整体回滚。"""
    spec = _spec(table)
    unknown = set(changes) - set(spec["columns"])
    if unknown:
        raise ValidationError(f"[{table}] 未知字段：{', '.join(sorted(unknown))}")
    if not changes:
        return 0
    with dao.transaction(conn):
        current = _fetch(conn, table, keys)
        merged = {**current, **changes}
        _validate(conn, table, merged, L)
        where = " AND ".join(f"{k}=?" for k in spec["key"])
        set_sql = ", ".join(f"{k}=?" for k in changes)
        try:
            cur = conn.execute(f"UPDATE {table} SET {set_sql} WHERE {where}",
                               [changes[k] for k in changes] +
                               [keys[k] for k in spec["key"]])
        except sqlite3.IntegrityError as exc:
            raise ValidationError(f"[{table}] 修改被数据库约束拒绝：{exc}") from exc
        if table == "preference":
            validators.validate_preference_set(conn, merged["year"], merged["student_id"])
            if (current["year"], current["student_id"]) != (merged["year"], merged["student_id"]):
                validators.validate_preference_set(conn, current["year"], current["student_id"])
        if table == "enrollment_plan" and check_split:
            if L is None:
                raise ValidationError("[enrollment_plan] 切分核对需要提供全市最低控制线 L")
            validators.validate_plan_split(conn, merged["year"], L)
        return cur.rowcount


def delete_row(conn: sqlite3.Connection, table: str, keys: dict) -> int:
    """删除一条基础数据；被其他数据引用时拒绝并给出原因。
    删除志愿后自动压缩同批次序号，保证序号从 1 连续。"""
    spec = _spec(table)
    with dao.transaction(conn):
        current = _fetch(conn, table, keys)
        where = " AND ".join(f"{k}=?" for k in spec["key"])
        try:
            cur = conn.execute(f"DELETE FROM {table} WHERE {where}",
                               [keys[k] for k in spec["key"]])
        except sqlite3.IntegrityError as exc:
            raise ValidationError(
                f"[{table}] 删除被拒绝：记录被其他数据引用（{exc}）") from exc
        if table == "preference":
            _compact_preferences(conn, current["year"], current["student_id"], current["batch"])
            validators.validate_preference_set(conn, current["year"], current["student_id"])
        return cur.rowcount


def _compact_preferences(conn: sqlite3.Connection, year: int, student_id: int, batch: int) -> None:
    rows = conn.execute(
        "SELECT pref_id, pref_no FROM preference "
        "WHERE year=? AND student_id=? AND batch=? ORDER BY pref_no",
        (year, student_id, batch)).fetchall()
    for expect, r in enumerate(rows, start=1):
        if r["pref_no"] != expect:
            conn.execute("UPDATE preference SET pref_no=? WHERE pref_id=?",
                         (expect, r["pref_id"]))
