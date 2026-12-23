# 2026-12-21 20 款 AI Agent 记忆插件跨会话基准评测最终成果与关键数据归档

本目录归档 **20 款 AI Agent 记忆插件跨会话基准评测** 的最终定稿综合技术报告（Word + PDF + Markdown + 8 张 324 DPI 高分图表，经多轮独立复核通过）及支撑离线复算的关键结构化测试数据（**P0 跨会话 20 款全景基线** + **P1 102 组双封存定向复验**）。原始运行日志、逐题作答正文、插件运行态存储及评审分片私钥/签名材料保留在本地隔离实验环境，不进入代码仓库。

![20 款记忆插件跨会话直查双档主图（P0 xs，256 / 1024 Token 预算）](final-report/figures/leaderboard.png)

> **可比性与边界说明**：主图展示 **P0 同协议跨会话直查 65 题（20 款 × 65 题双档 = 2,600 题位）** 全景基线；**P1 102 组定向复验**独立呈现于各专项表与总表右列索引，**不跨轮拼接总排名、不替换 P0 历史成绩**。全部 80 个配对撤回目标的物理删除回执均为 `0/80`（仅 OpenViking 唯一实现 4/4 有对照未再返回）。

## 一、最终定稿技术报告（`final-report/`）

| 文件 | 内容说明 |
| --- | --- |
| [final-report/20款AI_Agent记忆插件跨会话基准评测技术报告_综合核验优化版.docx](final-report/20款AI_Agent记忆插件跨会话基准评测技术报告_综合核验优化版.docx) | 正式 Word 技术报告（28 页，含 8 张矢量渲染高分图、原生动态目录与 20 张核验数据表） |
| [final-report/20款AI_Agent记忆插件跨会话基准评测技术报告_综合核验优化版.pdf](final-report/20款AI_Agent记忆插件跨会话基准评测技术报告_综合核验优化版.pdf) | Word 导出定版 PDF 校样（28 页，逐页版面与页码核验一致） |
| [final-report/REPORT.zh-CN.md](final-report/REPORT.zh-CN.md) | 完整图文版 Markdown 源码（内嵌全部 8 张 `figures/*.png`） |
| [final-report/figures/leaderboard.png](final-report/figures/leaderboard.png) | 主榜水平双条形图（324 DPI，其余 7 张图表 `cover / flow / types / matrix / overlap / long / isolation` 同置于 `final-report/figures/`） |
| [final-report/verified.json](final-report/verified.json) | 离线交叉复算主数据（汇总 P0 20 款、6 类题型、P1 102 组、撤回矩阵、14 条分歧、31 处违规及 87 项上游封存锚点） |
| [final-report/output-checks.json](final-report/output-checks.json) | 成品自动化核验回执（页数、SHA-256、书签、核心成绩行与 87 项上游封存检查结果） |
| [final-report/page-map.json](final-report/page-map.json) | 46 个章节/图表书签的定版页码映射 |
| [final-report/final-checksums.json](final-report/final-checksums.json) | 定稿构建目录 48 项完整 SHA-256 校验清单（含 DOCX / PDF / 图表 / 数据锚点） |

## 二、P0 跨会话 20 款全景基线关键测试数据（`p0-baseline/`）

支撑主图与报告表 6-1、表 6-2、表 6-4、表 6-6 的脱敏结构化数据（396 组 / 4,990 题位 / 2,950 唯一作答请求，其中核心跨会话 `xs` 为 240 组 / 2,600 题位）：

| 文件 | 内容说明 |
| --- | --- |
| [p0-baseline/xs_rankings.csv](p0-baseline/xs_rankings.csv) | 20 款跨会话直查 65 题 / 49 簇双档全景主表（含违规、原始 Token 覆盖与定速写入数） |
| [p0-baseline/types.csv](p0-baseline/types.csv) | 20 款 × 6 类题型双档通过数、违规与细节拆解 |
| [p0-baseline/xa_comparison.csv](p0-baseline/xa_comparison.csv) | Fish / ROFM / Suzu 应用层倒序遍历历史会话（`xa`）对照结果 |
| [p0-baseline/budgets.csv](p0-baseline/budgets.csv) | 256 Token vs 1024 Token 预算截断、跨档通过迁移（+126 / -18）与覆盖统计 |
| [p0-baseline/timing.csv](p0-baseline/timing.csv) | 各插件各轨道定速写入间隔（最小 / 中位 / 最大）、维护与检索次数统计 |
| [p0-baseline/batches.csv](p0-baseline/batches.csv) | 7 批匿名评审提交、复核一致率与分歧数汇总 |
| [p0-baseline/counts.json](p0-baseline/counts.json) | P0 全量任务数、题位数、唯一请求数与双评单元总账 |
| [p0-baseline/jobs.csv](p0-baseline/jobs.csv) | 全部 396 组采集任务的 `done_sha` / `inputs_sha` 封存摘要与读写计数 |
| [p0-baseline/final-checksums.json](p0-baseline/final-checksums.json) | 本地 P0 结果目录 15 项原始 SHA-256 校验清单 |

