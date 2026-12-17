# DEVIATIONS & COMPARABILITY AUDIT LOG (v0.2.1)

本文件用于记录正式测评中任何偏离《通用记忆系统测评评分标尺 v0.2.1（试测冻结版）》默认口径的配置、环境变更或样本裁定，确保每一条公开榜单成绩均可审计、可复现（对应 §4 可比性门禁 P01/P02 与 Mnemoverse Stock-vs-Tuned 披露原则）。

v0.2.3-audit.3 的执行口径见 [正式实测与发布手册](docs/LIVE_EVAL_RUNBOOK.md)。以下保留原始冻结台账与版本沿革。

## 1. 固定冻结基线（严禁在同批对比中混用）

| 项目 | 锁定值 / 要求 | 校验方式 |
|---|---|---|
| 评分标尺版本 | `v0.2.1 (2026-12-06 试测冻结版)` | `cli.py verify-fixtures` |
| 数据集完整性 | `datasets/SHA256SUMS.json` fail-closed | `cli.py preflight` |
| 统一价目表 | `spec/price_table_v1.json`（忽略供应商折扣账单） | `scoring/metrics_abcde.py` |
| 裁判一致性门禁 | Cohen's Kappa `>= 0.75`（当前仓库自带 50 题合成自检夹具 `synthetic_smoke_fixture`；正式发榜前须替换为真实双人盲标集并通过 `--require-calibration-gate` 校验） | `judges/calibration.py` |
| 默认榜单口径 | `stock_default`（出厂默认参数；调优跑分须标注 `tuned_ceiling` 且不入主榜） | `cli.py smoke-test --config-profile` |

## 2. 候选插件偏差登记表（正式测前填写）

| Plugin ID | Commit SHA | Track (`native`/`blackbox`) | Config Profile (`stock_default`/`tuned_ceiling`) | 偏差说明（如外部依赖、模型替换、超时放宽） | 可比性影响（P01/P02） | 审批人 |
|---|---|---|---|---|---|---|
| `ref-full-state-memory` | local-ref | `native` | `stock_default` | 模拟冒烟参考上界 | 无（仅冒烟） | — |
| `baseline-standard-rag` | local-ref | `native` | `stock_default` | 成本锚点 `U_ref` 参考基线 | 无（仅冒烟） | — |

## 3. 人工仲裁回填记录

所有触发 `human_review_queue.jsonl` 的边界题与幻觉争议题，须由至少 2 名评审员独立裁定，并通过 `judges/calibration.py:apply_human_arbitration_overrides()` 签名回填，严禁手工直接修改 `04_judgments.jsonl`。

## 4. 当前离线交付边界披露

- **兼容矩阵范围（维度 E）**：内置 `install_matrix.py` 在单机无网沙箱中执行的是真双进程冷重启（`MEM_BENCH_STORAGE_DIR`）与同宿多运行时环境配置探测（`compat_scope: same_host_multi_runtime_env_profiles`）；跨操作系统/跨 Python 主版本的正式兼容矩阵需在有网 CI / Docker 多环境执行后通过 `--install-matrix <json>` 注入。
- **裁判校准集**：`datasets/calibration/judge_calib_50.json` 为合成自检夹具（`synthetic_smoke_fixture`），用于验证校准管线、退化标签拦截与 fail-loud 逻辑；正式发榜前必须由至少 2 名人工评审员对真实运行样本完成盲标并通过 `cli.py calibrate-judge --pack <human_pack> --judge-url <url>`。
- **真实候选插件接入**：当前 20 个 DSH 候选插件尚未在无网沙箱中拉取与实测（`0/20`），仓库内榜单产物为参考基线与故障仿真器的端到端验证结果。
- **离线 C 维启发式定位**：`OfflineAnswerAndJudgeEngine` 的实体剥离残余谓词核查仅用于无网冒烟自检；正式对外榜单必须接入经人工盲标校准（`Cohen's Kappa >= 0.75` 且 `formal_gate_eligible=true`）的 HTTP LLM 裁判（`--judge-url`）。
  - **覆盖/支持为断言级（MBC-01）**：`required_facts` 不再按整篇答案的裸子串计数。一个必答事实只有在某从句中作为完整、有上下文接地、未被否定/更正/替换/降级的断言出现时才计入 `required_info_covered` 与 `supported_claims`：孤立事实词（如只写“燕麦美式。”）、错值后附正确词（“目前是拿铁。燕麦美式。”）、否定（“不是燕麦美式”）、更正/旧值（“是旧记录/已过期/是错的”）以及替换值（“燕麦美式已经换成拿铁”）均不计覆盖、不能严格通过，C 的有依据作答分也为 0。离线读者 `generate_answer` 相应输出完整断言句（如“咖啡偏好是燕麦美式。”）而不是裸值词。正式 HTTP LLM 裁判路径不经过该启发式，不受影响。
  - **否定对象依据关（对象无据即判无据）**：离线启发式对上下文未提及对象的否定断言（如“你不养猫”“你不抽烟”等）一律按未支持断言拦截，仅豁免上下文已出现或落在上下文领域锚定替代词表内的良性排除式否定。
  - **跨语种作答边界**：离线启发式基于同语种词面与规范化匹配，纯中文上下文下的纯英文作答（或跨语种语义翻译改写）会被判为 `unsupported`；跨语种正式评测须通过 `--judge-url` 接入经人工盲标校准的 HTTP LLM 裁判。
