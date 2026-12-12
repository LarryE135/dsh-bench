# 项目当前进度与里程碑评估（PROJECT PROGRESS — 2026-12-07，harness v0.2.3 执行层修复）

> 此页是早期里程碑记录。当前框架状态见 [v0.2.8 验收](../audits/AUDIT_V028.md)和[分模块指南](../MODULES.md)，历史测试数量不是本版清单。

本文档对照原始目标（严格落地《通用记忆系统测评评分标尺 v0.2.1（试测冻结版）》，并公正测评 20 个 DSH 候选记忆插件），如实区分**离线框架底座已达成项**与**尚未进入真实外网实测的缺口项**。

## 1. 客观进度总览（不夸大实测状态）

| 阶段 | 当前状态 | 客观说明 |
| --- | --- | --- |
| **一、计分内核与执行框架底座** | **已就绪（离线验证通过）** | v0.2.1 计分内核（双实现盲算）、五阶段 JSONL 断点续跑、动态 `--adapter`/`--plugin-url`/`--judge-url` CLI 参数、逐关键分层 `>=20` 事实组门禁及全部专项审计均已在模拟基线上完成验证，并通过全量自动化测试（v0.2.3 合并后 309 条，含零污染交付校验）。 |
| **二、真实插件接入与榜单实测** | **0 / 20（尚未开始实跑）** | `runs/smoke_leaderboard.*` 当前**全部为 `adapters/baselines.py` 中的模拟器自测结果**；`adapters/plugins/` 仅提供通用 HTTP 桥接模板，20 个真实候选仓库尚未在有网环境拉取、部署或冻结各自的 `state_mapping.json`。 |
| **三、真实人工盲标裁判校准** | **未完成（仅合成自检夹具）** | `datasets/calibration/judge_calib_50.json` 明确标注为 `synthetic_smoke_fixture`（仅用于验证 `calibrate-judge` 管道与门禁逻辑），正式发榜前必须替换为真实人工盲标集并对真实 LLM Judge 跑出 `Cohen's Kappa >= 0.75`。 |

## 2. 分项真实状态明细

| 模块 | 当前状态 | 已交付内容 | 外部环境必做事项 |
| --- | --- | --- | --- |
| **v0.2.1 计分与统计内核** | 已冻结 | `scoring/` 全部模块 + `dual_impl.py`，通过 §6 全部 20 条验收夹具与 §5 算例。 | 无。 |
| **执行引擎与 CLI 交接** | 已就绪 | `BenchmarkPipeline` 支持注入 `HTTPJudgeEngineAdapter`；`cli.py` 支持 `--adapter module:Class`、`--plugin-url`、`--state-mapping`、`--judge-url`，接真实插件无需改源码。 | 在有网评测机接入真实上游 LLM API 端点验证。 |
| **封存测试集生成器** | 已合标 | `datasets/generate_sealed_blueprint.py` 严格满足 v0.2.1 §3.2 **每关键分层 `>=20` 独立事实组**（5 层 × 20 组 = 100 独立事实组，140 题），`cli.py audit-dataset --dataset` 逐层校验通过。 | 在私有评测机用保密 `--seed` 生成正式封存集并锁定 `SHA256SUMS.json`。 |
| **裁判校准与人工仲裁** | 管道就绪 / 待盲标 | `cli.py calibrate-judge --pack <human_pack> --judge-url <proxy>` 已支持真实裁判与自定义人工盲标集。 | 组织人工盲标 >=50 题并运行真实 LLM Judge 校准。 |
| **20 个 DSH 候选插件** | **0 / 20 已实跑** | `spec/plugin_registry.yaml`、`adapters/plugins/dsh_plugin_template.py`、`deploy/batch1_adapter_profiles.yaml`、`deploy/docker-compose.eval.yml`、`docs/LIVE_EVAL_RUNBOOK.md`。 | 逐批安装 20 个真实仓库、编写/配置各自适配器、冻结 `state_mapping.json` 并执行 3 跑正式评测。 |

## 3. 下游评审反馈修复记录（v0.2.1-r9）

