"""从 CSV 数据目录发布投档输入版本。"""

import argparse

from .app.run_store import SQLiteRunStore, data_root


def main() -> None:
    parser = argparse.ArgumentParser(description="发布投档输入快照")
    parser.add_argument("source", help="包含 manifest.json 和六张 CSV 的目录")
    parser.add_argument("--data-root", default=data_root(), help="模拟运行数据库目录")
    args = parser.parse_args()
    print(SQLiteRunStore(args.data_root).publish_snapshot(args.source))


if __name__ == "__main__":
    main()
