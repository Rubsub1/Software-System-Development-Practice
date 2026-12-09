# Python 后端

开发环境使用 Python 3.14，Web 服务由 FastAPI 和 Uvicorn 启动。SQLite 使用 Python 自带的 `sqlite3`。

## 本地运行

从仓库根目录执行。已有 `.venv` 时，从安装依赖开始。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app
```

访问 [健康检查](http://127.0.0.1:8000/api/health) 应返回 `{"status":"ok"}`。访问 [接口文档](http://127.0.0.1:8000/docs) 可查看已提供的接口。

另开 PowerShell 窗口启动前端。公共骨架使用 Node.js 24、npm 11 和 Vite + TypeScript。

```powershell
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run dev
```

打开 Vite 提示的本地地址。页面通过开发代理访问后端，服务可用时显示“后端已连接”。

## 投档输入与输出

`RuleParameters` 保存全市最低控制线 L、第一梯度线 G1 和梯度间隔 Δ。三者为整数，`0 ≤ L ≤ G1 ≤ 810`，Δ 默认为 40 且必须大于 0。`RunRequest` 将规则关联到字符串形式的运行编号和固定数据版本。它是 Python 模块内部的约定，业务 HTTP 接口随运行服务实现。

```python
from backend.contracts import RuleParameters, RunRequest

request = RunRequest(
    run_id="sample-run",
    data_version="sample-version",
    rules=RuleParameters(minimum_score=492, first_gradient=700),
)
```

| 输入 | 主要字段 |
| --- | --- |
| 考生 | 考生编号、总分、同分序号、所属初中 |
| 志愿 | 考生、批次、原志愿序号、目标高中 |
| 招生计划 | 计划编号、目标高中、批次、名额、控制线（可空）；第二批含所属初中 |
| 自主招生资格 | 考生、目标高中、有效状态、校内考核排名 |

投档结果按运行编号查询。录取记录包含考生、计划、批次、志愿和投档顺序。处理记录包含梯度（第一批为空）、余额及录取或跳过原因。计划快照列出初始数、转入、转出、已录取和剩余名额。结转流水可追溯来源计划、同校第三批目标计划和数量。小数据及人工预期见 [阶段二成果](../阶段成果/02-建模与预测试/README.md)。

## 验证

从仓库根目录运行后端测试和前端构建：

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
npm.cmd --prefix frontend run build
```
