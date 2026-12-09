"""Python Web 服务的启动入口。"""

from fastapi import FastAPI

app = FastAPI(title="简化广州中考录取模拟系统")


@app.get("/api/health")
def health() -> dict[str, str]:
    """供本地启动和前后端联通检查。"""
    return {"status": "ok"}
