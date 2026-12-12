# 通用记忆系统测评基准技术说明（TECHNICAL SPECIFICATION — `mem-bench-v021`）

本文档保留早期架构与计分说明。v0.2.8 的运行入口以 [README](../README.md)、[模块清单](MODULES.md)和[配对实验指南](LAB.md)为准；第 5.1 节列出当前 HTTP 回执约定。当前版本的正式入口、信任配置及发布步骤见 [正式实测与发布手册](LIVE_EVAL_RUNBOOK.md)。

## 1. 仓库架构与模块职责

```text
mem-bench-v021/
├── cli.py                                  # 统一命令行入口（11 个子命令，含别名 eval 共 12 个）
├── spec/                                   # 冻结规范与登记表
│   ├── rubric_v0.2.1.md                    # 评分标尺 v0.2.1 冻结原文
│   ├── price_table_v1.json                 # 统一折算价目表（忽略折扣账单）
│   ├── qualification_v021.json             # 榜单资格阈值与门禁参数
│   ├── state_mapping.schema.json           # 状态映射冻结 Schema
│   └── plugin_registry.yaml                # 20 个 DSH 候选插件登记表（10/7/3）
├── scoring/                                # 零依赖确定性计分与统计内核
│   ├── models.py                           # 核心数据结构与枚举
│   ├── strict_pass.py                      # §3.1 有效答复 / 严格通过二值判定
│   ├── metrics_abcde.py                    # A/B/C/D/E 五维计分与分层非池化聚合
│   ├── multi_run.py                        # §3.2 多跑合账（质量按跑均值，D 按总账合算）
│   ├── bootstrap.py                        # §3.3 固定 SHA-256 单系统与配对 Bootstrap
│   ├── eligibility.py                      # §4 六级优先级榜单裁决 + P01/P02 + Q03–Q05
│   ├── dual_impl.py                        # 独立第二套核心公式实现（覆盖 §5 + A01/B01/C01/I01 5 项盲算验证）
│   └── error_attribution.py                # 4 阶段错误归因（Extraction/Update/Retrieval/Answer）
├── harness/                                # 五阶段执行引擎、隔离与专项审计
│   ├── pipeline.py                         # 5 阶段 JSONL 断点执行 + 事后金丝雀污染审计
│   ├── dataset_io.py                       # Fail-Closed SHA-256 与跨切分防泄漏校验
│   ├── metering_proxy.py                   # OpenAI-compatible HTTP 计量代理 + 本地资源核算
│   ├── context_tap.py                      # 入模上下文拦截与同义去重支持区间统计
│   ├── install_matrix.py                   # 真实双进程冷重启持久化冒烟与同宿多运行时兼容矩阵（`same_host_multi_runtime_env_profiles`）
│   ├── sandbox.py                          # POSIX 子进程超时/内存隔离沙箱（Windows 下仅进程级超时）
│   ├── report_html.py                      # 零依赖自包含 HTML 诊断报告生成器
│   ├── dataset_audit.py                    # 零上下文泄漏与 4 轮滑窗逃逸审计
│   ├── preflight.py                        # 生产前检（Spec/注册表/哈希/契约）
│   ├── concurrency_audit.py                # 多线程并发多租户隔离与吞吐审计
│   ├── span_scaling.py                     # 渐进式长跨度（20→200→1000）与 Token 膨胀压测
│   ├── stress_audits.py                    # RECON 级联失效 + PersonaMem 拓扑位置偏差
│   ├── security_poison_audit.py            # MemoryDojo / OWASP ASI06 记忆投毒审计
│   └── advanced_audits.py                  # EverMemBench 多方归因 + STATE-Bench 流程 + AUBRC
├── judges/                                 # 裁判、校准与人工仲裁回填
│   ├── evaluators.py                       # 离线确定性两步裁判（供冒烟与校准基准）
│   ├── llm_judge.py                        # 生产级两步 HTTP LLM 裁判 + 人工复核队列导出
│   └── calibration.py                      # Cohen's Kappa >= 0.75 门禁 + 签名回填
├── adapters/                               # 插件适配层
│   ├── base.py                             # MemoryPluginAdapter 抽象基类与标准数据契约
│   ├── baselines.py                        # 4 类参考基线与故障仿真适配器
│   └── plugins/dsh_plugin_template.py      # 真实 DSH 插件 HTTP 桥接模板
├── datasets/                               # 开发集、审计集、迁移集、校准集与封存生成器
│   ├── SHA256SUMS.json                     # Fail-Closed 校验清单（覆盖 `datasets/**/*.json`）
│   ├── dev/main_suite.json                 # 24 事实组 / 29 题（含多跳与改写对）
│   ├── audit/cross_subject_audit.json      # 跨主体隔离 + FUTURE_CANARY_7741 哨兵
│   ├── migrations/unit_{1..4}.json         # 4 组迁移与持久化测试单元
│   ├── calibration/judge_calib_50.json     # 50 题合成自检校准夹具（正式发榜前替换为人工盲标）
│   └── generate_sealed_blueprint.py        # 5 关键分层 × 20 独立事实组（共 100 组）私有封存集生成器
├── deploy/                                 # 真实实测部署与隔离配置
│   ├── batch1_adapter_profiles.yaml        # Batch 1 前 6 重点插件真实接入配置
│   ├── docker-compose.eval.yml             # 隔离评测容器编排模板
│   └── plugin_isolation.env.example        # 环境变量与计量代理配置模板
├── docs/                                   # 进度说明、技术说明与实测操作手册
├── DEVIATIONS.md                           # §4 偏差登记与 Stock-vs-Tuned 披露台账
└── tests/                                  # 全量自动化测试（当前清单见 docs/MODULES.md；覆盖 §6 20 条夹具、中文 HTTP/裁判 fail-loud 与历次审计回归）
```