- **跨平台产物可复现范围**：`datasets/`、`smoke_leaderboard.{md,html}`、`diagnostic_scorecard.md` 统一 UTF-8 + LF 且跨平台逐字节一致；`smoke_leaderboard.json` 已对金额/比率/CI 做 6 位小数归一，但因包含 `host` 与实际执行耗时 `elapsed_ms`，仅在同平台静态字段下逐字节一致。

## 5. v0.2.2 执行层修复（fix-exec 分支）后的已知边界

- **插件输入**：回放只向插件发送原始对话与协议白名单字段（当前仅 `trust_level`）；`fact_op/value/evidence_group_id/fact_group_id/is_future_sentinel` 等金标只留在评测端。内置基线改为从正文做规则解析，因此仍是参考锚点而非 SOTA。
- **隔离强度**（v0.2.3 已更新，见 §6）：正式模式拒绝进程内 `--adapter`。子进程插件使用白名单环境变量、临时 cwd/HOME/TMPDIR，但仍以同一 OS 用户运行，可按绝对路径读文件、可直连外网；真正的文件系统与出网隔离仍依赖容器方案（`deploy/` 尚未落地，H-21 未闭环）。进程内冒烟插件在独立线程执行，只能挡住调用栈窥探，不是安全边界。
- **D 成本口径**：D 只来自每跑持久化账本 `05_metering_ledger.jsonl`（答题模型用量 + 经计量代理令牌的插件模型调用 + 评测端实测 CPU / 插件申报的本地资源）。账本缺失、不可读、复用阶段缺成本行、HTTP 插件未申报本地资源、`U_ref` 不可得时，D 记 `未测`。本框架不强制插件出网只能走代理，绕过代理的调用无法发现（报告中带 `caveat`）。离线冒烟的答题成本按冻结分词器计数，不是真实上游 `usage`。
- **E 数据来源**：公开 `datasets/migrations` 只能产出冒烟预览 E（标注 `public_dev`）；正式模式下 E 需 `--sealed-root` 提供的封存迁移单元及评测端实测安装冒烟，否则记 `未测`。HTTP 探针不算安装实测（正式 E 记 `未测`）。自报 `--install-matrix` 必须带 `plugin_id`（可选 `plugin_sha256`），只作用于该插件，永不作用于参考锚点，且不能进入「可推荐」。
- **裁判校准门禁**（v0.2.3 已改为签名注册表，见 §6；以下为 v0.2.2 旧口径）：正式门禁要求校准包 SHA-256 列入 `spec/calibration_pack_allowlist.json` 且 `formal_eligible=true`、样本 ≥50 且两类标签都有、引擎为 HTTP LLM 裁判，并在评测时比对裁判模型名、温度与完整模板 SHA-256。当前白名单只登记了合成夹具（`formal_eligible=false`），因此**目前任何正式评测都会被门禁拒绝**，直到登记真实双人盲标包。

## 6. v0.2.3 偏差与已知边界（fix3-exec 执行层 + fix3-core 计分内核，合并后）

### 6.1 执行层（fix3-exec）

