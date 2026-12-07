# 变更记录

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
