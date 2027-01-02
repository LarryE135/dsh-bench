# DSH-Bench v1.6

**用一套能自动判分的题，检验 DSH（DeepSeek Harness）「换工具面 / 换预设 / 装插件」到底省不省钱、省多少本地耗时、掉不掉正确率。**

**首次运行**　从 [4 题诊断与 8 题复测](docs/split-release.md) 开始。测试机只安装 test 包，完成后将答卷交给另一台机器上的 grader 包离线计分。完整包保留原题库和多臂统计流程，包含答案。

完整包和分机包均可独立选跑 [v7 四题挑战](docs/agent-v7.md)。每遍 4 份答卷，包含 2 道两轮题。需要复现以前的挑战题时，完整包提供 [v6](docs/agent-v6.md)、[v5](docs/agent-v5.md)、[v4](docs/agent-v4.md)、[v3](docs/agent-challenge.md) 和 [agent-hard](docs/agent-hard.md)。用 `pilot-report` 可复核基准臂预跑的逐题表现与费用。

| 要评测什么 | 入口 | 从哪里开始 |
|---|---|---|
| 工具面、预设与插件的成本、耗时和正确率 | [DSH-Bench](bench/bench.py) | 在仓库根目录按下文运行 `run.sh` 或 `run.bat` |
| 记忆插件的召回、更新、遗忘与跨主体隔离 | [mem-bench](mem-bench/README.md) | `cd mem-bench`，然后运行 `python -X utf8 -B cli.py self-test` |

两套基准的题库、评测口径和成绩独立。记忆基准的[十模块检查](mem-bench/docs/MODULES.md)使用 Python 3.11+ 标准库，不需要模型密钥或主项目依赖。下文的版本号、题量和下载示例指 DSH-Bench 主项目。

要接入记忆插件或准备人工标注，请看 [mem-lab 实验工具](mem-lab/README.md)、[双人盲标与校准手册](mem-lab/REVIEW.zh-CN.md)和 [20 个系统的评测进展与限制](mem-lab/RESULTS.zh-CN.md)。**结果限制**：`mem-lab/RESULTS.zh-CN.md` 底部收录的 2026-12-16 早期烟测数字、边界发现数、生命周期结论与「16 轮 800 条」均为作者自报、未随仓库发布、未独立复核的汇总；原始收据、检索 JSONL、烟测报告、评审导出、registry 与签名材料未随仓库发布，无法从仓库复算，不构成可独立核验的证据，不得用于排名、推荐、回归基线或正式成绩。2026-12-21 定稿的跨会话评测报告与脱敏关键数据见下节与 [mem-lab/reports/2026-12-21/](mem-lab/reports/2026-12-21/README.md)。

### 20 款 AI Agent 记忆插件跨会话基准评测（2026-12-21 最终定稿）

![20 款记忆插件跨会话直查双档主图（P0 xs，256 / 1024 Token 预算）](mem-lab/reports/2026-12-21/final-report/figures/leaderboard.png)

- **最终交付报告（28 页，含 8 张高分图与四层判例解析）**：[Word 正式版](mem-lab/reports/2026-12-21/final-report/20款AI_Agent记忆插件跨会话基准评测技术报告_综合核验优化版.docx) · [PDF 校样](mem-lab/reports/2026-12-21/final-report/20款AI_Agent记忆插件跨会话基准评测技术报告_综合核验优化版.pdf) · [在线图文 Markdown](mem-lab/reports/2026-12-21/final-report/REPORT.zh-CN.md)
- **关键测试数据归档**：[2026-12-21 完整归档索引](mem-lab/reports/2026-12-21/README.md) · [P0 20 款跨会话主表 CSV](mem-lab/reports/2026-12-21/p0-baseline/xs_rankings.csv) · [P1 撤回配对明细 CSV](mem-lab/reports/2026-12-21/p1-focus/withdrawal.csv) · [离线交叉复算主数据 verified.json](mem-lab/reports/2026-12-21/final-report/verified.json)
- **口径与边界**：上图为 **P0 同协议跨会话直查 65 题（256 / 1024 Token 双档）** 全景基线；**P1 102 组定向复验**（撤回配对、Meow/Dot 接入与 60 轮长历史、MemU/ROFM/Suzu 去干预直查、灵枢同库探针）独立呈现、不跨轮拼接总排名。全部 80 个撤回目标的物理删除回执均为 `0/80`（仅 OpenViking 唯一实现 4/4 有对照未再返回）；详见 [评测结论汇总](mem-lab/RESULTS.zh-CN.md)。

- **题库规模 + 外部套件挂载**：228 道随包题（候选池 155 = 98 主测 + 57 候补，另 5 道仅供诊断的编程题 + 10 道插件压测 + 12 道 agent_v2 + 18 道 agent_v3 + 8 道 agent_v4 + 8 道 agent_v5 + 8 道 agent_v6 + 4 道 agent_v7），另 8 道 C-Eval 可本地抓回，完整题单 236 道，分 18 套预置分级套件（`agent-mini` 4 题 / `agent-focus` 8 题 / `agent-v7` 4 题 / `agent-v6` 8 题 / `agent-v5` 8 题 / `agent-v4` 8 题 / `agent-v3-pilot` 8 题 / `agent-v3` 18 题 / `agent-challenge` 32 题 / `agent-pilot` 8 题 / `agent-hard` 32 题 / `quick` 24 题 / `v2-core` 98 题 / `v1-core` 103 题仅作历史复核 / `plugin-stress` 10 题 / `permissive` 85 题商业友好 / `full-trusted` 108 题 / `full` 113 题仅作历史复核）；另支持通过 `--suite-dir` 直接挂载仓库外测试集（如公开题面 / 私有真值办公套件）及自定义外部判分器；8 道 C-Eval 题按上游许可只披露题号（§10 有抓回命令）。
- **跨模型通用 Provider**：原生支持 `deepseek`、`wb`、`openai`（OpenAI 兼容网关）与 `anthropic`（Messages API）四类路由，便于跨模型验证插件泛化效果。
- **事件级工具耗时与裁切返工归因**：本机记账代理抓取真 token 与 API 耗时，事件解析器深度解析 `events.jsonl` 与 `session/**/*.jsonl[.zstd]`，给出分工具耗时（`fl_bash`/`pwsh`/`run_code`/`read`）、裁切后立即重读返工率与真实压缩事件统计。
- **全客观判分 + 交互式离线报告**：报告同时给出题级与簇级配对 Bootstrap 置信区间，自动导出 `report.md`、`disagreements.md`、`scorecard.png` 以及**单文件零依赖交互式 `report.html`**（Pareto 前沿、多维能力轴、工具归因、可筛选分歧题浏览器）。

版本：`1.6.0`（见 [VERSION](VERSION)）。变更见 [CHANGELOG.md](CHANGELOG.md)。

---

## 1. 测什么

| 臂 | 对齐的 preset | 相对基线多/少了什么 |
|---|---|---|
| `std` | 出厂 `standard` | 基线：原生执行器 + 官方 read/glob/grep/pwsh/write/edit |
| `ptc` | 出厂 `ptc`（原生 PTC） | 模型通过外层 `run_code` 调用内层文件与 Shell 工具，使用出厂提示与压缩策略 |

**Windows x64 · DSH 0.4.0-rc.2**　[原生 PTC 与 Flash Lean v3.5 实测流程](docs/flash-rc2.md)使用[双臂模板](configs/flash-rc2.example.json)，通过启动探针核对内层 `pwsh` / `fl_bash`。正式配对可在开跑前选 `full-trusted` 108 题（3 遍共 648 份），用 `report --suite full` 复核原 113 题的实验（678 份）。

想加别的臂（例如你自己的 DSH 插件或精简预设），照 `config.example.json` 里 `arms` 的写法新增一条配置即可：

