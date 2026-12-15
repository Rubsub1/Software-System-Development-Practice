# 本地联调与 Docker 部署

临时联调页用仓库的 16 人样例演示四批投档。浏览器可以发起运行、读取批次统计、检查名额结转，并下载录取名单。组员可在此基础上扩展正式业务页面。

## 在 Windows 本地运行

从仓库根目录执行。开发依赖的版本和安装方式见[后端启动说明](../backend/README.md#本地运行)。

```powershell
$env:ADMISSION_DATA_DIR = 'data/db/integration'
.\.venv\Scripts\python.exe -m backend.import_snapshot data/small
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8081
```

打开[联调页](http://127.0.0.1:8081/)。选择已发布的数据版本，使用默认规则 `L=492`、`G1=700`、`Δ=40`，点击「运行四批投档」。保留页面显示的运行编号，之后可用「查询已有运行」找回结果。

前端开发时保留 Python 服务，在另一窗口运行 Vite。浏览器访问 Vite 输出的地址，`/api` 请求由 Vite 代理到同一个 Python 服务。

```powershell
$env:ADMISSION_API_TARGET = 'http://127.0.0.1:8081'
npm.cmd --prefix frontend run dev
```

## 接入约定

- **前端**可以复用 [TypeScript 请求模块](../frontend/src/api.ts)中的数据版本、规则、进度、计划余额和结转类型。使用同一运行编号查询进度与结果，接口详情可在 [Swagger](http://127.0.0.1:8081/docs) 及[后端接口说明](../backend/README.md#http-接口)查看。
- **数据**通过 `python -m backend.import_snapshot <CSV目录>` 发布。运行绑定发布时的数据版本与规则。重试使用同一编号，更换规则或做对照实验时创建新运行。
- **错误处理**。连接或批次执行失败后，页面保留运行编号，可点击「继续同一运行」。404 表示运行或版本不存在，409 表示运行约定冲突，422 表示输入错误，503 表示当前版本写入繁忙。

## Docker 启动及持久化验收

启动 Docker Desktop 后，从仓库根目录执行以下命令。示例使用宿主端口 8082。

```powershell
$env:ADMISSION_PORT = '8082'
docker compose config -q
docker compose up -d --build --wait
docker compose ps
Invoke-RestMethod http://127.0.0.1:8082/api/health
```

容器启动时发布固定样例，等服务健康后访问[联调页](http://127.0.0.1:8082/)。Compose 的默认端口为 8080，以上命令通过 `ADMISSION_PORT` 覆盖了验收端口。

1. 启动后发起一条新运行，记录运行编号。核对四批录取人数依次为 2、8、3、0，最终录取 13 人、未录取 3 人、剩余 9 个名额。
2. 核对第二批 `P9 → P11` 结转 2 个名额。下载 CSV，核对其中 13 条录取明细。点击「下载统计 Excel」，核对五张表、总体完成率 59.09%、分数分布合计 16 人及 P11 有效名额 5。
3. 执行 `docker compose down` 和 `docker compose up -d --wait`。重新打开页面，用原编号查回结果，确认名单、余额与结转记录一致。

SQLite 目录 `/var/lib/admission` 使用 Compose 命名卷 `admission-data`，保存版本数据库和运行编号索引。镜像包含固定样例，历史运行由命名卷保留。

## 使用限制

- Compose 只监听本机回环地址。首次构建时需要能访问基础镜像和依赖源。
- 联调页使用已发布的数据版本。容器启动时只自动导入 `data/small` 样例，其他数据需通过导入命令发布。
- 重建时保留原 Compose 项目名和命名卷。请勿在需要保留历史运行时执行 `docker compose down -v`，该命令会删除数据卷。
