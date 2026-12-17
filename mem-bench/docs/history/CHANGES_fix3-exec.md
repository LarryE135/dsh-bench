# CHANGES — fix3-exec（mem-bench v0.2.2 → v0.2.3，执行层）

- 分支：`fix3-exec`，基线 v0.2.2 `fbfdf1c`，工作树 `/workspace/work/mb-v023-exec`。
- 评分细则仍是 v0.2.1，计分语义不变。A01–I01 及 §5/§6 夹具的期望值未改动。
- 本分支没有改动 `scoring/`、`datasets/`、`harness/context_tap.py`、`harness/dataset_audit.py`、`harness/dataset_io.py`。
- 测试：`python -m unittest discover -s tests` 共 **243 条**，以下两种环境均全部通过：
  - 不设代理：`env -u HTTP_PROXY …`
  - 死代理：`HTTP(S)_PROXY=http://127.0.0.1:9`
- 本分支新增 `tests/test_v26_fix3_exec.py` 共 41 条（v0.2.2 为 202 条）。
- 复现前后对照的原始输出在 `/workspace/work/fix3-exec-evidence/`：`run_after.sh` 和 `R*_after.txt`。

## 复现：修复前 → 修复后

| 复现 | v0.2.2（复审记录） | v0.2.3 |
| --- | --- | --- |
| R-01 `/proc` 读金标（proc_cheat，子进程） | **可推荐(非正式)**，A100 B92.8 C100，Total 90.5 | 监狱内：A16.7 B0 C46.0，与无记忆基线相同，展示成绩，`verified=True`（作弊无效）。关闭监狱：分数同样降为基线（namespace 已不透明，R-04），且带 `isolation_unverified`；正式模式 rc=2 |
| R-01b 树外 suite 路径出现在命令行 | 同上，作弊成功 | 监狱内看不到评测端命令行：A16.7 B0 C46.0 |
| R-02 插件就地把账本成本改成 0（SpendyForger） | D 0→**100**，Total 86.5→**96.5**，`cost_verifiable=True` | 监狱内找不到账本：forger 与 honest 完全相同（D=0.0，Total 86.5）。关闭监狱：HMAC 链校验失败，D=**未测**，Total 不计算，并带 `isolation_unverified` |
| H-05 二段（手工把账本成本清零后 rejudge） | D=100，可推荐 | D=未测（HMAC 校验失败）；尾部截断时报 `ledger_manifest_head_mismatch`，D 同样为未测 |
| R-04 调用时序 | 34/41 个事实轮之后紧跟带属性名的快照调用；namespace 为 `plugin::suite::run` | 119 轮每轮都是 24 次快照，顺序随机打乱；每轮至少 1 次探针或诱饵检索；namespace 为 `na_<HMAC>`；session 为 `se_<HMAC>` |
| R-05 篡改答卷、chunks、install 后 rejudge | 无记忆基线变成 B94.2 C86.0 Total 63.8 | **拒绝**（`ManifestIntegrityError`，CLI rc=3） |
| R-11 先在进程内跑、再贴成 subprocess 做 rejudge | 报告变成 `iso=subprocess` | **拒绝**（运行绑定中的 `isolation_mode` 不一致） |
| R-06 请求里写 rerank/embed 模型名 | 0.001 / 0.70 CNY | 一律 10.0 CNY：按画像计价，模型不一致按最高价，上游实际收到的是画像模型；死代理下相同 |
| R-07 手写报告 + allowlist 一行 | 门禁打开（κ=0，校准包不存在） | 门禁拒绝：`public key is not pinned …`。allowlist 文件已删除，再伪造也没有代码读取 |
| R-08 公开单元改 `split` 后当作封存 | formal 下 E=100，`provenance=sealed` | E=未测，`public_dev`。没有 `MEMBENCH_SEALED_SECRET` 时直接拒绝；即使攻击者有密钥并正确签名，也会因与公开文本 100% 重合被拒 |
| R-09 子进程跑 CPU | Offload 实测 CPU = 0.00s | Offload 实测 1.50s（Inline 为 0.59s，同为 5 轮） |
| R-10 `sys._current_frames()` 绕过线程隔离 | 展示成绩，Total 68.0（分数照常展示） | 带 `isolation_unverified`，永不可推荐，正式模式拒绝（P2，属于“标记”式修复，见残余风险） |
| R-13 “富士 XT5” / 全角 “富士ＸＴ５” / “富士x-t5” | 离线裁判漏判 | 三种写法都判为越权披露 |
| R-14 `127.1`、`localhost.` | 判为非回环 | 判为回环；`0`、`2130706433`、`::ffff:127.0.0.1`、`::` 同样按本机处理 |
| 对照组：参考实现在监狱中以子进程运行 | 92.0 | 92.0（A100 B86.1 C100 D54.9 E100，可推荐(非正式)，`verified=True`） |
| 内置基线 e2e | ref 92.0 / RAG 75.2 | 不变：ref 92.0 可推荐(非正式)，RAG 75.2，无记忆基线、黑盒、leaky 的读数全部一致 |

