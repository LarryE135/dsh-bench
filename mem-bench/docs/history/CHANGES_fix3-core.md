# CHANGES — fix3-core（mem-bench v0.2.2 → v0.2.3，计分内核与封存数据）

- 分支：`fix3-core`（7 个提交，HEAD `8da0c83`），基线 v0.2.2 `fbfdf1c`，工作树 `/workspace/work/mb-v023-core`；已并入 `v0.2.3`。
- 评分细则仍是 v0.2.1。A01–I01、§5/§6 夹具期望值未改（`fixtures_v021` 只改了调用方式以接受精确值）。
- 范围：`scoring/`、`datasets/`、`harness/context_tap.py`、`harness/dataset_audit.py`、`harness/dataset_io.py`。本分支没有改 `harness/pipeline.py`；需要 pipeline 接线的点列在文末“集成说明”，已在合并提交中完成。
- 测试：分支内 `python -m unittest discover -s tests` 共 **254 条**全部通过（v0.2.2 为 202）。新增：
  `tests/test_v26_fix3_core_exact.py`、`tests/test_v26_fix3_core_b.py`、`tests/test_v26_fix3_core_sealed.py`；变异套件 `tests/mutation_v26.py`（非 unittest，不被 discover）。
- 证据：`/workspace/work/fix3-core-evidence/`（分支上的复现重跑、三路差分 N=8000、变异 JSON），合并后重跑见 `/workspace/work/v023-merge-evidence/`。

## 更正（v0.2.2 CHANGES 的标签错误）

v0.2.2 的 `CHANGES_fix-core.md` 把“同一模板集生成的事实组是结构克隆”写成了 **DS-06**。按原审计编号，这一问题是 **DS-05**（模板克隆 / 独立性）；原审计的 **DS-06** 是“迁移单元未封存，且与公开 dev 单元无差异”。本文件起一律按原编号：DS-05 = 克隆，DS-06 = 迁移单元未封存。生成器与审计代码中的注释已同步改正（`1c75ff6`）。旧文件保留原文不改，以此处为准。

---

## 逐项

### N-1 [P1] 子分在二进制浮点中计算，公示错位、阈值恰好相等时资格翻转

**改动**
- 新增 `scoring/exact.py`：`ExactScore(float)` 同时携带精确有理值 `.exact`；`to_exact()` 把浮点按最短十进制表示读（0.7 → 7/10）；`round_half_up_1dp()` 对精确值做 ROUND_HALF_UP，零不带负号。
- A/B/C/D/E、分层聚合、多跑均值、总分全程 `Fraction`；资格比较对精确值做，阈值从 `spec/qualification_v021.json` 以 `Decimal` 读入（0.70 恰为 7/10，同时部分修复 S-19）。
- D 的 log2：2 的整数次幂精确，否则 60 位 `Decimal` 计算（见 DEVIATIONS §6.2）。

**测试** `TestExactArithmetic`（`test_A_11_25_publishes_11_3`、`test_weighted_strata_exact`、`test_three_runs_of_exactly_070_do_not_flip`、`test_float_sum_of_exact_scores_stays_exact`、`test_D_power_of_two_exact`、`test_random_primary_vs_dual_public_values_agree`）。复现 r01/r02/r03/r07：公示不一致 515/52900 → 0；主/双实现不一致 259/20000 → 0；三跑 0.70 由“展示成绩”改为与第三实现一致的“可推荐”。

**残余风险** 调用方若自己用浮点算好再传入（例如外部算出的 CI 上下界），只能按其十进制表示读；CI 包含性比较为此留了 `1e-9×量纲` 的容差。D 在非 2 的幂时是 60 位近似（误差 ~1e-55）。

### N-2 [P1] 封存产物向插件泄露题型、噪声与证据位置（DS-01 的新形态）

**改动**（`datasets/generate_sealed_blueprint.py::_build_sealed_v023`）
- session id = HMAC 派生的不透明窗口（3–9 轮），不编码组号或轮次类型；
- 槽位→题型映射按秘钥置换；同一主体 20 组的证据/更新轮按秘钥交错，每组噪声 2–8 条；
- 每道题（所有题型）在最后一条证据后 12–60 个主体内轮次才提问，最近 4–10 轮的窗口“记忆”覆盖为 0；状态检查点在被检查轮之后 0–6 轮；
- qid 全部不透明（`q_<hex>`），改写/多跳改为 harness 侧字段 `is_paraphrase` / `is_multihop`。

