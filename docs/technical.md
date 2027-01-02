# 技术说明

写给「想知道每一步到底在干什么」的人。每节先说**做什么**，再说**为什么**。

## 1 一次运行的完整链路

```text
bench.py setup
  ├─ 在写入共享环境前更新 runs/_setup/setup.id，建 profile，准备依赖
  ├─ 逐臂导出合成配置，核对 expect 和预设保真，进行启动探针
  └─ 扫描题面和工作区；检查通过且未跳过保真时写当前实验通行证

bench.py stage1 --suite v2-core [--plan | --max-new N]
  ├─ 预跑及正式作答先检查完整题单，含 diagnostic 题目时拒绝派发
  ├─ 按完整题单、臂、遍次和 final_stage 构造计划；--only 只限定本次派发
  ├─ 核对路径、版本、通行证、账本与题目指纹；计算已有和待作答份数
  ├─ 超过上限则整批拒绝；--plan 到此结束。无缺口则直接对账或补评
  ├─ 有新增时才探测上游（--no-gate 跳过探测，不跳过作答）
  ├─ 按臂和重复组分槽，再按 slot_shards 分片；每槽启动一个记账代理
  ├─ 每个待答格使用独立 rid、工作区、会话目录和临时覆盖层
  │    登记 _map.jsonl → 启动前自检 → 代理确认标签 → 取得并发许可 → 启动 DSH
  │    记录每次尝试和请求用量，归档工作区和会话、核查日志，写作答记录
  ├─ 所有槽结束后对账；after 自动统一评分并复核，manual 待手动评分
  └─ 阶段汇总核对完成量、失败分布、请求异常和服务端模型
```

正式命令省略 `--plan` 且未设 `--max-new` 时，没有新增份数上限。请先阅读[首次实测流程](calibration-workflow.md)。限额按尚缺的（臂、题、遍）计算，不含探测、重试和工具往返；服务端金额上限须另行设置。`smoke` 和 `pre` 使用各自目录，不抵扣正式份数。

`slots_per_arm` 控制重复组数，`slot_shards` 把每组的题按下标分成互不重叠的子集，跳过空片。每臂首槽优先使用配置的 `proxy_port`，后续槽另选端口；端口占用时顺延。`max_parallel` 限制同时作答量，不限制代理数量。默认双臂正式全量有 2 × 2 × 2 个槽，最多同时作答 6 份。

## 2 脚本职责

### `bench/`（评测核心）