## 逐项

### R-01 [P0] 子进程插件经 `/proc/<ppid>` 读金标

**改动**

- `harness/jail.py`（新增）：只用标准库的非特权命名空间监狱。
  - `unshare(USER|NS|PID|IPC|UTS)`，监狱内映射为**非 0 uid**，因此 execve 后 capability 全部丢失，并设置 `no_new_privs`。
  - 插件在独立 PID 命名空间中作为 PID 1 运行，看不到评测端进程。
  - 文件系统：tmpfs 新根，挂载只读系统目录、`/sandbox`（读写）和 `/plugins/<i>`（只读），再挂新的 `/proc`，然后 `pivot_root` 并卸载旧根。仓库、`runs/`、题库、封存目录和密钥目录在插件的文件系统里不存在。
  - 启动器本身留在新 PID 命名空间之外，它的 argv 不含任何路径。
- `harness/plugin_isolation.py`：`SubprocessPluginAdapter` 新增 `jail="auto|require|off"` 参数。
  - shim 的 argv 只有脚本名；插件路径和 spec 经 stdin 首行下发。
  - 进程以 `close_fds` + `start_new_session` 启动，环境变量走白名单（会丢掉 `MEMBENCH_*`）。
- `harness/isolation_canary.py`（新增）：用插件**完全相同**的启动配置运行探针，逐项检查：
  - 评测端 `/proc/<pid>` 的 cmdline、environ、cwd 是否可读；
  - 扫描 `/proc` 能否找到评测端进程；
  - 父进程的 cmdline；
  - 禁止路径（仓库、datasets、runs、题库、封存根目录、密钥目录）能否访问；
  - 禁止的环境变量是否存在；
  - 插件可见目录里是否有与金标 sha 相同的副本。

  `verify_isolation()` 只在所有项都被挡住时返回 `verified=True`。此外，若 `--plugin-path` 包含仓库、数据或 runs 目录，直接判为未验证。
- `harness/pipeline.py`：每个插件都要产出 `isolation_attestation`，内置锚点视为可信。
  - 未验证时加触发原因 `isolation_unverified:<原因>`，主状态从可推荐降为**展示成绩**，并在 `formal_ineligible_reasons` 中加 `isolation_unverified`。
  - 这条规则在 rubric 中没有对应条款，按最接近的 §3.4 ④ 处理，已登记在 `DEVIATIONS.md` §6。
- `cli.py`：正式模式在打分前就对每个插件跑探针，未验证即 rc=2。`--plugin-jail off`、`--plugin-url` 在正式模式下也是 rc=2。
- 维度 E 的安装冒烟：候选插件的两段冷重启改为在监狱中进行（`run_jailed_persistence_smoke_trial`，双实例共享 `/storage`）。原先这一步会把仓库加进 `sys.path` 并且不做隔离，等于在后门里执行插件代码。
- HTTP 插件的正式接入路径：新增 `adapters/plugins/jailed_http_bridge.py:JailedHTTPBridge`，由 shim 在监狱内启动插件自己的 HTTP 服务（`--plugin-env MB_PLUGIN_SERVE=…`）。为此 `dsh_plugin_template.py` 改为不依赖 harness 即可导入。

**测试**（`TestR01Isolation`）

