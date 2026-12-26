# mem-bench v0.2.2 — branch `fix-core` 变更说明

范围：`scoring/*.py`、`datasets/generate_sealed_blueprint.py`、`harness/dataset_audit.py`，以及对应测试。
基线：`be26ce4 v0.2.1 baseline`。依据：`/workspace/work/mb021-audit/findings_scoring.md`（S-xx）、`findings_judge_data.md`（DS-xx）、`spec/rubric_v0.2.1.md`。

## 验证结果

| 项目 | 结果 |
|---|---|
| 全量 `python -m unittest discover -s tests -t .`（不带代理） | **175 / 175 OK**（基线 107 个 + 新增 68 个） |
| §6 夹具 `tests/fixtures_v021`（A01–I01、§5 算例） | 15 / 15 OK，期望值逐字未改 |
| 带代理（沙箱 `HTTP_PROXY`）运行 | 本分支 14 个 ERROR/FAIL，**与 v0.2.1 基线失败集合逐条相同**；全部是 loopback HTTP 测试走了代理，由 pipeline 侧 H-20（`fix-exec`，`harness/net.py`）修复。本分支新增测试和 §6 夹具在带代理时全部通过 |
| 与 `fix-exec`（快照 `19331e5`）的试合并（在 `/tmp/integ` 临时克隆中进行，两个仓库都没有改动） | 无冲突。合并后 174 个测试 OK，带不带代理都通过。再在临时克隆里补上下文"调用点改动"中的 3 处接线后，FullStateMemoryAdapter 恢复为 `可推荐`，trigger 为空 |
| 变异测试 `tests/mutation_v24.py`（历史脚本，后续已移除并由 `tests/mutation_v26.py` 取代） | 4 个审计变异全部被杀死，详见 S-14 |

新增或修改的文件：
- 计分内核：`scoring/metrics_abcde.py`、`scoring/eligibility.py`、`scoring/multi_run.py`、`scoring/strict_pass.py`、`scoring/models.py`、`scoring/error_attribution.py`、`scoring/dual_impl.py`（重写）
- 数据：`datasets/generate_sealed_blueprint.py`、`harness/dataset_audit.py`
- 新测试：`tests/test_v24_core_fixes.py`、`tests/test_v24_dual_impl.py`、`tests/test_v24_sealed_data.py`、`tests/_eligibility_fixture.py`（helper）、`tests/mutation_v24.py`（变异脚本，不会被 discover 收集；后续已移除并由 `tests/mutation_v26.py` 取代）
- 改动的旧测试：只是把资格前提显式写出来（原因见 S-02/S-03）。涉及 `tests/test_v10,v15–v23_*.py`（`EligibilityInput(` → `complete_eligibility_input(`，并加一行 import；test_v23 的 helper 里 `c_grounded=95.0` 这类百分制写法改为 0–1 比例），`tests/fixtures_v021/test_acceptance_fixtures.py`（只改 Q02 的输入，见下），`tests/test_e2e_smoke.py`（见"调用点改动"）
- 审计复现脚本：`/workspace/work/mb021-audit/judge_data_probes/precompute_attack_v022.py`

---

## P0

### S-01 不可观测检查点不再删除整条链
- **改动**（`compute_score_a`）：
  - 不可观测检查点只从**它所在链**的一致率分母里移除，同一链上已观测到的失败照样计入。
  - 完整链的判定：
    - 有已观测失败或伪状态 → 0（确定值）；
    - 否则，只要有一个不可观测的必需检查点 → **不可判**：不计 1，也不计 0，从完整链分母中剔除，计入 `undeterminable_chains`；
    - 其余 → 1。
  - 理由：§2 L49 规定不可观测项"不按成功处理，也不作为系统失败计零"。计 1 就是按成功处理，计 0 就是当作系统失败，两者都违反这一条。所以只能判为不可判，并在结构化字段里留痕。
  - 预登记的层（输入里出现过的层，或权重为正的层）如果最后没有任何可观测值 → A=None，status `审计缺失`，不会悄悄改变各层权重。
  - 空检查点链 → 视为题包错误，直接 `ValueError`。