| 文件 | 职责 |
|---|---|
| `bench/bench.py` | 主编排：参数解析、臂配置、并发调度、金丝雀核对、调用下面这些脚本 |
| `bench/run_bench.py` | 槽内逐题执行、代理标签、供应商故障判定、超时、中断与归档；单独调用属于未验证调试 |
| `bench/launch_probe.py` | 在宿主机上接收 setup 的本机请求，校验路径、模型、随机提示词，返回本次探针专用标记，不转发 |
| `bench/provenance.py` | 计算实验标识、运行环境标识和正式计划摘要；核对冻结基线的计划 |
| `bench/events.py` | 事件级解析器：解析 `events.jsonl` 与 `session/**/*.jsonl[.zstd]`，输出工具级耗时、裁切返工率与真实压缩事件 |
| `bench/external_suite.py` | 外部套件挂载：支持 `--suite-dir` 加载外部标准套件及公开题面/私有真值办公套件（隔离 `task_manifest.json`） |
| `bench/usage_proxy.py` | 记账代理：OpenAI/Anthropic 兼容转发，逐次记录 cache_hit/cache_miss/output token、耗时、错误码与附加请求头 |
| `bench/grade.py` / `bench/grade_runs.py` | 判分器：mcq / exact_int / ssb_cells / lcb_* / polyglot_* / self_* / external_cmd / office_structural；后者按目录批量评 |
| `bench/outcomes.py` | 同一作答 ID 的续跑与计分视图、作答失败归零和有效性判定 |
| `bench/analyze.py` | 配对统计：题级 + 簇级 bootstrap、按候选臂数校正、按题符号检验、工具耗时与裁切返工归因，输出 `report.md` / `disagreements.md` / JSON |
| `bench/html_report.py` | 单文件零依赖交互式 HTML 报告生成器（`report.html`：Pareto 前沿、多维能力轴、工具归因、分歧题筛选浏览器） |
| `bench/pilot.py` | `pilot-report` 核对基准臂预跑结果、用量和正式规模，见[长程工具任务](agent-hard.md) |
| `bench/scorecard.py` | 多维评分卡（按实际覆盖轴绘制的雷达图 + 分差图、整簇符号翻转，支持 `--platform`/`--batch`/`--suite`/`--baseline`），`--demo` 可看假数据样式 |
| `bench/suites.py` | 分级套件（`suites/*.json`）加载、指纹计算与独立题面簇映射 |
| `bench/snapshot.py` | 冻结基线快照导出/加载（支持仅跑新插件臂与基线对比） |
| `bench/preset_fidelity.py` | 保真核对：把「预设应有的样子」和「覆盖层合成出来的样子」逐行比 |
| `bench/isolation.py` | 隔离层：随机目录、断网变量、工作区准备、JS 题共享依赖注入、Docker 严格隔离 |
| `bench/leakcheck.py` | 泄漏自检：扫工作区里是否出现答案/题号/测试名等不该出现的词 |
| `bench/prompting.py` | 提示词组装：通用约束 + 8 种交付要求，各臂完全一致 |
| `bench/answers.py` | 答案打包/解包（`tasks/_answers.bin`，避免答案明文躺在题目目录里） |
| `bench/sample_size.py` | 预跑后的样本量/方差估计，决定跑几遍够 |
| `bench/calibrate.py` | 用预跑数据剔除坏题/全错题并用候补补位 |
| `bench/fetch_data.py` | 按 `manifest/upstream.json` 本地抓回受限第三方题并校验哈希 |
| `bench/check_tasks.py` | 题目包自检：manifest.csv / manifest.jsonl / tasks/ / `_answers.bin` / workspace 清单五方一致（不联网、不跑模型，可进 CI） |
| `bench/selftest.py` | 自检：判分器对已知答案与空答卷的回归测试 |
| `bench/integrity.py` | 跨进程锁、账本读写、损坏行与未收尾运行检查；命令行默认只读，`--fix` 先备份坏行再摘出。行数仅供排错，不等于有效覆盖 |
| `bench/mock/` | 离线全流程演练：`fake_api.py` / `fake_dsh.py` / `rehearse.py`，在无额度时端到端验证整条链路 |

### `tools/`（题库构建、维护与 QA 工具）与 `tests/`

| 文件 | 职责 |
|---|---|
| `tools/build_public.py` / `tools/gen_selfmade.py` / `tools/build_hard2.py` / `tools/gen_plugin_suite.py` | 从公开数据集构建题目 / 生成自建题 / 难题批次 / DSH 插件压测套件 |
| `tools/build_suites.py` | 同步 `suites/*.json` 分级套件清单 |
| `tools/preset_to_overlay.py` | 将 DSH 插件预设 YAML 自动翻译为 headless overlay 与金丝雀 `expect` 片段 |
| `tools/sanitize_tasks.py` / `tools/strip_xlsx_meta.py` | 清洗题源痕迹、剥离 xlsx 个人元数据 |
| `tools/audit_chain_exec.py` / `tools/audit_office_exec.py` / `tools/audit_plugin_exec.py` | 不读标准答案、独立按题面执行自建长链路、办公题与插件压测题，验证题面与判分器一致 |
| `tools/encoding_check.py` | 将标准答案改写为 GBK / UTF-16 后判分，验证编码鲁棒性 |
| `tools/check_package.py` / `tools/pack_package.py` | 发布包结构/UTF-8 标志位/模板渲染体检与 zip 打包 |
| `tests/test_launch_audit.py` / `tests/test_decision_audit.py` | 开跑限额和恢复故障注入、正式证据与统计判定反例 |
| `tests/test_multiarm_audit.py` | 合成多臂账本、费用分母、校准、模型与统计反例，见[多臂审计](audit-multi-arm.md) |
| `tests/test_core.py` | 判分、金丝雀、统计口径、保真门禁、校准 dry-run 等核心回归单元测试 |

