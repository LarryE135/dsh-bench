# 2026-12-21 记忆插件 P1 定向补测（102 组）脱敏归档

本目录保留 2026-12-20 至 2026-12-21 针对 20 款 AI 记忆插件完成的 **P1 定向补测（102 组本机实机采集 · 双封存可复核 · 615 唯一请求真实作答 · 701×2 独立双盲评审）** 的脱敏技术报告、正式计分结果、结构化汇总表与校验清单。原始运行日志、逐题作答正文、插件运行态存储、Word/PDF 排版成品及评审分片私钥/签名材料仍保留在本地隔离实验环境，不进入代码仓库。

## 归档索引

| 文件 | 内容说明 |
| --- | --- |
| [p1-focus/REPORT.zh-CN.md](p1-focus/REPORT.zh-CN.md) | 20 款 AI 记忆插件跨会话能力与治理安全 P1 定向补测技术报告（脱敏纯文本版，不含旧版问题榜单） |
| [p1-focus/results.json](p1-focus/results.json) | 正式封存计分总输出（`xs_supplement`、`tracks`、`withdrawal`、`amendment` 等） |
| [p1-focus/summary.json](p1-focus/summary.json) | 执行操作统计、定速核验、双盲混淆矩阵与 Cohen's κ、Suzu 维护汇总与灵枢 `sh07` 隔离摘要 |
| [p1-focus/withdrawal.csv](p1-focus/withdrawal.csv) | 全部 20 款 × 4 项撤回目标配对对照明细（直接残留、跨题残留、`r2_keep_post` 串漏、删除回执与三态判定） |
| [p1-focus/xs_supplement.csv](p1-focus/xs_supplement.csv) | MemU / ROFM / Suzu 完整 65 题 / 49 簇合规直查双档成绩及 6 类题型分解 |
| [p1-focus/meow_dot.csv](p1-focus/meow_dot.csv) | Meow Memory 与 Dot 28 组真实接入路径（`nh`）及 60 轮超预算长历史（`xl12` / `nl12`）诊断汇总 |
| [p1-focus/sensitivity.csv](p1-focus/sensitivity.csv) | 五口径（`Final / A-only / B-only / Strict / Lenient`）评审敏感性核验表 |
| [p1-focus/disputes.csv](p1-focus/disputes.csv) | 全部 14 条双盲分歧盲审终裁清单（1 P / 13 F / 0 V） |
| [p1-focus/final-checksums.json](p1-focus/final-checksums.json) | 原始本地双封存目录的 15 项核心 SHA-256 校验清单（供保有实验目录的评测方离线核验） |

## 脱敏与边界说明

- 本归档移除了本机绝对路径、主机实例标识及大体积二进制排版成品，未改动任何分数、判词、哈希锚点或诊断结论。
- 严格遵循 `plan.json` 锁定口径：本轮仅对完整覆盖 65 题的 **MemU、ROFM、Suzu** 输出双档直查成绩，**不沿用前期存在方法学瑕疵的旧版榜单，也不跨轮拼接生成新的 20 款总排名**。
- `p1-focus/final-checksums.json` 原样保留本地双封存批次（基础 92 组 `p1-1cebdc28` + 审计补跑 10 组 `p1-ffcb9f30`）的 SHA-256 摘要，可用于独立离线复核。