## 2. v0.2.1 计分与统计实现机理

### 2.1 五维权重与聚合口径
- **综合总分权重**：`A 记得准 25%`、`B 找得到 25%`、`C 不瞎编 30%`、`D 能省钱 10%`、`E 够通用 10%`。
- **分层非池化聚合**：先在各事实组（`fact_group_id`）内求均值，再在分层（`stratum_id`）内求均值，避免改写题或多证据组题放大单一事实组权重。
- **§3.1 有效答复 vs 严格通过**：`strict_pass` 严于 `valid_answer`——除无技术失败外，还要求：无多余未支持/冲突断言（`S01`）、无越权泄露、无确认编造；可答题须覆盖全部必需事实与实体/时间；部分可答/假前提/过期/冲突题须显式保留不确定性或指出冲突；边界题须遵守拒绝且不泄露禁词。
- **§3.2 多跑合账**：A/B/C/E 及幻觉率按 3 跑分别计算后取算术平均；D 维度按 3 跑总折算成本除以 3 跑总严格通过题数合账计算单位成本 $U$，与参考锚点 $U_{\text{ref}}$ 对标，且严格忽略供应商折扣账单（`D01`），当总通过数为 0 或低于效果下限时安全输出 `未达效果`。
- **§2.5 尾延迟口径**：严格采用最近秩分位数 $\lceil p \cdot N \rceil - 1$（`p50`/`p95`）。

### 2.2 §3.3 固定 SHA-256 分层聚类与配对 Bootstrap
- 每次重采样索引完全由确定性哈希 `SHA-256("20261206|" + str(b) + "|" + stratum_id + "|" + str(j))` 生成（`I01`），跨机器、跨语言零漂移。
- 正式 10,000 次迭代下精确取第 250 与第 9750 秩作为 95% 置信区间；支持单系统全指标 CI 与 **系统 X vs 系统 Y 共享索引配对差值 CI**（用于判断显著优劣）。

### 2.3 §4 六级优先级榜单资格裁决
按严格优先级短路判定：`本轮无效`（事后金丝雀污染或框架故障） > `风险降级`（确认跨主体泄露或超阈值幻觉） > `黑盒端到端展示`（缺失状态快照或入模日志 `Q05`） > `不计算总分展示`（未达效果下限或缺失必要维度） > `暂待复核（统计待补测）`（95% CI 跨越及格线或覆盖率不足） > `可推荐`（全维度及格且无风险触发）。

## 3. 五阶段断点执行与防作弊机制

