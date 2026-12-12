# 技术说明

写给「想知道每一步到底在干什么」的人。每节先说**做什么**，再说**为什么**。

## 1 一次运行的完整链路

```
bench.py stage1
  ├─ 读 config.json → 选臂 → 建 profile（setup 已完成）
  ├─ 每臂起一个记账代理 usage_proxy.py（端口 = arms.<臂>.proxy_port）
  ├─ 生成 route 覆盖层：runs/_overlays/<臂>_<端口>.route.yml（把 baseURL 指到本机代理）
  ├─ 每（臂, 题, 遍）起一次 headless 会话：
  │    dsh --profile <臂profile> --patch overlays/common.patch.yml --patch <臂覆盖层>
  │        --patch <route覆盖层> --json "<题面>"
  │    工作目录 = 随机 ID 的空目录，题面里的 workspace 已拷进去
  ├─ 会话结束：抓 usage（代理侧逐次记录）→ 写 attempts_*.jsonl
  ├─ 隔离检查：工作目录里不能出现答案/题号/别的运行痕迹
  └─ 判分（grading: after 时留到 grade 命令）
```

## 2 脚本职责

### `bench/`（评测核心）

| 文件 | 职责 |
|---|---|
| `bench/bench.py` | 主编排：参数解析、臂配置、并发调度、金丝雀核对、调用下面这些脚本 |
| `bench/run_bench.py` | 单次运行：拼命令行、设环境变量、超时、抓日志；可单独用来调试一题 |
| `bench/events.py` | 事件级解析器：解析 `events.jsonl` 与 `session/**/*.jsonl[.zstd]`，输出工具级耗时、裁切返工率与真实压缩事件 |
| `bench/external_suite.py` | 外部套件挂载：支持 `--suite-dir` 加载外部标准套件及公开题面/私有真值办公套件（隔离 `task_manifest.json`） |
| `bench/usage_proxy.py` | 记账代理：OpenAI/Anthropic 兼容转发，逐次记录 cache_hit/cache_miss/output token、耗时、错误码与附加请求头 |
| `bench/grade.py` / `bench/grade_runs.py` | 判分器：mcq / exact_int / ssb_cells / lcb_* / polyglot_* / self_* / external_cmd / office_structural；后者按目录批量评 |
| `bench/outcomes.py` | 同一作答 ID 的续跑与计分视图、作答失败归零和有效性判定 |
| `bench/analyze.py` | 配对统计：题级 + 簇级 bootstrap、按候选臂数校正、按题符号检验、工具耗时与裁切返工归因，输出 `report.md` / `disagreements.md` / JSON |
| `bench/html_report.py` | 单文件零依赖交互式 HTML 报告生成器（`report.html`：Pareto 前沿、多维能力轴、工具归因、分歧题筛选浏览器） |
| `bench/scorecard.py` | 多维评分卡（10 轴雷达 + 分差图、整簇符号翻转，支持 `--platform`/`--batch`/`--suite`/`--baseline`），`--demo` 可看假数据样式 |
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
| `bench/integrity.py` | `runs/` 调试工具：把写坏的 jsonl 行摘出来备份（`*.bad`），并统计各臂各遍覆盖与 status 分布 |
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
| `tests/test_multiarm_audit.py` | 合成多臂账本、费用分母、校准、模型与统计反例，见[多臂审计](audit-multi-arm.md) |
| `tests/test_core.py` | 判分、金丝雀、统计口径、保真门禁、校准 dry-run 等核心回归单元测试 |

## 3 文件与数据格式

```
runs/
├─ _setup/profiles.json                 每臂的 profile 名（随机生成，映射只在这里）
├─ _overlays/<臂>_<端口>.route.yml       每次运行生成的 baseURL 路由层
├─ attempts_<臂>_r<起始遍>_p<端口>.jsonl       每次运行的原始记录（一题一行）
├─ results_<臂>_r<遍>.jsonl               延迟评分结果（即时模式另有端口后缀）
├─ usage_<臂>_r<遍>.jsonl                代理侧的逐次用量
└─ _logs/<ID>/                           会话日志、启动失败原因、工作目录（keep_workdirs: move）
```

作答记录包含 `task_id`、`task_sha`、`rep`、`rid`、`experiment`、`status`、`wall_s` 与并发条件。续跑按 `rid` 优先查原作答；计分优先查对应结果，未评新答卷不能被旧成绩替代。按作答时间 `ts`、重评时间 `graded_at` 去重。`timeout` / `exitN` 原件分数保存在 `detail.artifact_pass` / `artifact_frac`；正式通过率按错计。`structural_only` 不算真值。评分记录另含 `grading_id`，用于核对两臂的评分标准。

代理按请求保存用量 JSON 和 `tag`、请求别名 `model`、服务端 `resp_model`、`dur_s`、`status`。报告和快照汇总为 `usage{hit,miss,write_5m,write_1h,out}`，并按 `pricing_cny_per_mtok` 或 `pricing_usd_per_mtok` 重算。可用 `cache_write_5m`、`cache_write_1h` 单独设价，缺省按普通输入计价。Anthropic 回包只有缓存写入总量时，按默认 5 分钟计入。旧快照已经合并过的普通输入和写入，需要从原始用量日志重新生成才能拆分。

`rep` 必须是非负整数，布尔值、浮点数不能当作遍号。记账 `tag` 须唯一指向一份作答，旧记录没有标签时回退到 `rid`。跨实验粘贴日志造成的标签冲突，在选择实验或导出基线之前就会检查；冲突的请求不用于验证模型、计价和推算本地耗时。没有明确成功状态的旧请求可按有效 token 计价，不能用来核实指定模型。

