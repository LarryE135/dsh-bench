# 正式实测与发布手册（框架 v0.2.8，标尺 v0.2.1）

本版评测统一读者下的记忆适配器（`shared_reader_adapter`）。候选和标准 RAG 参考向同一个冻结读者提供记忆上下文。依赖产品内置作答模型的原生端到端测评需另行接入实际产品入口。

启动前可按[分模块检查指南](MODULES.md)核对框架。模块覆盖只说明测试在相应环境执行过，不代替正式候选、私有数据及裁判的验收。HTTP 接口按[当前接入约定](TECHNICAL_SPEC.md#51-插件接入方式)返回 JSON 对象；维护无操作时也应返回成功回执。旧批次留给原版本复核，不跨版本续跑。

## 1. 冻结环境和数据

- 使用具备非特权用户命名空间的 Linux 评测机。用 `unshare --user --map-root-user true` 检查主机。正式候选通过 `--plugin-subprocess` 接入。HTTP 产品使用 `adapters.plugins.jailed_http_bridge:JailedHTTPBridge`，由评测端启动服务并当场验证其隔离。服务从 `$PORT` 读取端口，写入 `$MEM_BENCH_STORAGE_DIR`，通过 `reset` 获得代理地址和令牌。
- 将制品、依赖和配置固定下来。`--plugin-path` 按顺序只读挂载到 `/plugins/<i>`。把插件目录、私有题库、密钥和结果放在互不嵌套的目录。白盒状态语义按 `spec/state_mapping.schema.json` 登记。`--adapter` 和 `--plugin-url` 可用于公开冒烟。
- 使用独立的评测端密钥签署账本和运行清单。默认从 `$XDG_STATE_HOME/mem-bench/harness_secret.key` 读取，Linux 未设置该变量时使用 `$HOME/.local/state/mem-bench/harness_secret.key`。可通过 `MEMBENCH_HARNESS_KEY_FILE` 指定受控文件。续跑与重判使用同一密钥。封存签名密钥由题库保管方通过 `MEMBENCH_SEALED_SECRET` 交付。
- 从评测人员独立编写的私有素材池生成封存包。固定主集、四个迁移单元及一个跨主体审计集。生成器和 CLI 均检查内容承诺和题集适用性。发布前内部核验主集报告的 `formal_independence_ready=true`。输入格式见 [封存清单契约](../SEALED_MANIFEST_INTERFACE.md)。

```bash
python3 datasets/generate_sealed_blueprint.py --formal \
  --private-pool /private/pool.json --bundle-dir /private/sealed
python3 cli.py audit-dataset --dataset /private/sealed/main_suite.json
```

构建者可通过 `--audit-suite` 提供独立的跨主体材料。默认生成器给出按封存密钥派生的跨主体和未来信息探针。若使用 `--suite` 指定正式主集，使用该封存清单所签署的文件。

## 2. 校准在线裁判

1. 准备至少 50 道独立盲标样本。每题有唯一 `qid` 和布尔 `gold_strict_pass`，正负标签均须存在。记录标注来源和分歧处理。正式裁判使用严格的 `full-review-v4` 解析。
2. 配置 `--judge-url`、`--judge-model`、`--judge-model-version` 和 `--answer-model`。两步裁判均须使用同一部署修订，返回 `model_version` 或区别于请求别名的已登记 `model`。这套端点及本地执行环境需和正式评测一致。
3. 以已审批的校准公钥指纹调用下述命令。首次运行报告提供登记字段。维护者核验 κ≥0.75、严格解析无报错、两步修订一致，再用评测方 Ed25519 私钥签署登记文件原始字节。把轮次中的 `judge_calibration_report.json` 留在拟评测目录。
4. 完成签名后重跑同一条校准命令。以报告中的 `gate_passed=true` 与 `formal_gate_eligible=true` 为开测凭据。

模板 `mem-bench-judge-v0.2.5` 与新解析器的标识均参与校准核对。升级后须重新校准。第一步检查每条有据主张的回答引文、单轮原话和必答项下标。第二步确认编造时还须引用回答中具体的事实断言。原始历史不等于读者实际看到的检索窗口，单纯漏答或描述检索未命中不构成编造。

封题时把可用于纠正错误前提或过期说法的现值写入 `required_facts`。有现值时，明确给出有据纠正即可，无需附加“无法确定”。没有可用值时须保留不确定性。冲突题应预标至少两个不同的未决值，答复须说明各方记录且保留不确定性。旧题包会尝试从授权历史补齐同一属性的记录，无法还原双方时不得判通过。名称、型号和编号须完整，普通事实仍允许等义表达。缺少历史或标注不充分时应先复核题包。

```bash
python3 cli.py calibrate-judge --pack /private/blind_50.json \
  --judge-url "$JUDGE_URL" --judge-model "$JUDGE_MODEL" \
  --judge-model-version "$JUDGE_REVISION" --answer-model "$READER_MODEL" \
  --calibration-registry /private/calibration_registry.json \
  --calibration-trust-sha256 "$CALIBRATION_KEY_SHA256" \
  --runs-dir work/formal-candidate
```

登记 JSON 的 `registry_version` 为 `mb-calib-registry-v1`。`entries` 每项包含 `pack_path`、`pack_sha256`、`label_origin`、`formal_eligible`（布尔 `true`）、`kappa`、`sample_size`、`gold_class_counts`（`pass` 与 `fail`）、`judge_engine`、`judge_model`、`judge_model_version`、`judge_parser_version`、`judge_temperature`、`answer_model`、`judge_prompts_sha256`、`judge_environment_sha256` 和 `judge_endpoint_sha256`。签名和公钥使用十六进制，分别存于同目录的 `calibration_registry.json.sig` 和 `calibration_registry.pub`。指纹是原始 32 字节公钥的 SHA-256，来自独立配置或框架预置审批列表。公开的 50 题校准只用于离线自检。

## 3. 预注册资源和安装凭据

### D 成本

- 用 `--plugin-upstream` 提供受计量的上游服务。`--plugin-upstream-models` 指向类型到服务部署的 JSON 映射，类型为 `chat`、`embeddings`、`rerank`。`--model-profile` 将同一类型映射到冻结价目表中的模型名，用于折算。在适用时通过 `MEMBENCH_PLUGIN_UPSTREAM_KEY` 提供服务凭据。
- `--resource-monitor` 指向评测方控制的 Python 采集器。框架在每个套件运行前后执行该文件，给隔离候选和隔离参考使用同一采集规则。进程每次通过标准输入收到一个 JSON 对象，字段有 `action`（`begin`、`finish`、`abort`）、`observation_id`、`pid`、`sandbox`、`storage_path`、`plugin_build`、`workload_sha256`、`run_id`、`suite_id`、`include_initial_allocation`。采集器返回带相同 `observation_id` 的 JSON。`finish` 还返回 `receipt`（可回查的凭据 ID）及 `quantities`。
- `quantities` 包含 `cpu_core_hours`、`ram_gb_hours`、`gpu_hours`、`storage_gb_months` 四项非负有限数值。采集器按预注册范围核算进程树和关联资源，区分可证实的零与缺测，用 `include_initial_allocation` 标识每跑一次性分摊。保存原始测量和分摊方法。缺少独立凭据时 D 记缺测。`--plugin-resources` 用于候选申报披露，和采集器入口二选一。

### E 安装与兼容

为每个参测插件及 `baseline-standard-rag` 各提供一个独立跑手签名的 JSON，通过重复传入 `--install-matrix` 加载。为同一平台组冻结候选和参考的环境矩阵及各跑的试次配额。

- 顶层字段为 `attestation`、`public_key`、`signature`。后两项分别为 Ed25519 公钥与签名的十六进制。评测方通过 `--install-trust-sha256` 钉住受托跑手原始公钥的 SHA-256。签名字节使用 `harness.integrity.canonical_json(attestation)`。
- `attestation` 中 `purpose` 为 `membench-install-evidence-v1`。提供 `plugin_id`、`plugin_build_sha256`、`plugin_artifact_sha256`、`compatibility_environments` 和 `runs`。
- 用 `harness.run_identity.subprocess_build_digest(import_spec, plugin_paths, extra_env, runs_root)` 计算 `plugin_build_sha256`。传入与 CLI 实际运行一致的 `module:Class`、按序源码目录、环境覆盖字典与结果目录。隔离参考使用 `adapters.baselines:StandardRAGAdapter` 和空目录列表。提供 `--plugin-sha256 PLUGIN_ID=SHA256` 时，`plugin_artifact_sha256` 填制品摘要。仅登记源码构建时该字段填 `plugin_build_sha256`。
- `compatibility_environments` 是对象列表。每个对象有唯一 `id`、`host`、`runtime`、`platform` 及 `image_sha256`。`runs` 以 `run_1`、`run_2`、`run_3` 等为键，值有 `installs` 与 `compatibility` 两个试次列表。每个环境在各跑的 `compatibility` 中有一条独立试次。各跑 `installs` 中的环境分配一致。试次含全矩阵唯一 `id`、`environment`、布尔 `installed`、`wrote`、`read_after_restart`、`diagnostic`。失败试次提供 `failure_stage`。保留各试次证据，对实际冷重启读回失败如实登记。
- 内置安装冒烟验证同机双进程和环境配置，正式综合榜使用上述目标环境凭据。缺少可核验的目标环境矩阵时 E 记缺测。

## 4. 执行已冻结的正式批次

以下命令与校准共用 `work/formal-candidate`，目录内的校准产物先行生成。下一批使用新目录。

```bash
python3 cli.py eval --formal --sealed-root /private/sealed \
  --plugin-subprocess pkg.mod:Adapter --plugin-path /opt/plugins \
  --model-profile /private/model_profile.json --plugin-upstream "$PLUGIN_UPSTREAM" \
  --plugin-upstream-models /private/deployments.json \
  --judge-url "$JUDGE_URL" --judge-model "$JUDGE_MODEL" --judge-model-version "$JUDGE_REVISION" \
  --answer-model "$READER_MODEL" --answer-model-version "$READER_REVISION" \
  --calibration-registry /private/calibration_registry.json \
  --calibration-trust-sha256 "$CALIBRATION_KEY_SHA256" \
  --resource-monitor /private/resource_collector.py \
  --install-matrix /private/candidate_install.json --install-matrix /private/rag_install.json \
  --install-trust-sha256 "$INSTALL_KEY_SHA256" --reviewer-keys /private/reviewers.json \
  --runs 3 --bootstrap 10000 --config-profile stock_default --runs-dir work/formal-candidate
```

HTTP 产品将插件加载参数替换为 `--plugin-subprocess adapters.plugins.jailed_http_bridge:JailedHTTPBridge`，并提供对应的 `--plugin-path` 和 `--plugin-env`。例如将以下 JSON 作为服务启动配置传给 `--plugin-env`，并按该制品填写实际版本与提交摘要。

```bash
--plugin-env 'MB_PLUGIN_SERVE={"cmd":["node","/plugins/0/server.js"],"port":19100,"plugin_id":"dsh-memory","version":"<产品版本>","commit":"<40位SHA>"}'
```

`READER_REVISION` 填作答端点实报的部署修订。正式读者固定最大输出 512 tokens。`--reviewer-keys` 是评测方审批的 `{评审ID: Ed25519公钥十六进制}` 映射，至少两个独立身份和公钥。候选运行失败保留计划题分母。评测端作答或裁判故障使整批失效（退出码 4），设施恢复后须用新目录重跑。

## 5. 复核、对账和发布

1. 从各候选和参考的私有结果目录读取 `human_review_queue.jsonl`。队列既含强制复核也含分层抽样。每条 `publication_challenge` 绑定批次、套件、跑次、题、答卷和当前有效判词。
2. 两位评审审阅并签署同一个 challenge。提交 JSON 数组，每项形如 `{"challenge": {...}, "signatures": {"reviewer-a": "<hex>", "reviewer-b": "<hex>"}}`。签名使用 `harness.integrity.canonical_json(challenge)`。评审分歧留待裁决，未结案项保留待复核状态。
3. 如需更正分数，在受控环境调用 `judges.calibration.apply_human_arbitration_overrides(judgments_jsonl, overrides_jsonl)`。更正 JSONL 带 `run_id`、`qid`、`reason`、`adjudicator_id`、`secondary_adjudicator_id` 及需更正的字段。正式覆盖更正逐项引用 `required_fact_support`，每项有零起始 `index`、`source_turn_id`、`answer_quote` 和 `evidence_quote`。用原命令加 `--resume` 生成更正后的挑战，再由这两位裁决员签署。保留原自动判词以备追溯。
4. 用原命令加 `--resume --review-signoffs /private/signoffs.json` 结案。`--resume` 校验冻结清单，复用当前判分轮次的已签自动判词。需要重新调用裁判时才改用 `--rejudge-only`。重判创建新轮次，使用保存的答卷，需要新签审，保留计量账本字节。
5. 可在续跑时用 `--billing-receipts /private/billing.json --billing-trust-sha256 "$BILLING_KEY_SHA256"` 对账。文件为记录数组，每条有 `payload`、`public_key`、`signature`，使用 `canonical_json(payload)` 签名。`payload` 含 `purpose`（`membench-api-billing-v1`）、`currency`（`CNY`）、`plugin_id`、`run_id`、`ledger_commitment` 及 `calls` 列表。每条调用填账本 `call_id`、供应商 `provider_request_id`、`invoice_ref` 和 `paid_cny`。结果分别披露凭据覆盖率、可证实实付小计和冻结折算成本。账单凭据及原始账本留在评测端。

`publication_ready=true` 时生成 `formal_leaderboard.{json,md,html}`。待人工复核、批次无效或缺少可排序候选时输出 `formal_evaluation_status.{json,md,html}`。公开导出使用聚合值和承诺摘要。题目、上下文、原始判词、签审身份材料、运行清单及账本留作授权审计。

v0.2.4 不再附带 v0.2.3 的 `runs/` 归档。请为每批新建独立目录，不跨版本续跑。公开冒烟输出 `smoke_leaderboard.{json,md,html}`，不具备正式推荐或排序资格。签审前后都可以在评测机运行 `python3 cli.py verify-run work/formal-candidate/formal_evaluation_status.json`；结案并获得正式榜单时，改传 `formal_leaderboard.json`。请保留对应 `*.receipt.json`、原密钥与整棵目录。回执不会替代校准、签审或发布条件。正式模式默认 10,000 次重采样；显式指定更少跑次或不同抽样次数仅供演练，不能据此发布。
