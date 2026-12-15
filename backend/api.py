"""模拟运行、结果查询与文件导出接口。"""

import json
import sqlite3
from dataclasses import asdict
from typing import Annotated, cast

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .app import dao, run_queries
from .app.run_store import SQLiteRunStore
from .contracts import RuleParameters, RunRequest
from .runs import AdmissionService, Batch, RunConflict, RunNotFound
from .statistics_export import statistics_workbook


class RuleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    L: int = Field(ge=0, le=810)
    G1: int = Field(ge=0, le=810)
    delta: int = Field(default=40, gt=0)


class CreateRunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str
    data_version: str
    rules: RuleInput


def admission_filters(
    school_id: Annotated[int | None, Query(ge=1)] = None,
    middle_school_id: Annotated[int | None, Query(ge=1)] = None,
    batch: Annotated[int | None, Query(ge=1, le=4)] = None,
    plan_id: Annotated[int | None, Query(ge=1)] = None,
) -> run_queries.AdmissionFilter:
    return run_queries.AdmissionFilter(school_id, middle_school_id, batch, plan_id)


Filters = Annotated[run_queries.AdmissionFilter, Depends(admission_filters)]


def create_app(store: SQLiteRunStore) -> FastAPI:
    service = AdmissionService(store)
    app = FastAPI(title="简化广州中考公办高中录取模拟系统")

    @app.exception_handler(RunNotFound)
    async def not_found(_request: Request, error: RunNotFound) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=404)

    @app.exception_handler(RunConflict)
    async def conflict(_request: Request, error: RunConflict) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(sqlite3.OperationalError)
    async def database_error(_request: Request, error: sqlite3.OperationalError) -> JSONResponse:
        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return JSONResponse(
                {"detail": "该数据版本正在写入，请稍后重试同一请求。"},
                status_code=503, headers={"Retry-After": "2"},
            )
        raise error

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/data-versions")
    def data_versions() -> list[dict]:
        return store.list_snapshots()

    @app.post("/api/runs")
    def create_run(data: CreateRunInput) -> dict:
        try:
            rules = RuleParameters(data.rules.L, data.rules.G1, data.rules.delta)
            return store.create_run(RunRequest(data.run_id, data.data_version, rules))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.get("/api/runs/{run_id}")
    def progress(run_id: str) -> dict:
        return store.get_progress(run_id)

    @app.post("/api/runs/{run_id}/batches/{batch}")
    def run_batch(run_id: str, batch: Annotated[int, Path(ge=1, le=4)]) -> dict:
        return asdict(service.execute_batch(run_id, cast(Batch, batch)))

    @app.post("/api/runs/{run_id}/execute")
    def run_full(run_id: str) -> dict:
        service.execute_full(run_id)
        return store.get_progress(run_id)

    @app.get("/api/runs/{run_id}/admissions")
    def admissions(
        run_id: str, filters: Filters,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict:
        with store.open_run(run_id) as (conn, internal_id):
            rows = run_queries.admission_rows(conn, internal_id, filters, limit=limit + 1, offset=offset)
            items = [dict(row) for row in rows]
        return {"items": items[:limit], "next_offset": offset + limit if len(items) > limit else None}

    @app.get("/api/runs/{run_id}/admissions.csv")
    def export_admissions(run_id: str, filters: Filters) -> Response:
        with store.open_run(run_id) as (conn, internal_id):
            data = run_queries.admissions_csv(conn, internal_id, filters)
        return Response(
            content=data, media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="admissions.csv"'},
        )

    @app.get("/api/runs/{run_id}/plans")
    def plans(run_id: str, filters: Filters) -> list[dict]:
        criteria = {name: value for name, value in asdict(filters).items() if value is not None}
        with store.open_run(run_id) as (conn, internal_id):
            return [
                plan for plan in dao.stats_for_run(conn, internal_id)
                if all(plan[name] == value for name, value in criteria.items())
            ]

    @app.get("/api/runs/{run_id}/transfers")
    def transfers(run_id: str) -> list[dict]:
        with store.open_run(run_id) as (conn, internal_id):
            flows = dao.carry_over_state(conn, internal_id)
        for flow in flows:
            details = flow.pop("detail_json")
            flow["details"] = json.loads(details) if details is not None else None
        return flows

    @app.get("/api/runs/{run_id}/statistics")
    def statistics(run_id: str) -> dict:
        with store.open_run(run_id) as (conn, internal_id), conn:
            conn.execute("BEGIN")
            return run_queries.statistics(conn, internal_id)

    @app.get("/api/runs/{run_id}/statistics.xlsx", response_class=Response)
    def export_statistics(run_id: str) -> Response:
        with store.open_run(run_id) as (conn, internal_id), conn:
            conn.execute("BEGIN")
            run = conn.execute("""
                SELECT status, data_version, params_json,
                       (SELECT COUNT(*) FROM committed_batch WHERE run_id = r.run_id) AS batches
                FROM simulation_run r WHERE run_id = ?
            """, (internal_id,)).fetchone()
            if run["status"] != "已完成" or run["batches"] != 4:
                raise RunConflict("请先完成四批投档，再导出统计结果。")
            totals = run_queries.statistics(conn, internal_id)
            plans = dao.stats_for_run(conn, internal_id)
        # 在释放读事务后生成文件，避免长时间占用数据库。
        return Response(
            statistics_workbook(run_id, run["data_version"], json.loads(run["params_json"]), totals, plans),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="statistics.xlsx"'},
        )

    @app.get("/api/runs/{run_id}/students/{student_id}")
    def student_trace(run_id: str, student_id: Annotated[int, Path(ge=1)]) -> dict:
        with store.open_run(run_id) as (conn, internal_id), conn:
            conn.execute("BEGIN")
            try:
                result = run_queries.explain_student(conn, internal_id, student_id)
            except dao.DAOError as error:
                raise RunNotFound(str(error)) from error
            result["status"]["run_id"] = run_id
            if result["admission"] is not None:
                result["admission"]["run_id"] = run_id
            return result

    return app