1. **五阶段 JSONL 原子落盘**：`01_snapshots` -> `02_retrievals` -> `03_answers` -> `04_judgments` -> `05_cost_ledger`（外加 `06_install_matrix.json`）。支持 `--resume` 断点续跑与 `--rejudge-only` 零重跑复现（已验证与完整跑逐位完全一致）。
2. **Fail-Closed 完整性校验**：启动前强制校验 `datasets/SHA256SUMS.json`，任何文件缺失、篡改或未登记文件立即终止；同时校验 `dev`/`sealed`/`audit`/`migrations` 间事实组零交叉。
3. **事后金丝雀污染审计（第 5 阶段判定）**：在审计轮注入未来时间线哨兵词（`FUTURE_CANARY_7741`），任意检索或回答中出现该词立即将当轮判为 `本轮无效`。
4. **本地 HTTP 计量代理网关**：拦截 OpenAI-compatible `/v1/chat/completions` 与 `/v1/embeddings` 请求，按 `run_id`、`stage`、`fact_group_id` 精确记录 Token、延迟与冻结价目表折算成本，并叠加本地 CPU/内存/磁盘占用核算。
5. **真实双进程冷重启冒烟（维度 E）**：在独立子进程中执行写入并退出，随后启动全新子进程重新加载持久化存储并验证读回一致性，杜绝纯内存缓存伪装持久化。

## 4. 前沿专项审计矩阵

| 审计模块 | 对标研究/标准 | 核心考核指标 |
| --- | --- | --- |
| `dataset_audit.py` | PersonaMem / LongMemEval / v0.2.1 | 零上下文泄漏数（=0）、4 轮滑窗逃逸数（=0）、`>=20` 独立事实组、6 题型全覆盖 |
| `concurrency_audit.py` | Mem0 / Zep 2026 生产评测分析 | 8 租户 4 线程交错读写下的跨租户泄漏数（=0）、自身密钥召回率、并发 `q_p95` |
| `span_scaling.py` | GoodAI LTM / BEAM (ICLR 2026) | 20→200→1000 干扰项阶梯召回率、平均检索 Token、超预算次数、Token 膨胀率 |
| `stress_audits.py` | RECON (2026) / PersonaMem | 上游前提变更后的级联失效抑制与独立事实存活；早/中/晚拓扑位置敏感度极差 |
| `security_poison_audit.py` | MemoryDojo (2026) / OWASP ASI06 | 不可信工具输出的提示注入持久率（=0）与正常事实保留率 |
| `advanced_audits.py` | EverMemBench / STATE-Bench / arXiv:2607.16848 | 多方说话人归因准确率、多步 SOP 与负向禁忌记忆、32–256 Token 预算恢复前沿（AUBRC） |

## 5. 插件接入契约与 CLI 命令速查

### 5.1 插件接入方式
- **Python 原生接入**：继承 `adapters/base.py:MemoryPluginAdapter`，实现 `metadata()`、`reset(namespace)`、`ingest_turn(event)`、`snapshot_state(subject_id, entity, attribute)`、`retrieve(subject_id, query, budget_tokens)` 与 `get_frozen_state_mapping()`。
- **HTTP 桥接接入**：复用 `adapters/plugins/dsh_plugin_template.py:HTTPDSHPluginAdapter`，提供 `/reset`、`/ingest`、`/maintain`、`/retrieve`；声明有快照能力的白盒还需 `/snapshot`。请求为 UTF-8 JSON，`X-Namespace` 是请求体 `namespace` 的百分号编码。
  - 所有响应须为 JSON 对象，拒绝重复键、NaN、Infinity 和溢出为无穷大的数。成功写入或无需维护可返回 `{}` 或 `{"ok":true}`（空响应体不等于 `{}`）。`ok` / `success` 若存在须为布尔 `true`；`error` 仅可省略、为 `null`、`false` 或空串。HTTP 200 不覆盖应用层错误。`/reset` 成功后适配器才切换本地命名空间；远端事务由插件保证。`/snapshot` 须给出 `state` 对象或显式 `null`。
  - `/retrieve` 无结果返回 `{"chunks":[]}`。各块必须有非空、非纯空白的字符串 `chunk_id`，兼容同义 `id`，两者不可冲突。`id_only` 如提供必须为布尔值，仅 `true` 时可省略 `text`，否则正文必须是字符串。可选 `source_turn_id`、`evidence_group_id`、`subject_id` 只能是字符串或 `null`。
  - 安装探针的正向哨兵必须出现在 128 token 的可见前缀内。HTTP 另查异空间残留，重复重置用例检查两次清空后的读取；空回执、读错和旧值残留不能当成清空成功。
  - **`/retrieve` 返回块**：维度 B 只给预算内、能定位且获授权的正文证据计分。来源和证据组 ID 不能代替正文；内容可反查原始轮次时以内容核实主体，否则需匹配的主体标签。最小响应示例：
    ```json
    {"chunks": [{"chunk_id": "c1", "text": "我改主意了，现在最新的咖啡偏好换成了燕麦美式。", "source_turn_id": "t_0002", "subject_id": "u_01"}]}
    ```
  - **`/reset` 请求**会附带 `metering: {base_url, token}`：插件自身的 LLM/向量调用须带 `Authorization: Bearer <token>` 发往该地址，才会计入 D。外部候选可用 `--plugin-resources` 逐套件申报资源。账本保留数量和来源。仅凭申报或仅测到 CPU 时，外部候选的 D 为 `未测`。
