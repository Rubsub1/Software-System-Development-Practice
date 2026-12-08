# -*- coding: utf-8 -*-
"""数据库初始化脚本（施旭锋：小数据与初始化交付物）。

用法：
    python -m db.init_db --db data/db/app.db                  # 仅建库（表/触发器/索引/视图）
    python -m db.init_db --db data/db/app.db --import-dir data/small
    python -m db.init_db --db data/db/app.db --import-dir data/small --replace
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):  # 允许直接以脚本方式运行
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import dao, importer  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="初始化 SQLite 数据库（建表+可选导入）")
    ap.add_argument("--db", required=True, help="SQLite 数据库文件路径")
    ap.add_argument("--import-dir", help="可选：导入该目录下的 CSV 数据")
    ap.add_argument("--replace", action="store_true", help="导入前清空已有基础数据")
    ap.add_argument("--skip-import-if-data", action="store_true",
                    help="已有基础数据时跳过导入（容器重启/持久化卷复用场景）")
    args = ap.parse_args(argv)

    conn = dao.connect(args.db)
    dao.init_db(conn)
    print(f"[init_db] 表/触发器/索引/视图就绪：{args.db}")
    if args.import_dir:
        has_data = conn.execute("SELECT COUNT(*) FROM school").fetchone()[0]
        if has_data and args.skip_import_if_data and not args.replace:
            print(f"[init_db] 已有基础数据（{has_data} 所学校），跳过导入")
        else:
            result = importer.import_dir(conn, args.import_dir, replace=args.replace)
            print(f"[init_db] 导入完成：{result['counts']}")
            print(f"[init_db] 数据版本：{result['data_version']}（L={result['L']}）")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