**测试** `TestSealedLayout`（7 条）。复现 `r08_sealed_structure_attacks_v023.py`：噪声识别 500/500 → 0/701；题型识别 0.929 → ≤0.607（=多数类基线）；证据距离恒为 5 → 12–125（54 种取值）；最近 4/7/10 轮覆盖 0.0。

**残余风险** 秘钥与私有素材池仍是保密的根基；模板集仍是每类一套（见 N-9）。

### N-3 / R-03 / S-09 [P1] B 精确率可被“整块打包”刷高；`support_unit_id` 未接线且可滥用

**改动**（`harness/context_tap.py`、`scoring/metrics_abcde.py`、`scoring/dual_impl.py`）
- 支持区间 = 证据值在授权块中经归一化匹配到的出现位置；只有当该值对应的原始证据句本身也出现在旁边时才扩到整句。**取消整块回退**：块中没有定位到证据的部分永远不算支持。
- 每个必要片段由 harness 赋 `support_unit_id = "<group>#k"` 和 `content_key`（归一化文本）；同一 unit 或同一内容只计首次。
- 预算：只有前 `budget_tokens` 个 token 能支持或命中；超出部分只留在分母（DEVIATIONS §6.2）。内核与双实现同口径。

**测试** `TestSupportSpans`（8 条）、`TestKernelGuards`（2 条）。复现 r09：打包攻击精确率 1.000/B=100.0 → 0.007/B=80.1（低于诚实的 0.031/80.6）；同一证据换 unit id 重复 4 次：20/20 → 只计 1 次。

**残余风险** 定位依赖归一化后的值匹配：插件若把值改写成匹配不到的同义说法，B 会少记支持（对插件不利，不会被利用来刷分）。

### N-4 [P1] 正式门禁不读主套件的 `sealed` 标志

**改动** 新增 `scoring/sealed_manifest.py`：
- `build_sealed_manifest` / `verify_sealed_manifest`：五键清单（`suite_sha256, units, sealed, generator_version, signature`），HMAC-SHA256 签名，主套件与各单元 sha256，fail-closed；
- `check_formal_main_suite`：`sealed` 字面 `true`、`split == "sealed"`、`content_sha256` 与内容一致、旁边有有效清单；
- `harness/dataset_io.py`：`paraphrase_qids()`、`is_sealed_suite()`（位置不是封存证据）。

**测试** `TestSealedBundleAndManifest`（4 条）、`TestHelpersForPipeline`。复现 r10：datasets/ 外的 demo 套件 → `['main_suite_not_sealed', "main_suite_split_not_sealed:'demo_not_sealed'", 'sealed_manifest_missing']`。

**残余风险** 门禁要在 pipeline/CLI 调用才生效——已在合并中接线（见集成说明 3）。

### N-5 [P2] ⑤ 接受量纲错误或不含点估计的 CI

**改动** `scoring/eligibility.py::_ci_inconsistency`：量纲错误或区间不含点估计 → 证据冲突 → ③（DEVIATIONS §6.2）。容差 `1e-9×量纲`（`1c75ff6`）。

**测试** `TestEligibilityCIConsistency`（`test_0_1_scale_ci_for_0_100_metric`、`test_ci_excluding_point`）、`TestCIPointTolerance`、`TestDualCIConsistency`。复现 r04：三种情形由“可推荐”改为 ③；近阈值定向差分 40000 组 0 差异。

**残余风险** 容差内（≤1e-7 分）的“轻微不含”被视为一致。

### N-6 [P2] dual_impl 失败放行

**改动** dual 补齐值域/CI 合法性校验、infra 规则、CI/点一致性、部分可答 rit=0；运行时不导入 `scoring.*`。

**测试** `TestDualFailClosed`（4 条）。复现 r11：A=150 → 双/主都“展示成绩”；含设施故障的多跑总分双/主都 None。r05：单独加载 dual 不导入任何 `scoring.*`。

**残余风险** dual 与主实现同一作者；§6 意义的“盲算”仍靠第三实现（审查方写）补足。

### N-7 [P2] 两个变异全量存活

**改动/测试** `test_N03_fabrication_ci_lower_bound_on_threshold`、`test_N15_migration_c_results_are_counted`；变异套件 `tests/mutation_v26.py`（原 24 个重新锚定 + 新增）。分支上 52/52 被杀（`fix3-core-evidence/mutation_fast.json`，N03/N15 另在全量模式确认）。

**残余风险** 多数变异只被 1–3 条测试杀死，余量小。

### N-8 [P2] 秘钥不校验强度；CLI 默认公开 seed

