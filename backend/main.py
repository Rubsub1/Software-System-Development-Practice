"""Python Web 服务的启动入口。"""

from pathlib import Path

from fastapi.staticfiles import StaticFiles

from .api import create_app
from .app.run_store import SQLiteRunStore, data_root

app = create_app(SQLiteRunStore(data_root()))

frontend_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if (frontend_dist / "index.html").is_file():
    app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="frontend")
