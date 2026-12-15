"""固定输入版本与 SQLite 批次事务。"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from ..admission import BatchResult, Plan, RankedPreference, Reason, SelfRecruitQualification, StudentScore
from ..contracts import RuleParameters, RunRequest
from ..runs import Batch, BatchInput, BatchProgress, RunConflict, RunNotFound
from . import dao, importer

_INPUTS = {
    "schools.csv": "school",
    "school_year_plans.csv": "school_year_plan",
    "plans.csv": "enrollment_plan",
    "students.csv": "student",
    "qualifications.csv": "self_recruit_qual",
    "preferences.csv": "preference",
}
_SNAPSHOT_SCHEMA = """
CREATE TABLE snapshot_info (
    version TEXT PRIMARY KEY,
    year INTEGER NOT NULL,
    manifest_json TEXT NOT NULL
);
CREATE TABLE managed_run (
    run_key TEXT PRIMARY KEY,
    run_id INTEGER NOT NULL UNIQUE REFERENCES simulation_run(run_id)
);
CREATE TABLE committed_batch (
    run_id INTEGER NOT NULL REFERENCES simulation_run(run_id),
    batch INTEGER NOT NULL CHECK (batch BETWEEN 1 AND 4),
    admitted_count INTEGER NOT NULL,
    attempt_count INTEGER NOT NULL,
    transferred_count INTEGER NOT NULL,
    PRIMARY KEY (run_id, batch)
);
"""


def data_root() -> Path:
    return Path(os.environ.get("ADMISSION_DATA_DIR", "data/db/runs"))


class SQLiteRunStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _catalog(self) -> sqlite3.Connection:
        conn = dao.connect(self.root / "catalog.db")
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS run_binding (
                    run_key TEXT PRIMARY KEY,
                    version TEXT NOT NULL,
                    params_json TEXT NOT NULL
                )
            """)
        except BaseException:
            conn.close()
            raise
        return conn

    def _snapshot_path(self, version: str) -> Path:
        if not re.fullmatch(r"sha256-[a-f0-9]{64}", version):
            raise RunNotFound("数据版本不存在。")
        # 文件名用摘要前半段，完整版本号保存在库内，以兼容较深的 Windows 目录。
        return self.root / f"{version[7:39]}.db"

    def list_snapshots(self) -> list[dict]:
        snapshots = []
        for path in sorted(self.root.glob("*.db")):
            if re.fullmatch(r"[a-f0-9]{32}", path.stem):
                with closing(dao.connect(path)) as conn:
                    row = conn.execute("SELECT version, year FROM snapshot_info").fetchone()
                    snapshots.append({"data_version": row["version"], "year": row["year"]})
        return snapshots

    def publish_snapshot(self, source: str | Path) -> str:
        """校验并发布独立的数据库。相同文件内容复用原版本。"""
        self.root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=self.root) as temporary:
            work = Path(temporary)
            fingerprint = hashlib.sha256()
            for filename in ("manifest.json", *_INPUTS):
                stored = work / filename
                shutil.copyfile(Path(source) / filename, stored)
                with stored.open("rb") as stream:
                    fingerprint.update(hashlib.file_digest(stream, "sha256").digest())
            version = "sha256-" + fingerprint.hexdigest()
            destination = self._snapshot_path(version)
            if _snapshot_exists(destination, version):
                return version

            staging = work / "snapshot.db"
            manifest = (work / "manifest.json").read_text(encoding="utf-8")
            year = json.loads(manifest).get("year", 2026)
            with closing(dao.connect(staging)) as conn:
                dao.init_db(conn)
                importer.import_dir(conn, work)
                conn.executescript(_SNAPSHOT_SCHEMA)
                with dao.transaction(conn):
                    conn.execute("INSERT INTO snapshot_info VALUES(?, ?, ?)", (version, year, manifest))
                    for table in _INPUTS.values():
                        for action in ("INSERT", "UPDATE", "DELETE"):
                            conn.execute(f"""
                                CREATE TRIGGER freeze_{table}_{action}
                                BEFORE {action} ON {table}
                                BEGIN SELECT RAISE(ABORT, '已发布的输入版本不可修改'); END
                            """)
                conn.execute("PRAGMA journal_mode = DELETE")
            # 同一个目录内原子发布。目录锁避免并发导入覆盖已有运行。
            with closing(self._catalog()) as catalog, dao.transaction(catalog):
                if not _snapshot_exists(destination, version):
                    staging.replace(destination)
            return version

    def create_run(self, request: RunRequest) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", request.run_id):
            raise ValueError("运行编号须为 1 至 64 个字母、数字、下划线或连字符，且以字母或数字开头。")
        path = self._snapshot_path(request.data_version)
        if not path.is_file():
            raise RunNotFound("数据版本不存在。")
        rules = request.rules
        params = {"L": rules.minimum_score, "G1": rules.first_gradient, "delta": rules.gradient_step}
        binding = (request.data_version, json.dumps(params, sort_keys=True))
        with closing(dao.connect(path)) as conn:
            snapshot = conn.execute("SELECT year FROM snapshot_info WHERE version=?", (request.data_version,)).fetchone()
            if snapshot is None:
                raise RunNotFound("数据版本不存在。")
            year = snapshot["year"]
            with closing(self._catalog()) as catalog, dao.transaction(catalog):
                registered = catalog.execute(
                    "SELECT version, params_json FROM run_binding WHERE run_key=?", (request.run_id,),
                ).fetchone()
                if registered is None:
                    _validate_run_inputs(conn, year, rules)
                    catalog.execute("INSERT INTO run_binding VALUES(?, ?, ?)", (request.run_id, *binding))
                elif tuple(registered) != binding:
                    raise RunConflict("运行编号已绑定其他数据版本或规则参数。")
            # 进程在登记后中断时，同一请求可以继续初始化运行。
            with dao.transaction(conn):
                row = conn.execute("SELECT run_id FROM managed_run WHERE run_key=?", (request.run_id,)).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT OR IGNORE INTO data_version_registry(version, fingerprint, year) VALUES(?,?,?)",
                        (request.data_version, dao.fingerprint(conn), year),
                    )
                    run_id = dao.begin_run(conn, year, params, data_version=request.data_version)
                    conn.execute("INSERT INTO managed_run VALUES(?, ?)", (request.run_id, run_id))
        return self.get_progress(request.run_id)

    @contextmanager
    def open_run(self, run_key: str) -> Iterator[tuple[sqlite3.Connection, int]]:
        with closing(self._catalog()) as catalog:
            binding = catalog.execute("SELECT version FROM run_binding WHERE run_key=?", (run_key,)).fetchone()
        if binding is None:
            raise RunNotFound("运行不存在。")
        path = self._snapshot_path(binding["version"])
        if not path.is_file():
            raise RunNotFound("运行的数据版本文件不存在。")
        with closing(dao.connect(path)) as conn:
            row = conn.execute("SELECT run_id FROM managed_run WHERE run_key=?", (run_key,)).fetchone()
            if row is None:
                raise RunNotFound("运行尚未初始化。请重试创建请求。")
            yield conn, row["run_id"]

    def get_progress(self, run_key: str) -> dict:
        with self.open_run(run_key) as (conn, run_id), conn:
            conn.execute("BEGIN")
            run = conn.execute(
                "SELECT data_version, year, status, params_json, started_at, finished_at "
                "FROM simulation_run WHERE run_id=?", (run_id,),
            ).fetchone()
            rows = conn.execute(
                "SELECT batch, admitted_count, attempt_count, transferred_count "
                "FROM committed_batch WHERE run_id=? ORDER BY batch", (run_id,),
            )
            progress = dict(run)
            progress["rules"] = json.loads(progress.pop("params_json"))
            progress["run_id"] = run_key
            progress["batches"] = [dict(row) for row in rows]
            return progress

    def calculate_and_commit(
        self, run_key: str, batch: Batch, calculate: Callable[[Batch, BatchInput], BatchResult],
    ) -> BatchProgress:
        with self.open_run(run_key) as (conn, run_id), dao.transaction(conn):
            rows = conn.execute(
                "SELECT batch, admitted_count, attempt_count, transferred_count "
                "FROM committed_batch WHERE run_id=? ORDER BY batch", (run_id,),
            ).fetchall()
            completed = {row["batch"]: BatchProgress(**dict(row)) for row in rows}
            if batch in completed:
                return completed[batch]
            if tuple(completed) != tuple(range(1, batch)):
                raise RunConflict(f"请先完成第 {len(completed) + 1} 批。")
            data = _load_batch(conn, run_id, batch)
            result = calculate(batch, data)
            _save_result(conn, run_id, batch, data, result)
            counts = (len(result.admissions), len(result.attempts), sum(t.amount for t in result.transfers))
            conn.execute("INSERT INTO committed_batch VALUES(?,?,?,?,?)", (run_id, batch, *counts))
            if batch == 4:
                dao.finish_run(conn, run_id)
            return BatchProgress(batch, *counts)