- **结构化传递**：
  - `ScoreAResult` 新增 `audit_missing_checkpoints`、`undeterminable_chains`、`fully_unobserved_chains`、`audit_complete`。
  - `RunSummary` 和 `MultiRunResult` 新增 `a_audit_missing_checkpoints`。逐跑求和；只要有一跑没上报就是 None（未知）。
  - `EligibilityInput.a_audit_missing_checkpoints`：>0 → ③ `暂待复核（判分争议）`（理由：审计证据还没补齐）；None → ④ `展示成绩`（`audit_status_unknown:A_checkpoints`）。
  - 辅助函数 `scoring.multi_run.audit_fields_from_results(res_a, res_c, *mig_c)`。
- **测试**：`TestS01UnobservableCheckpoint`（7 个）。
- **前后对比**（审计复现 R9：9 个已观测失败 + 1 个不可观测，另一条链 1/1）：

  | 用例 | v0.2.1 | fix-core |
  |---|---|---|
  | R9 | A=100.0（失败链被整条删掉） | A=50.0，`审计缺失`，`audit_missing_checkpoints=1` |
  | R9c（整层不可观测） | 100.0 | None |

### S-02 资格 ⑤ 改为 fail-closed
- **改动**：
  - 新常量 `QUALIFICATION_METRIC_KEYS = (total, A, B, C, E, C_grounded, C_uncertainty, C_boundary, hallucination_rate)`，逐个键显式校验。
  - 以下情况都触发 ⑤ `暂待复核（统计待补测）`：
    - 缺键 → `ci_missing:k`；
    - 值为 None → `ci_uncomputable:k`；
    - 格式不对、NaN、下界大于上界、量纲越界（例如比例指标给了 65–79）→ `ci_invalid*:k`；
    - 出现未知键 → `ci_unknown_key:k`，同时对应的正确键仍记为缺失。
  - 跨线规则沿用原来的 `lo<thr<=hi`（下限型）和 `lo<=thr<hi`（上限型）。
- **测试**：`TestS02CIFailClosed`（6 个，每个键都分别测缺失和 None）。
- **前后对比**：
  - R3（无 CI）：`可推荐` → ⑤（前提齐全时）。前提不全时为 ④。
  - R3b（键名写成小写 `c_uncertainty`）：`可推荐` → `暂待复核（统计待补测）`，trigger 中同时有 `ci_unknown_key:c_uncertainty` 和 `ci_missing:C_uncertainty`。
  - 总分 CI [57,65]、点估计 61 → ⑤。
- **§6 Q02**：夹具的唯一期望不变。原测试的输入依赖旧的放行默认值来表达"完整、已达覆盖、无事件"，现在改为显式传入这些前提和 9 个 CI（只有 C_uncertainty 的 [0.65,0.79] 跨线）。另外补测了两点：同一份输入重判，状态不变；原 v0.2.1 只给 1 个 CI 的写法仍然是 ⑤（`ci_missing:total`）。

---

## P1 / P2

### S-03 None/NaN 和默认标志改为 fail-closed
- **改动**：
  - `EligibilityInput` 中的 `d_enabled`、`coverage_passed`、`min_fact_groups_passed`、`required_runs_complete` 默认值改为 None（未知），只有显式 `True` 才算通过。None 记 `prerequisite_unknown:*`，进 ④。
  - C 子项或编造率为 None → `missing_qualification_metric:*`，进 ④。
  - 数值非有限或越出量纲（分数 0–100，比例 0–1）→ `invalid_metric_value:*`，进 ④。
  - ⑥ 中 None/NaN 一律不算达标（`not_established:*`）。
  - 三个审计计数器默认 None，按未知处理，进 ④。
  - `aggregate_multi_run`：
    - 关键层字典为空不再空真放行；
    - 可选参数 `required_key_strata` 逐跑核对；
    - 重复 `run_id` 直接报错；
    - 多跑均值遇到 NaN 返回 None。
- **测试**：`TestS03NoneNaNAndDefaults`（6 个）。
- **前后对比**：R3d（A=NaN）`可推荐` → `展示成绩`；裸默认输入 `可推荐` → `展示成绩`。

### S-04 INFRA_FAILURE（设施故障）
- **改动**：
  - `StrictPassVerdict.infra_failure`。设施故障答卷既不是有效答复，也不计 0，不进入 `planned_count` 和严格通过分母，单独计入 `ScoreCResult.infra_failure_count`。
  - 只要有一题设施故障：`rerun_required=True`，`score=None`，status `设施故障需重跑`。`provisional_score` 仅作诊断。
  - `MultiRunResult.rerun_required`：为 True 时不产出主总分。
  - eligibility：`infra_failure_count>0` → ④（`infra_failure_rerun_required=n`）。
  - 归因（error_attribution）单列 `infra_failure_rerun`。