## 3 文件与数据格式

```
runs/
├─ _setup/profiles.json                 每臂的 profile 名（随机生成，映射只在这里）
├─ _setup/setup.id                       当前设置批次
├─ _setup/verified_<实验id>.json           通行证：设置批次、平台、DSH 版本、策略和合成配置摘要
├─ _map.jsonl                            启动登记：rid、实验、臂、题目、指纹和遍号
├─ _forgotten.jsonl                      按需出现：已移出的作答与结果，用于核查重抽
├─ attempts_<臂>_r<起始遍>_p<端口>.jsonl       每次运行的原始记录（一题一行）
├─ results_<臂>_r<遍>.jsonl               延迟评分结果（即时模式另有端口后缀）
├─ usage_<臂>_r<起始遍>[_s<槽号>].jsonl     代理侧的逐次用量
└─ _logs/<ID>/                           会话日志、启动失败原因、工作目录（keep_workdirs: move）
```

正式答卷的 `plan` 记录完整题号集合摘要、题数、基准臂、启用臂的阶段区间、预定停止点、模型和非劣界。题号集合摘要不代表题面内容，单题版本另由 `task_sha` 核对。配置变更若产生不同实验标识，旧答卷不会抵扣新实验预算。

作答记录包含 `task_id`、`task_sha`、`rep`、`rid`、`experiment`、`status`、`wall_s` 与并发条件。续跑按 `rid` 优先查原作答；计分优先查对应结果，未评新答卷不能被旧成绩替代。按作答时间 `ts`、重评时间 `graded_at` 去重。`timeout` / `exitN` 原件分数保存在 `detail.artifact_pass` / `artifact_frac`；正式通过率按错计。`structural_only` 不算真值。评分记录另含 `grading_id`，用于核对两臂的评分标准。

同一 `rid` 的原始作答副本和最新判分记录须在计划、退出状态、题簇、验证状态、请求标签和已知并发条件上相符。报告在 `meta.evidence_conflicts` 中标出冲突来源，保留描述性分数。重评前也会检查所选答卷的副本。重评失败且旧评分规则已失效时，`status` 将该答卷列为待评。

若成绩缺少 `task_sha`，而对应的原始作答带有可由本地题库核实的指纹，普通 `grade` 会从答卷归档补评，即使 `grading_id` 没有变化。归档缺失时保留原成绩，恢复 `_logs/<rid>/work` 后再执行 `grade`。原件冲突或成绩明确指向其他题目版本时，先核查记录。

旧版校准后的 `grading_id` 可能含原始角色 `calibration_role`。升级后保留原成绩和标识。对不同标识，完整包可用本地同题版本、真值和判分器复算，只有差异能完全归因于该字段时才允许合并。分机测试包缺少判分材料，无法核实不同标识时仍需用同版评分包离线重评。

若编程题判分采用非默认时限，复核时请沿用原配置中的 `grade_time_scale`。独立执行 `calibrate.py` 或 `sample_size.py --pre` 时可传入同值的 `--time-scale`。不同判分时限产生的评分标识不能混用。

旧办公清单题曾把判分器名称计入题目指纹。重评时会用原题库核对旧指纹和当前指纹，并在成绩的 `task_sha_alias` 中记录两者，原始答卷保持不变。若旧成绩已转为当前指纹却缺少该记录，可用 `python bench/sample_size.py --pre runs_pre --suite-dir <原题库目录>` 复算别名。用 `scorecard.py --weighting difficulty --pre runs_pre` 时也应带上原来的 `--suite-dir` 或含 `suite_dir` 的配置。无法证实的指纹差异会暂停功效估计和难度加权。

