# 2026-12-19 记忆插件评测与流程复查阶段性归档

本目录保留 2026-12-19 针对 20 款记忆插件完成的三个连续阶段的脱敏报告、汇总数据与验收校验清单。原始运行目录、逐题作答正文、插件运行态存储与签名材料仍保留在本地隔离实验环境，不进入仓库。

## 阶段索引

| 阶段 | 核心报告 | 关键汇总与验收文件 | 阶段结论与适用范围 |
| --- | --- | --- | --- |
| **R2：20 款深度复测与统一重排** | [R2 报告](r2/REPORT.zh-CN.md) | [rankings.csv](r2/rankings.csv) · [counts.json](r2/counts.json) · [sensitivity.csv](r2/sensitivity.csv) · [shared.csv](r2/shared.csv) · [CASES.zh-CN.md](r2/CASES.zh-CN.md) · [final-checksums.json](r2/final-checksums.json) | 760 组任务、4,600 题位、2,592 份作答回执、双盲评审一致率 95.67%（98 条分歧全部裁决）。**主榜仅代表“每人分实例、单会话长历史、定速 ≥ 8.5s、256 词元预算”表现**；第一梯队为 Meow Memory（62/65）、PMem（62/65）、OpenViking（60/65）、灵枢（58/65，适配器分库）、Neo4j（57/65）、MemU（55/65）。20 款均未证明可靠的选择性遗忘；共享实例同会话下 7 款越界可见。 |
| **R3：流程缺陷修复与跨会话/预算/时间复查** | [R3 报告](r3/REPORT.zh-CN.md) | [review.json](r3/review.json) · [budgets.csv](r3/budgets.csv) · [replay.csv](r3/replay.csv) · [clock.csv](r3/clock.csv) · [reader.csv](r3/reader.csv) · [coverage.html](r3/coverage.html) · [source.json](r3/source.json) | 定位并修复 R2 审计暴露的四类问题：ReMe 旧题 `ob01` 29/29 题位 `sk-` 正则误拦与 12 题分片归属核验；Neo4j/Mnemon 适配器会话锁定（`ob03–06` 从 0/20 恢复至 20/20）；Fish 复述回放时钟（27/65 降至 0/65）；256 vs 1024 词元截断对照（证实 Dot/Brain/MemSearch 损失主要发生在输入裁切）。新增 12 套跨逻辑日对照，未重新双盲评分，**旧 50 题排名继续暂停横向引用**。 |
| **Retest：重测前全链路复查与预检** | [重测前复查报告](retest-readiness/REPORT.zh-CN.md) | [checks.json](retest-readiness/checks.json) · [final-checksums.json](retest-readiness/final-checksums.json) | 补齐跨会话近期窗口隔离（修正 38/65 题）、直接检索与历史补查分实例、旧 `ob01` 仅保留 4 次指定探针、批处理引擎查询前提交校验与 ReMe 读取时索引行核验。104 项测试、8 类异常注入拦截、20 款启动/样本预检及 1,036 组调度离线演练全部通过，尚未启动全量计分重测。 |

## 脱敏说明

- 与本地封存原件相比，本目录仅对 [r2/REPORT.zh-CN.md](r2/REPORT.zh-CN.md)、[r2/counts.json](r2/counts.json)、[r2/shared.csv](r2/shared.csv)、[r2/reference_other_session.csv](r2/reference_other_session.csv)、[r2/freshness.csv](r2/freshness.csv)、[r3/REPORT.zh-CN.md](r3/REPORT.zh-CN.md) 与 [retest-readiness/REPORT.zh-CN.md](retest-readiness/REPORT.zh-CN.md) 移除了本机绝对路径前缀并调整了指向仓库内文件的相对链接，未改动任何指标、分数或判词。
- `r2/final-checksums.json` 与 `retest-readiness/final-checksums.json` 保留原始本地封存文件的 SHA-256 清单，供保有实验目录的评测方离线核验。