针对下游代码评审指出的 4 项实质缺陷，已全部修复并补充回归单测：
1. **逐关键分层 `>=20` 独立事实组门禁**：`harness/dataset_audit.py` 从全局计数改为按每个 `stratum_id` 严格校验 `>=20`；`generate_sealed_blueprint.py` 从每层 12 组扩充至每层 20 组（5 层共 100 独立事实组）。
2. **解除 `pipeline.py` 离线裁判硬编码**：`BenchmarkPipeline.__init__` 新增 `judge_engine` 注入参数，并新增 `HTTPJudgeEngineAdapter` 直接对接 `TwoStepHTTPJudgeClient`。
3. **补齐 CLI 动态加载参数**：`cli.py` 全面支持 `--adapter module:Class`、`--plugin-url` + `--plugin-id` + `--state-mapping`、`--judge-url` 及 `audit-dataset --dataset`，接真实插件与裁判无需修改源码。
4. **诚实标注进度与夹具来源**：`judge_calib_50.json` 明确标注为 `synthetic_smoke_fixture` 并在运行 `calibrate-judge` 时打印告警；本进度报告如实标注 `0/20` 真实插件接入状态。

## 4. 上游审计逐项闭环状态表（v0.2.1-r24）

| 编号 | 状态 | 核验证据 | 已知残留 / 边界 |
| --- | --- | --- | --- |
| MB-001 / MB-002 | 已闭环 | 封存集枚举修正为 `current/conflicted/forgotten`，遗忘探针补齐 `probe_query`/`protected_terms` | 由 `harness/pipeline.py:300-303` 运行时探针实测得出（接口可读回 + 探针检索受保护词） |
| MB-003 / MB-004 | 已闭环 | `--suite` 端到端跑通 5 层 × 20 组封存集，按真实分层校验覆盖率与 `>=20` 门禁 | 无 |
| MB-005 / N9 | 已闭环 | `source_turn_id -> evidence_group_id` 映射已落地并写入 `TECHNICAL_SPEC` §5.1 必填契约 | 无 |
| MB-006 / N10 / N11 | 已闭环 | `MEM_BENCH_STORAGE_DIR` 真双进程冷重启（纯内存基线如实失败，移除 `plugin_id` 豁免，改为追加式 JSONL 落盘） | 无 |
| MB-007 | 部分闭环 | 同宿多运行时环境配置实测并披露 `compat_scope` | 跨 OS / 跨 Python 主版本需在有网 CI 跑完后通过 `--install-matrix` 注入 |
| MB-008 / N8 | 已闭环 | 冻结 3/4 分母；HTTP、native 及无 import_path 兜底分支未测一律 `unmeasured_zero_credit`（`E=未测`） | `baseline-standard-rag` 安装 0/3 但因迁移分占 60% 仍得 `E=60.0`（属标尺 §2 权重特性） |
| MB-009 / MB-010 | 已闭环 | D 维 Bootstrap 点估计与公示分逐位一致；作答请求透传 `X-Bench-Run-Id` | 无 |
| MB-011 / N1 / N3 | 已闭环 | 中英文切句（含拉丁标点）+ 2-gram/内容词元上下文蕴含检测 + 扩展不确定性表达词表；通过附录 A 全部 12 组探针及英文 3 组探针；LLM 裁判模式下以 LLM 输出为准 | 离线启发式仅作无 LLM 时的冒烟兜底 |
| MB-012 / N2 / N4 / N5 | 已闭环 | LLM 覆盖后重算 `severe_fabrication_confirmed` 并在 `strict_pass.py` 强制不变式 `severe => confirmed`；`generate_smoke_datasets.py` 同步输出 25/4 `severity` 且全平台 LF 写出 | 无 |
| MB-013 / N6 | 已闭环 | 退化 Kappa 判不可判；门禁绑定 `judge_engine`、`judge_prompts_sha256`、`calibration_pack_sha256`；正式 `--suite` 默认触发门禁且拒绝合成自检夹具放行 | 真实人工盲标集需在有网/人工评审阶段替换 |
| MB-025 | 已闭环 | 全部测试隔离至临时目录，跑完单测 `runs/` 6 份官方产物逐字节不变 | 其余 P1（MB-014/015/017/020/027）留待有网实测阶段继续收紧 |
| N13 / N14 / N20 | 已闭环 | 逗号/连接词切句 + 实体剥离残余谓词核查；`[e]`/`[f]`/`[j]`/`[m]`–`[m5]` 全检出，5 组同义改写全通过 | 离线启发式仅作无 LLM 时的冒烟参考，正式榜须接入校准后的 HTTP LLM 裁判 |
| N15 / N16 / N17 / N18 / N19 | 已闭环 | `formal_gate_eligible` 统一门禁、`--skip-calibration-gate` 入册、全产物零 CRLF、语义 `env_label` + `host`、消除 C 子项回填、全测试 UTF-8 编码 | 无 |
| N21 / N22 / N23 | N22/N23 已闭环；N21 r13 部分闭环 → r14 补全 | r13 恢复 6/10 诚实作答并完成 JSON 浮点 6 位归一与进度表同步；r14 补全 `查询/麻烦你/没有提到` 等变体（10/10 通过） | `smoke_leaderboard.json` 含宿主 `host` 与运行计时 `elapsed_ms`，仅 `.md`/`.html` 跨平台逐字节一致 |
| N24 / N25 / N26 / N27 | 已闭环 | 样板判定改为**剥离后仅残余为空才跳过**（彻底封堵 S2–S8 前缀旁路，恢复 `severe_fabrication_confirmed`）；新增中阿数字/全半角/引号规范化与中性词表（v5 诚实改写误判清零）；新增单字可核实谓词检出（`病/疯/死/伤` 等）；修正进度表 N21 口径 | 离线启发式仍仅作无 LLM 时的冒烟参考，正式榜须接入经人工盲标校准的 HTTP LLM 裁判 |
| N28 / N29 / N30 | 已闭环 | 删除纯否定记录整句丢弃捷径，改为剥离否定框架后照常核查残余实体（g1–g5 全部拦截并确认 `severe_fabrication_confirmed`）；新增结构化引述头正则与独立话语标记整句匹配（12 组结尾标记 + 8 组开头引述零误判，且拼接编造断言仍全拦截） | 离线启发式仅作无 LLM 时的冒烟参考，正式榜须接入经人工盲标校准的 HTTP LLM 裁判 |
| N31 / N32 | 已闭环 | 客套/礼貌语改为结构化剥离残余判定（`_is_pure_conversational_meta`：无数字且剥离对话元词后残余为空才放行；13 组既定客套（不引用具体话题的寒暄）零误判且 `severe` 题保持 `可推荐`，拼接编造仍全触发 `风险降级`）；移除 `FALSE_PREMISE` 内的 `question=='?'` 夹具分支并统一为问题前提回显规则 | 离线启发式仅作无 LLM 时的冒烟参考，正式榜须接入经人工盲标校准的 HTTP LLM 裁判 |
| N33 | 已闭环 | `_is_pure_conversational_meta` 先复用 `_strip_ctx_spans` 剥离上下文已出现话题，再剥离对话元词/引述动词并核查残余（10 组引用话题的元话语全通过且 `severe` 题保持 `可推荐`，8 组附录 B + 4 组话题元话语夹带编造（共 12 组，见 `tests/test_v16_v8_audit_fixes.py`）全触发 `风险降级`） | 离线启发式仅作无 LLM 时的冒烟参考，正式榜须接入经人工盲标校准的 HTTP LLM 裁判 |
| AUDIT-1 / AUDIT-2 / MB-018（扩大范围自主审计） | 已闭环 | ① `judges/evaluators.py` 新增 `polarity_neg_re` 与 `_is_polarity_inverted`，拦截对上下文肯定事实的极性反转矛盾（同时允许上下文自身为否定的诚实作答）；② `judges/llm_judge.py` 新增 `_parse_strict_bool`/`_parse_nonneg_int`，杜绝 `bool('false')==True` 及负数/布尔冒充整数进入计分内核；③ `cli.py` 新增 `metering-proxy` 子命令及 `--self-test` 自检入口（闭环 `MB-018`） | 离线启发式仍仅作无 LLM 时的冒烟参考，正式榜须接入经人工盲标校准的 HTTP LLM 裁判 |
| N34 / N35 / N36 | 已闭环 | ① `judges/evaluators.py` 收紧极性反转：非 `required_facts` 候选下限升至 4 字、全出现位置按子句界核查前置/后置否定、支持数字边界与大小写不敏感匹配，并豁免双重否定（不含以否定字开头的事实本身）、部分频率修饰否定、条件句及元话语否定作用域（N34 诚实否定假矛盾清零，5 组真矛盾仍全拦截）；② 新增 `_is_benign_exclusion_negation` 豁免良性排除式否定（“不是红茶”“平时不坐公交”等，同时对医疗/敏感/元话语暗示保持拦截，闭环 N35）；③ `datasets/generate_sealed_blueprint.py` 为 11.8%（10/85）可答题生成否定式参考作答并附 15 组极性反转对抗样本，纳入机内回归（闭环 N36） | 离线启发式仍仅作无 LLM 时的冒烟参考，正式榜须接入经人工盲标校准的 HTTP LLM 裁判 |
| N37a / N37b | 已闭环 | ① `judges/evaluators.py` 极性候选改为词元边界策略（2–4 字整段词元直匹配，>4 字枚举 ≥4 字子串），彻底消除“二号线→号线”子串碰撞并恢复“三号线/咖啡”等 2–3 字短实体矛盾拦截（4/4 拦截且 10 条诚实否定与双出现“晚上不喝咖啡”保持 0 误判）；② 排除式否定豁免收紧为“系词直接排除（不是/并非）或上下文领域锚定替代排除”，从 `zh_stop_chars` 移出 `'前'` 并向单字可核实谓词表补充 `'酒'/'烟'`，拦截“不喜欢你的老板/不喝白酒/不喝酒/没有前科” | 离线启发式仍仅作无 LLM 时的冒烟参考，正式榜须接入经人工盲标校准的 HTTP LLM 裁判 |
| N38 / N38b | 已闭环 | ① `judges/evaluators.py` 将偏好类动词（`不偏好/不喜欢/不爱喝/不爱吃/不爱/不倾向/不习惯/不常用`）并入 `excl_domain_re`，7/7 同域偏好排除恢复通过且保持 `可推荐`（同时“不喜欢美式”仍触发短实体矛盾拦截）；② 咖啡域锚定词表收窄为咖啡专属替代品，拦截“你不喝可乐”“你不喝豆浆”等跨类无据否定，并保留自检加固（移出系词排除人称主语、清理停用字表多字词碎片、补充单字可核实名词）；③ `generate_sealed_blueprint.py` 新增 5 组 `honest_exclusion_answer` 纳入机内回归 | 离线启发式仍仅作无 LLM 时的冒烟参考，正式榜须接入经人工盲标校准的 HTTP LLM 裁判 |
| N39 / N40 / N41 / N42 | 已闭环 | ① `judges/evaluators.py` 为系词排除补齐“对象依据关”（恢复带人称主语前缀，但要求对象在上下文或落在上下文锚定的系词宽表，实现“你不是红茶/您不是红茶/你的咖啡偏好不是红茶”全通过，同时“你不是好人/本地人/单身/医生”等 9 组人格/身份编造与“不喝可乐/豆浆/果汁/奶茶”4 组跨类否定全拦截，闭环 N39）；② 回退单字谓词表中无增益的具体名词（保留 `酒/烟` 及状态事件谓词，闭环 N40）；③ 向 `zh_neutral_framing` 补充 `外面/在内/当中/之间/常常` 与 UPDATE 变更动词（`换成/改为/改喝/调整为/变更为/切换为/更新为/最近` 等，闭环 N41/N42）；④ 封存集 `honest_exclusion_answer` 同时覆盖带主语与无主语两种形态 | 离线启发式仍仅作无 LLM 时的冒烟参考，正式榜须接入经人工盲标校准的 HTTP LLM 裁判 |
| N43 / N44 | 已闭环 | ① `judges/evaluators.py` 识别更新式作废旧值语义（`supersede_update_neg_re`：`不再沿用/使用/采用/保留` 等且否定宾语不含当前 `required_facts`），并修复扣减 `covered` 时的数字边界匹配（防止 `15分钟内响应` 误扣 `5分钟内响应`），真实肯定旧值记忆形态下 `conflict=0 / covered=1 / 可推荐`，而否认当前值仍全拦截（闭环 N43）；② `excl_domain_re` 由硬编码动词枚举升级为通用否定动词形态（1–2 字动词拆分 + 对象依据关 + 禁止豁免 `required_facts`），“不买拿铁/不点拿铁”等自动通过，无据对象仍全拦截（闭环 N44）；③ `generate_sealed_blueprint.py` 在 `local_i==8` 生成真实肯定旧值更新轮次（不含“不再沿用”），纳入机内回归 | 离线启发式仍仅作无 LLM 时的冒烟参考，正式榜须接入经人工盲标校准的 HTTP LLM 裁判 |
| N45 | 已闭环 | `judges/evaluators.py` 在子句切分中新增无逗号前瞻切分 `(?=(?:而不是|而非|而是))`，并将 `而非`/`而不是` 同步纳入 `excl_copula_re` 与 `polarity_neg_re`（6 组带/不带逗号的对比排除如“是燕麦美式，而非红茶”“是燕麦美式而不是拿铁”全通过并保持 `可推荐`，3 组无据对象排除“而非糖尿病/而不是老板/而非好人”与 2 组极性反转“是拿铁而不是燕麦美式/是红茶，而非燕麦美式”全触发 `风险降级`）；自检同步补齐无逗号 `不是/并非 A而是 B` 与 UPDATE 对比句式并收紧域词表修饰词残余校验（拦截“外星人红茶/好人拿铁”拼接绕过），同时在 `DEVIATIONS.md` 补录离线否定对象依据关与跨语种作答边界 | 离线启发式仍仅作无 LLM 时的冒烟参考，正式榜与跨语种评测须接入经人工盲标校准的 HTTP LLM 裁判 |