`ts`、`graded_at` 和 `attempt_windows` 是用于对齐日志的系统时间。作答、排队、退避和代理耗时用单调时钟测量。`wall_s` 只记录最后一次尝试，`attempts_wall_s` 逐次记录，`queue_s` 和 `backoff_s` 另列。时钟倒序导致有效答卷与故障记录冲突时，不依靠时间戳自动重抽。

代理按请求保存用量 JSON 和 `tag`、请求别名 `model`、服务端 `resp_model`、`dur_s`、`status`。报告和快照汇总为 `usage{hit,miss,write_5m,write_1h,out}`，并按 `pricing_cny_per_mtok` 或 `pricing_usd_per_mtok` 重算。可用 `cache_write_5m`、`cache_write_1h` 单独设价，缺省按普通输入计价。Anthropic 回包只有缓存写入总量时，按默认 5 分钟计入。旧快照已经合并过的普通输入和写入，需要从原始用量日志重新生成才能拆分。

`rep` 必须是非负整数，布尔值、浮点数不能当作遍号。记账 `tag` 须唯一指向一份作答，旧记录没有标签时回退到 `rid`。跨实验粘贴日志造成的标签冲突，在选择实验或导出基线之前就会检查；冲突的请求不用于验证模型、计价和推算本地耗时。没有明确成功状态的旧请求可按有效 token 计价，不能用来核实指定模型。

报告 JSON 中，`paired[].n_items` 为正确率配对题数，`cost_n_items`、`wall_n_items` 分别为可计价和可比较墙钟的配对题数。`overview[].wall_ok` 是有有效墙钟的运行次数，覆盖不全则 `wall_h` 为空；`diagnostics[臂].timed_runs / n_runs` 为 API 和本地耗时归因的运行覆盖。全待评时 `report` 更新诊断页并返回非零，不嵌入旧评分卡。

配对表、总览、分维度、诊断与分歧表以及评分卡轴分均提供服务端格式化的 `*_display` 字段，HTML 优先消费以与 Markdown 保持同一舍入规则。数值字段供运算使用，JSON 中非有限数值仍为 `null`。区间端点无穷时，展示字段以 `+∞` / `-∞` 区别于缺失。评分卡按逐臂完整配对执行主报告的实验设计检查（单臂模式亦核验质量标记与平台一致性），并沿用计划比较臂集合；若多臂交集被其他臂缩减，评分卡会注明覆盖缩减并抑制截断子集上的配对推断（完整逐臂配对仍以主报告为准），诊断数据仅展示描述性结果，具体原因见 `design_issues`。

基线快照沿用 schema 1。`suite_digest_kind=task_versions_v1` 时，`suite_sha256` 取题号与版本集合摘要的前 16 位十六进制。快照保留排除清单（`excluded`、`n_excluded`）、各次尝试、排队和退避时长。新增的 `stage_peers` 和 `n_stage_peers` 保留原计划同一阶段其他臂的请求统计，支持核对重试和记账失败。

阶段区间的起止遍号必须是非负整数，左闭右开，同一臂的区间不能重叠。若某臂同格记录的计划互相矛盾，按对照原计划核对该臂和遍次，暂停受影响阶段的正式推断。同阶段所有正常作答均须有可归属的成功响应，返回的模型名须一致。快照保存这些核对结果，回放时可在缺少其他臂账本的情况下检查原阶段。

v1.5.0 及更早的快照缺少阶段请求证据。读取时先核验旧格式的记录数和已声明的版本摘要，再把低信任诊断题移入排除清单。报告和评分卡保留其余观测值，停止正式推断。请用包含各参测臂作答、评分和用量的原始账本重新导出快照，无需重新调用模型。不要手工补空清单。

<a id="external-grader"></a>
#### 外部判分接口

适配器从命令模板接收 `{result_file}` 指向的私有文件路径。请在判分进程中直接将可信结果写到该路径，禁止把候选程序的输出拼入成绩文件。只输出到 stdout 的旧脚本需要修改写出逻辑。示例假设适配器用 argparse 将 `--result-file` 解析为 `args.result_file`，并已从判分逻辑拿到布尔值 `passed`。

