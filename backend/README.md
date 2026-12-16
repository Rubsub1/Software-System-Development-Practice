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

打开 Vite 提示的本地地址。页面通过开发代理访问后端，读取已发布的数据版本。浏览器运行样例、下载 CSV 和 Docker 启动方式见[本地联调与 Docker 部署](../deploy/README.md)。前端构建完成后，FastAPI 也会从同一地址提供页面及 `/api`。

## 投档输入与输出

`RuleParameters` 保存全市最低控制线 L、第一梯度线 G1 和梯度间隔 Δ。三者为整数，`0 ≤ L ≤ G1 ≤ 810`，Δ 默认为 40 且必须大于 0。`RunRequest` 将规则关联到字符串形式的运行编号和固定数据版本。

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

运行 `python -m pytest tests/test_first_batch.py -q` 可对照仓库固定的 16 人 CSV 和补充场景。

## 第二批名额分配

`backend.admission.calculate_second_batch` 接收规则、考生总分与同分序号、所属初中、第二批志愿、第一批结束后的计划余额和已录取考生编号。第二批计划填写 `middle_school_id`。按梯度从高到低处理，同一梯度内先处理第 1 志愿，再处理第 2、3 志愿。同轮同子计划按总分降序、同分序号升序。前批或本批已录取者不再处理其余志愿。

只有目标高中给考生所属初中的子计划可以录取该考生。未分配名额、低于计划线和名额用完分别记录原因。批次结束后逐子计划保留转出流水，汇入各自高中第三批余额。使用 `python -m pytest tests/test_second_batch.py -q` 可核对两批衔接、19 条人工推演记录和补充场景。

## 第三、四批统招

`backend.admission.calculate_unified_batch` 的 `batch` 取 3 或 4，输入当前批次的志愿、已校验的考生成绩、前批结束时各计划的余额和前批累计录取的考生编号。统招使用全市最低控制线和对应批次的高中计划。每个梯度依次处理最多 6 个志愿，同轮同计划按总分降序和同分序号升序录取。第三批使用累计结转后的余额，第四批使用原有第四批余额。

返回值沿用 `BatchResult`，包含本批录取、逐志愿处理记录和更新后的计划余额，结转记录为空。

运行 `python -m pytest tests/test_second_batch.py tests/test_unified_batch.py -q` 可核对 16 人样例的完整四批结果，以及第四批第 6 志愿录取等补充场景。

## 发布数据并运行样例

固定样例的六份 CSV 和 `manifest.json` 统一使用 LF 换行。清单按文件字节校验，换行差异也会改变版本号。已有工作区可用 `git ls-files --eol data/small` 检查，七个文件都应显示 `w/lf`。如果仍为 `w/crlf`，请先保留本地修改，在干净检出中运行 `python -m pytest tests/test_sample_checkout.py -q`。旧版本和原运行编号仍可查询，切换版本时请使用新的运行编号。

先启动服务，再从仓库根目录执行以下命令。相同 CSV 和清单文件复用原数据版本，换一份输入会建立独立的版本库。数据库默认保存在 `data/db/runs/`，导入命令和服务均可通过 `ADMISSION_DATA_DIR` 指向同一个目录。

```powershell
$version = .\.venv\Scripts\python.exe -m backend.import_snapshot data/small
$api = 'http://127.0.0.1:8000/api'
$runId = 'sample-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
$body = @{
    run_id = $runId
    data_version = $version
    rules = @{ L = 492; G1 = 700; delta = 40 }
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$api/runs" -ContentType 'application/json' -Body $body
Invoke-RestMethod -Method Post -Uri "$api/runs/$runId/execute"
Invoke-RestMethod -Uri "$api/runs/$runId/statistics"
```

样例应录取 13 人、未录取 3 人，剩余 9 个名额。也可在 [Swagger 接口文档](http://127.0.0.1:8000/docs) 中获取数据版本、创建运行、执行投档和查看结果。

### HTTP 接口

| 方法和路径 | 用途 |
| --- | --- |
| `GET /api/data-versions` | 列出已发布的数据版本和年度。 |
| `POST /api/runs` | 创建或找回运行。请求包含 `run_id`、`data_version` 和 `rules`（`L`、`G1`、`delta`）。 |
| `GET /api/runs/{run_id}` | 查询运行状态与已提交批次。 |
| `POST /api/runs/{run_id}/batches/{batch}` | 执行指定批次。前序批次已完成时可以执行，重复请求返回原批次统计。 |
| `POST /api/runs/{run_id}/execute` | 按 1 至 4 批运行，已提交的批次直接复用。请求完成后返回进度。 |
| `GET /api/runs/{run_id}/admissions` | 查询名单。可组合筛选 `school_id`、`middle_school_id`、`batch`、`plan_id`。分页使用 `limit` 和 `offset`。 |
| `GET /api/runs/{run_id}/admissions.csv` | 按相同筛选项导出 UTF-8 CSV。 |
| `GET /api/runs/{run_id}/plans` | 查询各计划余额、完成率、最低录取分和末位考生，支持与名单相同的筛选项。 |
| `GET /api/runs/{run_id}/transfers` | 查看第一、二批的结转流水和第二批初中明细。 |
| `GET /api/runs/{run_id}/statistics` | 查询分批录取、总体及分校学位统计、分数分布。 |
| `GET /api/runs/{run_id}/statistics.xlsx` | 下载四批全部完成的整次运行统计。返回 Excel 附件，运行不存在返回 404，未完成返回 409。 |
| `GET /api/runs/{run_id}/students/{student_id}` | 查看考生志愿、处理日志与录取去向或未录取原因。 |

每批在一个 SQLite 事务内更新录取、余额、结转、日志及批次完成记录。本批失败时可以使用同一运行编号重试。换规则或主动重跑时使用新运行编号。顺序或运行约定冲突返回 HTTP 409，未知运行或版本返回 404，参数校验失败返回 422，数据库写入繁忙时返回 503。无人录取的计划以 JSON `null` 表示最低分和末位考生。

### 统计下载

前端在运行状态为「已完成」时调用 `getStatisticsXlsx(runId)`，将返回的 Blob 保存为 `<运行编号>-statistics.xlsx`。此接口不受名单筛选和分页影响。按条件导出录取名单仍使用 `admissions.csv`。

总体统计附运行编号、数据版本及规则，计划条数与学位数分别显示。总体、学校按初始名额计算完成率，批次、计划按初始名额加转入计算。转出单列，零分母显示「不适用」。计划明细分别列出最低分和实际末位录取者，无人录取时显示「无」。分数分布涵盖全体考生，以最低控制线为分段基点，沿用运行的梯度间隔。

## 验证

从仓库根目录运行后端测试和前端构建：

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
npm.cmd --prefix frontend run build
```