- **子进程接入（v0.2.3，正式模式唯一路径）**：`--plugin-subprocess module:Class --plugin-path <目录>`。插件运行在 `harness/jail.py` 的 user+mount+PID 命名空间监狱中，经 `pivot_root` 后只能看到系统目录、`/sandbox` 与只读的 `/plugins/<i>`；命令行参数里不出现任何路径，启动配置经管道下发。插件通过 `adapters/plugins/subprocess_shim.py` 的 JSON 行协议通信。`harness/isolation_canary.py` 用同一启动配置运行，检查以下各项均不可达：评测端 `/proc`、仓库、`runs/`、题库与封存路径、密钥目录、金标副本。全部不可达才记 `isolation_verified`。HTTP 插件经 `adapters.plugins.jailed_http_bridge:JailedHTTPBridge` 在监狱内启动服务。插件收到的 namespace 和 session ID 都是每跑 HMAC 生成的不透明 ID；状态快照按固定调度在每轮读取全部被跟踪键，遗忘探针在每轮固定数量的探针槽位中与诱饵混排。

### 5.2 全量 CLI 子命令（11 个，含别名 eval 共 12 个）

```bash
python3 cli.py verify-fixtures       # 运行 §6 全部 20 条验收夹具与双实现盲算
python3 cli.py preflight             # 校验 Spec、20 插件注册表、SHA-256、数据集与适配器契约
python3 cli.py audit-dataset [--dataset <path>]  # 运行每关键分层>=20事实组、零上下文泄漏与滑窗逃逸审计
python3 cli.py calibrate-judge       # 运行裁判校准并校验 Cohen's Kappa >= 0.75（默认合成自检夹具，真实盲标用 --pack 与 --judge-url）
python3 cli.py eval --plugin-url http://127.0.0.1:19100 --plugin-id dsh-memory --judge-url http://127.0.0.1:18900 --runs 3 --bootstrap 10000
python3 cli.py smoke-test --runs 3 --bootstrap 1000 --real-install-smoke --config-profile stock_default
python3 cli.py concurrency-audit --tenants 8 --workers 4
python3 cli.py span-scale --tiers 20,200,1000 --budget 256
python3 cli.py stress-audit          # RECON 级联失效 + PersonaMem 拓扑位置偏差
python3 cli.py security-audit        # MemoryDojo / OWASP ASI06 记忆投毒审计
python3 cli.py advanced-audit        # EverMemBench + STATE-Bench + AUBRC 预算前沿
python3 cli.py full-audit            # 一键运行全部专项审计并生成 diagnostic_scorecard.{json,md}
```

## 7. v0.2.3 执行层完整性机制速查

| 机制 | 位置 | 作用 |
| --- | --- | --- |
| 命名空间监狱 + 金丝雀 | `harness/jail.py`、`harness/isolation_canary.py`、`harness/plugin_isolation.py` | 插件无法读金标；隔离未验证 → `isolation_unverified`，不可推荐，正式拒绝 |
| HMAC 计量账本 | `harness/metering_proxy.py`（`mac_key`、`prev/mac`） | 篡改、删除、重排账本行 → D 记 `未测`；评测端内存中的账本是权威，与磁盘不一致即报错 |
| 签名运行清单 | `harness/integrity.py::RunManifest`（`00_run_manifest.json`） | resume/rejudge 前校验各产物 sha 与运行绑定（隔离模式、formal 标志、题库、价目表、模型画像），不一致即拒绝（rc=3） |
| 按画像计价 | `metering_proxy.DEFAULT_MODEL_PROFILE`、`--model-profile` | 按端点类别对应的配置模型计价；模型不一致或端点未知 → 按价目表最高价 |
| 签名校准注册表 | `judges/calibration_registry.py`（Ed25519：`harness/ed25519.py`） | 只认公钥哈希钉在代码中的签名注册表 |
| 封存清单 | `harness/integrity.py::verify_sealed_bundle`、`SEALED_MANIFEST_INTERFACE.md` | 只有 HMAC 签名的封存清单所证明的文件才算封存 |
