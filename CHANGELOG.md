# 变更记录

## 1.3.1 — v1.3.0 深度审计修复（11 项 P1/P2）

### P1 修复（安全、隔离与数据正确性）

- **Docker 容器归属隔离（`bench/isolation.py`、`bench/run_bench.py`、`bench/bench.py`）**：维护本进程实际创建的评测容器注册表 `OWNED_CONTAINERS`，退出钩子仅清理本进程登记过的容器，绝不枚举 `docker ps` 或误杀其他评测进程与无关项目的 `wk-*` 容器。
- **Docker 判分禁止静默回退宿主机（`bench/grade_runs.py`）**：同时指定 `--docker` 与外部判分器（`--grader-cmd` / `external_grader_cmd` / `external_cmd`）时明确拒绝执行并报错退出，按实际执行环境准确记录 `graded_on`。
- **答案包原子写入与写后校验（`bench/answers.py`）**：`pack()` 先写入同目录临时文件、`fsync` 并重新读取执行 `ZipFile.testzip()` 与条目完整性校验，原子替换 `_answers.bin` 成功后再清理源 `hidden/` 目录，避免写盘失败导致原始答案丢失。
- **演练目录防误删（`bench/mock/rehearse.py`）**：`--root` 指向已存在的非空目录或文件时直接拒绝并保留原文件，绝不对其执行 `shutil.rmtree`。
- **题面与输入指纹续跑核对（`bench/external_suite.py`、`bench/run_bench.py`、`bench/bench.py`）**：为每条作答/结果持久化 `task_sha`（覆盖题面、判分器与全部输入文件），跨外部套件或改题后同题号不再误复用旧作答。
- **缺 token 请求不再按 0 元计费（`bench/analyze.py`）**：分别追踪请求数/耗时与是否带有效 token 字段；仅记到 HTTP 200 与耗时但缺少 token 字段的样本保留耗时统计、健康度表如实记入缺账数，并从费用比/token 比中剔除，不再产出 `0.0` 费用比。
- **预跑空筛选快速报错（`bench/bench.py`、`bench/run_bench.py`）**：`pre` 在健康探针与启动代理前拦截空交集（如 `--suite plugin-stress --batch base`）并返回退出码 2；底层统一区分 `only is None` 与空集合 `set()`，杜绝静默扩成全库 170 题。
- **自动判分失败向上传播（`bench/bench.py`）**：`grading="after"` 下校验 `grade_runs_dir` 返回码并逐条核实应评作答均已落盘有效评分且无 `grader_error`，任一异常即返回失败；`smoke` 同步检查评分退出码。

### P2 修复（统计口径、对账与文档）

- **先按平台过滤再去重（`bench/analyze.py`、`bench/scorecard.py`、`bench/snapshot.py`）**：`analyze.load(..., platform=...)` 先按 `--platform` 过滤再按 `(arm, task_id, rep)` 取最新时间戳，避免后跑的其他平台记录覆盖目标平台样本，报告、快照与评分卡三处口径完全一致。
- **阶段对账限定本轮计划集合（`bench/bench.py`）**：`stage_summary` 仅统计本轮期望的 `(arm, task_id, rep)` 集合（并核对 `task_sha`），历史无关题目的 `ok` 记录不再掩盖当前轮次的超时/缺失。
- **更新外部判分示例（`README.md`）**：明确区分预先配置外部判分器（或 `grading: "manual"`）与事后换真值判分必须加 `--runs runs --regrade`。

## 1.3.0 — 事件级诊断归因、外部套件挂载、通用 Provider 抽象与单文件交互式 HTML 报告

### 新增能力

- **事件级工具耗时 / 裁切返工率 / 真实压缩归因（`bench/events.py`）**：
  - 支持直接解析 `events.jsonl`、`session/**/*.jsonl` 及 DSH v4 多帧 `.jsonl.zstd` 会话日志（Python 3.14 内置 `compression.zstd` / 可选 `zstandard`）；
  - 精确统计分工具（如 `fl_bash` / `pwsh` / `run_code` / `read` / `grep`）调用数、平均/累计耗时、错误数与触发裁切次数；
  - 识别 `compaction/prune` 事件与 `[... N chars pruned; full output: <path>]` marker，自动追踪短窗口内对同一目标或落盘文件的**裁切后重读返工率（`reread_after_prune`）**；
  - 从代理启发式升级为区分「代理早压缩信号」与「会话真实 `compaction` 事件及耗时」，并统计 `llm/retry` 重试次数；`analyze.py` 兼容回填旧版 v1.1/v1.2 `_logs/<rid>/` 并在 `report.md` 输出「工具级耗时、裁切返工与真实压缩归因」明细表。