def _snapshot_exists(path: Path, version: str) -> bool:
    if not path.is_file():
        return False
    with closing(dao.connect(path)) as conn:
        if conn.execute("SELECT 1 FROM snapshot_info WHERE version=?", (version,)).fetchone() is None:
            raise RunConflict("数据版本文件名冲突，请检查数据目录。")
    return True


def _validate_run_inputs(conn: sqlite3.Connection, year: int, rules: RuleParameters) -> None:
    for table, label in (("student", "考生"), ("enrollment_plan", "招生计划")):
        if conn.execute(f"SELECT 1 FROM {table} WHERE year=? LIMIT 1", (year,)).fetchone() is None:
            raise ValueError(f"年度 {year} 没有{label}数据。")
    too_low = conn.execute("""
        SELECT plan_id FROM enrollment_plan
        WHERE year=? AND batch IN (1, 2) AND plan_control_line < ?
        ORDER BY plan_id LIMIT 1
    """, (year, rules.minimum_score)).fetchone()
    if too_low is not None:
        raise ValueError(f"计划 {too_low['plan_id']} 的控制线低于本次最低控制线。")


def _load_batch(conn: sqlite3.Connection, run_id: int, batch: Batch) -> BatchInput:
    run = conn.execute("SELECT year, params_json, status FROM simulation_run WHERE run_id=?", (run_id,)).fetchone()
    if run["status"] != "运行中":
        raise RunConflict("该运行已结束。")
    year = run["year"]
    params = json.loads(run["params_json"])
    students = {}
    previously_admitted = set()
    for row in conn.execute("""
        SELECT ss.student_id, ss.admitted, s.total_score, s.tie_no, s.middle_school_id
        FROM run_student_status ss JOIN student s ON s.student_id=ss.student_id WHERE ss.run_id=?
    """, (run_id,)):
        student_id = row["student_id"]
        students[student_id] = StudentScore(row["total_score"], row["tie_no"], row["middle_school_id"])
        if row["admitted"]:
            previously_admitted.add(student_id)
    preferences = tuple(RankedPreference(*row) for row in conn.execute("""
        SELECT student_id, target_school_id, pref_no FROM preference WHERE year=? AND batch=?
    """, (year, batch)))
    qualifications = ()
    if batch == 1:
        qualifications = tuple(
            SelfRecruitQualification(row["student_id"], row["school_id"], row["rank_no"], row["status"] == "有效")
            for row in conn.execute("SELECT * FROM self_recruit_qual WHERE year=?", (year,))
        )
    plans = tuple(Plan(*row) for row in conn.execute("""
        SELECT st.plan_id, st.school_id, st.batch, st.remaining_quota, p.plan_control_line, st.middle_school_id
        FROM run_plan_state st JOIN enrollment_plan p ON p.plan_id=st.plan_id WHERE st.run_id=?
    """, (run_id,)))
    return BatchInput(
        RuleParameters(params["L"], params["G1"], params["delta"]),
        students, preferences, plans, frozenset(previously_admitted), qualifications,
    )