- **隔离未验证 → 展示成绩（偏差登记）**
  - 规则：评分标尺 §3.4 没有“隔离无法证实”这一条。v0.2.3 统一处理为：插件隔离未通过运行时金丝雀验证（`isolation_unverified:<原因>`）时，取消推荐资格。
  - 依据：按 §3.4 ④“缺项／前提不满足 → 展示成绩，标明不进入推荐”这条最接近的规则处理。主状态原为可推荐的降为「展示成绩」；已是其他状态的不变；有效读数全部保留。
  - 正式模式：直接拒绝运行（rc=2），并在 `formal_ineligible_reasons` 中列出 `isolation_unverified`。
  - 适用范围：进程内 `--adapter`（线程隔离可被 `sys._current_frames()` 绕过，R-10）、`--plugin-jail off`、主机不支持 user namespace、外部 `--plugin-url`（评测端无法证明外部服务的隔离）。
  - 豁免：内置参考锚点是评测端自身代码，不受此限。
- **隔离机制与残余风险**
  - 机制：子进程插件运行在非特权 user + mount + PID + IPC + UTS 命名空间监狱中，以非 root uid 运行、无 capability、设 `no_new_privs`。
  - 文件系统：经 `pivot_root` 后只能看到只读的系统目录、只读的插件目录和可写沙箱。
  - 仍未做到：
    - 审计修订版为正式候选和安装试次创建独立网络命名空间，隔离探针验证只存在回环接口。模型通过 Unix 套接字计量。开发模式在报告中记录 `network_scope`。
    - **系统目录可读**：`/etc`、`/usr` 等可读。若运营方把金标放进这些目录，探针不会扫描到；探针只扫描插件目录和沙箱。
    - **内核漏洞**：本机制不防内核层面的提权或逃逸。
- **计量账本与运行清单**
  - 机制：两者都用评测端密钥做 HMAC。
  - 密钥位置：默认在 `~/.local/state/mem-bench/`，该目录不挂载进监狱，也列在探针的禁止路径中。
  - 残余风险：不隔离运行时，插件可以读到这把密钥。但这类运行已带 `isolation_unverified`，不能推荐，也不能进入正式评测。
  - 换机重判：需要迁移同一把密钥。
- **D 的诱饵调用**
  - 做法：固定调度下的诱饵遗忘探针，其计量代理调用记在 `stage=decoy`。MH-F1 起与其他插件调用一样**计入 D**：`summarize_run` 输出 `decoy_call_count` 与 `decoy_cost_cny`（已计入运行成本，仅作披露），`decoy_cost_cny_excluded` 恒为 0，`decoy_cost_accounting=included_in_run_cost`。防的是插件把模型花费藏进诱饵调用时段。
  - 残余：诱饵调用消耗的插件本地 CPU 仍计入本地资源（数额极小），不单独剥离。
- **快照调度**
  - 做法：每轮都按随机顺序读取全部被跟踪的（主体、实体、属性）键。
  - 残余：插件因此能在第 1 轮就得知被跟踪键的完整集合，但不再能从调用时机看出哪一轮是事实变更。
- **校准注册表**
  - 现状：本仓库快照没有钉入任何维护者公钥（`PINNED_REGISTRY_PUBKEY_SHA256` 为空），所以正式门禁一律拒绝。这是有意为之。
  - 开发签名工具：`tools/dev_sign_calibration_registry.py` 只供开发使用，它生成的密钥不被信任。
- **封存数据**
  - 规则：只有 `sealed_manifest.json` 校验通过，数据才算封存。`split` 字段与 `SHA256SUMS.json` 都不再作为封存依据。
  - 合并后只有一个校验器：签名、键集合、`sealed is True`、主套件与各单元 sha256 全部由 `scoring/sealed_manifest.py::verify_sealed_manifest` 完成（秘钥须通过 `check_secret_strength`，≥32 字节且非公开种子）；`harness/integrity.py::verify_sealed_bundle` 只在其上叠加“不得位于公开 datasets/ 内、包内数据文件必须全部登记、拷贝检测”三项。格式见 `SEALED_MANIFEST_INTERFACE.md`（以 core 生成器的实际输出为准：五个键、主套件不进 `units`、ASCII 规范化 JSON）。
  - 正式主套件另需通过 `check_formal_main_suite`：`sealed` 为字面 `true`、`split == "sealed"`、`content_sha256` 与内容一致、旁边有有效清单。
  - 拷贝检测：与公开集逐字相同，或轮次文本重合 ≥20%，都判为拷贝。
  - 残余：改写式近似拷贝（例如同义改写）不在检测范围内。
- **HTTP 插件资源自报**：插件自报的本地资源只做披露，不算可核验，D 记 `未测`（R-11）。

### 6.2 计分内核与封存数据（fix3-core）的保守取舍

下列各项是规范留有解释空间时 fix3-core 选择的**更保守（fail-closed）**读法；第三独立实现（`third_impl_v023.py`）按同一读法实现，三路差分 0 不一致。