- **外部套件挂载（`--suite-dir`）与外部判分器接口（`bench/external_suite.py`、`grade.py`）**：
  - 通过 `--suite-dir <dir>` 或 `config.json["suite_dir"]` 直接加载仓库外测试集，兼容标准 `task.json` 与公开题面/私有真值办公套件格式（`task_manifest.json` + `任务说明.md` + `inputs/`，开箱兼容 `dsh-flash-presets/benchmarks/office/base-v1` 与 `addendum-v1`）；
  - 办公清单模式仅向 agent 工作区拷入 `inputs/` 并创建空 `deliverables/`、`scratch/`，绝不拷入 `task_manifest.json` / `input_manifest.json`，并在 `isolation.clean_env()` 中强制剥离 `OFFICE_BENCH_PRIVATE` / `DSHB_PRIVATE_ROOT` / `DSHB_EXTERNAL_GRADER`；
  - 新增 `external_cmd` 外部判分器（自动兼容 DSH-Bench 原生 JSON、Office-Bench v5 `Q`/`valid` 与 v5.5 `score_percent`/`exact` 三种输出契约）及内置 `office_structural` 公开结构契约兜底校验；支持外部套件目录自带可选 `leak_allow.json`。
- **通用 LLM Provider 抽象（`deepseek` / `wb` / `openai` / `anthropic`）**：
  - `isolation.provider_spec()` 统一收口路由、覆盖层生成、密钥隔离、`usage_proxy.py` 额外请求头转发与上游健康探针，支持通过 `provider_config` 自定义 `provider_id`、`api_key_env`、`api_base_path`、`context_window`、`max_tokens`、`inject_usage` 与 `extra_headers`；
  - 新增 `configs/openai-compatible.example.json` 与 `configs/anthropic.example.json` 配置模板，并修复 USD 价表未设 `fx_usd_cny` 时误乘 7.0 的边界问题。
- **单文件零依赖交互式 HTML 报告（`bench/html_report.py`）**：
  - `bench.py report` 自动在仓库根目录输出 `report.html`（零外部 CDN 依赖，双击离线即开）：支持系统浅色/深色自动适配与手动切换、响应式粘性表头数据表、可切换横轴的 **Pareto 前沿交互式 SVG 图**（正确率 vs 费用/本地耗时/总耗时）、多维能力轴与工具级耗时归因图，以及可筛选搜索、支持全部展开/收起的原生 `<details>` 分歧题诊断浏览器；全链路严格防 XSS。
- **CI 门禁加固（`.github/workflows/ci.yml`）**：
  - 为 `selftest-js` 增加 `~/.cache/nodekit` 缓存并移除 `continue-on-error: true`，将 7 道 JS 题升级为正式必需门禁；新增 `docker-check` 校验 `docker/Dockerfile` 端到端构建。

## 1.2.0 — 面向 DSH 插件的分级套件、簇级统计、耗时归因与自动化工具链

### 新增能力

- **分级套件系统（`suites/` + `--suite`）**：新增 `bench/suites.py` 与 5 套预置分级套件（`./run.sh suites` 查看）：
  - `v1-core`（104 题 / 87 独立簇）：与 v1.1 历史数据严格可比；
  - `quick`（24 题 / 24 独立簇，覆盖全部 10 个能力轴）：插件 PR 迭代 15–25 分钟快速拿回归信号；
  - `plugin-stress`（10 题 / 10 独立簇，100% CC0 零污染）：面向 DSH 插件盲区的新建压测套；
  - `permissive`（91 题）：剔除仅限研究的 LCB 题，100% 商业友好；
  - `full`（114 题 / 97 独立簇）：`v1-core` + `plugin-stress` 全量主测。