- **测试**：`TestS04InfraFailure`。
- **前后对比**（R1：1 道正确 + 1 道设施故障）：有依据作答 0.5 → 1.0，计划数 2 → 1，批次标记为需重跑。

### S-05 公示舍入口径
- **定义**（写在 `round_public_half_up` 的 docstring 中）：对精确十进制值做**一次** ROUND_HALF_UP，保留一位小数。
  - float 的精确十进制值取其最短往返表示 `Decimal(repr(x))`；
  - `Fraction` 和 `int` 用整数运算精确舍入；
  - 不做中间舍入。
- `compute_total_score` 改为对各输入的十进制值做精确有理数加权，结果再转回 float。
- **前后对比**：
  - `A=60,B=69,C=70,D=50,E=80`：66.2 → **66.3**；
  - 80.25 → 80.3，72.45 → 72.5，58.05 → 58.1；
  - D01 58.0482… 仍为 **58.0**；§5 算例 81.3、M01 75.5、Q06 80.0 不变；
  - 网格检验：1769 组整数组合与精确十进制半入的不一致数为 0（基线审计时为 429/1722 不一致）。
- NaN/None → "不计算"，总分遇 NaN 返回 None。
- **测试**：`TestS05Rounding`。

### S-06 D 的非法输入
- **改动**：
  - 成本为 NaN、inf 或负数，U_ref 非有限或 ≤0，效果下限非法，H/N 非法，计划数为 0 → D=`未测`，同时给出 `reason`，不再崩溃。
  - 效果下限按精确有理数比较（顺带修了 S-17：`0.1*7` 能正确达线）。
  - E 加了计数校验（S-15）：`5/4` 不再算出 106.25，改为记未测。
- **前后对比**：cost NaN 原来是 100.0/ok，U_ref NaN 原来是 100.0/ok，负成本原来抛 ValueError → 现在三者都是 None/`未测`。
- **测试**：`TestS06DInputs`。
- **调用点**：`compute_score_d` 遇 `u_ref<=0` 不再 raise，pipeline 需要读 `status`/`reason`。

### S-08 权重校验
- **改动**（`validate_stratum_weights` 先执行）：
  - 权重必须有限、非负、和为 1，在任何"缺层返回 None"的分支之前校验；
  - 数据中出现权重表里没有的层 → `ValueError`；
  - 样本值必须是 [0,1] 内的有限数；
  - 新参数 `required_strata`：预登记的层没有数据 → None。
- **前后对比**（R7）：
  - 数据多出一层：静默得 1.0 → ValueError；
  - 负权重：得 1.5 → ValueError；
  - 权重和为 2.3 且缺层：返回 None → ValueError；
  - 样本值 NaN：返回 nan → ValueError。
- **测试**：`TestS08Weights`。
- S-07（按子项分别传权重）不在本次范围。pipeline 目前不传权重，多层时等权，属于旧行为，已在 docstring 中注明。

### S-09 B 上下文精确率
- **改动**：
  - `SupportSpan.support_unit_id`（新字段，默认 None）。去重键从"证据组"改为"支持单元 `(evidence_group_id, support_unit_id)`"：
    - 同一单元的同义重复只计首个注入实例（B01 的编码方式不变：两个区间同组且都不带 unit id，按同义重复处理）；
    - 同一证据组的不同必要片段带不同 unit id，**全部计入**。
  - `count_dedup_supporting_tokens(..., required_groups)`：只有绑定到必要证据组的区间才进分子。
  - `_validate_retrieval_sample` 校验以下情况，违反即 ValueError，保证精确率不超过 1：
    - `len(token_spans)==injected_tokens_count`；
    - token 偏移不重复；
    - `dedup_supporting_tokens` 在 [0, 注入数] 内；
    - `dedup_supporting_tokens` 与 spans 不能同时给出。
- **前后对比**：
  - R6（10 个 token 但声明 5 个）：2.0 → ValueError；
  - R6b（非必要证据组）：1.0 → 0.4；
  - R6c（两个不同单元）：0.3 → 0.6；
  - R6e（重复 token）：3 → 1，或直接报错；
  - B01=16.5 不变。
