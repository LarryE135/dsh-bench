# docs 目录

此处是 DSH-Bench 主项目的文档。记忆插件评测请看 [mem-bench 文档导航](../mem-bench/docs/README.md)、[十模块检查](../mem-bench/docs/MODULES.md)和[配对实验](../mem-bench/docs/LAB.md)。

文件名统一用 ASCII（避免 GBK 控制台与 `git ls-files` 显示乱码），中文写在各文件的标题里。

| 文件 | 内容 | 旧文件名（1.3.1 之前） |
|---|---|---|
| [design.md](design.md) | 设计说明：题目构成、判分规则、配对与统计、公平性、许可 | `docs/设计.md` |
| [agent-v7.md](agent-v7.md) | 独立四题的运行、判分与三轮 1214 预试记录 | — |
| [agent-v6.md](agent-v6.md) | 限时算法、关联条件、追溯修订与多情形排期，含 6 种数据变体 | — |
| [agent-v5.md](agent-v5.md) | 限时算法、语义判断、记录合并和 Excel 交付，含 4 种数据变体 | — |
| [agent-v4.md](agent-v4.md) | 8 道高难边界与两轮衔接挑战题（`agent-v4`）及两轮封存交付说明 | — |
| [agent-challenge.md](agent-challenge.md) | 18 道多阶段交付新题、8 题预跑和 32 题对照 | — |
| [agent-hard.md](agent-hard.md) | 面向新模型的长程工具任务、分步预跑、结果解释与换种子复测 | — |
| [technical.md](technical.md) | 技术说明：每一步做什么、为什么 | `docs/技术.md` |
| [calibration-workflow.md](calibration-workflow.md) | 流程与校准：开跑前必须钉死的条件 | `docs/流程-校准.md` |
| [valley-run-hardening-2026-12-23.md](valley-run-hardening-2026-12-23.md) | 2026-12-22 四臂实跑后的运行可靠性加固：宿主内存准入（`host_memory_guard`）与续跑条件冻结 | — |
| [audit-reconcile-2026-12-22.md](audit-reconcile-2026-12-22.md) | 桌面审计报告与远端 main 975b9d2 核对：DS-01～12 的复现、修复、回归和口径边界 | — |
| [audit-2026-12-21-p1.md](audit-2026-12-21-p1.md) | 记忆插件 P1 定向复测审计发现、修复实现与 102 组双封存实测验证 | — |
| [audit-2026-12-20.md](audit-2026-12-20.md) | 主项目、记忆评测与实验室的可靠性审计、复验结果和升级注意事项 | — |
| [audit-remediation-v1.3.1.md](audit-remediation-v1.3.1.md) | 2026-12-17 审计与跨平台复验 | — |
| [audit-multi-arm.md](audit-multi-arm.md) | 原多臂基准审计：反例、修复、离线复现与升级说明 | — |
| [audit-v1.0.0.md](audit-v1.0.0.md) | v1.0.0 审计报告（历史记录，题量等数字是当时的版本） | `docs/审计-v1.0.0.md` |

CHANGELOG 和部分源码注释里还可能出现旧文件名，按上表对应即可。