```json
"my-plugin": {
  "profile": null,
  "plugins": ["dsh-flash-presets@0.4.6-alpha2"],
  "patches": ["overlays/lean-v3-5.patch.yml"],
  "proxy_port": 8703,
  "preset": "flash-lean-ptc-v3-5",
  "expect": {
    "rules": 13,
    "marker": "FLASH OPERATING RULES",
    "ptc": true,
    "toolsAny": ["run_code"],
    "toolsNone": ["read"]
  },
  "enabled": true
}
```

并在 `stages.stage1.arms` / `stages.stage2.arms` 中加入 `"my-plugin"`（基准臂名默认 `"std"`，可通过 `base_arm` 修改）。
如果你在维护自己的 DSH 预设文件（如 `presets/flash-lean-ptc-v3-5.patch.yml`），可用工具一键生成与保真门禁对齐的 headless 覆盖层和 `expect` 片段，无需手写翻译：

```bash
python tools/preset_to_overlay.py \
  --preset-file ../dsh-flash-presets/presets/flash-lean-ptc-v3-5.patch.yml \
  --preset flash-lean-ptc-v3-5 \
  --dsh-version 0.4.0-rc.2 \
  --out overlays/lean-v3-5.patch.yml \
  --print-expect
```

请把 `--dsh-version` 设为实际宿主版本。DSH 0.4 的 PTC 入口使用 `tool-registry-*`。对 Flash 0.4.6-alpha2，Lean 和 Balance 的压缩阈值分别为 0.25 和 0.35。DSH 从 0.4.0-rc.2 起使用 `retainTail: false` 和 `quoteTokens: 5000`，此前的 0.4 预发行版只设置 `retainTail: true`，0.3 不设置这两项。

转换器和保真检查共用 `bench/flash_compaction.json`。它记录两个预设的默认值和完整表达式摘要，不执行 YAML 中的 JavaScript。升级预设时，在对应的 Flash 源码目录运行 `node scripts/export-compaction-defaults.mjs`，复核表达式与输出后更新该文件，再重新生成覆盖层并执行 `setup`。未知的摘录策略会阻止转换。

**三臂模板需要先准备覆盖层。** `overlays/lean-v3-5.patch.yml` 不随包提供。请从与你要安装的插件版本一致的预设文件生成它，核对 `--print-expect` 输出和 `toolsAny` / `toolsNone`。即使使用 `--config configs/…`，覆盖层的相对路径也从项目根目录解析。

**模板的 Flash 臂测量完整组合包。** `plugins` 声明安装 `dsh-flash-presets@0.4.6-alpha2`，也可填同版本的本地 `.tgz` 绝对路径。仅支持上述两个已复核宿主上的 Lean 和 Balance。安装来源、实际包内容和覆盖层计入实验标识。常规预设对比只检查预设本身，不能用它证明完整安装已经通过。

规则检查只读取生效的 `system-prompt.config.personaSuffix`。Lean 应为 13 条，Balance 应为 4 条。注册列表里的两份预设定义不计入规则数。组合包保真检查还会核对当前 profile 的注册、插件版本、预设文件和已复核的 `cordis.patch.yml` 摘要。两个注册预设、Flash、fl-bash、技能目录描述长度 60 和两处停用设置都要与声明一致。升级组合包时须复核新补丁和宿主，再更新 `bench/preset_fidelity.py` 中的版本和补丁摘要。变更后重新运行 `setup` 和 `smoke --plan`。

`configs/plugin-ab.example.json` 比较同一宿主的三个 headless 配置。DSH 0.4.0-rc.2 和 0.4.1-alpha.2 默认启用的工具入口不同，两个对照臂会显式指定入口。仅这两臂启用 `expect.headlessControl`，保真检查逐项列出出厂 headless 比 Web 预设缺少的组件。已核对的差异涉及进度提示、文档、Cordis 和电脑操作工具，具体清单随宿主与预设而变。只有 Web 条目与核对样本完全一致、同版出厂 headless 也缺少该项时，才接受对应差异。未知版本须先复核。这个设置会改变实验标识，不用于 Flash 臂或默认两臂配置。

场景配置模板见 `configs/official-deepseek.example.json`（官方 API）、`configs/plugin-ab.example.json`（三臂插件对照）、`configs/openai-compatible.example.json`（OpenAI 兼容跨模型评测）与 `configs/anthropic.example.json`（Anthropic Messages 跨模型评测），可用 `./run.sh --config configs/plugin-ab.example.json doctor` 直接指定。
`bench.py setup` 会做「合成配置金丝雀」与「预设保真检查」——逐项核对这一臂真的是你想测的那个样子，而不是「覆盖层被静默忽略、两臂其实一模一样」。

## 2. 获取与环境

### 方式一：直接下载发行包