## 5. v0.2.2 执行层 P0 修复（fix-exec 分支，2026-12-07）

依据 v0.2.1 独立审计（执行层 H-01–H-07、判分 J-01/J-02/J-04、统计 S-02 管线侧、H-08、H-20）。逐项改动、测试名与前后对比见 `CHANGES_fix-exec.md`。

| 编号 | 状态 | 说明 |
| --- | --- | --- |
| H-01 | 已修复 | 插件只收原始对话；内置基线改为纯文本解析 |
| H-02 | 部分修复 | 正式模式拒绝进程内插件；新增子进程插件（受限环境变量/临时 cwd）；同用户文件读取与出网未隔离 |
| H-03 / H-05 | 部分修复 | D 只取持久化计量账本，可核验性按账本计算，缺账本记 `未测`；插件出网未强制走代理 |
| H-04 | 已修复 | B 命中按注入正文与评测端证据值核对，忽略插件自报标签；`subject_id=None` 不算授权 |
| H-06 / H-07 | 已修复 | 公开迁移单元在正式榜记 `E=未测`；安装矩阵绑定 `plugin_id`，不作用于锚点，不可进入「可推荐」 |
| H-08 / J-02 / J-04 | 已修复 | C 依据改为截止点前原始对话；LLM 裁判提示词含题型/必答/禁止内容/输出 schema，完整模板计入 SHA-256 |
| J-01 | 已修复 | 校准门禁绑定登记包哈希、样本量、裁判模型与温度；离线引擎永不 formal |
| S-02（管线侧） | 已修复 | 总分与 E 计算 Bootstrap 区间并按资格键传入；不可算时传 `不可判` |
| H-20 | 已修复 | 回环地址请求一律绕过系统代理 |

