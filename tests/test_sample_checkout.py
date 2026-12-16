"""仓库固定样例在不同 Git 换行设置下应发布为同一版本。"""

import hashlib
import json
from contextlib import closing
from pathlib import Path

from backend.app import dao, importer
from backend.app.run_store import SQLiteRunStore
from backend.datagen.generate import CSV_FILES
from backend.verify.conservation_check import verify_data_files


SAMPLE = Path(__file__).resolve().parents[1] / "data" / "small"


def test_checked_out_sample_matches_manifest_and_lf_version(tmp_path_factory):
    manifest = json.loads((SAMPLE / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["sha256"]) == set(CSV_FILES)
    with closing(dao.connect(":memory:")) as conn:
        dao.init_db(conn)
        importer.import_dir(conn, SAMPLE)
        report = verify_data_files(conn, SAMPLE)
        assert report["ok"], report

    # 版本指纹还包含 manifest.json，其换行变化也会产生不同的版本号。
    expected = hashlib.sha256()
    for name in ("manifest.json", *CSV_FILES):
        content = (SAMPLE / name).read_bytes().replace(b"\r\n", b"\n")
        expected.update(hashlib.sha256(content).digest())
    store = SQLiteRunStore(tmp_path_factory.mktemp("eol"))
    assert store.publish_snapshot(SAMPLE) == "sha256-" + expected.hexdigest()
