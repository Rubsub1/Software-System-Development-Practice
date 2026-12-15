"""Python Web 服务的启动入口。"""

from .api import create_app
from .app.run_store import SQLiteRunStore, data_root

app = create_app(SQLiteRunStore(data_root()))