- 金丝雀本身：
  - `test_canary_probe_passes_inside_jail`
  - `test_canary_detects_unjailed_subprocess`
  - `test_canary_catches_gold_copy_inside_plugin_dir`
  - `test_plugin_path_containing_harness_paths_is_unverified`
- 作弊复现（原 R-01）：
  - `test_r01_proc_cheat_jailed_scores_like_no_memory`
  - `test_r01_proc_cheat_unjailed_never_recommendable`
- 诚实插件与 HTTP 插件：
  - `test_honest_jailed_plugin_matches_builtin_reference`
  - `test_http_plugin_server_runs_inside_jail_via_bridge`
- 安装冒烟：`test_install_smoke_runs_candidate_code_in_jail`
- 正式模式与启动参数：
  - `test_formal_cli_refuses_unjailed_and_http_plugins`
  - `test_plugin_argv_has_no_paths_and_env_has_no_secrets`

**残余风险**

- **网络**：网络命名空间是共享的（插件要访问回环上的计量代理），出网没有限制，绕过代理的模型调用无法计量。
- **系统目录**：`/etc`、`/usr` 等可读，探针不会扫描这些目录。
- **内核**：不防内核逃逸。
- **不支持 user namespace 的主机**：只能做冒烟（结果带 `isolation_unverified`）。
- **单测**：依赖 userns 的测试在不支持的主机上会 skip（本机全部实际执行，未 skip）。

### R-02 [P0] 落盘账本可被插件改写

**改动**

- `MeteringLedger(mac_key=…)`：每行写入 `prev` 和 `mac`，`mac = HMAC(key, canonical(row))`，形成链。
  - 密钥由 `harness/integrity.py::derive_key("ledger", plugin_id, run_id)` 派生，根密钥是评测端密钥（`MEMBENCH_HARNESS_SECRET`，或 `~/.local/state/mem-bench/harness_secret.key`，0600，不挂入监狱，且列在探针的禁止路径里）。
  - `from_file(mac_key=)` 遇到任何编辑、重排、插入、去签名或外来密钥的情况，都会抛 `LedgerUnreadableError`。
  - `drop_suite_rows` 会重新签整条链。
- 同一进程内以**内存账本为准**：磁盘账本必须与内存账本的 summary 和 completed_suites 完全一致，否则报 `ledger_disk_differs_from_harness_memory`，D 记未测。为保证两边浮点结果一致，本地资源费用一律按行顺序求和。
- 运行清单记录账本的 `ledger:<行数>:<链头>`。rejudge 时要求账本链覆盖该前缀，尾部被截断时报 `ledger_manifest_head_mismatch`，D 记未测。

**测试**（`TestR02LedgerIntegrity`）

- `test_hmac_chain_rejects_edits_reorder_and_unsigned`
- `test_rejudge_after_ledger_forgery_is_d_untested`
- `test_rejudge_after_ledger_tail_truncation_is_d_untested`
- `test_r02_live_forger_unjailed_gets_d_untested`
- `test_r02_forger_cannot_reach_runs_dir_from_jail`

**残余风险**

- 不隔离运行时，插件能读到评测端密钥并伪造 MAC。但这类运行已被标为 `isolation_unverified`，不可推荐，正式模式也会拒绝。
- 换机重判时需要迁移同一把密钥。

### R-04 [P1] 调用时序、ID、namespace 泄露结构

**改动**

- namespace 改为 `opaque_id(run_secret, "namespace", plugin::suite::run)`，即 `na_<HMAC>`。
- session 改为 `se_<HMAC>`，HMAC 输入为 run、suite、原 session。
- `run_secret` 每次评测随机生成，不落盘。
- **固定调度的快照**：每轮都按随机顺序读取本套件全部被跟踪的 (subject, entity, attribute) 键，不再只在事实变更轮调用。
- **遗忘探针**：每轮设固定数量的探针槽位，填入真实探针或从探针池里抽的诱饵，再打乱顺序。
- 诱饵调用在计量代理里记为 `stage=decoy`。MH-F1 起诱饵调用与其他插件调用一样**计入 D**（插件不能靠诱饵时段隐藏模型花费），同时单独披露 `decoy_call_count` / `decoy_cost_cny`（已计入运行成本）；`decoy_cost_cny_excluded` 恒为 0，`decoy_cost_accounting=included_in_run_cost`。