```python
with open(args.result_file, "x", encoding="utf-8") as f:
    json.dump({"pass": passed, "frac": float(passed)}, f, allow_nan=False)
```

只读取一份 UTF-8 JSON 对象，上限 4 MiB，拒绝重复键、链接和额外文本。支持 `{"pass": true, "frac": 1, "detail": {}}`、`{"valid": true, "Q": 80}`、`{"exact": true, "score_percent": 100}` 和旧式 `{"passed": true, "score": 100, "score_max": 100}`。布尔字段用 JSON 布尔值，`frac` 取 0–1，百分制分数取 0–100。通过使用退出码 0，退出码 1 可搭配明确的未通过结果。缺失或无效成绩记为 `grader_error`，可重新评分。

优先使用参数数组与绝对路径（解释器建议写 `{python}`）。将脚本、辅助模块及只读数据放在不含符号链接的专用普通文件目录，另选位置保存账本、日志和临时文件；禁止把被测工作区或交付目录（`{work_dir}` / `{deliverables}`）当作判分脚本执行。评分指纹覆盖规范化命令、脚本与文件参数（自动跳过标准解释器二进制本身并归一化私有根内路径）、脚本所在目录、目录参数、`OFFICE_BENCH_PRIVATE` 或 `DSHB_PRIVATE_ROOT` 的去重目录内容摘要，以及 `DSHB_EXTERNAL_ENV_ALLOW` 显式放行的语义环境变量（排除 `TEMP`/`PATH`/`HOME` 等机器与会话变量，避免跨 shell 或跨机漂移）。目录树跳过 `.git` 和 `__pycache__`，拒绝链接。切勿将结果目录与判分脚本放在同一目录树中。

仅在显式声明 `external_grader_version`、题目 `grader_version` 或 `DSHB_EXTERNAL_GRADER_VERSION` 且指纹相同时复用已评成绩。动态导入、系统库和外部服务无法全部自动追踪，这些依赖变化时请更新版本标记。缺少版本时每次重新判已有答卷。

### 3.1 task.json 字段

随包 228 道题（155 候选池 + 5 仅供诊断 + 10 插件压测 + 12 道 agent_v2 + 18 道 agent_v3 + 8 道 agent_v4 + 8 道 agent_v5 + 8 道 agent_v6 + 4 道 agent_v7）的 `task.json` 是**同一套顶层字段 + 题型附加字段**（机器校验见 `bench/check_tasks.py`）。
注意字段名是 `task_id` / `grader`，不是 `id` / `grade` —— 外部脚本按后者写会直接 KeyError。

| 字段 | 出现范围 | 说明 |
|---|---|---|
| `task_id` | 全部 228 | 目录名，也是 `manifest.csv` 的行键 |
| `dimension` | 全部 | 编程 / 长任务注意力 / 日常办公 / 知识 |
| `source` / `source_id` | 全部 | 题源与题源内 ID（自建题为 `self`） |
| `license` | 全部 | 见 `THIRD-PARTY-DATA.md`；非商用与仅研究题在 README 第 10 节单独标注 |
| `stratum` / `role` | 全部 | 分层（选题用）与 `main` / `reserve` / `suite` / `diagnostic`（仅供诊断）。校准淘汰的题标为 `dropped` |
| `grader` | 全部 | 判分器之一，名单由 `bench/grade.py` 的 `GRADERS` 决定（`check_tasks.py` 会打印当前种数） |
| `prompt` | 全部 | 题面本体（模板变量在 `bench/prompting.py` 里拼） |
| `timeout_s` | 全部 | 单题墙钟上限（600–2400 秒，取值 600/1200/1500/1800/2400）；超时记 `status=timeout`，按答错进分母（审计 R4） |
| `test_files` | 编程题（polyglot / lcb） | 隐藏测试文件名，判分时从 `_answers.bin` 解出 |
| `answer_sheet` / `answer_position` | `ssb_cells` | 工作表与判分区域；**13 题 `answer_sheet` 为 null、3 题区域串丢了开头引号**（靠 strip 兜住，见审计 P2-9） |
| `repo_chars` | 18 道 needle | 仓库字符数；`long-chain-*` 缺这个字段（审计 P2-6） |
| `context_chars` | 17 道 lb2 | 长文字符数 |
| `batch` | base / hard2 / plugin_v1 / agent_v2 / agent_v3 / agent_v4 / agent_v5 / agent_v6 / agent_v7 | 生成批次；csv 里有、部分 task.json 没有 |

