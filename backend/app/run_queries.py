"""投档结果只读查询。"""

import csv
import io
import json
import sqlite3
from dataclasses import dataclass

from . import dao


@dataclass(frozen=True, slots=True)
class AdmissionFilter:
    school_id: int | None = None
    middle_school_id: int | None = None
    batch: int | None = None
    plan_id: int | None = None


_ADMISSION_COLUMNS = (
    "student_id", "student_name", "middle_school_id", "middle_school_name",
    "school_id", "school_name", "plan_id", "batch", "pref_no",
    "total_score", "tie_no", "admit_order",
)


def admission_rows(
    conn: sqlite3.Connection, run_id: int, filters: AdmissionFilter,
    *, limit: int = -1, offset: int = 0,
) -> sqlite3.Cursor:
    sql = """
        SELECT a.student_id, s.student_name, s.middle_school_id, m.school_name AS middle_school_name,
               p.school_id, h.school_name, a.plan_id, a.batch, a.pref_no,
               a.total_score, a.tie_no, a.admit_order
        FROM admission_result a
        JOIN student s ON s.student_id = a.student_id
        JOIN enrollment_plan p ON p.plan_id = a.plan_id
        JOIN school h ON h.school_id = p.school_id
        JOIN school m ON m.school_id = s.middle_school_id
        WHERE a.run_id = ?
    """
    params = [run_id]
    for column, value in (
        ("p.school_id", filters.school_id), ("s.middle_school_id", filters.middle_school_id),
        ("a.batch", filters.batch), ("a.plan_id", filters.plan_id),
    ):
        if value is not None:
            sql += f" AND {column} = ?"
            params.append(value)
    return conn.execute(
        sql + " ORDER BY a.batch, a.plan_id, a.admit_order LIMIT ? OFFSET ?", (*params, limit, offset),
    )


def admissions_csv(conn: sqlite3.Connection, run_id: int, filters: AdmissionFilter) -> bytes:
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(_ADMISSION_COLUMNS)
    for row in admission_rows(conn, run_id, filters):
        record = list(row)
        for index in (1, 3, 5):
            text = record[index]
            if text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@")):
                record[index] = "'" + text
        writer.writerow(record)
    return out.getvalue().encode("utf-8-sig")


def statistics(conn: sqlite3.Connection, run_id: int) -> dict:
    summary = dao.run_summary(conn, run_id)
    params = json.loads(summary.pop("run")["params_json"])
    schools = conn.execute("""
        SELECT st.school_id, s.school_name, SUM(st.initial_quota) AS initial_quota,
               SUM(st.admitted_count) AS admitted_count, SUM(st.remaining_quota) AS remaining_quota,
               CASE WHEN SUM(st.initial_quota) > 0
                    THEN ROUND(100.0 * SUM(st.admitted_count) / SUM(st.initial_quota), 2)
               END AS completion_rate
        FROM run_plan_state st JOIN school s ON s.school_id = st.school_id
        WHERE st.run_id = ? GROUP BY st.school_id ORDER BY st.school_id
    """, (run_id,))
    summary["schools"] = [dict(row) for row in schools]
    summary["score_distribution"] = dao.score_distribution(conn, run_id, width=params["delta"])
    return summary


def explain_student(conn: sqlite3.Connection, run_id: int, student_id: int) -> dict:
    trace = dao.student_trace(conn, run_id, student_id)
    run = conn.execute("SELECT status, params_json FROM simulation_run WHERE run_id=?", (run_id,)).fetchone()
    minimum = json.loads(run["params_json"])["L"]
    if trace["admission"]:
        reason = None
    elif run["status"] != "已完成":
        reason = "pending"
    elif trace["status"]["total_score"] < minimum:
        reason = "below_city_line"
    elif not trace["prefs"]:
        reason = "no_preferences"
    else:
        reason = "no_admission"
    trace["unadmitted_reason"] = reason
    for log in trace["logs"]:
        value = log["balance_snapshot"]
        log["balance_snapshot"] = json.loads(value) if value is not None else None
    return trace