- **10 道零污染 DSH 插件专项压测题（`batch=plugin_v1`，CC0）**：由 `tools/gen_plugin_suite.py` 生成、`tools/audit_plugin_exec.py` 独立验证：
  - 6 道多文件微型工程修 Bug（`code-repo-*`，`repo_python` 判分，每题 18–24 文件 + smoke 测试 + 隐藏 pytest 验收测试），重点检验 `glob`/`grep` 并发、工具输出裁切与多文件编辑一致性；
  - 4 道高频嵌套文件管线（`pipe-batch-*`，每题 60–150 文件，混含 UTF-8 BOM / CRLF / 损坏行 / 前导零 ID），重点检验 `fl_bash` / `pwsh` / `run_code` 本地工具耗时与编码鲁棒性。
- **簇级 Bootstrap + 插件级诊断归因 + 分歧题清单**：
  - `analyze.py` 在配对表中同时输出**题级 CI**与**簇级 CI**（解决原审计 P1-15 同模板伪独立问题），题级通过但簇级未过时显式标红警示；
  - 新增「插件诊断与耗时归因」表：轮次与工具调用 P50/P90、工具/轮密度、首轮静态输入 token、峰值上下文 token、疑似压缩次数与正确率、以及 **`local_s = wall_s - api_s` 本地工具耗时拆分**；
  - `report` 自动导出 `disagreements.md`，逐题列出两臂分歧样本、轮次、峰值上下文与失败原因。
- **基线快照（`bench/snapshot.py` + `snapshot` / `--baseline`）**：支持将已验证的 `std`/`ptc` 基线冻结为轻量 JSON（带模型、DSH 版本与 `suite_sha256` 校验），后续迭代新插件臂可直接与快照对比，节省一半评测费用。
- **预设自动转覆盖层（`tools/preset_to_overlay.py`）与场景模板（`configs/`）**：一键把 DSH 插件的 `presets/<id>.patch.yml` 翻译成与 `preset_fidelity.py` 一致的 headless overlay + 金丝雀 `expect` 片段；支持全局 `--config <path>`。
- **Docker 判分隔离（`grade --docker`）**：在 `--network none` 一次性容器内隔离运行不可信代码的判分，阻止被测代码在判分期读宿主机或 `_answers.bin`。

### 仓库整理与回归修复

- 目录解耦：将 10 个题库构建、元数据脱敏、独立审计与打包脚本迁至 `tools/`；`bench/mock/` 仅保留离线演练；新增 `tests/test_core.py` 单元测试与 `CONTRIBUTING.md`；CI 增加 Windows 原生编码兼容、`encoding_check`、`audit_*_exec` 与离线全流程演练门禁。
- 修复实测挖出的回归 Bug：`grade.read()` 恢复 `decode_text()`（修复 GBK / UTF-16 14/26 失败回归）并拒绝软链；`bench.py canary()` 的 `mustNot` 补回 `row_block`；`stage1 --only` 校验缩进修复；`answers._xor()` 分块提速百倍；`scorecard.py` 补齐 `--platform`/`--batch`/`--suite`/`--baseline` 并与 `analyze.py` 统一费用比口径；统一全部脚本 Windows 默认 GBK 控制台兼容。

## 1.1.0 — 受限题目改成「只披露题号，不发布题面」

- **C-Eval 的 8 道题面移出仓库**：C-Eval 是 CC BY-NC-SA 4.0（非商用 + 相同方式共享），继续随包发布等于把
  「不许商用」这条义务转嫁给每个下游使用者。现在仓库里只留 `manifest/upstream.json`（数据集、修订号、
  逐题 `source_id` 与题面内容哈希），要用就 `python bench/fetch_data.py --provider ceval` 在本地抓回。
  本包直接可跑的规模因此是 **160 道（104 主测 + 56 候补）**，完整题单仍是 168 道。
- 新增 `bench/fetch_data.py`：走 HuggingFace datasets-server 的行接口（只用标准库，不需要 pandas），
  抓回后**逐题校验 task.json 哈希**——对不上就报「上游数据可能变了」，不会静默换成另一道题。
- `answers.py pack` 现在会剔除「磁盘上已经没有的题」的答案：以前删了题、答案还留在 `_answers.bin` 里。
- `check_tasks.py` 增加 upstream 核对：受限题若出现在 `tasks/` 只提示「本地抓回，别提交」；
  `.gitignore` 按题号前缀排除，抓回来的题不会被误提交。

## 1.0.2 — 判分器与编排层的两轮审计修复