报告 JSON 中，`paired[].n_items` 为正确率配对题数，`cost_n_items`、`wall_n_items` 分别为可计价和可比较墙钟的配对题数。`overview[].wall_ok` 是有有效墙钟的运行次数，覆盖不全则 `wall_h` 为空；`diagnostics[臂].timed_runs / n_runs` 为 API 和本地耗时归因的运行覆盖。全待评时 `report` 更新诊断页并返回非零，不嵌入旧评分卡。

新快照在 schema 1 中增加 `suite_digest_kind=task_versions_v1`、`excluded`、`n_excluded`，并保留各次尝试、排队和退避时长。`suite_sha256` 是题号与版本集合摘要（截取前 16 位十六进制），不是对成绩或文件的签名。旧快照没有排除清单时仅供描述；从原始账本重新冻结，不要手工补一个空清单。

外部判分器向标准输出写入一条 JSON 成绩对象，支持 `{"pass": true, "frac": 1, "detail": {}}`、`{"valid": true, "Q": 80}`、`{"exact": true, "score_percent": 100}` 和旧式 `{"passed": true, "score": 100, "score_max": 100}`。布尔字段用 JSON 布尔值，`frac` 取 0–1，百分制分数取 0–100。通过使用退出码 0，退出码 1 可搭配明确的未通过结果。缺失或无效成绩记为 `grader_error`，可重新评分。私有真值或规则有变更时，可更新配置中的 `external_grader_version` 来标记评分标准。

### 3.1 task.json 字段

随包 170 道题（160 候选池 + 10 插件压测）的 `task.json` 是**同一套顶层字段 + 题型附加字段**（机器校验见 `bench/check_tasks.py`）。
注意字段名是 `task_id` / `grader`，不是 `id` / `grade` —— 外部脚本按后者写会直接 KeyError。

| 字段 | 出现范围 | 说明 |
|---|---|---|
| `task_id` | 全部 170 | 目录名，也是 `manifest.csv` 的行键 |
| `dimension` | 全部 | 编程 / 长任务注意力 / 日常办公 / 知识 |
| `source` / `source_id` | 全部 | 题源与题源内 ID（自建题为 `self`） |
| `license` | 全部 | 见 `THIRD-PARTY-DATA.md`；非商用与仅研究题在 README 第 10 节单独标注 |
| `stratum` / `role` | 全部 | 分层（选题用）与 `main` / `reserve` |
| `grader` | 全部 | 判分器之一，名单由 `bench/grade.py` 的 `GRADERS` 决定（`check_tasks.py` 会打印当前种数） |
| `prompt` | 全部 | 题面本体（模板变量在 `bench/prompting.py` 里拼） |
| `timeout_s` | 全部 | 单题墙钟上限（600–2400 秒，取值 600/1200/1500/1800/2400）；超时记 `status=timeout`，按答错进分母（审计 R4） |
| `test_files` | 编程题（polyglot / lcb） | 隐藏测试文件名，判分时从 `_answers.bin` 解出 |
| `answer_sheet` / `answer_position` | `ssb_cells` | 工作表与判分区域；**13 题 `answer_sheet` 为 null、3 题区域串丢了开头引号**（靠 strip 兜住，见审计 P2-9） |
| `repo_chars` | 18 道 needle | 仓库字符数；`long-chain-*` 缺这个字段（审计 P2-6） |
| `context_chars` | 17 道 lb2 | 长文字符数 |
| `batch` | 24 道 hard2 | 生成批次；csv 里有、部分 task.json 没有 |

`manifest/manifest.csv`（170 行 + 表头）是唯一权威索引，`manifest.jsonl` 与 `tasks/` 由它派生。
`manifest/workspace_files.json` 记录每题 `workspace/` 的文件清单；空目录里放了一个 `.gitkeep`，
否则 zip 与 git 都不保留空目录 —— 早期打包曾因此丢掉 24 道知识题的工作目录。

## 4 覆盖层机制

命令行 `--patch` 是**叠在默认组合包之上**的改动，按行 id 覆盖：

- `overlays/common.patch.yml`：各臂共用（固定模型、关会话日志上传、关联网工具）
- `overlays/standard.patch.yml`：std 臂（补子代理的 modelSelection/modelDiscovery）
- `overlays/native-ptc.patch.yml`：ptc 臂（关原生执行器、开 PTC 执行器、停用 workflow 两行）
- `runs/_overlays/*.route.yml`：每次自动生成，把模型 baseURL 指到本臂的记账代理

`config.arms.<臂>.expect` 是「金丝雀」：建会话前把合成后的配置读出来，逐条断言——有没有 persona 规则、工具面是不是 PTC、某行有没有/不该有某个参数。断言失败即判该臂不可信，直接停。

## 5 排错顺序

1. `doctor`：Python 依赖、dsh 可执行、版本 pin、端口占用、磁盘
2. `setup` 是否建好 profile（`runs/_setup/profiles.json`）
3. `smoke`：2 道题跑通再上量
4. 单题复现：`python bench/run_bench.py --arm ptc --task <task_id> --rep 0`
5. 看 `runs/_logs/<ID>/`：里面是 dsh 的原始 stdout/stderr
6. 供应商问题：代理日志里 429/503 的分布、`provider_fail_threshold` 是否触发
7. 判分问题：`grade --regrade --prefix <前缀>`，旧结果自动备份