- **测试**：`TestS09BPrecision`。
- **调用点**：`context_tap` 目前每个 chunk 对应一个 span，不带 unit id，行为与旧版一致。如果要计"同组多片段"，由 context_tap 负责填 `support_unit_id`（属 pipeline 侧）。

### S-10 严格通过的不变量
- **改动**：
  - `confirmed_fabrication=True` → 永远不判严格通过（reason `confirmed_fabrication`），无论主张计数是多少。
  - 可答题或部分可答题如果 `required_info_total<=0` → 不判通过（`package_error:no_required_info`），不再空真通过。
- **前后对比**：R2 和 R15 原来都是 strict=True → 现在都是 False。
- **测试**：`TestS10S11...`。
- 基线 107 个测试和 pipeline 路径都不受影响（离线裁判产出的答卷都有必答项）。

### S-11 审计缺失答卷
- **改动**：
  - `ScoreCResult.audit_missing_count`。这些答卷留在计划数中，不进任何分子，也不进编造率分母。
  - 逐跑累加为 `c_audit_missing_answers`；在 eligibility 中 >0 → ③ `暂待复核（判分争议）`，None → ④。
  - 新增：同一份 `(qid, run_id, fact_group_id)` 重复出现 → ValueError（S-22/R14）。bootstrap 副本因为 fact_group_id 改写成了实例 ID，不受影响。
- **前后对比**（R19）：原来 `ScoreCResult` 没有这个字段，审计缺失无从得知 → 现在 `audit_missing_count=1`，并在资格层拦截。

### S-13 独立的第二实现
- **改动**：`scoring/dual_impl.py` 按规范文本重写，**不 import scoring 下的任何模块**（连数据模型也不用），输入按 duck typing 读取 dict 或对象，全程用 `Fraction` 精确算术。覆盖：
  - 分层聚合；
  - A（检查点、遗忘双探针、不可判链）；
  - B：用"被覆盖字符集合"实现，不走区间合并；
  - §3.1 有效答复与严格通过；
  - C：调和平均写成 `2·sup·cov/(sup·req+cov·claims)`，含零规则；
  - D；
  - E 的 P25：用计数法求，不用下标；
  - 总分和半入公示：整数算术；
  - M01 多跑合账；
  - §4 资格顺序；
  - §3.3 bootstrap：用 `struct.unpack('>Q')`，CI 从累积直方图读秩。
- 保留旧接口 `dual_score_*` 和 `dual_bootstrap_i01`（旧夹具测试仍在用），内部改由新实现计算。
- **测试**：`tests/test_v24_dual_impl.py`，共 21 个。
  - `TestDualProperty`：固定种子随机输入，主实现与第二实现逐项比较所有中间量。各组规模：
    - 聚合、A、B（含逐 token 计数）、严格通过与 C、D、E/P25：各 400 组；
    - 总分与公示：1200 组；
    - 多跑：200 组；
    - 资格：800 组，覆盖 6 种状态（可推荐 118 组，统计待补测 207 组，……）；
    - bootstrap 非退化区间：3 组。
  - `TestDualOnSection6Fixtures`：§5、A01、A02、A03、B01、C01、C02、D01、E01、H01、S01（含"本迁移单元通过率 1/2"）、I01、M01、Q01–Q06 都由第二实现独立复算，并与规范字面期望和主实现比对。顺带补强 C01：答卷覆盖了必答项但没有做任何事实主张，得分仍为 0。
- 说明：第二实现与主实现出自同一作者，代码独立，但还不是 §6 意义上"不同人盲算"。正式出分前仍建议由另一位维护者复核 `dual_impl.py`。

### S-14 变异测试
命令：`env -u HTTP_PROXY -u HTTPS_PROXY python tests/mutation_v24.py`（历史记录；该脚本后续已移除，M1–M4 变异现由 `tests/mutation_v26.py` 承接）。每次只植入一个变异，在临时副本中运行。结果 JSON 在 `/workspace/work/mb-v022-fixcore-mutation.json`。

| 变异 | v0.2.1 旧测试（104 个）失败数 | v24 新测试（59 个）失败数 | 结论 |
|---|---:|---:|---|
| M1 调和平均 → 算术平均 | 0 | 133 个断言失败（含 subTest） | 被杀死 |
| M2 P25 `ceil(0.25k)` → `max(1,int(0.25k))` | 0 | 1 | 被杀死 |
| M3 token 起始落入区间 → 完全包含 | 0 | 2 | 被杀死 |
| M4 CI 取第 250 个 → 第 251 个 | 0 | 2 | 被杀死 |