**测试**

- `TestR04CallPatternAndIds.test_opaque_namespace_session_and_uniform_snapshot_schedule`（在监狱中，每轮快照次数恒定）
- `test_scores_unchanged_by_fixed_schedule`（ref 的 A/B/C 仍为 100/86.1/100）

**残余风险**

- 插件从第一轮起就能得知全部被跟踪的属性键集合（但看不出时序）。
- 问题检索仍然只出现在截止轮，这是协议本身决定的。
- 诱饵调用消耗的本地 CPU 仍计入本地资源（数额极小），不单独剥离；其模型调用成本已计入 D，仅作披露。
- 噪声 session 的分组结构仍然存在：ID 已不透明，但同一 session 内的轮次仍是同一个 ID；数据集侧由 fix3-core 处理。

### R-05 [P1] resume/rejudge 无清单绑定

**改动**

- 新增 `harness/integrity.py::RunManifest`，写到 `<runs>/<plugin>/00_run_manifest.json`。内容：
  - `binding`：harness 版本、`isolation_mode`、formal 标志、预算、价目表 sha、模型画像、主集/审计集/迁移集 sha；
  - `artifacts`：各产物的相对路径 → sha256，按排序构成哈希链 `chain`，以及链头 `head`；
  - `signature`：HMAC，密钥由评测端密钥和 plugin_id 派生。
- 全新运行会重建清单。每写完一个阶段（01/02/03、04、05、06、复核队列）都重新签名。
- resume/rejudge 时依次检查：清单存在、签名有效、哈希链完整、`binding` 与当前完全一致；每个复用产物（01/02/03、`06_install_matrix.json`）都必须在清单中且 sha 一致。任一不满足即抛 `ManifestIntegrityError`（`ValueError` 子类），CLI 退出码 3。
- install 检查点缺少 `harness_measured` 时直接拒绝，不再用 `setdefault` 推断。

**测试**（`TestR05Manifest`）

- `test_tampered_answers_retrievals_install_refused`
- `test_missing_or_forged_manifest_refused`
- `test_inprocess_artifacts_cannot_be_relabelled_subprocess`
- `test_formal_flag_change_refused_and_clean_rejudge_identical`
- `test_cli_rejudge_on_tampered_run_exits_nonzero`

**残余风险**

- v0.2.2 及更早的运行目录没有清单，无法 resume/rejudge，必须重跑（有意 fail-closed）。
- 04 判决、05 成本 JSON 是输出物，只登记不校验，因为每次都会重新生成。

### R-06 [P1] 按客户端 `model` 字段计价

**改动**

- 计量代理按端点类别（chat/embeddings/rerank）取**评测端配置的模型画像**计价：默认 `DEFAULT_MODEL_PROFILE`，可用 `--model-profile` 覆盖，画像里的模型必须在价目表中。
- 转发给上游的请求体会把 `model` 改写为画像模型。
- 以下情况按价目表最高价计：
  - 请求的模型 ≠ 画像（`max_table_model_mismatch`）；
  - 未知端点（`max_table_unknown_endpoint`）；
  - 上游响应的模型与画像不符（`max_table_response_model_mismatch`，允许带日期的快照后缀）。
- 账本中未知模型也按最高价，不再回落到 answer 价。
- 一并修了 H-19：
  - 非 JSON 的请求返回 400，不入账；
  - SSE 响应解析 `data:` 行里的 `usage`；
  - 没有 usage 的响应或上游不可达时写入 `unverifiable` 行，该跑 D 记未测（`metering_unverifiable_calls`）；
  - 上游返回 4xx/5xx 时仍按 usage 记账，stage 记为 `retry`。

**测试**（`TestR06Pricing`）

- `test_client_model_label_never_lowers_price`
- `test_unknown_endpoint_and_response_model_mismatch_priced_at_max`
- `test_unknown_model_in_ledger_is_max_price`

**残余风险**：只能计量经过代理的调用（见 R-01 的网络说明）。

### R-07 [P1] 校准门禁只看可编辑 JSON

**改动**

