# -*- coding: utf-8 -*-
"""大规模数据验证：守恒与唯一性核对 CLI（施旭锋验收项）。

对数据库中的运行结果做全面不变量核对（与 pytest 共用 dao.conservation_report），
额外核对数据版本指纹与统计-明细一致性。适合在 15 万考生完整投档后运行。

用法：
    python -m verify.conservation_check --db data/db/app.db                 # 核对全部运行
    python -m verify.conservation_check --db data/db/app.db --run-id 1      # 指定运行
    python -m verify.conservation_check --db data/db/app.db --json          # 机器可读输出

退出码：0 = 全部通过；1 = 存在违反项。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import dao, validators  # noqa: E402

_COUNT_TABLES = {
    "schools": "school",
    "school_year_plans": "school_year_plan",
    "plans": "enrollment_plan",
    "students": "student",
    "qualifications": "self_recruit_qual",
    "preferences": "preference",
}


def verify_data_files(conn, data_dir: Path) -> dict:
    """对照 manifest 核对数据总量与 CSV 指纹（大规模数据验证）。"""
    manifest_path = data_dir / "manifest.json"
    if not manifest_path.exists():
        return {"ok": False, "error": f"缺少 {manifest_path}"}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = manifest.get("row_counts", {})
    counts = {name: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
              for name, table in _COUNT_TABLES.items()}
    count_mismatch = {
        name: {"expected": expected[name], "actual": counts[name]}
        for name in counts
        if name in expected and expected[name] != counts[name]
    }
    sha = {}
    for name, exp in manifest.get("sha256", {}).items():
        path = data_dir / name
        actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
        sha[name] = {"expected": exp, "actual": actual, "ok": actual == exp}
    return {
        "data_dir": str(data_dir),
        "counts": counts,
        "count_mismatch": count_mismatch,
        "sha256": sha,
        "ok": not count_mismatch and all(v["ok"] for v in sha.values()),
    }


def verify(conn, run_id: int | None, data_dir: str | Path | None = None) -> dict:
    rep = dao.conservation_report(conn, run_id)
    # 基础数据体检（唯一性、引用关系）
    rep["base_invariants"] = validators.check_db_invariants(conn)
    # 数据版本指纹与登记表一致（运行期间输入未被静默改动）
    fp = dao.fingerprint(conn)
    rows = conn.execute("SELECT version, fingerprint FROM data_version_registry").fetchall()
    rep["current_fingerprint"] = fp
    rep["registered_versions"] = [dict(r) for r in rows]
    rep["fingerprint_registered"] = any(r["fingerprint"] == fp for r in rows)
    # 运行记录引用的版本仍然登记在册
    rep["runs_reference_unknown_version"] = [dict(r) for r in conn.execute(
        "SELECT run_id, data_version FROM simulation_run r "
        "WHERE NOT EXISTS (SELECT 1 FROM data_version_registry v "
        "                  WHERE v.version = r.data_version)")]

    ok = (rep["ok"] and not rep["base_invariants"]
          and rep["fingerprint_registered"]
          and not rep["runs_reference_unknown_version"])
    if data_dir is not None:
        rep["data_files"] = verify_data_files(conn, Path(data_dir))
        ok = ok and rep["data_files"]["ok"]
    rep["ok"] = ok
    return rep


def _fmt(rep: dict) -> str:
    lines = []
    head = "【守恒核对报告】" + (f"运行 {rep['run_id']}" if rep["run_id"] else "全部运行")
    lines.append(head)
    lines.append("-" * 46)
    for row in rep["conservation_by_run"]:
        # 结转是校内转移：Σ初始名额 应等于 Σ(已录取+余额)；转入与转出应相抵
        supply = row["initial_total"]
        used = row["admitted_total"] + row["remaining_total"]
        mark = "OK" if supply == used else "FAIL"
        lines.append(
            f"运行{row['run_id']}: 计划{row['plans']}条 初始{row['initial_total']} "
            f"转入{row['transferred_total']} 转出{row['transferred_out_total']} "
            f"已录{row['admitted_total']} 余额{row['remaining_total']} "
            f"-> 初始{supply} vs 已录+余额{used} [{mark}]")
    checks = [
        ("计划已录取数与明细一致", "plan_admitted_mismatch"),
        ("考生冗余状态(是否录取)同步", "status_flag_mismatch"),
        ("考生冗余状态(批次/学校)同步", "status_detail_mismatch"),
        ("结转转入数与流水一致", "transfer_mismatch"),
        ("结转转出数与流水一致", "transfer_out_mismatch"),
        ("转入与转出总量平衡", "transfer_balance"),
        ("按运行名额守恒", "conservation_violation"),
        ("计划初始名额与年度总计划一致", "plan_total_mismatch"),
        ("无重复录取", "duplicate_admission"),
    ]
    for label, key in checks:
        bad = rep[key]
        status = "通过" if not bad else f"异常 {len(bad)} 条 -> {bad[:3]}"
        lines.append(f"{label}: {status}")
    lines.append("基础数据体检（引用/唯一性）: "
                 + ("通过" if not rep["base_invariants"]
                    else "异常 " + "；".join(rep["base_invariants"])))
    lines.append(f"数据版本指纹: {rep['current_fingerprint']} "
                 + ("已登记" if rep["fingerprint_registered"] else "未登记"))
    lines.append("运行引用未知版本: "
                 + ("无" if not rep["runs_reference_unknown_version"]
                    else str(rep["runs_reference_unknown_version"])))
    if "data_files" in rep:
        df = rep["data_files"]
        if "error" in df:
            lines.append(f"数据文件核对: 失败 {df['error']}")
        else:
            lines.append("数据文件行数核对: "
                         + ("与 manifest 一致" if not df["count_mismatch"]
                            else "不一致 " + str(df["count_mismatch"])))
            bad_sha = {k: v for k, v in df["sha256"].items() if not v["ok"]}
            lines.append("数据文件 SHA256 核对: "
                         + ("与 manifest 一致" if not bad_sha else "不一致 " + str(bad_sha)))
    lines.append("-" * 46)
    lines.append("结论: " + ("全部通过" if rep["ok"] else "存在违反项"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="守恒与唯一性核对（大规模验证）")
    ap.add_argument("--db", required=True, help="SQLite 数据库路径")
    ap.add_argument("--run-id", type=int, default=None, help="仅核对该运行（缺省=全部）")
    ap.add_argument("--data-dir", help="可选：数据目录（对照 manifest 核对行数与 SHA256）")
    ap.add_argument("--json", action="store_true", help="输出 JSON（供界面/CI 使用）")
    args = ap.parse_args(argv)

    conn = dao.connect(args.db)
    dao.init_db(conn)  # 幂等：确保核对视图存在
    rep = verify(conn, args.run_id, args.data_dir)
    conn.close()
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(_fmt(rep))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
