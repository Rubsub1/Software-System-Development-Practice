# 阶段三 实现与集成

本目录用于记录实现及集成阶段的成果入口。源代码可以放在仓库中适合的目录，无需复制到此处；请在下表链接实际路径或提交记录。

## 提交清单

- [x] TypeScript 联调页、Python 后端及依赖说明。
- [x] SQLite 初始化脚本、约束、模拟数据生成与导入程序。
- [x] 四批次投档、名额结转、运行快照和处理日志。
- [x] 结果查询、统计、录取 CSV 和统计 Excel。
- [x] Docker 构建及运行配置、SQLite 持久化及临时联调记录。
- [ ] 数据管理 HTTP 接口、正式页面与最终联调。见[接口对接清单](../../docs/接口对接清单.md)。
- [ ] 核对三人实际贡献与占比。

## 成果登记

| 成果 | 文件或提交链接 | 提交人 | 日期 |
| --- | --- | --- | --- |
| 数据库、导入校验和生成器 | [设计](../../docs/数据库设计文档.md) · [提交 c836209](https://github.com/Rubsub1/Software-System-Development-Practice/commit/c836209) | 施旭锋 | 2026-12-08 |
| 前后端公共骨架 | [启动与测试说明](../../backend/README.md) · [PR #8](https://github.com/Rubsub1/Software-System-Development-Practice/pull/8) | 林伟翔 | 2026-12-09 |
| 第一批自主招生计算 | [投档代码](../../backend/admission.py) · [验收测试](../../tests/test_first_batch.py) · [PR #10](https://github.com/Rubsub1/Software-System-Development-Practice/pull/10) | 林伟翔 | 2026-12-09 |
| 第二批名额分配计算 | [投档代码](../../backend/admission.py) · [验收测试](../../tests/test_second_batch.py) · [PR #12](https://github.com/Rubsub1/Software-System-Development-Practice/pull/12) | 林伟翔 | 2026-12-09 |
| 第三、四批统招计算 | [投档代码](../../backend/admission.py) · [四批样例验收](../../tests/test_second_batch.py) · [统招边界测试](../../tests/test_unified_batch.py) · [PR #14](https://github.com/Rubsub1/Software-System-Development-Practice/pull/14) | 林伟翔 | 2026-12-14 |
| SQLite 批次运行与结果接口 | [运行入口](../../backend/runs.py) · [SQLite 实现](../../backend/app/run_store.py) · [后端接口与运行说明](../../backend/README.md#发布数据并运行样例) · [集成测试](../../tests/test_run_store.py) · [PR #16](https://github.com/Rubsub1/Software-System-Development-Practice/pull/16) | 林伟翔 | 2026-12-14 |
| Web 联调与 Docker 配置 | [本地联调、接入约定与 Docker 说明](../../deploy/README.md) · [TypeScript 请求模块](../../frontend/src/api.ts) · [Compose 配置](../../compose.yaml) · [PR #18](https://github.com/Rubsub1/Software-System-Development-Practice/pull/18) | 林伟翔 | 2026-12-15 |
| 五表统计导出与末位查询优化 | [PR #22](https://github.com/Rubsub1/Software-System-Development-Practice/pull/22) · [接口](../../backend/README.md#统计下载) · [验证](../04-测试与交付/统计导出实测.md) | 林伟翔 | 2026-12-15 |

公共骨架已验证后端 75 项测试、前端构建和 Vite 代理到 `/api/health` 的连通性。

第一批使用 [16 人样例](../../data/small/) 核对 [人工预期](../02-建模与预测试/小数据人工推演.md#3-第一批自主招生)。实际录取 `S5 → P1`、`S7 → P5`，`S9` 因 `P5` 已满未录取。第一批两条计划余额为 0，第三批余额保持 `P4=2`、`P8=2`、`P11=3`。补充场景验证排名优先、达线、无资格及有余额结转。后端全部 **78 项测试通过**。

第二批沿用同一份样例，从第一批的实际输出继续计算。与 [第二批人工预期](../02-建模与预测试/小数据人工推演.md#4-第二批名额分配) 对照，19 条逐轮记录一致，第二批录取 8 人，两批累计 10 人。结转 `P9 → P11` 共 2 个名额，`P9` 清零，`P11` 从 3 增至 5。补充场景验证梯度边界、志愿与同分顺序、初中名额隔离及多条来源结转。后端全部 **81 项测试通过**。

同一份样例完成四批计算后，与[人工预期名单](../02-建模与预测试/小数据人工推演.md#7-预期录取名单)和[预期计划余额](../02-建模与预测试/小数据人工推演.md#8-预期计划余额与结转)一致。第三批录取 `S14 → P8`、`S9 → P8`、`S13 → P11`，第四批没有达到最低控制线的待录取考生。四批累计录取 13 人、未录取 3 人，总名额 22，最终余额 9。补充场景覆盖同分顺序、梯度与志愿优先、前批已录取者排除及第四批第 6 志愿录取。后端全部 **84 项测试通过**。

SQLite 小数据验收对照了四批名单、余额和唯一的正数结转。第二批完成登记前注入失败后，第一批记录保留，第二批录取、结转、余额状态和日志均已回滚。并发请求复用同一批次结果，发布新版本后原运行可继续查询。通过实际 Uvicorn 服务运行小数据，统计接口返回录取 13 人、未录取 3 人、剩余 9 个名额。

不要提交真实考生信息、密钥、虚拟环境或未经处理的运行数据。
