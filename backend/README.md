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

## 第一批自主招生

`backend.admission.calculate_first_batch` 接收规则、以考生编号索引的总分、第一批志愿、自主招生资格及本次运行的计划余额。资格按考生和目标高中匹配，达到控制线后按校内考核排名竞争。返回录取记录、每条已填志愿的处理原因和前后余额、结转后的计划余额及正数结转流水。未单设计划线时采用全市最低控制线。

运行 `python -m pytest tests/test_first_batch.py -q` 可对照仓库固定的 16 人 CSV 和补充场景。第一批算法由 Python 函数调用，SQLite 批次事务及业务 API 属于后续集成。

## 第二批名额分配

`backend.admission.calculate_second_batch` 接收规则、考生总分与同分序号、所属初中、第二批志愿、第一批结束后的计划余额和已录取考生编号。第二批计划填写 `middle_school_id`。按梯度从高到低处理，同一梯度内先处理第 1 志愿，再处理第 2、3 志愿。同轮同子计划按总分降序、同分序号升序。前批或本批已录取者不再处理其余志愿。

只有目标高中给考生所属初中的子计划可以录取该考生。未分配名额、低于计划线和名额用完分别记录原因。批次结束后逐子计划保留转出流水，汇入各自高中第三批余额。使用 `python -m pytest tests/test_second_batch.py -q` 可核对两批衔接、19 条人工推演记录和补充场景。

## 第三、四批统招

`backend.admission.calculate_unified_batch` 的 `batch` 取 3 或 4，输入当前批次的志愿、已校验的考生成绩、前批结束时各计划的余额和前批累计录取的考生编号。统招使用全市最低控制线和对应批次的高中计划。每个梯度依次处理最多 6 个志愿，同轮同计划按总分降序和同分序号升序录取。第三批使用累计结转后的余额，第四批使用原有第四批余额。

返回值沿用 `BatchResult`，包含本批录取、逐志愿处理记录和更新后的计划余额，结转记录为空。纯计算可由 Python 调用。SQLite 批次事务、运行状态查询和 Web 投档接口将在集成阶段接入。

运行 `python -m pytest tests/test_second_batch.py tests/test_unified_batch.py -q` 可核对 16 人样例的完整四批结果，以及第四批第 6 志愿录取等补充场景。

## 验证

从仓库根目录运行后端测试和前端构建：

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
npm.cmd --prefix frontend run build
```