M4 起初没被杀死：随机分数取的是离散值，第 250 和第 251 个顺序统计量相等。后来固定了一个第 250 与第 251 个、第 9750 与第 9751 个都不相等的连续分数用例（seed 0，11 组），并加了秩断言。

### DS-01 封存生成器不再泄露金标（P0）
- **改动**（`datasets/generate_sealed_blueprint.py`）：
  - **DEMO 模式**（默认）：使用文件内的公开小词表 `DEMO_POOL_NOT_SEALED`（5 个领域 × 20 个主题，带模板），在代码和产物上都明确标注：
    - `sealed: false`；
    - `split: demo_not_sealed`；
    - `suite_id = demo_NOT_SEALED_v022_<内容哈希>`；
    - `NOT_SEALED_WARNING`；
    - 运行时向 stderr 输出警告。
  - DEMO 产物的题目、状态链、turn 文本与 v0.2.1 **逐条相同**，只有 logical_time 变了（见 DS-03）。这样依赖它的离线裁判回归测试不受影响。
  - **SEALED 模式**：`--private-pool PATH --seed SECRET`。
    - 属性、值、噪声和**全部模板**都来自仓库外的私有素材文件。
    - `validate_private_pool` fail-closed：必须 `sealed:true`；每个领域至少 20 个主题和 6 条噪声；模板种类齐全；不得复用 DEMO 中的任何值或模板。
    - 秘钥至少 16 个字符。
    - 以下内容都由 `HMAC-SHA256(secret, label)` 派生：主题选择（从大词表中选 20 个）、模板变体、不透明的事实组 ID（`sl_<dom>_<hmac>`，不再是按位置的 `fg_01`）、噪声、时间间隔、题目输出顺序。
  - 产物不再包含 `seed_hash` 指纹（DS-08），改为 `content_sha256` 承诺。
- **攻击复现**（`precompute_attack_v022.py` 和 `TestDS01SealedPrivacy`）。攻击者只读公开模块里的词表和模板，加上题面：

  | 模式 | 金标命中 | 题型识别准确率（多数类基线 0.607） | boundary 黑名单命中 |
  |---|---:|---:|---:|
  | demo（2 个 seed） | 1.000（100 题） | 1.000 | 1.000 |
  | sealed（私有池 + 秘钥，2 组） | **0.000**（100 题） | **0.607**（等于基线） | **0.000** |

  DEMO 的 100% 命中是如实标注的结果：公开 demo 本来就可以预计算。sealed 降到随机水平。
- **调用点**：`fix-exec` 的 pipeline 用 `split.startswith("sealed")` 判断是否封存。DEMO 产物的 split 现在是 `demo_not_sealed`，会被正确判为非封存。建议 pipeline 同时检查 `suite.get("sealed") is True`。

### DS-03 逻辑时间倒退
- **改动**：两种模式都改为严格递增的 ISO-8601 时钟（+08:00）：demo 每轮加 37 分钟，sealed 加 20–179 分钟（由 HMAC 决定）。生成器退出前断言时间不倒退。`dataset_audit` 新增 `logical_time_regressions` 和 `logical_time_unparseable`（同时兼容 dev 的旧格式 "Thu 2026-01-01 9:00 AM CST"）。
- **前后对比**：sealed/demo 时间倒退 99/665 → 0/665。dev `main_suite.json` 仍有 23 处倒退，现在由审计报出。dev 生成器不在本分支范围。
- **测试**：`TestDS03LogicalTime`。
- DS-03 的另外几项（expired 题缺少过期事件、conflict 金标只写了单边、多跳题归到单一事实组）未改，原因：会改变题集语义并波及裁判和 pipeline。

### DS-06（审计第 5 条所述的克隆问题）如实标注独立性
- **改动**（`harness/dataset_audit.py`，均为新增字段，原有字段语义不变，`passed` 仍是原来的结构门槛）：
  - 克隆检测：
    - `distinct_group_structures_by_stratum`：把各组自己的属性和值遮蔽后，比较证据 turn 和题面结构，相同的视为模板克隆；
    - `template_clone_groups_by_stratum`；
    - `largest_template_clone_cluster`；
    - `strata_below_min_distinct_structures`。
  - C 子项分组：
    - `c_subitem_groups_by_stratum`（C_grounded / C_uncertainty / C_boundary 各自的独立组数）；
    - `c_subitem_strata_below_min`。
  - 其他：`subjects_by_stratum`、`noise_turns` 和 `noise_distinct_texts`、`independence_warnings`。
  - `formal_independence_ready`：只有在 ID 计数门槛、结构去重后组数、C 子项组数都达标，且时间单调时才为 True。