def _save_result(
    conn: sqlite3.Connection, run_id: int, batch: Batch, data: BatchInput, result: BatchResult,
) -> None:
    conn.execute(
        "INSERT INTO admission_log(run_id,batch,action) VALUES(?,?,'批次开始')", (run_id, batch),
    )
    conn.executemany("""
        INSERT INTO admission_result(run_id,student_id,plan_id,batch,pref_no,total_score,tie_no,admit_order)
        VALUES(?,?,?,?,?,?,?,?)
    """, (
        (run_id, item.student_id, item.plan_id, batch, item.pref_no,
         data.students[item.student_id].total_score, data.students[item.student_id].tie_no, item.admit_order)
        for item in result.admissions
    ))
    conn.executemany("""
        INSERT INTO admission_log(run_id,batch,grade_group,pref_no,plan_id,student_id,action,reason,balance_snapshot)
        VALUES(?,?,?,?,?,?,?,?,?)
    """, (
        (run_id, batch, item.grade_group, item.pref_no, item.plan_id, item.student_id,
         "录取" if item.reason is Reason.ADMITTED else "跳过", item.reason.value,
         json.dumps({"school_id": item.school_id, "before": item.balance_before, "after": item.balance_after}))
        for item in result.attempts
    ))
    if batch in (1, 2):
        flows = dao.carry_over_from_batch(conn, run_id, batch)
        expected: Counter[int] = Counter()
        for transfer in result.transfers:
            expected[transfer.to_plan_id] += transfer.amount
        if {flow["to_plan_id"]: flow["amount"] for flow in flows} != expected:
            raise dao.DAOError("结转结果与业务计算不一致。")
    remaining = dict(conn.execute("SELECT plan_id, remaining_quota FROM run_plan_state WHERE run_id=?", (run_id,)))
    if remaining != result.remaining_quotas:
        raise dao.DAOError("保存的名额余额与业务计算不一致。")
    conn.execute("INSERT INTO admission_log(run_id,batch,action) VALUES(?,?,'批次结束')", (run_id, batch))