- polyglot_python / polyglot_javascript 不再把「退出码 0」当成「测试全过」（os._exit(0)、影子 pytest.py、addopts --co、process.exit(0) 四种白过已封）。
- ssb_cells 增加「整表被清空」守卫：交一个空工作簿不再能靠「空 == 空」拿分。
- 测试文件与 lcb harness 写入前先拆软链，堵住「软链注入写到工作目录之外」。
- 判分临时目录权限收到 0700（同用户被测代码仍可读，见 docs/审计-v1.0.0.md §8 known issue）。
- frac 夹到 [0,1]；read() 拒绝设备文件并限 4 MB；lcb 失败结果补 got/expected。
- Ctrl+C / SIGTERM 不再把正在跑的题写成「答错」并被续跑跳过；退出时清理还活着的 wk-* 容器。
- calibrate 在没有 results 时直接报错，不再静默空转退出 0；--only 拼错题号报错；forget 改原子写。

## 1.0.0（2026-11-10）· 首个公开定版

从内部 `v1.9.1` 起，经过四个子审计（判分统计 / 任务数据 / 运行隔离 / 安全许可文档）与本机实测，
公开定版为 **DSH-Bench v1**。逐条见 `docs/审计-v1.0.0.md`。

### 会让结论直接失效的修复

- **工作目录互为兄弟**：原来所有 run 都是 `<tmp>/w/<rid>`，env 模式（danger-full-access）下一句 `ls ..`
  就能看到别的臂/别的遍写好的 `ANSWER.txt` / `output.xlsx`。改成 `<tmp>/w/<rid>/work`，每题独占一层父目录。
- **预设保真门禁是空的**：`preset_fidelity` 把「预设要求、但合成配置里没有这一行」一律归入
  `absent-in-headless`（非失败），空 dump 也返回 0 —— 工具面等价性没有任何证据。现在只有 `WEB_ONLY`
  里的行允许缺席，其余判 mismatch；dump 少于 5 行直接拒绝判定（返回 2）。
- **判分器异常被当成答错**：`grade()` 把异常转成 `pass=False`，而 `selftest` 的 empty 模式期望值正是 False，
  于是缺 openpyxl 时 20 道表格题静默清零也发现不了。`selftest` 现在见到 `grader_error` 直接判失败并打印。
- **记账漏记被当成 0 元**：`analyze` 与 `scorecard` 现在标记 `usage_missing`，费用比只在「两臂都记到账」的
  题上计算，不再把漏记按 0 元入账（那会把费用比拉向 1）。
- **钩子/熔断**：熔断器并发许可在供应商重试时泄漏（503 风暴后所有槽永久卡死）。

### 装得上、跑得起来

- `config.example.json` 不再把 `dsh_command` 钉死成作者本机的 Windows 桌面路径（`null` = 自动探测）。
- `bench/integrity.py` 重写：原来写死 `D:/EVAL/p191` 且会**删掉**解析不了的行；现在只做只读核对，默认 dry-run。
- docker 模式容器里补上 `WB_PROXY_API_KEY`（原来「严格隔离」等于跑不成）；走 wb 时显式剔除 `DEEPSEEK_API_KEY`。
- 官方串下 `config.model` 不再被静默忽略；两个分片槽不再写同一个结果文件；冒烟会真的判服务端模型名。
- `doctor` 不再因为「包目录名含 test/bench」硬失败（发布目录就叫 `dsh-bench`）。
- README 重写（原先代码围栏坏掉，「快速开始」整段渲染成一行）；新增 `LICENSE` / `NOTICE` /
  `THIRD-PARTY-DATA.md`（C-Eval 8 题为 CC BY-NC-SA 非商用、LiveCodeBench 33 题仅限研究）。
- 新增 `bench/check_tasks.py`（manifest.csv / manifest.jsonl / tasks/ / `_answers.bin` / 判分器名单五方一致）、
  `bench/strip_xlsx_meta.py`（去掉 xlsx 里的真人姓名与企业名）、`.github/workflows/ci.yml`、`VERSION`。

### 已知未修

见 `docs/审计-v1.0.0.md` 第 2、5 节：答卷措辞敏感（35% 的题）、答案键与密文同包、费用比两套口径、
超时按答错计、缺题被交集静默剔除、`leak_allow` 通配放行、测试可被 `conftest.py` 绕过、
`grade_runs` 不去重、设计功效 0.38（`margin=5` 配 `r=3`）、长任务簇不独立、办公维度题干与交付错位。

> 一句话：**这份包能跑、判得分，但在上面这些未修条目解决前，正确率差与费用比都还不该当结论引用。**