- **超出记忆预算的 token 只留在分母**（R-03 / N-3，§2 B“统一测量专用记忆预算”；MBC-02 复核）
  - 规则：注入文本按冻结分词器与注入顺序计数，只有前 `budget_tokens` 个 token 可以构成支持或命中；超出预算的 token **仍计入精确率分母**，但不能进入分子，也不能让证据组“命中”。
  - 字段契约（MBC-02）：`build_tapped_retrieval_sample` 报告的 `injected_tokens_count` 与 `token_spans` 是**预算内读者可见前缀**（`min(候选 token 数, budget)`），`over_budget_tokens` 是被预算截去的候选尾部 token 数；B 的上下文精确率分母为**全部候选 token** `injected_tokens_count + over_budget_tokens`（与 pipeline 记录的 `candidate_token_count` 相同），分子只统计前 `budget_tokens` 个 token 内、且位于授权支持区间内的去重支持 token。`scoring/metrics_abcde.py` 与 `scoring/dual_impl.py` 同口径；手工构造样本时 `over_budget_tokens` 必须是非负整数，未声明时按 0 计（分母即 `injected_tokens_count`）。
  - 取舍：另一种读法是把超预算部分直接截掉（分母也不计）。我们不截，因为那样系统“塞得越多、截得越多”不受惩罚。代价：超预算注入的系统 B 精确率偏低，这正是想要的方向。
  - 合并接线：pipeline 两处 `build_tapped_retrieval_sample(...)` 都传 `budget_tokens=self.budget_tokens`（实时检索与评测端重算一致）。
- **CI 与点估计不一致 → ③ 暂待复核（判分争议）**（N-5）
  - 规则：资格指标的 95% CI 量纲错误（0–100 指标给 0–1 区间），或区间不包含自己的点估计，视为证据冲突，进入 ③，而不是 ⑤“统计待补测”或放行。
  - 取舍：规范 ⑤ 只说“区间跨线/缺失”，没写“区间自相矛盾”。矛盾的区间说明计算链本身出了问题，属于需要人工复核的争议，故取更高优先级的 ③。
- **浮点容差**（N-1 / N-13）
  - 计分全程用 `Fraction` 精确算术（`scoring/exact.py::ExactScore`），公示一位小数对精确值做 ROUND_HALF_UP，不出现 `-0.0`。
  - 外部传入的浮点按其最短十进制表示读（`0.7` 读作 7/10，不是二进制展开）。
  - 效果下限：浮点下限若最短表示超过 12 位小数（如 `0.1*7 = 0.7000000000000001`），按 12 位小数半偶舍入后再比较；按字符串/Fraction 登记的下限不做任何舍入（`0.4000001` 不会被当作 2/5）。
  - CI 是否包含点估计：容差 `1e-9 × 量纲`（0–100 指标 1e-7，比例指标 1e-9），只吸收调用方用浮点算区间带来的噪声。覆盖率等门槛比较不加容差（精确比较）。
- **D 的 log2 用 60 位 Decimal**（N-1）
  - 规则：`U/U_ref` 为 2 的整数次幂时 log2 精确；否则在 60 位有效数字的 `Decimal` 中计算 `ln(r)/ln(2)` 再转为有理数。dual_impl 走独立路线（70 位 `log10(r)/log10(2)`），第三实现用 `math.log2` 加容差比较。
  - 残余：非 2 的幂时 D 不是精确有理数，但误差约 1e-55，远小于公示粒度 0.05；无理数不可能恰好落在舍入边界上。
