# 高难边界与两轮衔接挑战（agent-v4）

## 升级动机

2026 年 12 月 26 日使用 DSH ACP、Cherry 返回的 `deepseek-v4.1-flash-1214`、Standard 预设和 `high` 推理档位完成两轮诊断后，第一批 12 道新题首遍 12/12，第二批 18 道新题首遍 18/18。离线定向反例暴露了两个真实缺口：表达式引擎的深依赖链递归溢出（参考实现与模型答卷均触发 `RecursionError`），以及同线减免出现零票价绕行时的完整路径字典序裁剪盲区。

本批新增 **8 道 `agent_v4` 原创题**（每维度 2 题），保留既有全部 200 道题目与 10 套题单不变，随包总题库增至 **208 道**。重点覆盖：

1. **真实多模块工程维护**：引入 6 模块并发事务存储引擎（v1→v2 迁移、WAL 残尾截断与崩溃重启、嵌套保存点与二级索引、精确串行化隔离 SGT 环检测与安全垃圾回收）；
2. **两轮封存交付（`bench/handoff.py`）**：第一轮先交初稿 `draft.json`，跑题器立刻在外部留存哈希与内容快照后再发送 `revision_prompt`；第二轮不得篡改 `draft.json`，且新方案受第一轮已提交选择约束（锁定项目/取消费、祖父条款、第一阶段失效快照返工）；
3. **固定化边界样本**：将深递归长公式、免费同线绕行三截面、双向拉丁方并列最优计数与固定格、三值可废止基础不动点与恢复效应、FTA 吸收/完全累积/微量容忍/微小加工等边界固定进题库数据。

## 套件构成（`suites/agent-v4.json`）

| 维度 | 题号 | 交付轮次 | 判分器 | 核心验收点 |
|---|---|---:|---|---|
| 编程 | `code-repo-grid-1` | 1 | `repo_python` | 显式栈求值、80 格深依赖 + 14 项长公式、惰性分支、循环恢复与重复区域重算 |
| 编程 | `code-repo-mvcc-0` | 1 | `repo_python` | 6 模块 MVCC/SSI 事务引擎、v1 迁移、WAL 残尾截断重启、嵌套保存点、3 事务只读异常与可达性 GC |
| 日常办公 | `office-self-staffing-4101` | 1 | `ssb_cells` | 9 片区 5 轮拉丁方排班与两波改派、首轮锁定、并列最优方案计数与固定格数 |
| 日常办公 | `pipe-batch-budgetrev-4101` | 2 | `self_json_strict` | 初稿超额累进返利 + 全局工位背包；次轮追溯作废、封顶下调、锁定延续与取消费重优化 |
| 知识 | `know-case-statute-4101` | 2 | `self_json_strict` | 初稿多文档三值可废止基础不动点（恢复、2/3 环、未决传播）；次轮紧急解释令与祖父条款 |
| 知识 | `know-case-origin-4101` | 1 | `self_json_strict` | 四文档 FTA 原产地 DAG、吸收/完全累积、微量容忍排除章、微小加工、保税转运与 TRQ 配额最优申报 |
| 长任务注意力 | `long-evidence-transit-4101` | 1 | `self_json_strict` | 历史截面公告、零票价同线绕行三截面（P42/P43/P44）与完整路径字典序裁决 |
| 长任务注意力 | `long-evidence-recovery-4101` | 2 | `self_json_strict` | 初稿多片日志污染溯源、快照时刻干净性与一期恢复；次轮延迟日志、新零号告警、失效快照返工与二期增量恢复 |

簇映射方面，`code-repo-grid-1` 沿用 `code-repo-grid` 簇，`long-evidence-transit-4101` 沿用 `long-evidence-transit` 簇，其余 6 题为全新独立簇。

## 两轮交付与种子轮换

两轮交付题在 `task.json` 中提供 `revision_prompt` 字段，`hidden/expected.json` 以 `delivery.json` 封装 `{"draft": ..., "revision": ...}`。运行器通过 `bench/handoff.py` 在两轮之间独立封存初稿并核验次轮未改动 `draft.json`，两轮共用单题 1800 秒墙钟限时。

运行计划与 6 道文件题的种子轮换（不调用模型）：

```text
python bench/bench.py suites
python bench/bench.py pre --suite agent-v4 --plan
python tools/gen_v4_data.py --seed 5202 --out ../rotation-v4-5202
python bench/selftest.py ../rotation-v4-5202
```
