# 2026-12-22 桌面审计报告核对与修复记录

## 范围与基线

- 输入为用户提供的桌面归档 `DSH-Bench.zip`（67,765 字节，SHA-256 `45c48efd7180347656f9b341aeae625f652c5860dd4aa923577373befada9319`），原包不修改。
- GitHub API 的提交列表与远端 main tarball 交叉核对：**远端最新 main 为 `975b9d2b454f10375e1080590747363e556ae248`**（PR #11，公开归档与文档），含 #9 判分正确性、#10 复测证据以及 #11 记忆归档等进度。早于本地的缓存 origin/main `77ad89c`。本次在从该提交解压的独立副本上修复；副本以导入快照 `ce2bef2` 为本地基线，**不是远端提交哈希**，也不改写原工作分支和既有实验。
- 只使用报告及 Git 源码、合成输入、原报告独立重放脚本与新增回归；未调用真实模型/API、未读取封存真值、未产生正式基准分数。修复后完整测试见下；真实隐藏作答包不在仓库快照中，未声称重跑实题全库。

## 逐项核对

| 编号 | 报告发现与核对 | 已落地的修复 |
|---|---|---|
| DS-01 | 成立。快照归一化后同格冲突按行序选分；导出丢 `graded_at`。 | `analyze.versioned_map_from_records` 对归一后的同键收集全部记录，按 stamp 取真正最新；同为最新但证据不相等时 SystemExit 拒绝（两序一致），相同重复可去重。`snapshot.py` 导出保留 `graded_at/graded_on`，另冻结 attempt/conflict 证据。 |
| DS-02 | 成立。评分卡忽略同戳成绩冲突，仍输出有限 CI、p、性价比。 | 评分卡读取 `analyze.SCORE_CONFLICTS`，notes/MD/JSON 明示；冲突候选或冲突基准涉及的配对臂将区间、p、p_adj 置空并标 `paired_inference=false / inference_blocked_by`，性价比不计算；点值仅稳定描述。 |
| DS-03 | 成立。倒置范围零比较得满分；重叠坐标重复计分母/错格。 | `g_ssb_cells` 先校验范围，倒置/不可解析/答案表缺失/空覆盖返回 `grader_error`，不再满分或崩溃；重叠范围按 (sheet, coordinate) 去重。 |
| DS-04 | 成立；旧有效分仍保留，错的是仅缺档失败时退出 0。 | `grade_runs` 的“无待评分项”退出路径检查 `missing_work_keep`，有缺档失败返回 1；混入可重评项时仍只更新可评分项、保留旧分并记失败账，整体退出 1。 |
| DS-05 | 成立。JSON 候选/期望先经 float 舍入，近邻值与 2^53±1 边界可误判。 | `grade.py` 用 `decimal.Decimal` 直接解析 JSON 数值字面量（含 expected）；`_json_eq` 精确十进制比较，整数任意精度；非有限/下溢非法字面量仍拒绝；普通 42.0、4.2e1 等等值数值通过，bool 仍与 1/0 区分。 |
| DS-06 | 成立。CSV 所有像小数的文本统一 float→两位小数。 | `g_csv_rows` 区分文本与显式 `numeric: {列: {decimals: d}}`：未声明列精确字符串比较；声明列校验规范十进制、固定小数位并精确比较，错位/多余精度/前导零不通过。生成器 `gen_selfmade.py`、`gen_plugin_suite.py` 给 region、invoices、logagg、reconcile 声明列；dedupe 的 phone 与 cfgdiff 的 old_val/new_val 保持文本。旧 expected 无元数据时走文本精确比较，不跨列猜。 |
| DS-07 | 成立，但报告数字需校正：只换 usage tag 时 **token 比 1.00→7.36、费用比 1.00→6.00**；wall 10↔35 时耗时比 1.00→3.50。 | 所有同戳并列都按整条记录稳定选展示行；相同成绩但用量 tag 不同的格标 `usage_conflict`，从 token/费用/用量诊断/性价比剔除并警告；wall/attempts/windows/queue/backoff 不同的格标 `timing_conflict`，从耗时比与 API/本地耗时诊断剔除；用量可比时费用仍可独立使用。JSON `meta.evidence_conflicts` 留审计信息。 |
| DS-08 | 成立。API 区间只并集未裁到 attempt 窗口。 | `analyze.load` 在有有效 `attempt_windows` 时，将每个 API 区间与窗口并集求交后再并集，写入 `usage.api_s` 并标 `api_time_basis=attempt_windows`；重叠仍去重。无窗口旧账保留旧口径并标 `legacy_unclipped`，不冒充已裁剪。 |
| DS-09 | 成立，但仅覆盖说明错；金额与配对未错。 | `reprice_snapshot` 分别保留原账面/重算记录的键集合：仅集合完全相同时保留“原总额→重算总额”同批表述；集合不同则分别列出各端覆盖条数、金额与交集条数，明确不能作同批换算/涨跌。总额和比值逻辑未改。 |
| DS-10 | 成立。评分卡省略零基准，无费用区间/无界及 0/0 解释。 | 评分卡按与主报告相同的逐题费用重抽 `bootstrap_ratio`，每个可用候选输出 `cost_ci`、`cost_ci_info`、`cost_ci_display`、`cost_ratio_display`；零基准仍输出条目（+∞或不可估计并警告）；有正/零分母质量时性价比为 null，MD/JSON/notes 明示。有限数据保留原费用比、性价比和覆盖口径；全零基准/0/0/混合无界均不静默省略。 |
| DS-11 | 成立，仅规划脚本标签错，算法与数值正确。 | `sample_size.py` 的截断分支把 0.95975 明确标为“能证明非劣效的把握（功效；不是误判率）”；真实恰在边界的另一分支仍保留误判率说明。 |
| DS-12 | 数值/相对链接与报告限定已核对；真实缺口是 Git LF 字节与封存清单 CRLF 不同，其余为口径编辑建议。 | 原三份封存清单原样保留。新增 `mem-lab/reports/2026-12-21/git-checksums.json`：对当前公开目录全部 34 个普通文件（不含清单自身）给出 Git/检出字节 SHA-256；README 解释两套清单用途。同步在 README 说明 P0 xs 4/65 与 P1 nh 28/65、64/65 不可作跨协议因果比较；1041 原始候选超过 1024 预算，指裁切后作答得 1/5，不是完整放入。未改封存 DOCX/PDF 或试验数字。 |