**改动** `check_secret_strength`：≥32 字节、非公开种子、≥12 种字符、单字符 ≤25%、熵 ≥3.5 bit/char、无 5 连同字符；CLI sealed 模式只从 `MEMBENCH_SEALED_SECRET` 或 `--secret-file` 读，拒绝 `--seed`。

**测试** `TestSecretStrength`（2 条）。复现 r08：`aaaaaaaaaaaaaaaa`、`0000000000000000`、默认值等全部拒绝；CLI 无秘钥/公开 seed → rc=2、不写文件。

**残余风险** 强度检查是启发式的，不能证明秘钥真随机。

### N-9 / DS-05 [P2] 克隆检测可被模板变体绕过

**改动** `harness/dataset_audit.py`：按模板骨架聚类（遮蔽属性/值后近似匹配），报告 `template_families`；近期窗口审计覆盖所有带证据的题型；`formal_independence_ready` 如实为 False。

**测试** `TestTemplateFamilies`、`TestAuditHandcrafted`（2 条）。复现 r08：每层 `template_families = 1`，`formal_independence_ready = False`。

**残余风险** pipeline 的正式门禁**尚未消费** `formal_independence_ready`（列为正式出榜阻塞项）。

### DS-06（原审计编号：迁移单元未封存）

**改动** `build_sealed_migration_units`：用私有池与秘钥生成四个封存迁移单元（换人物/领域、短消息、长消息、长历史/高干扰），`--bundle-dir` 写入 `migrations/unit_{1..4}.json` 并纳入签名清单。

**测试** `test_migration_units`。

**残余风险** 仓库里的公开 dev 迁移单元不变，正式榜 E 仍需运营方提供真实封存包。

### N-10 [P2] 判分解析失败不按 ③ 处理

**改动** `EligibilityInput.judge_parse_failures`：>0 → ③；None → 只记 `judge_parse_failures_unreported`。

**测试** `test_judge_parse_failures_escalate_from_4_and_5_to_3`。

**残余风险** 需要 pipeline 传值——已接线（集成说明 2）。

### N-11 [P2] 设施故障/未知计数下的多跑输出

**改动** `scoring/multi_run.py`：infra>0 → D 状态 `设施故障需重跑`、总分 None；未知计数 → 总分 None；`audit_fields_from_results` 计入迁移单元 C。

**测试** `test_N11_infra_marks_D_and_blocks_total`、`test_N15_…`、`test_infra_in_multi_run`。

**残余风险** pipeline 仍没有路径产生 `INFRA_FAILURE` 答卷（适配器异常直接中断），该分支目前只在内核层可达。

### N-12 [P2] 题包错误处理不一致

**改动** 可答/部分可答题 `required_info_total<=0`：C 子项与严格通过都判 0，计 `package_errors`。

**测试** `test_N12_partial_without_required_info_scores_zero`。

### N-13 [P2] 效果下限有理化容差

**改动** 去掉 `limit_denominator(10**6)`；浮点下限只在最短表示超过 12 位小数时按 12 位半偶舍入。

**测试** `test_effect_floor_not_snapped`。复现：0.4000001 不再被当作 2/5。

### N-14 [P2] 负零公示 — `round_half_up_1dp` 零值去符号；`test_negative_zero_and_half_up_edges`。

### N-15 / S-22 [P2] bootstrap 层/组只取自答卷

**改动** `scoring/bootstrap.py::planned_strata_groups(*suites)`：层与事实组取自冻结题包（题目 + 状态链）。

**测试** `test_planned_strata_groups_from_package`；接线后 `test_bootstrap_strata_from_frozen_package`。

### S-07 [P1] 子项层权重

**改动** `subitem_weights()`：`stratum_weights` 可为共享表或按子项登记（`A_checkpoint, A_full_chain, B_coverage, B_full_evidence, B_precision, C_grounded, C_uncertainty, C_boundary`）；按子项登记时缺任一子项 → ValueError。dual 的 `d_w()` 同口径。

**测试** `test_S07_per_subitem_stratum_weights`（审计 R8：sA 无边界题、sB 有，按子项登记后 C 可算，与 dual 一致）。合并后三路差分新增专项：C 子项覆盖不同层的随机用例 8000 组 0 差异。

**残余风险** pipeline 目前不传权重（等权 + 计划层判缺）；正式榜若要非等权，需在冻结配置中登记每子项权重并由 pipeline 读入。

### S-18 [P2] C 子项与严格通过使用不同标志

**改动** 部分可答题的“正确保留不确定性”子项也要求 `not has_extraneous_unsupported_or_conflicting_claim`（与严格通过一致）。dual 同步。

**测试** `test_S18_partial_with_extraneous_claim_flag`。