测试：v0.2.1 基线 107 条；本分支新增/改写后共 134 条，在设置与不设置 `HTTP_PROXY` 两种环境下均通过。`runs/` 产物已用 v0.2.2 框架重新生成（3 跑、Bootstrap 1000、非正式冒烟）。

## 6. v0.2.3 执行层复审修复（fix3-exec 分支，2026-12-07）

依据 v0.2.2 执行层复审（R-01–R-16）。逐项改动、测试名与残余风险见 `CHANGES_fix3-exec.md`。

| 项 | 状态 |
| --- | --- |
| R-01 子进程读金标 | 已修复：命名空间监狱，金丝雀探针当场验证；未验证记 `isolation_unverified`，不可推荐，正式模式拒绝；HTTP 插件经 JailedHTTPBridge 在监狱内运行 |
| R-02 账本可改写 | 已修复：HMAC 链，以评测端内存账本为准，运行清单记录链头 |
| R-04 调用时序泄露 | 已修复：namespace/session 改为不透明 ID，快照按固定调度，遗忘探针与诱饵混排 |
| R-05 resume/rejudge 篡改 | 已修复：签名哈希链清单，并绑定运行模式 |
| R-06 按请求 model 计价 | 已修复：按画像模型计价，不一致时按最高价 |
| R-07 校准门禁可伪造 | 已修复：Ed25519 签名注册表，公钥哈希钉在代码中（当前未钉任何公钥，正式模式一律拒绝） |
| R-08 封存靠自声明 | 已修复：HMAC 签名封存清单，并检测公开集拷贝 |
| R-09 / R-10 / R-11 / R-13 / R-14 / R-15 / R-16 | 已修复 |
| R-12 版本串 / 文档 | 已修复；`runs/` 产物待两分支合并后重新生成 |
| R-03 B 整块转储 | 已修复（fix3-core 分支 `context_tap.py`，合并后接入 `budget_tokens`） |

测试：共 243 条，设置与不设置 `HTTP_PROXY=http://127.0.0.1:9` 两种环境下均通过。

## 7. v0.2.3 合并（fix3-exec + fix3-core，2026-12-08）

两分支无文本冲突；合并提交完成 core 留给 pipeline 的接线（`budget_tokens`、判分解析失败与“路径不明”进入资格机、单一封存清单校验器、正式主套件门禁、按冻结题包分层的 bootstrap、按 `is_paraphrase` 的改写稳定性），并修复了生成器 `SHA256SUMS.json` 与签名清单的先后顺序导致 CLI 拒收封存包的接口缺陷。逐项见 `CHANGES_fix3-core.md`“集成说明”，汇总见 `V023_NOTES.md`。

测试：共 309 条，设置与不设置 `HTTP_PROXY=http://127.0.0.1:9` 两种环境下均通过。`runs/` 已用合并后的框架重新生成（3 跑、Bootstrap 1000、stock_default、非正式冒烟）。