`manifest/manifest.csv`（228 行 + 表头）和 `manifest.jsonl` 由 `python bench/bench.py manifest` 从 `tasks/` 同步。加入新题可用 `python bench/bench.py manifest --add-workspaces` 同时为新增目录登记逐文件摘要，已有摘要不变。
`manifest/workspace_files.json` 记录每题 `workspace/` 的文件清单；空目录里放了一个 `.gitkeep`，
否则 zip 与 git 都不保留空目录 —— 早期打包曾因此丢掉 24 道知识题的工作目录。

## 4 覆盖层机制

命令行 `--patch` 是**叠在默认组合包之上**的改动，按行 id 覆盖：

- `overlays/common.patch.yml`：各臂共用（固定模型、关会话日志上传、关联网工具）
- `overlays/standard.patch.yml`：std 臂（补子代理的 modelSelection/modelDiscovery）
- `overlays/native-ptc.patch.yml`：ptc 臂（关原生执行器、开 PTC 执行器、停用 workflow 两行）
- `<会话状态目录>/c/1.yml`、`2.yml` 等：前几份是公共层和臂覆盖层的中性副本，最后一份是本次生成的路由和存储配置，指向本槽代理。正常收尾时清理临时目录。

`setup` 读取每臂的合成配置，按 `config.arms.<臂>.expect` 核对规则数、执行器和关键行。宿主启动探针用占位密钥向本机临时服务发送随机提示，匹配请求后返回带随机标记的模拟错误，只有 CLI 按预期退出并回显该标记才算成功。Docker 使用断网启动检查，不等同于宿主回环；带 `preset` 时无法检查保真，不发通行证。`smoke` 另按实际结构化调用事件检查 `toolsAny` 和 `toolsNone`。

## 5 排错顺序

1. `doctor` 检查 Python 依赖、DSH、版本、路径和端口。自行检查磁盘空间、账号额度和服务端价表。
2. `setup` 后核对 `runs/_setup/setup.json`、`profiles.json`、当前批次与通行证。setup 可能联网安装依赖；首次实测请用专用账号。
3. 先用 `smoke --plan` 检查新增量。批准后再冒烟，逐臂核实交付物、服务端模型、工具和用量；不要仅凭退出码扩跑。
4. 用 `python bench/bench.py stage1 --suite v2-core --only know-mmlupro-10359 --plan` 预览单题。付费执行须另行批准，执行后计入正式计划。切勿直接调用底层槽脚本补正式样本。
5. 查对应运行目录中的 `_map.jsonl` 和 `_logs/<rid>/`。`archive_error` 表示可能已作答但收尾失败；强制终止也可能留下登记无终态。保留原工作目录和日志，从备份恢复，不要当作空格补跑。
6. 供应商问题先看 `usage_*.jsonl` 与 `_gate.jsonl`。明确的 `provider_error` 可在恢复后按原计划补跑；`timeout`、`exitN` 是有效失败。`retry` 和 `forget` 会改变后续作答范围，不是补评命令。
7. 评分故障先修复环境或恢复原件，运行 `python bench/bench.py grade --runs runs`。需要替换已出成绩时才加 `--regrade`，可用 `--prefix` 或 `--experiment` 限定范围。损坏账本的抢救和正式放行是两回事，详见[异常恢复](calibration-workflow.md)。