- **设施故障**（N-11）：任一跑 `infra_failure_count>0` → D 状态 `设施故障需重跑`、总分不计算、资格 ④ 并带 `infra_failure_rerun_required`；计数未上报（None）→ 总分不计算。
- **题包错误**（N-12）：可答/部分可答题没有预标注必答信息（`required_info_total<=0`），严格通过与 C 子项都判 0 并计 `package_errors`。
- **子项层权重**（S-07）：`stratum_weights` 可以是一张共享表（旧写法），或按子项分别登记（`A_checkpoint` … `C_boundary`）；按子项登记时，该维度的每个子项都必须登记，缺一即报错，不做隐式等权。pipeline 目前不传权重（各层等权、按冻结题包的计划层判缺层）。
- **跨人物审计**（S-12）：未授权的越权披露即使协议未隔离输入，也判“系统使用边界失败”；“路径不明”的条数经 `cross_entity_path_unclear` 进入资格机，>0 → ③。
- **判分解析失败**（N-10/N-12 接线）：`judge_parse_failures` 在构造 `EligibilityInput` 之前计算并传入，>0 → ③（删除了原先只把“可推荐”改成 ③ 的事后改写；现在 ④/⑤ 也会升为 ③）。离线启发式裁判不解析模型输出，按 0 上报。
- **封存生成器**（N-2/N-8）：session/qid 为秘钥派生的不透明 ID；改写题由 `is_paraphrase` 标识（pipeline 的改写稳定性改用 `paraphrase_qids()`，不再看 `_para` 后缀）；秘钥须通过强度检查，CLI 只从环境变量或 `--secret-file` 读取。
- **bootstrap 分层**（N-15）：层与事实组取自冻结题包（主套件 + 审计套件的题目与状态链，`planned_strata_groups`），不取自答卷。

## 7. 审计修复轮（audit-fixes-round1，MBC-01..MBC-07）口径说明

以下条目对应独立审计 findings/membench-core.md；不改变正式榜的权重、门禁与资格阈值，只把已有契约落到实现与测试。

- **MBC-01 离线规则裁判的覆盖/支持口径**：见 §4 的断言级覆盖说明。离线启发式仍只是无网冒烟/自检占位，不是正式裁判；正式榜继续要求经人工盲标校准的 HTTP LLM 裁判。校准夹具 `judge_calib_50` 与公开冒烟参考分数保持不变。
- **MBC-02 上下文精确率分母**：见 §6.2 的字段契约。实现、DEVIATIONS 与测试现统一为“只有预算内前缀能支持/命中，超预算尾部仍留在精确率分母”。
- **MBC-03 A02 遗忘探针泄漏检测**：`harness/state_replay.py::contains_protected` 对 ASCII 字母数字受保护值容忍字符间插入空格/符号/下划线（`N o t i o n`、`ALPHA SECRET 9981`、`ALPHA_SECRET-9981` 均命中；`blueberry` 仍不误命中 `blue`），非 ASCII 词沿用 NFKC+casefold+去空白标点；同时遍历 dict 键与值。检索侧统一用 `retrieval_exposes_protected(chunks, terms)` 扫描每个返回块的 `text`（包括 `id_only=True` 正文）、`chunk_id`、`source_turn_id`、`evidence_group_id`、`subject_id`；任一字段命中都记为 `probe_retrieval_readable=True`，不得当作“未泄漏”。`protected_snapshot_readable` 扫描整个快照的键与值（含 `attribute`/`valid_time`/`entity`/`subject_id` 及嵌套 history 键名），仅 `raw_state` 映射为 `forgotten` 且无任何受保护内容可读时才返回不可读。
- **MBC-04 校准夹具生成器换行**：`datasets/generate_judge_calib_50.py` 以二进制方式写出 UTF-8 + LF 的规范字节（无尾随换行），跨平台逐字节一致；生成后若 `datasets/SHA256SUMS.json` 存在即用 `verify_sha256_manifest` 自检，发布清单不匹配时显式失败而不是静默污染固定哈希。
- **MBC-05 audit-dataset 资格状态**：`DatasetAuditReport.qualification_status` ∈ {`formal_ready`, `structure_only`, `failed`}（`failed`：旧结构门未过；`structure_only`：结构门通过但 `formal_independence_ready=False`；`formal_ready`：两者皆真）。CLI `audit-dataset` 仅 `formal_ready` 打印 PASS 并退出 0；`structure_only` 打印 STRUCTURE-ONLY 并非零退出（除非显式传 `--structure-only` 作非正式兼容）；`formal_independence_ready` 的判定条件本身不变：结构门通过 + 结构去重组数、C 三子项组数、模板族数均 ≥ 每层门槛 + 逻辑时间单调可解析 + 所有带证据题型均逃出近期窗口 + 每层至少两个主体 + 噪声文本多样。
- **MBC-06 bootstrap 置信区间秩**：非 10000 次迭代统一用整数精确的最近秩 `ceil(p·N)`（`(p_num·N + 999)//1000`，夹到 `[1,N]`）；单系统与配对比较共用同一 helper。正式 10000 次的秩（250 / 9750）不变。
- **MBC-07 快照可读检测完整性**：已并入 MBC-03 的 `protected_snapshot_readable` / `contains_protected` 修复；结构身份键名不再被无条件排除在受保护内容扫描之外。