DS-07 的校正是报告文本错误而非代码缺陷；代码侧另有“矛盾证据仍由行序决定”的实质缺陷，已一并处理。

## 复验证据

- 原报告归档的独立合成脚本不改语义，只把 root 指向修复副本重放；前后输出保存在审计目录 `_audit_out/reconcile_repro_*` 与 `_audit_out/reconcile_after_*`。
  - 快照：等戳新旧指纹冲突的所有行序/摘要组合，主报告和评分卡修复前 rc=0 且分差翻转，修复后 rc=[1,1] 明确拒绝；不同 `graded_at` 两组行序均选同一条真正最新；导出记录保留 300/299 等真实重评时间。
  - Timing 14 例：有窗口样本与按窗口交集的预期逐项一致，例如 retry_gap API=4s、本地=6s、60%（原7s/3s/30%）；完全窗外计0；无窗口旧账保持旧口径并标注。重叠并集旧通过项保持。
  - Ledger：tag-only 与 wall-only 两向结果一致且有警告，受影响费用/token 或耗时指标被剔除；新 `graded_at` 无论行序稳定胜出。评分卡成绩冲突样本仍有描述性点值，但 CI/cluster_ci/p/p_adj 为 null、性价比 null、notes/MD 明示。
  - Reprice 24组：正常同覆盖组的同批箭头保留；disjoint 与等条数部分重叠组改为明示不同覆盖，原金额、重算金额与配对值不变。
  - Ratio-zero 24组：有限正/候选零费用行为保留；全零/混合无界/含0/0 在评分卡均有区间状态、说明和性价比 null，不再静默省略。
  - SSB：合法范围与正确/错误分数保持；倒置/混合倒置不再满分，改为明确 `grader_error`；重叠范围分数和 cells 不重复。
- 新增回归：`tests/test_audit_reconcile_numeric.py`（DS-03/05/06/11）、`tests/test_audit_reconcile_reporting.py`（DS-01/02/04/07/08/09/10）；并更新两条既有评分卡断言以容纳新增区间字段、一处旧 monkeypatch 改指向精确 expected 解析入口。
- 完整根 pytest（最终工作树，含归档说明与 Git 字节清单）：**833 passed, 7 skipped, 1 warning**，exit 0，275.48s；原始日志见 `_audit_out/reconcile_pytest_final.log`。跳过项是原环境限制，不是新增失败。文档和 README 的说明不改变代码/成绩；生成器新增元数据有专门回归。

## 兼容性与边界

- 新快照字段向后兼容读取；旧快照缺失 `graded_at` 且同键别名冲突时不再猜测先后，直接拒绝并提示从原账本重冻。正式使用新规则重评后，旧 `grading_id` 可能不同；按项目既有流程重评/重冻，不拿本合成结果替换任何正式成绩。
- CSV 新元数据由生成器重新产出时写入 expected.json；原有不带元数据的期望全部按精确文本，不会凭列名/内容猜成数值。没有本地真实 hidden 金标包可独立复跑全部实题；本次验证是源码、生成器输出与合成边界，而非新的正式模型成绩。