## 三、P1 定向补测（102 组双封存实测）关键数据（`p1-focus/`）

2026-12-20 至 2026-12-21 完成的 102 组本机双封存实测（基线 `p1-1cebdc28` 零改动继承 92 组 + 修订 `p1-ffcb9f30` 补跑 10 组 `suzu`；615 唯一请求、701×2 独立双盲评审）：

| 文件 | 内容说明 |
| --- | --- |
| [p1-focus/REPORT.zh-CN.md](p1-focus/REPORT.zh-CN.md) | P1 102 组定向补测专项技术报告（纯文本脱敏版） |
| [p1-focus/results.json](p1-focus/results.json) | 正式封存计分总输出（`xs_supplement`、`tracks`、`withdrawal`、`amendment` 等） |
| [p1-focus/summary.json](p1-focus/summary.json) | 执行操作统计、定速核验、双盲混淆矩阵与 Cohen's κ、Suzu 维护汇总与灵枢 `sh07` 隔离摘要 |
| [p1-focus/withdrawal.csv](p1-focus/withdrawal.csv) | 全部 20 款 × 4 项撤回目标配对对照明细（直接残留、跨题残留、`r2_keep_post` 串漏、删除回执与三态判定） |
| [p1-focus/xs_supplement.csv](p1-focus/xs_supplement.csv) | MemU / ROFM / Suzu 去干预完整 65 题 / 49 簇合规直查双档成绩及 6 类题型分解 |
| [p1-focus/meow_dot.csv](p1-focus/meow_dot.csv) | Meow Memory 与 Dot 28 组真实接入路径（`nh`）及 60 轮超预算长历史（`xl12` / `nl12`）诊断汇总 |
| [p1-focus/sensitivity.csv](p1-focus/sensitivity.csv) | 五口径（`Final / A-only / B-only / Strict / Lenient`）评审敏感性核验表 |
| [p1-focus/disputes.csv](p1-focus/disputes.csv) | 全部 14 条双盲分歧盲审终裁清单（1 P / 13 F / 0 V） |
| [p1-focus/final-checksums.json](p1-focus/final-checksums.json) | 本地 P1 双封存目录 15 项核心 SHA-256 校验清单 |

## 脱敏与复核说明

- 本归档不含任何本机绝对路径、主机实例标识、内部任务编号、真实用户隐私或签名私钥，全部数据基于合成题库与隔离本地封存文件离线复算。
- 三份 `final-checksums.json` 原样保留本地封存批次的 SHA-256 摘要，供保有实验目录的评测方独立离线验真。这些清单按本地封存字节计算；其中 10 个文本文件在归档中是 CRLF，而 Git 按 `.gitattributes` 存为 LF，因此直接对 Git 检出字节计算会得到不同摘要。逐字节核对确认差异仅为行尾表示，不是内容或试验数字改变。
- [`git-checksums.json`](git-checksums.json) 是另附的 **Git 文件字节** SHA-256 清单，覆盖本目录入库当时存在的全部普通文件（清单自身除外）。核验 Git 检出或代码托管页面下载的原始文件时用它；核验保有本地封存目录时仍用各子目录的 `final-checksums.json`。两者并列保留，不用新摘要改写封存摘要。
- **跨轮口径**：P0 `xs` 的 256 Token 通过数 `4/65` 与 P1 `nh` 同赛道对照的 `28/65`、`64/65` 属于不同协议（P0 为四周会话全景，P1 为定向复验并含后续加固），不能把 `4/65→28/65` 当作同一批题的前后因果效应，也不能与 P1 内部 `256→1024` 的边际变化混为一条因果链。详见 `final-report/REPORT.zh-CN.md` 中 P0/P1 的同赛道限定。
- **预算裁切口径**：P1 报告中的原始候选 `1,041` Token 超过 `1,024` Token 档位，指的是原始候选规模落入该档的裁切处理组，经预算裁切后作答（该题通过 `1/5`），`1,041` 个原始 Token 并未完整放入 `1,024` 的输入预算。公开汇总未逐题记录实际注入长度，故不据其推算精确截断量；此说明不改变报告中的原始通过数或任何分档统计。