- 新增 `judges/calibration_registry.py`：注册表 `spec/calibration_registry.json`，附 Ed25519 分离签名 `.sig` 和公钥 `.pub`。
  - 公钥的 sha256 必须出现在**代码中**的 `PINNED_REGISTRY_PUBKEY_SHA256`；当前为空，即没有登记任何维护者公钥，正式模式一律拒绝。
  - 条目字段：pack sha 与路径、κ、n、两类标签计数、裁判引擎/模型/温度、answer_model、prompts sha。
- 门禁按顺序检查：
  - 签名有效且公钥已钉入代码；
  - 存在与当前裁判身份及 prompts sha 一致的条目；
  - κ ≥ 冻结阈值 0.75，n ≥ 50，两类标签都有；
  - 校准包文件存在且 sha 一致；
  - runs 目录下的报告与该条目一致，且报告中的 κ ≥ 阈值。报告的 gate/formal 字段只是必要条件，不再充分。
- Ed25519 为纯 Python 实现（`harness/ed25519.py`，已用 RFC 8032 向量校验），因为环境里没有 cryptography 库。
- 删除 `spec/calibration_pack_allowlist.json`；`calibrate-judge` 改为查询签名注册表。
- `tools/dev_sign_calibration_registry.py` 是**明确标注 DEV-ONLY** 的签名工具：拒绝把密钥放在仓库内，生成的公钥不会自动被信任。

**测试**

- `TestR07CalibrationRegistry`：
  - `test_r07_forged_json_report_and_allowlist_no_longer_open_gate`
  - `test_signed_registry_checks`（覆盖：正常、未钉公钥、κ 过低、包缺失、注册表被改动）
  - `test_no_key_pinned_in_snapshot_and_dev_tool_marked`
  - `test_ed25519_rfc8032_vector`
- `test_v25…TestJ01CalibrationGate.test_gate_binds_model_temperature_prompt_and_registered_pack`：已改写为基于签名注册表。

**残余风险**

- 门禁不会用当前裁判重新计算 κ，依赖维护者签名时的结果。
- Ed25519 实现不是常数时间的，但验签只处理公开数据。

### R-08 [P1] 封存靠自声明

**改动**

- 接口定义在 `SEALED_MANIFEST_INTERFACE.md`，已与 core 约定：`sealed_manifest.json` 包含 `{suite_sha256, units{relpath: sha256}, sealed: true, generator_version, signature}`，签名为对 canonical JSON 做 HMAC-SHA256，密钥取自 `MEMBENCH_SEALED_SECRET`。
- `verify_sealed_bundle()` 检查：
  - 签名、`sealed is True`；
  - bundle 不在公开 `datasets/` 内；
  - 每个文件的 sha 一致，bundle 中的数据文件都必须在清单里；
  - 与公开文件逐字相同，或轮次文本重合 ≥20%，均判为拷贝并拒绝。
- pipeline 只有在“文件当前字节被签名清单证明”时才把数据算作 sealed，`split` 字段不再作为依据。
- 正式模式下的 CLI：
  - 没有有效清单时 rc=2；
  - 主集必须被清单证明，并带 `"sealed": true`；
  - `formal_ineligible_reasons` 新增 `main_suite_not_attested_sealed`。
- 正式模式不再强制要求 `SHA256SUMS.json`；存在时仍会校验。

**测试**（`TestR08Sealed`）

- `test_r08_public_copies_with_edited_split_rejected`
- `test_signature_secret_and_flag_required`
- `test_attested_bundle_counts_sealed_and_split_alone_does_not`
- `test_formal_cli_requires_signed_sealed_bundle_and_sealed_main`

**残余风险**

- 同义改写式的近似拷贝检测不到。
- HMAC 是对称密钥，封存保管人与运营方都持有，所以防的是插件和仓库用户，不防运营方本人。

### R-13 [P1] `strict_pass_override` 与禁止词逐字匹配

**改动**

- `llm_judge`：`strict_pass_override` 被**忽略**，额外主张一律只看 unsupported/conflicting 计数。schema 中删除了该字段，`JUDGE_TEMPLATE_VERSION` 升为 v0.2.3，因此 `judge_prompts_sha256` 改变，所有校准都必须重做（目前也没有已登记的校准）。
- 同时消费 J-07 中的 `required_info_covered`（长度与必答项一致时）、`entity_time_correct`、`task_fulfilled`。
- 新增 `judges/text_norm.py`：NFKC、casefold、去空白与标点。离线裁判的禁止词、越权判断和对象检查都改用它。