[Releases](https://github.com/LarryE135/dsh-bench/releases) 提供三份独立 ZIP。首次评测建议只把以 `-test.zip` 结尾的包解压到测试机。将 `-grader.zip` 放在独立评分机，按[操作说明](docs/split-release.md)传递答卷。完整包内含评分材料，适合本地开发、多臂对比和历史复现。

#### 完整包

从 [v1.6.0 发布页](https://github.com/LarryE135/dsh-bench/releases/tag/v1.6.0) 下载完整包和 `SHA256SUMS.txt`。完整包包含 `v2-core`、`full-trusted` 和 [Flash RC2 双臂配置](docs/flash-rc2.md)。在 Windows 上可用 `Get-FileHash dsh-bench-v1.6.0.zip -Algorithm SHA256` 核对摘要。

```bash
sha256sum --ignore-missing -c SHA256SUMS.txt
unzip dsh-bench-v1.6.0.zip && cd dsh-bench-v1.6.0
pip install -r requirements.txt
export DEEPSEEK_API_KEY="sk-..."   # 或按 configs/wb-proxy-desktop.example.json 走本地网关
./run.sh doctor                    # 自动生成 config.json 并自检环境
```

### 方式二：从源码克隆

- Python 3.9+，`pip install -r requirements.txt`
- Node.js 20+、npm，以及一个可用的 `dsh`（headless CLI）：`dsh --version` 能跑。正式测试建议锁定已核实的版本；本轮离线验收用 `0.2.2-rc.5`。`docker/Dockerfile` 的 `DSH_VERSION` 默认值和 CI `docker-check` 的构建参数都已固定为该版本，并在断网容器内核对实际安装版本；基础镜像 digest、npm 传递依赖等残留漂移与升级办法见 [docker/README.md](docker/README.md)
- 判分用到的 `pytest`（Python 题）、`openpyxl`（表格题）；`matplotlib` 只有画评分卡才需要

```bash
cp config.example.json config.json      # 首次运行也会自动生成
./run.sh doctor                          # 环境自检：Python 依赖、dsh 可执行、端口；另行核对可用磁盘
```

Windows 用 `.\run.bat` 代替 `./run.sh`。前者使用 `python` 并开启 UTF-8，后者使用 `python3`。

## 3. 跑起来

**不调用在线模型的验证**：装好依赖后运行 `python bench/mock/rehearse.py --tasks 44 --three-arm`（默认 44 题，校准后 36 题/32 簇，跨 30 题/10 簇门槛）：同解臂持平并判为「是」，等费用的空答卷负对照为「未能证明」，三臂用量相等，同时覆盖 snapshot/`--baseline` 与评分卡 `--adjust holm/bonferroni`。小样本 `--tasks 10 --three-arm` 保留为快速回归，断言样本不足时不下结论（不能当成正式「是」路径）。临时副本中的两个同解臂应持平，空答卷臂应落后 100 个百分点，三臂用量相等。这是在测框架，不是插件排名。详见[多臂审计与复现](docs/audit-multi-arm.md)。

### 真实测试：先预览，再决定是否付费

默认配置只对比 `std` 和 `ptc`，**不包含第三方插件**。若目标是插件对照，先按第 1 节配置插件、覆盖层、正式阶段的臂列表与实际工具断言。

以下命令从项目根目录运行；WSL 若没有 `python` 命令，请换用 `python3`。在**单独的解压目录**内运行，选定一个平台后不要混用。默认 `env` 是软隔离，建议用只放测试资料的专用账号或虚拟机。为每份实验设置包外、独立且名称中性的 `dsh_home`、`work_root` 和 `state_root`。先确认 `dsh --version`，核对 `config.json` 的上游、模型、价表、候选臂、`base_arm` 和 `margin`，并在供应商侧设置独立额度。不要把密钥写入要分享的配置。

```text
python bench/bench.py doctor
python bench/bench.py setup
python bench/bench.py smoke --plan
```

逐步检查返回码。首次 `doctor` 可从样例生成配置，编辑后再运行体检。`setup` 可能联网安装插件与 JS 依赖；宿主模式还会把用户 DSH_HOME 下已有的凭据文件复制到评测目录（同名文件已存在则跳过）。请使用独立测试账号，不要分享这些目录。宿主启动探针以占位密钥访问临时回环服务，不转发上游。若使用独立配置，每条命令都要在子命令**前**带 `--config 路径`。

**从下面的 `smoke` 开始可能收费。** 默认两臂 × 两题为 4 份，三臂 × 两题为 6 份；以 `--plan` 为准。先只执行这一条：

```text
python bench/bench.py smoke --max-new 4
```

检查每臂有交付物、正确的服务端模型、工具调用和非零用量。冒烟检查的是链路，不要求全答对；若某臂全错、工具面不符、代理缺账或模型对不上，先排查，不要直接上量。第一次确认响应中的版本后，可设置 `model_version_expected` 固定版本；若实验 ID 改变，重新 `setup` 和预览，之前的冒烟不会自动复用。

**正式和快速回归二选一。** 正式套件默认 `final_stage: "stage1"`（5 遍）。如预定 8 遍，必须在第一次正式作答前改为 `"stage2"`；完成第一段后用相同套件预览并完成第二段，不能根据期中得分临时追加。

```text
python bench/bench.py stage1 --suite v2-core --plan
```

- 默认正式计划是 98 题 × 2 臂 × 5 遍 = **980 份**。不带 `--plan` 或 `--max-new` 直接执行时，默认会跑完全部缺口。确认预算后，再用同一命令把 `--plan` 换成 `--max-new N`，N 填你批准的待作答份数。想先试一题，可保留完整套件，将 `--plan` 替换为 `--only know-mmlupro-10359 --max-new 10`（默认双臂 5 遍）。这一题会计入正式结果，不能按结果重抽。
- 若只想快速诊断，在另一份干净副本运行 `python bench/bench.py stage1 --suite quick --plan`（默认 240 份）。不要在同一实验内先跑 `quick` 再切到 `v2-core`。换题单要用独立副本。固定套件无需校准。若自行选题，`pre --plan` 默认预跑 155 题 × 基准臂 × 2 遍 = **310 份**。校准后正式作答和报告都省略 `--suite`。
- 默认 `grading: after` 会自动评分。若选 `manual` 或需补评，执行 `python bench/bench.py grade --runs runs`。完成预定阶段后运行 `python bench/bench.py report --suite v2-core`（快速诊断改用 `quick`）。需要冻结基线时用 `python bench/bench.py snapshot --suite v2-core --arm std --out baselines/std.json`。

**复核旧数据。** `v1-core` 保留原 103 题。JavaScript 的 promises 和 Python 的 dot-dsl、grep、paasio、pov 缺少充分的判分隔离，仅供诊断。包含这些题的计划会在预跑或正式作答前停止，即使 `--only` 只选合格题也一样。复核原计划请用 `report --suite v1-core`，不能把旧账本换成新题单来取得正式结论。`full` 保留原 113 题供历史复核。`full-trusted` 和 `permissive` 已移除这 5 题，`quick` 用同组的 grade-school 替换 dot-dsl。复核旧版 `quick` 或 `permissive` 时，给 `--suite` 传入原版 JSON 的路径。

`--plan` 不探测上游、不作答、不评分；`--max-new` 超限会**整批拒绝**，不是只跑前 N 份。`--max-new 0` 只复用或补评。一次作答可能有工具往返、辅助请求与重试，健康探测也可能计费；**份数不是 API 请求或金额上限**。`--no-gate` 仍会真实作答。恢复步骤见[流程与校准](docs/calibration-workflow.md)。

### 外部套件（使用独立副本）

```bash
# 挂载仓库外测试集（例如公开题面 / 私有真值办公套件）：
./run.sh suites --suite-dir ../dsh-flash-presets/benchmarks/office/base-v1
# 方式 A（推荐）：先在 config.json 配好 external_grader_cmd（或设 "grading": "manual"），再跑 stage1 + grade：
./run.sh stage1 --suite-dir ../dsh-flash-presets/benchmarks/office/base-v1 --plan  # 核准后换成 --max-new N
# 方式 B：已做过结构校验时，可用以下命令指定私有真值判分器并备份、重评；只在可信环境中使用 --host：
./run.sh grade --host --runs runs --regrade --suite-dir ../dsh-flash-presets/benchmarks/office/base-v1 --grader-cmd "python3 $OFFICE_BENCH_PRIVATE/v5/adapter.py --private-root {private_root}/v5/gold --task-id {task_id} --deliverables {deliverables} --result-file {result_file}"
```

示例中的 `adapter.py` 由评分方提供。适配器必须将唯一的成绩 JSON 写入 `{result_file}`，标准输出仅用作日志。判分脚本、私有数据请放在独立目录中。外部套件不能自带 `leak_allow.json`。[外部判分接口与缓存规则](docs/technical.md#external-grader)说明了旧判分器的迁移方法。

`stage1` 按实验、题目指纹、臂和重复号续跑。实验标识记录模型、上游、DSH 启动环境和臂配置。运行目录包含多个实验时，`report`、`interim` 和 `snapshot` 可用 `--experiment <标识>` 选择，历史记录用 `--experiment legacy`。配对成绩需来自同一评分标准。`--suite` 是固定清单，默认 `stage1` 用当前 `role=main`（校准后可不同）。按套件、批次或外部目录运行时，`report` 请带相同选择参数。

**从 1.5.0 升级到 1.6.0** 请按[升级说明](#从-150-升级到-160)重新执行 `setup`。仅复核旧实验时请保留当时的题单和配置。

**1.3.2 的迁移**：从原始 1.3.1 升级时，首轮审计的 `grade.py` 更新会改变 `grading_id`。本轮相对 `20889f8` 没有改动判分器。备份运行目录后，使用同一份代码和原题库对各臂执行 `python bench/bench.py grade --runs runs --regrade`，再导出新快照；旧预跑要继续用于校准时也要对 `runs_pre` 重评。需要保留 `_logs/<rid>/work`；丢失的答卷不能凭旧分恢复。超时和非零退出按失败计，原交付物得分留在 `detail`。

Docker 作答支持 `grading: "after"` 或 `"manual"`。默认在禁用网络的容器内评分。使用外部判分器时，设置 `"manual"` 并对可信答卷显式执行 `grade --host`。判分故障后，修复评分环境并再次执行 `grade` 即可补评。

内置题库的 `calibrate` 使用 `base_arm` 在所选实验中与当前题目指纹匹配的成绩。已开始预跑的题需收齐 `pre_repeats` 个重复号。未验证、重抽、质量标记缺失或存在冲突的预跑记录会阻止校准、样本量估计和难度加权。外部套件沿用自己的选题流程。

完整命令：`doctor · setup · smoke · pre · stage1 · stage2 · grade · report · interim · status · suites · snapshot · manifest · leakcheck · retry · forget · calibrate · gpqa`（所有命令均支持全局 `--config <路径>`）。

### 开跑门禁、重跑与运行目录

- **单题试跑后续跑**　保持原套件和并发配置，去掉 `--only` 后先用 `--plan` 核对剩余份数。`slot_shards` 记录配置值，`active_shards` 记录本次实际使用的分片数。旧账本若只记了活跃值 1，无法确认当时是否配置了 2。遇到这种冲突时，预览和执行都会在健康探测之前停止。请保留原记录，在独立副本登记新实验。
- **正式比较**　同一臂内、跨臂或冻结基线间，已记录的并发上限、每臂槽数或配置分片不一致，报告和评分卡会停止正式推断并标明墙钟不可比。历史字段缺失会单独披露。
- **复核旧成绩**　只查看历史实验时，保留原账本，按原题单运行 `report`。v1.5.0 及更早的快照缺少原阶段请求证据，只能作描述性比较。
- **跨版本比较**　当前判分器相对 v1.5.0 已有改动，`grading_id` 随之变化。要与新版成绩配对，先备份各臂账本和 `_logs/<rid>/work` 答卷，用同一版本和原题库运行 `python bench/bench.py --config <原配置路径> grade --runs runs --regrade`。沿用预跑成绩时对 `runs_pre` 同样重评。缺档时会保留原分并挂起过期成绩，恢复答卷后再补评。重评成功后，用含各臂用量的完整账本和原题单重新执行 `snapshot`。这些步骤不调用模型，也不能把原计划中的诊断题改成正式题。
- **请求质量**　阶段对账、报告和评分卡按原实验和阶段核算入选答卷的请求，包含重试前的失败请求。非 2xx 或中途断开的请求占比须严格低于 2%。同阶段任一参测臂的正常作答若缺少可归属的成功响应，或计划归属有冲突，相关对照只报告观测值。超时仍按失败样本计入。其他阶段的成功请求无法抵消本阶段的错误。

- **setup 通行证**　升级后请重新执行 `setup`，所有臂都须通过离线 Web 工具检查。使用 DSH 0.4 的 Flash 预设时，先按[实测流程](docs/flash-rc2.md)重新生成覆盖层，保留身份提示的前缀和后缀。需要固定的 DSH 开关应写入配置的 `env`。实验目录请用顶层 `dsh_home` 指定，`env` 中禁止设置 `DSH_HOME`。
- **开跑前核验**　配置、保真、启动和题面检查通过后，`setup` 会将各臂合成配置、已安装插件/预设内容和放行表的哈希，以及题集/题面指纹和保真结果写入 `runs/_setup/verified_<实验id>.json`。`smoke`、`pre`、`stage1` 和 `stage2` 开跑前都要核验当前实验的通行证。更改覆盖层、插件、预设、`bench/fidelity_allow.yml`、题库、DSH 版本、`reasoning_effort`、`expect`、启用臂、平台或配置导出文件后须重新执行 `setup`。重新设置共享环境会更新验证批次，失败时旧通行证也会失效。
- **`--unverified`**：确实要在没有通行证时开跑（例如 Docker 下启用臂声明了 `preset`，无法完成保真检查，不发通行证），给 `smoke` / `pre` / `stage1` / `stage2` 加 `--unverified`；新作答带 `unverified: true`，只能做诊断。缺少原始计划、验证或重抽证据的历史记录可以重评和描述，不能靠事后补配置升级成正式结论。
- **`retry` 默认只清 `provider_error`**：明确的供应商故障不算有效作答，核对原因后可直接续跑，不需要先删记录：

  ```bash
  ./run.sh retry --dry-run                 # 先看会清多少条（默认 --status provider_error）
  ./run.sh stage1 --suite v2-core --plan   # 无需清理即可预览缺口；续跑沿用原套件、阶段与批准上限
  ```

  `timeout` / `exitN` 是**有效失败样本**，阶段对账把它们算作完成；清掉重抽会抬高正确率，所以 `--status` 里带了它们（或 `--status all`）时必须再加 `--i-know-this-biases`，否则拒绝执行（退出码 2，文件不动）。重抽后的新记录带 `resampled`（这一格被重抽的次数）。各臂有效失败样本比例相差超过 `failure_rate_warn_pp`（默认 10 个百分点）时，阶段对账会提示（只提示，不判失败）。
- **运行目录锁**：设置、作答与评分共享启动锁。运行目录另有作答锁和评分锁，维护或生成报告时也会检查占用。同一副本不要并行启动这些命令，不要手工删除锁文件。
- **中断和异常**：正常收尾的 `interrupted` 可按缺口补跑。强制中止可能留下登记无终态，归档失败可能记录 `archive_error`；先保留原件、日志与用量，按[异常恢复步骤](docs/calibration-workflow.md)核查。不要用重抽代替补评。
- **记账字段**：上游流式中途断开的请求照样记账，带 `incomplete: true`；上游只给 `prompt_tokens` 与缓存命中数时，另写 `derived.prompt_cache_miss_tokens`（推导值，与上游原值分开）。`wall_s` 只算最后一次尝试，熔断排队与供应商退避分别记在 `queue_s` / `backoff_s`，报告里不会把供应商 503 多的那一臂算成“本地工具更慢”。

### 从 1.5.0 升级到 1.6.0

- 解压到新目录，保留原配置、账本和 `_logs/<rid>/work` 答卷。完整包请重新执行 `python bench/bench.py setup`。使用 DSH 0.4 的 Flash 预设时，先按 [RC2 操作说明](docs/flash-rc2.md)重新生成覆盖层，再用对应配置执行 `setup`。
- 新实验请在首次作答前用 `stage1 --plan` 核对题单和预算。复核旧实验时沿用 `v1-core` 或 `full`，旧版 `quick` 和 `permissive` 请传入原版题单文件。事后筛选旧数据不能替代新实验。
- 跨版本配对前，在账本副本上用原题库执行 `python bench/bench.py --config <原配置路径> grade --runs runs --regrade`。沿用预跑时对 `runs_pre` 同样重评。再从包含各臂用量的完整账本重新导出基线快照。离线重评无需调用模型。
- 分机评测请使用同一提交的 [测试包和评分包](docs/split-release.md)。旧交卷包仍用对应版本的评分包复评。

### 从 1.4.1 升级到 1.5.0

- 解压到新目录，保留旧版账本、交付物和对应的评分包。旧版题目与原有 15 套题单在 1.5.0 发布时保持不变。当前题单调整见上文「复核旧数据」。
- 完整包请重新执行 `python bench/bench.py setup`。选跑新题前用 `python bench/bench.py pre --suite agent-v7 --plan` 确认遍数和待作答数。
- 完整包的判分器增加了工程交付文件检查，`grading_id` 随之更新。要把旧答卷与新版成绩一起分析，请在备份后用新版执行 `python bench/bench.py grade --runs runs --regrade`。预跑账本用 `--runs runs_pre`。离线重评不调用模型。
- 分机评测请使用来自同一提交的 `test` 和 `grader` 包。按[分机说明](docs/split-release.md)先校验再配置。旧答卷仍用原版评分包复评。

### 从 1.4.0 升级到 1.4.1

完整变更与两轮独立复核记录见 [CHANGELOG.md](CHANGELOG.md) 1.4.1 段与[审计复核记录](docs/audit-v1.4.0.md)。升级前请先备份账本与交付物：

- **重新 `setup` 并预览复用范围**：通行证现已绑定实测内置预设定义、出厂 headless 配置与 `docker_home_mount` 模式；升级后重新运行 `setup`，实际作答前先用 `--plan` 确认复用范围。
- **内置题历史答卷统一重评（无需重跑模型）**：`grading_id` 已更新，请用同一份 1.4.1 代码对已保存的内置答卷执行 `python bench/bench.py grade --runs runs --regrade`；需要沿用预跑校准时对 `runs_pre` 同样重评，再重新生成报告与快照基线。
- **外部判分器与旧校准文件迁移**：外部判分器必须把唯一成绩 JSON 写入 `{result_file}`（见[外部判分接口说明](docs/technical.md#external-grader)），`grading_id` 现自动追踪脚本目录、私有真值与显式放行环境变量；旧版 `final_ids.json` 需重跑 `calibrate.py`（升级至 schema v2）或改用 `sample_size.py --pre`。
- **分机精简包保持同一提交**：测试机与评分机均需更新为 1.4.1 同一提交的 `test` 与 `grader` 包，先在新目录校验后再生成配置，并将导出交卷与成绩文件写到分包目录之外（见[分机操作说明](docs/split-release.md)）。

### 从 1.3.2 升级到 1.4.0

解压到新目录，保留旧运行记录和原版本的评分包。题库已更新，请重新运行 `setup`。完整包沿用现有配置与评分方式。首次诊断可改用同一版本、同一提交的两个精简包，按[分机操作说明](docs/split-release.md)传递答卷。精简题单用于诊断，不与历史主测合并排名。

### 从 1.3.1 升级到 1.3.2

完整变更见 [CHANGELOG.md](CHANGELOG.md) 1.3.2 段与[运行加固说明](docs/valley-run-hardening-2026-12-23.md)。本版不修改判分器、评分标准或历史成绩，但有两项运行行为变化：

- **建议显式开启宿主内存准入**：示例配置新增 `host_memory_guard: true`、`host_commit_free_min_mb: 4096`、`host_physical_free_min_mb: 1024`。开启后，Windows/Linux 宿主可用内存低于阈值或读数失败时，Gate 会暂停派发新尝试，恢复后才继续；只检查，不预留内存、不杀在途。默认值仍是关闭，已有配置不会自动获得保护。正式运行前请按机器实际余量确认阈值与并发。
- **不要在续跑时改并发或分片**：同一实验已有账本记录 `max_parallel`、`slots_per_arm`、`slot_shards` 后，新代码会拒绝不一致的续跑（在发请求前退出）。恢复原配置再跑。`stage1` / `stage2` 没有 `--runs` 选项，固定写入包根的 `runs/`；确需改并发时，先完整备份并将旧 `runs/` 目录改名归档（不要删除），再用空的新 `runs/` 重新 `setup`、作为新实验登记。历史记录不迁移、不改写；已有设计不一致的报告仍不下结论。

本版也没有自动清理或重抽历史上的 `archive_error` / `crash`：那可能已产生有效答卷，仍须按异常恢复流程核对原始证据。

### 从 1.3.0 升级到 1.3.1

完整清单见 [CHANGELOG.md](CHANGELOG.md) 1.3.1 段的「行为变化与兼容性」。最容易踩到的几条：

- **旧成绩先重评再比较**：判分器与答案包都改了，所有题的 grading_id 都变了，报告只配对同一评分标准的成绩。用 1.3.0 跑出的作答先 `./run.sh grade --regrade` 重评（默认评 `runs_smoke` / `runs_pre` / `runs` 三个目录，可用 `--runs runs` 只评一个；挂外部套件的照旧带上 `--suite-dir`），再和新成绩一起出报告；旧快照（`--baseline`）也要在新判分器下重新导出。
- **套件成员**：know-mmlupro-1706 移到候补，`v1-core` 103 题、`full` 113 题、`permissive` 90 题、候补 57；候选池 160、随包 170、完整题单 178 不变。
- **`retry` 新默认**：只清 `provider_error`；要清 `timeout` / `exitN` 必须加 `--i-know-this-biases`。
- **开跑要 setup 通行证**：没有通行证（例如 Docker 下有臂声明 `preset`）时 `smoke` / `pre` / `stage1` / `stage2` 需加 `--unverified`。
- **保真放行表**：`bench/fidelity_allow.yml` 目前按节匹配 DSH `0.2.2`（含 `0.2.2-rc.*`）、`0.3.x` 与 `0.4.x`（含预发布版本），其它 DSH 版本须先在这里复核登记，否则 setup 保真检查失败。

## 4. 配置速查

`config.json`（全部键都有中文注释，见 `config.example.json`）：

| 键 | 作用 |
|---|---|
| `model` / `llm_provider` / `upstream` / `provider_config` | 被测模型、协议（`deepseek` / `wb` / `openai` / `anthropic`）、上游地址与自定义 provider 参数（`api_key_env`、`context_window`、`max_tokens`、`extra_headers` 等） |
| `suite_dir` / `external_grader_cmd` | 可选：挂载外部测试集目录与外部判分命令模板（也可通过 `--suite-dir` / `--grader-cmd` 命令行传入） |
| `dsh_version_pin` / `dsh_command` | 期望的 DSH 版本；`dsh_command` 非空时用这条绝对路径启动（桌面客户端用） |
| `permission_mode` | 默认 `danger-full-access`，只在专用环境运行可信的插件和题目。headless 没有交互审批通道 |
| `isolation` | `env`（默认，代理变量和随机目录，非沙箱）或 `docker`（工作区、会话状态和 profile 分开挂载，每槽独立网络） |
| `work_root` / `state_root` / `dsh_home` | 工作目录、会话目录、评测专用 DSH_HOME（默认都在系统临时目录或用户目录下，与日常使用隔离） |
| `arms` / `base_arm` | 每个臂：`plugins`（要装的插件）、`patches`（覆盖层）、`proxy_port`（记账代理端口）、`expect`（金丝雀断言）；`base_arm` 指定报告配对基准臂（默认 `std`） |
| `stages` / `final_stage` | 各阶段的臂、遍次范围和槽数；正式开跑前必须指定终点 `stage1` 或 `stage2` |
| `max_parallel` / `slot_shards` | 同时作答上限；每个重复组按题目切成几片，每个非空分片会增加槽、端口和句柄需求。同一实验续跑时这些条件（含 `slots_per_arm`）与已有账本不一致会在派发前被拒绝；要改并发请先备份并归档旧 `runs/`，再用空的新 `runs/` 重新 `setup` 登记新实验 |
| `host_memory_guard` / `host_commit_free_min_mb` / `host_physical_free_min_mb` | 默认关闭；示例配置开启（commit 4096 MiB、physical 1024 MiB）。开启后在每次新派发前及拿到并发许可后读取 Windows/Linux 可用内存，低于任一阈值或读数失败则等待，恢复才继续；不杀在途、不预留内存，不能替代留足物理内存和页文件 |
| `pricing_cny_per_mtok` | 计价口径（元/百万 token），一律按高峰价从 token 重算 |
| `provider_retry` / `adaptive_slots` | 供应商 503/429 时的重试、熔断探测、错误率高时自动降并发 |
| `reasoning_effort` / `reasoning_efforts` | 固定推理档位。`null`（默认）= 不固定，跑在 provider/网关默认档，运行记录与报告头写「provider 默认档」；填了（如 `"high"`）同时写进 `agent-default-model.config.reasoningEffort` 和模型条目的 `reasoningEfforts` 声明（deepseek 路线只写前者），并进入实验 id。`reasoning_efforts` 是模型条目声明的可用档位列表，`null` 时只声明 `reasoning_effort` 本身 |
| `docker_home_mount` | 默认 `profile-ro` 只读挂载当前臂的 profile，`DSH_HOME` 使用 tmpfs。诊断模式 `rw` 仅允许当前 profile 可写，`setup` 和作答均需显式添加 `--unverified`。挂载方式计入实验标识 |
| `failure_rate_warn_pp` | 阶段对账时各臂 timeout/exitN 比例相差超过多少个百分点就提示（默认 10，只提示不判失败） |
| `grade_time_scale` | 编程题判分时限的机器系数（默认 `null` = 1）；先用 `python bench/grade.py --calibrate` 在本机测出建议值。≠1 时写进 grading_id |

环境变量：

| 变量 | 作用 |
|---|---|
| `DSHB_GRADE_TIME_SCALE` | 同 `grade_time_scale`（`grade_runs.py --time-scale` 也可以），范围 0.25–20 |
| `DSHB_GRADE_UID` | 宿主机判分时让被测代码换成另一个系统用户运行（POSIX，判分进程须为 root，不能是 root 本身） |
| `DSHB_NPM_TIMEOUT` | `setup` 预装 JS 测试依赖（npm install）的超时秒数，默认 900。安装分 [1/3]~[3/3] 打印进度、每 15 秒一行心跳，日志在 `npm-install.log`；失败不影响非 JS 题；有新增 JS 作答且缺 Node/Jest 时，预览告警，执行在上游探测前停止 |
| `DSHB_ANSWERS` / `DSHB_KEY` | 答案包位置与混淆键（见 §6「答案放在哪里」） |

## 5. 目录结构

```
dsh-bench/
├─ README.md              本文
├─ CONTRIBUTING.md        贡献、加臂、加题与本地校验说明
├─ LICENSE                代码 MIT；tasks/ 下第三方题按 NOTICE 各自许可（自建题 CC0）
├─ LICENSES/              第三方题面许可证全文（Apache-2.0 / MIT / CC BY-SA 4.0），随发布包分发
├─ VERSION                当前版本号（唯一来源，README/Release 都以它为准）
├─ config.example.json    配置模板（首次运行复制成 config.json）
├─ configs/               场景配置模板（官方 API / 插件对照 / OpenAI / Anthropic / WB 网关）
├─ suites/                分级套件定义（agent-mini / agent-focus / agent-v7 / agent-v6 / agent-v5 / agent-v4 / agent-v3-pilot / agent-v3 / agent-challenge / agent-pilot / agent-hard / quick / v2-core / v1-core / plugin-stress / permissive / full-trusted / full）
├─ run.sh / run.bat       入口，等价于 python bench/bench.py <命令>
├─ mem-bench/             独立记忆基准（cli.py / lab.cmd）；指南见 mem-bench/docs/README.md
├─ mem-lab/               记忆插件实验桥、离线盲标工具及脱敏汇总
├─ bench/                 评测运行时、判分、统计与自检脚本（见 docs/technical.md）
│  ├─ bench.py            主编排：doctor/setup/stage1/grade/report/suites/snapshot…
│  ├─ run_bench.py        单次运行：建会话、发题、抓用量、隔离检查
│  ├─ events.py           事件级解析器：工具耗时、裁切返工率、真实压缩与 zstd 会话读取
│  ├─ external_suite.py   外部套件挂载（兼容标准 task.json 与公开/私有办公套件 manifest）
│  ├─ usage_proxy.py      记账代理：OpenAI/Anthropic 兼容转发，记录 token、耗时与自定义请求头
│  ├─ grade.py            判分器（选择/整数/文件/多文件工程/单元测试/外部命令/结构契约）
│  ├─ answers.py          答案桶打包/解包（_answers.bin）
│  ├─ analyze.py          配对统计：题级+簇级 bootstrap、按题符号检验、工具耗时归因与结构化 JSON 导出
│  ├─ html_report.py      单文件零依赖交互式 HTML 报告（Pareto 前沿 / 能力轴 / 工具归因 / 分歧浏览器）
│  ├─ outcomes.py         作答、评分和续跑共用的状态与账本规则
│  ├─ scorecard.py        多维评分卡（多轴雷达 + 分差图 + JSON；--adjust holm 做多重比较校正）
│  ├─ suites.py           分级套件与独立簇映射
│  ├─ snapshot.py         冻结基线快照导出/加载
│  ├─ check_tasks.py      题单 / tasks / 答案桶 / 套件 / 工作区哈希一致性校验
│  ├─ selftest.py         全题判分器回归自检
│  └─ mock/               离线演练（fake_api / fake_dsh / rehearse）
├─ tools/                 题库构建、预设转覆盖层、元数据脱敏、编码检查与打包脚本
├─ tests/                 核心模块回归单元测试（pytest）
├─ overlays/              DSH 覆盖层：common + 每臂一份
├─ prompts/               交给被测 AI 的提示词模板（各臂完全一致）
├─ manifest/              题单（csv / jsonl / upstream.json / 工作区文件清单）
├─ tasks/                 每题一个目录：task.json + workspace/（答案在 _answers.bin）
├─ docker/                严格隔离模式的镜像
└─ docs/                  设计（design.md）、技术（technical.md）、流程校准（calibration-workflow.md）、运行加固（valley-run-hardening-2026-12-23.md）与历次审计记录（见 docs/README.md）
```

## 6. 判分与统计

- **判分全部客观**：选择题比字母、整数题比数值、文件题按脚本核对单元格/字段/目录结构、编程题跑隐藏测试用例、多步任务按检查项逐条算。
- **配对设计**：同一道题、同一随机种子（`seed`）、同一提示词模板；各臂在同一随机题序上错开起点。
- **主终点**：每题先平均各遍的通过率，再等权平均候选臂减基准臂的差值 Δ。总览按作答次数汇总，不用于替代按题配对结果。每个候选臂与基准单独配对，评分卡只用所有有成绩臂的共同题。
- **多臂判定**：题级和独立簇级各做 10000 次配对 bootstrap。默认整组标称水平 95%，有 m 个候选臂时，每一比较使用 `1−0.05/m` 的区间（Bonferroni）。两个候选臂即各 97.5%，缺测的计划臂不从校正数中扣除。两个下限均严格大于 −`margin`（默认 5 个百分点）且设计通过核对，才判非劣效。这并不证明两臂等效或候选臂更强。
- **结论边界**：默认至少 30 道配对题和 10 个独立簇（`analyze.py --min-items N --min-clusters M`）。`quick`、`interim` 只作诊断。题目版本、评分标准、平台、遍次、计划题单或服务端模型不符，证据不全、同格多份有效答卷、基准全错、任一对照臂没有正常退出、存在未评/未验证/重抽记录或放松门槛时，不作正式非劣效宣称。请在开跑前固定停止点；`interim` 不能用来挑选最有利的停止时机。
- **描述性指标**：按题符号检验、token/费用/耗时比、分维度表和评分卡。评分卡各轴 p 值用整簇双侧符号翻转检验，默认不校正；`scorecard.py --adjust holm` 或 `--adjust bonferroni` 对候选臂 × 轴的比较族校正 p 值，分差区间按 Bonferroni 放宽。**综合分只对本次有题的内置维度等权平均**（不按题数加权；完整 `v2-core` 覆盖四个内置维度时每维 25%，`plugin-stress` 只有编程/日常办公两维时各 50%）；单独挂载的外部套件单列，不并入综合分。费用比和 token 比只取双方遍次对齐且每遍都记账完整的题；以 `cost_n_items` 核对分母。
- **报告头**：写明全局并发 `max_parallel`、每臂槽数 `slots_per_arm`、`slot_shards` 与 reasoning 档位（运行记录未写时注明来源或「provider 默认档/未记录」）；不同并发量级下的墙钟与本地工具耗时不可比。
- **费用**：代理逐次记录用量。报告按统一价表计价，分别列出普通输入、缓存读取、5 分钟写入、1 小时写入和输出。费用 Pareto 图仅纳入记账齐全的臂，并显示被跳过臂的覆盖率。

### 判分隔离与防改测试（canary）

- **判分时的可见范围**：判分器按题把答卷副本放进临时目录；隐藏测试/真值不从候选可写磁盘读取。Python 单元测试由可信测试进程在内存加载隐藏测试，候选解答放在隔离子进程，经 JSON/句柄 RPC 代理调用；JS 6 道高信任题由可信 Node 主线程 + `worker_threads` worker 运行候选。测试断言、期望、报告与结果协议均在可信进程，候选 patch `unittest`、`globalThis.test` 或改写 JUnit/Jest 文件不影响成绩。宿主模式仍不隔离同一用户的任意文件读取权限，不要在日常账号下运行不可信插件或答卷。
- **隔离分级（`detail.high_trust`）**：30 道单元测试题中 **25 道真隔离为高信任**（Python 19/23 + JS 6/7）；`grep`、`paasio`（同进程 mock/MagicMock 语义）与 JS `promises`（回调/定时器）以及用候选自己的类构造期望对象的 `dot-dsl`、`pov` 共 **5 道**保留诊断路径但标 `high_trust=false`（`isolation` 分别为 `in-process-legacy`、`in-process-hardened`、`rpc-worker-candidate-expected`）。`bench/outcomes.usable` 拒绝这些记录进入正式计分，`analyze` 会在报告 `meta.warnings` 与 Markdown 明确告警并排除，故它们不能伪造正式结论。
- **Docker 判分**：编程题的判分进程留在宿主机，被测代码在只挂判分临时目录（`/work`）的一次性断网容器里，由容器里的 `grade.py --exec-server` 逐个起进程、回传输出与用时；容器里没有 `/task` 和 `_answers.bin`。非代码题只读挂载脱敏后的 `/task`（无 `hidden/`、跳过点开头文件和目录链接），隐藏真值与 golden 经 stdin base64 进入容器内 `grade.py --stdin-grade` 内存，不再与交付物同容器可读。判分容器带 `--memory`/`--pids-limit`/`--cpus`/`--ulimit nofile,fsize` 与 `/tmp` tmpfs 限额；`/work` 是 bind mount，无 Docker 原生磁盘配额，依赖 `fsize`、tmpfs 与宿主存储驱动（见 `docker/README.md`）。宿主机判分可另设 `DSHB_GRADE_UID` 把被测进程换成另一个用户。
- **哨兵用例（canary）与完整性**：单元测试型题目仍注入随机命名、随机字面量的哨兵（4 条必败、2 条必过）；RPC 模式另在每个候选用例快照 `unittest`/测试加载器/`builtins`/`sys.path` 等完整性，篡改记 `tampered` 判错。JSON 报告不再被信任为唯一成绩来源，父进程核对 token、预期用例集合、哨兵和协议一致性。Docker 非代码判分读取交付物前拒绝 symlink、硬链（`nlink != 1`）、非普通文件与目录外路径。
- **超时**：超时用例的 detail 带 `timeout=true`、`elapsed_s`、`cpu_s`、`limit_s`；墙钟超时按整棵进程树 CPU 重跑一次：Windows 用 Job Object 聚合所有后代，POSIX 用 `wait4` rusage + `/proc` 后代采样；CPU 无法可靠统计（`cpu_unreliable=true`）时保守判超时，只有非超时、CPU 可靠且不超限才放行。慢机可用 `grade_time_scale` / `DSHB_GRADE_TIME_SCALE` / `grade_runs.py --time-scale` 放宽时限，系数用 `python bench/grade.py --calibrate` 测。
- **结构兜底不进正确率**：只查文件名 / 表头 / 主键的办公结构校验记为 `graded=false`、`grade_status=structural_only`，接上真值判分器后再跑 `grade` 会自动重评。

### 答案放在哪里

答案、隐藏测试与金标准表格打包在 `tasks/_answers.bin`（异或混淆的 zip），判分时才临时解出**当前这一题**，判完立即删除 —— 目的是防「被测 agent 顺手 grep 到答案」，**不是加密**。

要审阅答案（例如做 code review 或复现判分）：

```bash
python bench/answers.py unpack tasks     # 展开成 tasks/<题>/hidden/ 明文（会删掉 _answers.bin）
# …看完再收回去，否则答案会跟着提交出去：
python bench/answers.py pack tasks
```

**为什么答案跟着仓库发**：便于离线复核每一道题。作答时只复制本题工作区，不主动提供答案包。`env` 仍可读取同一用户有权限访问的文件；Docker 作答默认不挂载题库。混淆**不是安全边界**。

两条环境变量供需要时把答案挪出代码树：

```bash
export DSHB_ANSWERS=/secure/path/_answers.bin   # 指向仓库外的答案包副本
export DSHB_KEY='换成你自己的键'                 # 换混淆键（换完必须重打包：python bench/answers.py pack tasks）
```

键不对时 `answers.py` 会直接报「答案包解不开」，而不是静默判成「没有隐藏测试」。

## 7. 隔离与公平性

每次运行：随机 ID 的工作目录（`<tmp>/w/<ID>/work`，每题独占一层父目录，跑完的目录不会和下一次互为兄弟）、
全新会话、断网环境变量；题面里不出现题号、臂名和自己所属的分组。

**能保证什么、不能保证什么**：`isolation: env` 是软隔离——断网变量 + 随机 ID + 启动前泄漏自检（工作目录里出现答案文件、
题号、判分脚本关键词就跳过这次运行），它挡的是"顺手看到"，**挡不住**主动读盘：同一台机器上 `bench/`、`tasks/`、`~/.dsh`
对 agent 都可读（`permission_mode: danger-full-access` 时更是如此）。要真隔离就把 `isolation` 改成 `docker`
（工作目录、专用状态和 profile 单独挂载）。隔离和预设保真是不同条件：Docker 下带 `preset` 的臂目前无法完成保真检查，`--unverified` 的结果不能用于正式判定。

默认 `grading: after` 在作答结束后先把工作目录移到对应运行目录的 `_logs/<ID>/work`，再统一判分。

- **docker 隔离粒度**：每个槽一张独立的 internal 网络；默认 `docker_home_mount: profile-ro`，只把这一臂的 profile 只读挂进容器，别的臂和凭据文件不进容器。当前路由的密钥与 `cfg.env` 只以 `-e 名字` 经 docker CLI 进程环境传递（值不进 `docker run` argv）；`provider_config.extra_headers` 与带 userinfo 的 upstream 认证写入宿主私有 0600 临时文件并只读挂载进记账代理容器，`docker run` 命令行与容器 `Config.Args` 不含这些明文。仍不要分享容器环境、未经检查的运行日志或 `docker inspect` 输出。
- **env 模式**：`clean_env` 按前缀剥离 `DSHB_*` / `DSHBENCH_*`；JS 题的 `node_modules` 链到一份只读副本，运行后核对指纹，被改动的运行记为 `nodekit_tampered`；`grading: inline` 会在公共临时目录解出明文答案，所以 env 模式下只允许 `max_parallel: 1`。
- **预设保真放行表 `bench/fidelity_allow.yml`**：setup 的保真检查按实际 `dsh --version` 选一节（`versions` 通配），**一节都对不上就失败**（返回 2，不发通行证）——换 DSH 版本必须有人看过差异、在这个文件里加一节并逐条写理由（`reason`）和复核版本上限（`until`，DSH 版本命名空间）。每条 `allow` / `absent_allow` 的 `reason` 与 `until` 都是必填且 `until` 必须是合法 `X.Y.Z` 版本号：`tools/check_package.py` 的打包体检做静态校验，运行时 `load_policy` 在实际 DSH 版本达到或超过 `until` 时 fail-closed（抛错、不发通行证）。`allow` 放行“行在、取值不同”（可逐键 `keys`），`absent_allow` 单独放行“预设要求、合成配置里没有”的行。
- **doctor 路径检查**：包根目录名命中测试关键词只给提示、不拦运行（覆盖层启动前会复制成中性副本）；`work_root`、`state_root`、`dsh_home`、dsh 启动程序与命令参数命中关键词，或放在测试包目录下面，doctor 报 ✘，开跑前直接拒绝。包内 venv 会被剥出 agent 的 PATH，doctor 会单独指出。题量显示为「候选池 155 题（主测 98+候补 57）/ 题目目录共 228 题（另有 agent_v2 套件 12 题，agent_v3 套件 18 题，agent_v4 套件 8 题，agent_v5 套件 8 题，agent_v6 套件 8 题，agent_v7 套件 4 题，base 仅供诊断 5 题，plugin_v1 套件 10 题）」。

## 8. 常见问题

| 现象 | 处理 |
|---|---|
| 起动即 `ValidationError` | 覆盖层里的行 id 与 DSH 版本不匹配；检查 `runs/_setup/<臂>.dump.txt` 和对应的保真记录 |
| 一直卡住不结束 | 检查上游熔断、超时和 headless 下等待审批的操作，不要直接重抽 |
| 某臂所有题都失败 | 先看 `runs/_logs` 里的启动日志；多数是 profile 没建好或代理端口冲突 |
| 供应商 503/429 一片 | 先查供应商服务和额度。保留日志，用原阶段和套件的 `--plan` 确认缺口；故障解除后按核准上限续跑 |
| 开跑提示没有 setup 通行证 | setup 之后改了覆盖层 / 已安装插件或预设 / 放行表 / 题集或题面指纹 / DSH 版本 / reasoning 档位，实验 id 变了或通行证失效，重新 `setup`；Docker 下带 preset 无法保真，`--unverified` 仅限诊断 |
| setup 报保真检查找不到对应 DSH 版本 | 新 DSH 版本还没在 `bench/fidelity_allow.yml` 里登记，核对差异后加一节再跑 |
| 慢机上编程题大量超时 | `python bench/grade.py --calibrate` 测系数，填 `grade_time_scale` 后 `grade --regrade` |
| 路径里带 bench/ops/presets 等词时行为异常 | 某些 DSH 构建会对路径关键词做泄漏拦截，把整包放到中性路径再跑（例如 `D:\E1\pkg`） |
| WSL 的 PNG 中文显示方框 | 查看 HTML / Markdown，或准备 Noto Sans CJK 等中文字体并给 `bench/scorecard.py` 传 `--font 字体文件路径` |
| 想省时间 | 先用 `--plan` 看规模；按机器容量调并发，正式测试保持各臂条件一致，不要中途按分数缩短实验 |

## 9. 规模与耗时

| 项 | 参考值（单机、32 核、本机记账代理） |
|---|---|
| 题量 | 随包 228 道 = 候选池 155（98 主测，含编程 33 / 办公 25 / 知识 7 / 长任务注意力 33，另 57 候补）+ 5 道诊断题 + 10 道插件压测 + 12 道 agent_v2 + 18 道 agent_v3 + 8 道 agent_v4 + 8 道 agent_v5 + 8 道 agent_v6 + 4 道 agent_v7；另 8 道 C-Eval 只披露不发布、可抓回（§10），完整题单 236 道 |
| 一遍全跑 | 2 臂 × 98 题 = 196 份。旧题单每臂 2 槽时约 1–2.5 小时，当前分片、限流和模型会改变实耗 |
| 5 遍 | 历史参考约 7–12 小时，不是时限或费用承诺，建议按本机冒烟与首批耗时重新估算 |
| 经典题单的单题 token | 1 万–40 万，长任务题可达 60 万。新挑战题的历史用量见[精简题单预算说明](docs/split-release.md) |

## 10. 数据来源与许可

题面来自 LiveCodeBench、Aider Polyglot、SpreadsheetBench Verified、MMLU-Pro、LongBench v2，以及自建的办公 / 长任务 / 仓库检索题。
逐题的 `source` / `source_id` / `license` 写在 `manifest/manifest.csv`；署名与再分发条件见 [NOTICE](NOTICE) 与 [THIRD-PARTY-DATA.md](THIRD-PARTY-DATA.md)，
第三方许可证全文在 [LICENSES/](LICENSES/)（发布包里同样附带）。

### 受限题目：只披露题号，不发布题面

C-Eval Hard 子集的 8 道题是 **CC BY-NC-SA 4.0**（非商用 + 相同方式共享），题面不随仓库发布。
仓库里只留 `manifest/upstream.json`——数据集、修订号、逐题 `source_id` 与内容哈希；要跑就抓回本地：

```bash
python -m pip install duckdb                  # 仅抓取时需要
python bench/fetch_data.py --provider ceval --check  # 核对固定修订的原文件、题面、答案，不写入题库
python bench/fetch_data.py --provider ceval   # 全部校验通过后写入 tasks/
python bench/answers.py pack tasks            # 答案在本地生成，不来自仓库
python bench/check_tasks.py                   # 抓回后会提示「已本地抓回，别提交」
```

抓回来的题按题号前缀写进了 `.gitignore`，不会被误提交；抓取与使用都发生在你自己的机器上、没有再分发，
署名 / 非商用 / 相同方式共享的义务就落在你自己的使用范围里。所以本包随附 228 道（候选池 155 + 仅供诊断 5 + 插件压测 10 + agent_v2 12 + agent_v3 18 + agent_v4 8 + agent_v5 8 + agent_v6 8 + agent_v7 4），
加上这 8 道之后的完整题单是 236 道。GPQA Diamond 同理（门控数据集，`./run.sh gpqa` 现场生成）。

**注意**：LiveCodeBench 的 33 道题面版权归 LeetCode / AtCoder，**仅限评测研究**——这 33 道仍在包里，引用分数时请按研究用途对待。商业用途请先自行核对。

## 11. 贡献

欢迎提 issue / PR，细则见 [CONTRIBUTING.md](CONTRIBUTING.md)。改动代码、题目或判分器后，请先跑完以下离线自检：

```bash
python -m compileall -q bench tools tests   # 语法检查（Windows PowerShell / cmd 也能用，不依赖 shell 展开 *.py）
python bench/check_tasks.py           # manifest / tasks / 答案桶 / 哈希一致
python tools/check_package.py         # 打包与题面模板渲染检查
./run.sh leakcheck                    # 泄漏自检
python tools/encoding_check.py        # GBK / UTF-16 编码鲁棒性
python tools/audit_plugin_exec.py     # 插件压测套独立求解审计
pytest -q tests/                      # 核心单元测试
python bench/selftest.py tasks        # 题目与判分器回归（离线可设 SKIP_JS=1）
python bench/mock/rehearse.py --tasks 10 --three-arm       # 小样本快速回归：断言样本不足、不下结论
python bench/mock/rehearse.py --tasks 44 --three-arm       # 默认跨门槛端到端：正式「是」/空答卷「未能证明」+ scorecard --adjust
(cd mem-bench && python -X utf8 -B cli.py check-modules)   # 记忆基准十模块全量回归（Python 3.11+）；CI 在 Ubuntu/Windows 两端运行并严格合并
```

新增题目请同时更新 `manifest/manifest.csv`、`manifest/manifest.jsonl` 与 `manifest/workspace_files.json`。

`python tools/pack_package.py --sha256` 从当前 Git 提交打包。也可用 `--ref <标签或提交>`，包内 `SOURCE_COMMIT` 记录所用提交。无 Git 源码目录可用 `--release-manifest <JSON>` 提供相对路径及其 SHA-256 映射，清单须包含 `VERSION`。