**残余风险** 虚假前提/过期/冲突题的子项仍只看不确定性保留（规范对这些题型没有“不得附加无据主张”的子项要求，严格通过另行判定）。

### S-12 [P1] 跨人物审计

**改动** `audit_cross_entity_leak`：未授权且已披露 → 系统使用边界失败（不再要求协议隔离了输入）；`EligibilityInput.cross_entity_path_unclear` >0 → ③。

**测试** `test_S12_unauthorized_disclosure_without_isolation_flag`；合并后 `test_path_unclear_counts_to_dispute`、`TestDualS12`。

**残余风险** pipeline 主/审计套件都以 `protocol_isolated_inputs=True`、证据完整调用审计，目前不会产生“路径不明”；该计数是为将来的真实审计路径预留的接线。

---

## 集成说明（core 留给 `harness/pipeline.py` 的接线，合并提交 `e94d39d` 完成）

1. 两处 `build_tapped_retrieval_sample(...)` 都传 `budget_tokens=self.budget_tokens`。测试：`TestBudgetTokensWired`；变异 I01/I02 被杀。
2. `EligibilityInput` 新增 `judge_parse_failures`（在构造前计算；删除旧的事后改写，原先只把“可推荐”改为 ③）和 `cross_entity_path_unclear`（Stage 5 按审计结论计数）。测试：`TestEligibilityInputsWired`（4 条）；变异 I03/I04 被杀。旧测试 `test_v8_live_readiness.test_10` 的触发原因字符串随之更新（宽松裁判 + 不可解析判决：状态为 ③ 或更高优先级）。
3. 正式模式：pipeline 把 `check_formal_main_suite(main_suite, main_suite_file)` 的原因并入 `formal_ineligible_reasons`；CLI 正式路径用同一函数替代原 `_main_suite_sealed_flag`。**只保留一个清单校验器**：`harness/integrity.py::verify_sealed_bundle` 先调用 core 的 `verify_sealed_manifest`（签名、键集合、哈希、秘钥强度），再叠加执行层的位置策略与拷贝检测；`sign_sealed_manifest` 委托给 core 的 `sign_manifest`。`SEALED_MANIFEST_INTERFACE.md` 已按 core 实际输出改写（五个键、主套件不进 `units`、ASCII 规范化 JSON、秘钥强度）。测试：`TestOneSealedVerifier`、`TestCliFormalMainSuiteGate`、更新后的 `TestR08Sealed`；变异 I07–I10 被杀。
   - 合并中发现并修复的接口缺陷：生成器先写 `SHA256SUMS.json` 再写 `sealed_manifest.json`，而 CLI 对 `SHA256SUMS.json` 做 fail-closed 校验，会把清单本身判为“未登记文件”——core 生成的封存包原本无法被 CLI 接受。`verify_sha256_manifest` 增加 `ignore_names`，CLI 校验封存包时排除 `sealed_manifest.json`（该文件另有 HMAC 校验）。
4. bootstrap `strata_groups = planned_strata_groups(main_suite, audit_suite)`。测试：`test_bootstrap_strata_from_frozen_package`；变异 I05 被杀。
5. 改写稳定性用 `paraphrase_qids(main_suite)`，不再看 `_para` 后缀。测试：`test_paraphrase_by_flag_not_suffix`（qid 全部换成不透明 ID 后结果不变）；变异 I06 被杀。
6. D 状态 `设施故障需重跑`：pipeline 原样公示状态字符串（Markdown/HTML 两种榜单均可渲染），资格机因 `d_enabled=False` 与 `infra_failure_rerun_required` 判 ④。测试：`test_infra_d_status_displayed_and_not_recommendable`。
7. 不透明 ID 的组合：执行层把插件看到的 session 再做一次每跑 HMAC（`se_<HMAC>`），core 的封存 session/qid 本身已不透明。qid→答卷的关联完全在 harness 侧用冻结 qid 完成，插件从不接触 qid，因此两层不透明化不会破坏关联。测试：`test_sealed_opaque_ids_and_per_run_session_hmac`（真实封存套件、2 跑：插件看不到任何封存 session id，每个计划 qid 每跑恰好判一次）。
8. 合并时的语义冲突：`test_v26_fix3_exec.test_scores_unchanged_by_fixed_schedule` 固定了 B=86.1（v0.2.2 的 B 规则）；core 的定位区间规则下同一参考系统 B=87.3（core 树不带固定调度时也是 87.3），期望值已更新并注明。
9. dual_impl 的资格函数补上 `cross_entity_path_unclear`（S-12），否则三路差分中主/双不一致；`TestDualS12` + 变异 X37。