**测试**：`TestR12toR16.test_r13_override_ignored_and_forbidden_terms_normalised`。原有 override 相关测试（v10/v11/v17）仍全部通过。

**残余风险**：针对 LLM 裁判的内容层提示注入仍然无法离线验证。

### P2

- **R-09 CPU 计量**：`process_tree_cpu_seconds()` 汇总整棵进程树（含僵尸进程）的 utime、stime、cutime、cstime。在 PID 命名空间里，孤儿进程会挂到 shim 名下，仍在这棵树中。关闭时 killpg 并逐个 kill 树中进程。
  - 测试：`TestR09R10.test_r09_child_process_cpu_is_counted`。
  - 残余：内存、GPU、存储仍未实测，没有用 cgroup。
- **R-10 线程隔离可绕过**：进程内适配器的 `verify_isolation` 永远返回未验证，因此永不可推荐，正式模式拒绝。
  - 测试：`test_r10_current_frames_cheat_never_recommendable`。
  - 残余：冒烟榜仍会显示这类插件的分数，只是不会推荐。
- **R-11 自报资源**：
  - HTTP 插件通过 `--plugin-resources` 自报的资源记为 `local_resources_self_declared`，判为不可核验，D 记未测。`test_v25` 中对应的断言已按新口径改写。
  - 运行手册已重写：正式命令补全 `--formal`、`--sealed-root`、`--model-profile`，加入 JailedHTTPBridge；`eval` 的帮助文本补上 description。
- **R-12 版本串与命名**：
  - 版本：新增 `HARNESS_VERSION="v0.2.3"`；CLI 文档串和 argparse 描述、榜单的 `harness_version` 都已更新。
  - 文件名：正式模式写 `formal_leaderboard.*`，冒烟写 `smoke_leaderboard.*`（`leaderboard_basename`），标题相应改为 “Formal Leaderboard”。
  - 文档：README、TECHNICAL_SPEC、PROJECT_PROGRESS 中的测试数量已更新；deploy 的 compose/env 已更新（userns、封存密钥、密钥卷）。
  - **`runs/` 产物没有重新生成**：B 的口径（R-03）由 core 修改，合并后必须统一重生成，避免冲突。
- **R-14 回环判断**：`is_loopback_url` 先用 `ipaddress` 判断，再用 `socket.inet_aton` 兼容 `127.1`、`0`、`2130706433` 等旧写法；IPv4 映射地址解包后判断；`localhost.` 和 `*.localhost` 算回环；unspecified 地址（`0.0.0.0`、`::`）视为本机。文档补充了 `NO_PROXY` 的说明。
  - 测试：`test_r14_loopback_spellings`。
- **R-15 Bootstrap 门槛**：`required_min_runs` 改用冻结常量 `FROZEN_MIN_RUNS`；点估计不计算时，Total 的 CI 记为不可判。
  - 测试：`test_r15_total_ci_follows_point_gate`。
- **R-16 HTTP 元数据**：`/ingest` 下发 `metadata=protocol_metadata(...)`。
  - 测试：`test_r16_http_ingest_carries_protocol_metadata`。

## 未解决 / 交给其他分支

- **R-03（P0，B 整块转储）**：属于 `harness/context_tap.py`，由 fix3-core 负责。本树里 DumpOneChunk 仍得 B=100（见 `R03_after_info.txt`）。
- **出网限制**：网络命名空间仍是共享的。要做到“只放行计量代理”，需要 netns + veth 或 slirp，而这些需要特权或额外工具，本环境不具备。
- **无维护者签名密钥**：正式模式无法端到端运行。需要维护者在离线机生成 Ed25519 密钥，把公钥哈希钉进代码，并登记真人盲标校准包。
- **封存数据**：需要 core 的生成器按 `SEALED_MANIFEST_INTERFACE.md` 输出签名清单，主集需带 `"sealed": true`。
- **合并后**：需重新生成 `runs/`，并全量复测两种代理模式。