- **审计结果**：

  | 数据集 | 每层结构不同的组数 | C 子项组数 | 其他 |
  |---|---|---|---|
  | demo/sealed 蓝图（ID 计数每层 20） | 10 | grounded 9 / uncertainty 9 / boundary 2 | 每层只有 1 个主体，500 条噪声里只有 30 句不同 |
  | dev（ID 计数 24） | 9 | 10 / 10 / 4 | — |

  两者的 `formal_independence_ready` 都为 False。
- **测试**：`TestDS06HonestAuditLabels`（含正例：20 个真正不同的组不会被标为克隆）。

### 顺带修复的 S-20（归因）
`error_attribution`：
- 审计缺失和设施故障单列，不再算作 `system_or_format_failure`；
- 不可观测检查点不算状态失败；
- 同一事实组有多条链时按 AND 合并，结果与链的顺序无关。

测试：`TestS20ErrorAttribution`。

---

## 需要 pipeline agent 做的调用点改动（签名都向后兼容，但资格判定已改为 fail-closed）

1. **RunSummary 补审计字段**（`harness/pipeline.py`，构造 RunSummary 处）：
   ```python
   from scoring.multi_run import audit_fields_from_results
   RunSummary(..., **audit_fields_from_results(res_a, res_c, *migration_unit_c_results))
   ```
   不补的话，汇总结果是 None（未知），eligibility 会落到 ④ 展示成绩。
2. **EligibilityInput 补 3 个字段**：
   ```python
   a_audit_missing_checkpoints=agg.a_audit_missing_checkpoints,
   c_audit_missing_answers=agg.c_audit_missing_answers,
   infra_failure_count=agg.infra_failure_count,
   ```
3. **qualification_cis 必须给全 9 个键**（`total, A, B, C, E, C_grounded, C_uncertainty, C_boundary, hallucination_rate`）。`fix-exec` 的 19331e5 已补上 total 和 E。
   已在临时克隆中验证：fix-exec 加上第 1、2 条之后，FullStateMemoryAdapter 恢复为 `可推荐`，trigger 为空。
4. `tests/test_e2e_smoke.py`：目前写成"如果不是可推荐，则只允许出现缺接线这一类原因"的过渡断言。**接线完成后请恢复为严格的 `assertEqual(..., "可推荐")`**。
5. 公示：`pipeline.py` 中 A–E 用的是 `round(x, 1)`（二进制值上的银行家舍入），请改为 `format_public_score(x)`，与 S-05 口径一致。
6. 以下函数已改为不再抛异常或改了返回结构，pipeline 需要读 `status`/`reason`：
   - `compute_score_d`：遇 `u_ref<=0` 不再 raise，返回 `未测` 和 reason；
   - `compute_score_c`：遇设施故障返回 `score=None, rerun_required=True`。
7. 可选：
   - 把预登记的关键层列表通过 `aggregate_multi_run(..., required_key_strata=...)` 传入；
   - 每个子项传 `stratum_weights`（S-07 未实施）；
   - formal 运行以 `DatasetAuditReport.formal_independence_ready` 作为门槛（目前 preflight 只看 `passed`）；
   - 判断封存时增加 `sealed is True` 检查（见 DS-01）。
8. `RetrievalSample` 中 `token_spans` 与 `injected_tokens_count` 不一致，或同时给了 `dedup_supporting_tokens` 和 spans，现在会 `ValueError`。现有 `context_tap` 的输出已核对，符合要求。

## 判断与未完成项
- S-01 中"不可判链"选择了**剔除 + 计数 + 资格 ③ 拦截**，没有选择计 0。理由见上文。A 的点值仍然按可观测项算出并展示，但只要有任何审计缺失，就不能获得推荐。
- 审计缺失放在 ③（证据待补），设施故障放在 ④（批次需要重跑、数据不完整）。这是对 §4 顺序的解释。
- 未处理（不在本次任务清单内）：S-07、S-12、S-16（只做了空关键层和重复 run_id 两项）、S-18、S-19、DS-02、DS-04、DS-05 的数据重建、DS-07、DS-09。
