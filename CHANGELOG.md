# 变更记录

## 1.6.0 — 2027-01-02 · 支持 DSH RC2 原生 PTC 与 Flash 双臂评测，新增 108 题可信题单

### 判分与题库

默认主测改为 `v2-core` 98 题。判分隔离不足的 5 道编程题仅供诊断，旧账本缺少标记时也按题号排除。`quick` 用 grade-school 替换 dot-dsl，`permissive` 调整为 85 题。随包仍有 228 题，`know-mmlupro-1706` 仍为候补题，`_answers.bin` 未变。

### 运行与隔离

Windows x64 上可在 DSH 0.4.0-rc.2 下比较原生 PTC 和 Flash Lean v3.5。双臂模板使用 alpha1，分别只启用 `pwsh` 和 `fl_bash`。alpha2 三臂模板保留双 Shell。启动探针会核对模型实际看到的工具声明，`setup` 也会核对身份提示、调用预算和工具开关。

### 统计报告与发布

开跑前选定 `full-trusted` 的 108 题、91 个题簇，两臂各跑三遍共 648 份答卷。报告分别列出正确率、用时和费用的有效配对数。每阶段上游请求失败率须低于 2%。并发设置冲突、响应证据缺失或服务端模型不一致时，报告会说明为何不能作正式推断。

### 集成

OpenCode Go 按答卷分配会话标识。冻结基线保留同阶段各臂的请求统计和诊断题排除原因。分机评分报告用 `quality_issues` 标明未验证、重抽或记录缺失的答卷。

### 行为变化与兼容性

`v1-core` 103 题和 `full` 113 题保留供历史复核。旧快照可查看观测值。判分器标识 `grading_id` 已更新。若成绩缺少 `task_sha`，普通补评可依据核实过的原始作答和归档恢复。重评失败会保留原成绩，`status` 将已失效的成绩列为待评。

## 1.5.0 — 2026-12-31 · 新增四道可单独选跑的应用挑战，默认测试量不变

### 判分与题库

完整包新增 `agent-v7` 四题，分别考查缓存故障定位、跨期补记、多方授权和跨站对账。缓存题还会检查容量上限、返回值类型和诊断样本的重复回放。随包题共 228 道。`_answers.bin` 只增补这四题的判分材料。

### 运行与隔离

精简测试包仍默认跑 `agent-mini` 四题。`agent-focus` 复用已完成的四题并补齐到八题。`agent-v7` 可直接选跑，每遍 4 份答卷，通常启动 6 次 DSH。两轮题沿用先封存首稿、再交修订的流程。

### 统计报告与发布

新增三轮 1214 预试摘要。测试中求解耗时增加，尚未观察到整题失败。预试按版本单列，避免重复样本混入正式成绩。

### 集成

两种分机包均支持新题。分机和完整包按同一份清单收取工程源码。少交任一指定文件，整题记为未交并计入分母。其他辅助文件不参与判分。完整包另附关账和授权两题的材料生成器。

### 行为变化与兼容性

原有题目和题单保持不变，`know-mmlupro-1706` 仍是候补题。完整包的判分器标识 `grading_id` 已更新。跨版合并成绩前请用同一版离线重评。分机验卷核对公开 `task_sha`，旧交卷包仍用原版评分包复评。打包工具可从 1.4.0 和 1.4.1 的完整包重建对应的两个分机包。

## 1.4.1 — 2026-12-27 · v1.4.0 全面审计与两轮独立复核修复

本版汇集针对 v1.4.0 的 20 项外部审计核实修复，以及两轮独立 DSH（Cherry）只读对抗复核的收口修订；完整逐项记录与回归证据见 [docs/audit-v1.4.0.md](docs/audit-v1.4.0.md)。随包 224 道题、全部预置套件及 Memory Bench（`mem-bench` / `mem-lab`）保持不变。

### 判分与题库

- **外部判分契约与便携指纹（M3-01 / M3-02）**：强制外部判分器通过 `{result_file}` 写入唯一成绩 JSON，拒绝重复键或无效输出，避免标准输出混入候选文本覆盖成绩；`grading_id` 改为规范化便携命令并自动追踪脚本目录、私有真值目录（按去重目录内容集合绑定）、参数文件与 `DSHB_EXTERNAL_ENV_ALLOW` 显式放行环境变量，跳过标准解释器本身以避免换机或换 venv 漂移，同时禁止将 `{work_dir}` / `{deliverables}` 作为脚本执行，未声明可追踪动态依赖版本时不复用旧分。
- **题库自检与 C-Eval 溯源固定（M3-04 / M6-01）**：`selftest.py` 在缺少正向参考解时以 `MISSING_ORACLE` 非零退出；`fetch_data.py` 固定 C-Eval 上游提交并核验 5 份 Parquet 文件及 8 对题面与答案摘要，统一落盘 LF；`check_tasks.py` 强制核验本地 `tasks/_answers.bin`（忽略 `DSHB_ANSWERS` 并提示），同时核对明文与答案桶内的 `answer_json_sha256` 并拒绝缺失摘要。
- **题库口径不变**：保留全部 224 道随包题与既有题单（含 `agent-mini` / `agent-focus` 及 `know-mmlupro-1706` 的候补身份）。

### 运行与隔离

- **恢复全部 7 道 JS 题采集并加固工作区链接检查（M2-01）**：`stage_workspace` 与 `leakcheck` 仅放行运行器新建、指向当前已校验依赖副本且指纹未变的根级 `node_modules` 链接；在 env 与 Docker 模式下均提前拦截 JS 题预置的 `workspace/node_modules`，`leakcheck.scan_dir` 对断链 `samefile` 异常按 fail-closed 拦截。
- **后代进程清理、每答卷独立代理路径与启动故障区分（M1-01 / M1-02 / M1-03）**：Windows 通过 Job Object、POSIX 通过独立进程组在作答退出后清理残留子进程；记账代理为每份答卷分配独立路径并保留已接收请求的原标签，防止换题串账；确认启动器尚未执行时记为 `crash`（不再误记为 `archive_error`）；内部入口 `_run_slots_locked` / `_execute_slots` 统一补齐 `_pending` 零待答阻断，避免多余探测或代理启动。
- **Docker 挂载收敛、用量恢复与预设绑定（M2-02 / M2-03 / M2-04）**：`docker_home_mount` 仅接受 `profile-ro`（默认）与 `rw`（仅当前 profile 可写、需显式 `--unverified`、不发通行证并计入实验标识）；销毁代理容器前通过鉴权接口停流并提取缓冲明细，无法核实用量时阶段报错；`presets_dump` 与 `factory_headless_rows` 改用 `isolation.clean_env` 并强制隔离 `DSH_HOME`，通行证同步绑定实测内置预设定义（对齐内置优先顺序）与出厂 headless 配置。
- **外部套件放行隔离与 zstd 防放大（M2-05 / M2-06）**：拒绝外部套件自带的 `leak_allow.json`；`events.py` 内置与第三方 zstd 路径统一改为纯 Python RFC 8878 帧边界扫描 + 64 KiB 分块受限读取，截断帧零解压直接上报 `truncated_zstd`，40 MiB 截断炸弹峰值内存低于 512 KiB。

### 统计报告与发布

- **评分卡、校准与多重比较质量门禁统一（M4-01 / M4-02 / M4-03）**：`scorecard.py` 同步主报告的计划、模型、验证状态、平台一致性与同戳评分冲突检查（含单臂基准质量检查与三臂逐臂完整配对对齐），脏数据或覆盖缩减时准确提示并抑制无效推断；`calibrate.py` 输出升至 `schema_version=2` 并附带 `quality` 核验字段与 `pilot_digest`，`sample_size.py` 与难度加权统一校验并拒绝旧版或篡改校准文件；Holm/Bonferroni 检验族大小纳入计划、实际与排除的候选臂总数，缺测按 p=1 参与校正。
- **Markdown 与 HTML 报表展示完全一致（M5-01 / M5-02 / M5-03）**：总览全部数值列、分维度费用、配对区间与功效、诊断表、工具统计、分歧浏览器与评分卡轴分均由服务端统一提供 `*_display` 文本，消除两端在 `+∞` / `-∞`、极小 p 值及银行家舍入上的差异。
- **分包整树校验与测试包 CLI 修复（M3-03）**：`test` 与 `grader` 精简分包（`agent-mini` / `agent-focus`）在导入包内模块前先核验整个解压目录树，拒绝未知文件、目录、符号链接与硬链接；禁止把导出答卷或成绩文件写入分包目录内部；修复测试包 CLI 读取校验题单时缺失模块导入的问题。

### 集成

- 测试机（`test` 包）与评分机（`grader` 包）继续支持 `agent-mini`（4 题）与 `agent-focus`（8 题）的断点续跑与离线 Docker 评分：测试包不含 `_answers.bin` 或判分器，仅记录公开 `task_sha`；评分包完成整树与交卷验签后，在断网容器中依据隐藏材料补充完整 `task_sha` 与 `grading_id`。
- 完整包与精简包均通过 Windows / Linux 双平台全量回归、224 题自检、真实 DSH `0.2.2-rc.5` + Docker 离线联调与两次独立构建逐字节一致性校验。

### 行为变化与兼容性

- **升级必做**：升级后须重新执行 `setup`（通行证现绑定内置预设定义、出厂 headless 配置与 `docker_home_mount`），实际作答前先用 `--plan` 复核复用范围。
- **历史内置答卷重评**：`grading_id` 已更新，请备份后对已有内置答卷执行 `python bench/bench.py grade --runs runs --regrade`（沿用预跑时同步重评 `runs_pre`），无需重跑模型；完整升级步骤见 [从 1.4.0 升级到 1.4.1](README.md#从-140-升级到-141)。
- **外部判分器与校准文件**：外部判分器需迁移至 `{result_file}` 契约（见 [docs/technical.md](docs/technical.md#external-grader)）；旧版 `final_ids.json` 需用 `calibrate.py` 重新生成（schema v2）或改用 `sample_size.py --pre`。
- **分包配对与兼容性**：`test` 与 `grader` 精简包须来自同一提交，并在生成本地配置前完成首次验包；历史题号、224 道随包题（`know-mmlupro-1706` 保持 `reserve`）、`task_sha` 绑定、`_answers.bin` 不公开分发边界以及 Memory Bench 均无变动。

## 1.4.0 — 2026-12-26 · 精简诊断题单与独立离线评分

### 判分与题库

- 新增 54 道自建题，完整包共 224 道。新题单 `agent-mini` 和 `agent-focus` 从 v5、v6 中按四个维度各选 1 或 2 题。原有题单保持不变，包括 `know-mmlupro-1706` 的候补身份。

### 运行与隔离

- 精简测试包只采集作答，不含 `_answers.bin`、参考解或判分器。两轮任务共享时限，并在第二轮前封存初稿。交卷只传约定的交付物和必要的运行信息。
- 修复非代码题的 Docker 评分调用。容器现在通过标准输入接收内存中的评分数据，避免表格与 JSON 题误报缺少评分文件。
- 修复 Standard 预设检查误报。`setup` 用同一版本 DSH 在空目录生成出厂配置，逐项核对预设未列出的服务，仍会拦截额外启用的插件和参数改动。
- DSH 明确报告 DeepSeek 消息流在内容块结束前中断时，按供应商故障处理，沿用重试上限。工具参数错误仍计入作答。

### 统计报告与发布

- 分开提供 test 和 grader 两个精简包，另保留完整包。离线报告列出逐题得分、各维度通过数及未验证和重抽标记。精简题单只用于诊断。
- 三份 ZIP 共用来源提交与校验清单。评分前核验版本、题目、遍次和文件摘要。默认在无网络的 Docker 容器中执行答卷代码。

### 集成

- 测试端复用 `pre`、并发控制、断点续跑和记账代理。评分端复用现有判分器，不需要模型密钥。测试端记录公开的 `task_sha`，评分时校验后补充含隐藏材料的指纹与 `grading_id`。

### 行为变化与兼容性

- 题库更新后请重新运行 `setup`。完整包保持旧版评分方式。两个精简包要求同一提交，默认单臂单遍，4 题试跑可续跑到 8 题。

## 1.3.2 — 2026-12-23 · 四臂实跑暴露的宿主内存与协议漂移防线

### 判分与题库

- **全面审计修复总览（2026-12-17，基线 9f81509；详见 docs/audit-remediation-v1.3.1.md）**：修复 64 项审计发现（G/RT/S/MBC/MH/ML/C/MT/MBL；K-01 为已披露设计边界）。判分：Python 单元测试 15/19 与 JS 6/7 改为可信测试进程 + 候选隔离子进程 RPC/worker_threads，共 21 道高信任；grep、paasio、promises、dot-dsl、pov 共 5 道标 `high_trust=false` 并由 `outcomes.usable`/`analyze` 排除正式计分与告警；补 CPU 进程树统计、交付物拒链接、Docker 脱敏 `/task`+stdin 真值、资源配额、zip-slip/no-follow、task_sha 覆盖真值、外部判分器最小环境等。运行时：宿主 events 权威、归档安全遍历、通行证绑定题集/插件内容、Docker 凭据走 secret 文件/`-e NAME`、预设保真双向与 `until` 校验、usage 记账失败显式告警恢复、zstd 截断/坏行上报、包内路径直接拒绝。统计：HTML 单次占位替换、演练默认 44 题/小样本硬断言、缺 dimension 容错、scorecard 权重口径。mem-bench：离线裁判反裸子串伪覆盖、B 分母统一含超预算 token、A02 规范化/全字段扫描、校准包 LF、audit-dataset `qualification_status` 与 `--structure-only`、bootstrap ceil；decoy 花费计入 D、upstream 精确端点白名单/URL 重组、金丝雀不可写+预启动取证、POSIX 后代清理、流式输出限额、严格回环判定；mem-lab 全端点 Bearer/Host/Origin/限额、盲标原始导出强制校验、check_blind 防误伤、归属规范化、mnemon 真清理、audit_run 新退出语义与 RESULTS 不可复算声明；SSB 判分区域/元数据/PII/needle/占位文件全部重生成；CI/release 纳入 mem-bench 双平台矩阵、N20 变异、实打包、CHANGELOG/题量/`until` 门禁与 Docker/依赖固定；mem-bench Lab 捕获 SystemExit、诊断输出目录不得覆盖或写入受保护目录。新增 6 个根回归文件与 4 个 mem-bench 回归文件；实测 mem-bench 560 tests（547 pass/13 skip/0 fail）、mem-lab Python 37 OK/Node 8 pass、code selftest 59 题、打包双次一致。Linux/Docker/真实模型/真实 GitHub Actions 未在本机端到端验证，见审计修复报告第 5 节。

- **SSB 判分区域扩大与 20/20 逐格复核（审计 C-F01、C-F06，`tasks/office-ssb-*`、`manifest/`、`tests/test_audit_remediation_corpus.py`）**：`office-ssb-47766` 判分区由 `K40` 扩大为 `'Total (2)'!K40:O42,'Total (2)'!K45:O47,'Total (2)'!K50:O52`（45 个数值格，不含 J 列标签与年份表头）；`office-ssb-50971` 由 `G3:G13` 扩大为 `'Sheet1'!G3:K14`（60 格，其中 18 个非空，补上 H11 等 7 个旧漏判值）；`office-ssb-50916` 由 `C12:H14` 扩大为 `'21-22 Schedule'!C12:H301`（290 行×6 列；188 个上课日×6=1128 个课程格），并补全 golden 原先缺失的 115 个上课日 D:H 共 575 个静态值。三题同步显式写 `answer_sheet`、`answer_position`、题面末尾“判分只看…”与 `manifest.jsonl`。对全部 20 道 SSB 逐格比对 golden 变化格与 `answer_position` 判分集合：其余 17 道未发现“题面要求但判分不看”的差异；5 道存在未判分差异且均非题面要求（33722、37462、382-29、57113、59902，已在回归测试白名单登记）。正反例实测：golden 作答案 20/20 pass、原样 input 20/20 fail；只填旧小区域（47766 旧 K40 / 50971 旧 G3:G13 / 50916 旧 C12:H14）fail，填满新区域 pass。同批统一 20 题的 `answer_sheet` 与带引号表名（修 41-47/53383/55085）、50486 大小写、53383 `Matched` 大小写、438-18 输出表名 `OUPUT` 说明、414-20/通用留空说明、374-31 删除整行规则与宏/脚本题“只交 output.xlsx”说明。

### 运行与隔离

- **2026-12-23 运行可靠性加固（依据 2026-12-22 四臂正式实跑）**：新增可选 `host_memory_guard`，在每次派发前及拿到并发许可后检查 Windows/Linux 宿主可用提交内存与物理内存，低于阈值或读数失败则暂停新尝试、回升恢复，状态写 `_gate.jsonl`；`config.example.json` 开启（commit 4096 MiB / physical 1024 MiB），默认仍关闭。同一 experiment id 续跑时若 `max_parallel` / `slots_per_arm` / `slot_shards` 与既有账本不一致，在创建 Gate、代理和发请求前拒绝，要求恢复原条件，或备份归档旧 `runs/` 后用空目录重新 setup 登记新实验。新增 8 项回归。内存准入不预留内存、不杀在途，也不自动修复 `archive_error`；详见[运行加固说明](docs/valley-run-hardening-2026-12-23.md)。

- **[实测前终审](docs/audit-multi-arm.md)**：四个作答入口支持 `--plan` 与 `--max-new`；先核对已有答卷、完整账本和限额，再探测上游。新增回环启动验证、设置批次、结构化工具核验和归档异常保护，修复时钟回拨与补评触发重复作答的问题。正式作答前须在配置中指定 `final_stage` 并重新 `setup`；`--only` 不重定义题单。报告和冻结基线核验原计划、服务端模型、验证状态及重抽记录；旧账本缺少这些证据时仅供描述。见[首次实测流程](docs/calibration-workflow.md)。

### 统计报告与发布

- **2026-12-22 桌面审计报告核对与修复（远端基线 975b9d2）**：按独立审计逐项核对 DS-01～DS-12。归一化指针别名快照冲突改为按重评时间取最新、同戳证据冲突拒绝并保留导出 `graded_at`；评分卡传递成绩冲突门槛、费用配对重抽区间与零分母/无界/0-0 状态；SSB 倒置/空范围和重叠坐标 fail-closed；JSON 用 Decimal 精确比较、CSV 按显式列类型与小数位判分；缺档重评失败返回非零；同戳用量归属/耗时证据冲突稳定处理并剔除对应指标；API 时间裁到尝试窗口；重价说明区分覆盖集合；修正功效标签。新增回归与[核对修复记录](docs/audit-reconcile-2026-12-22.md)，公开归档另增 Git 字节校验清单及口径说明。

- **审计修复：发布门禁、打包与文档口径（2026-12-17）**：CI 新增 mem-bench 十模块全量回归（Ubuntu + Windows 矩阵），并把双平台报告按测试 ID 严格合并（`--require-all`，fail/error/skip 必须为 0）；`release.yml` 在 tag 源码上重跑同一矩阵与严格合并并让发布 job 依赖，`ci_verdict` 同步要求这两个 job；根 pytest 新增评分权重 N20 变异回归（`mutation_v26.py fast N20`，必须 KILLED）。CI/release 实际执行 `tools/pack_package.py` 两次比对确定性、`SHA256SUMS.txt` 校验与 `check_package.py --zip`（新增禁止明文 hidden/runs/密钥/环境文件的产物检查），并补齐打包工具 pytest 回归。`tools/check_package.py` 对缺失/空/无版本标题的 CHANGELOG 不再假绿；题量校验覆盖 `docs/design.md` 的自建 64 = 54 v1 + 10 插件压测（主测 31），并校验 `bench/fidelity_allow.yml` 每条 `reason`+`until` 必填与格式（运行时到期 fail-closed）；`release_notes.truncate` 正确补齐任意长度代码围栏。Docker/依赖固定到已验收版本（DSH 0.2.2-rc.5、pytest 8.4.2、openpyxl 3.1.5、nodekit 直接依赖精确版本，requirements 加区间上界），残留漂移与升级办法见 [docker/README.md](docker/README.md)。文档修正 RT-05/RT-09/RT-10、S-F5 综合分口径、`bench/mock/rehearse.py` 默认 `--tasks 44` 与小样本 10 的区别、CONTRIBUTING 对 CI 实际范围的准确说明、mem-lab 结果“作者自报/未独立复核”限制，以及 CHANGELOG 旧「其余 19 道 SSB 已逐格扫描」不实表述；新增 `tests/test_audit_remediation_meta.py` 与 N20 回归。

- **[原多臂基准审计](docs/audit-multi-arm.md)**：统一即时、延迟、重评和旧账本的失败口径；修复批次选择、断点续跑和有效样本覆盖；校准功效限定入选题。主报告逐臂配对并按候选臂数校正，期中只作诊断；修复缺题方向、缺账分母和快照质量标记。评分卡用全臂共同题和整簇双侧符号翻转。新增离线三臂负对照及专项回归。`grade.py` 变更会改变 `grading_id`，请按文档重评旧成绩并重新冻结基线。

- **Release 正文改为从 CHANGELOG 截取（`.github/workflows/release.yml`、新增 `tools/release_notes.py`）**：发版时截取 CHANGELOG.md 的「## X.Y.Z」段，前面加下载与校验命令（`dsh-bench-vX.Y.Z.zip`、`sha256sum -c SHA256SUMS.txt`）和 README 里「从 … 升级到 X.Y.Z」小节，用 `gh release create --notes-file` 发布，不再用 `--generate-notes`。找不到该版本段、段为空或顶部还是 Unreleased 时工作流失败；正文超过 GitHub 125000 字符上限时截断并附 CHANGELOG 链接。已存在的 Release 只补传附件、不改正文。新增 `tests/test_release_notes.py`。

### 集成

- **2026-12-21 记忆插件跨会话评测最终定稿报告、主榜图与 P0/P1 关键测试数据归档（`mem-lab`）**：归档经多轮独立复核通过的 28 页综合技术报告（[Word 正式版](mem-lab/reports/2026-12-21/final-report/20款AI_Agent记忆插件跨会话基准评测技术报告_综合核验优化版.docx)、[PDF 校样](mem-lab/reports/2026-12-21/final-report/20款AI_Agent记忆插件跨会话基准评测技术报告_综合核验优化版.pdf)、[图文 Markdown](mem-lab/reports/2026-12-21/final-report/REPORT.zh-CN.md) 与 8 张 324 DPI 高分图表及 `verified.json` 离线复算数据）；补齐支撑主榜与分题型/预算/遍历/定速分析的 [P0 跨会话 20 款全景基线关键数据](mem-lab/reports/2026-12-21/README.md#二p0-跨会话-20-款全景基线关键测试数据p0-baseline)（`xs_rankings.csv`、`types.csv`、`xa_comparison.csv`、`budgets.csv`、`timing.csv`、`batches.csv`、`counts.json`、`jobs.csv`、`final-checksums.json`）；在根目录 [README.md](README.md)、[mem-lab/RESULTS.zh-CN.md](mem-lab/RESULTS.zh-CN.md) 与 [2026-12-21 归档总览](mem-lab/reports/2026-12-21/README.md) 直接挂出主榜双条形图 `leaderboard.png` 并严守 P0/P1 不跨轮拼接口径。

- **2026-12-21 记忆插件 P1 定向复测修复与 102 组双封存归档（`mem-lab`）**：围绕独立复核与实机执行暴露的问题落地六项协议与桥接修复——新增 `xc06` 无撤回对照与全 5 次后测跨题残留扫描并单列 `deletion_receipt`；`recheck/protocol.py` 增加跨档公共前缀交集裁切消除短档末尾元数据碎片；`recheck/retest.py` 与 `panel.py`/`pipeline.py` 按 `(request, review_context, response_seal)` 联合哈希绑定盲评单元（100% 1-to-1 绑定）；`recheck/native_receipts.py` 与 `diagnostics.py` 显式区分 `written/ack_only/event_only/skipped` 写回执并核验原生引擎逐次 API 回执与 Suzu 维护计数；`recheck/controls.py` 去除 MemU 补字与 ROFM 模拟计量、修复 Suzu `未找到` 子串过滤与重试复用单次 `prepareCall` 缺陷，新增 Meow/Dot 事件路径与 60 轮长历史对照（28 组）及灵枢合成同库隔离探针 `sh07`；`campaign.py`/`pipeline.py` 支持 `--base` 双封存零改动继承补跑；CI 纳入 `recheck.test_campaign`。同步归档 [2026-12-21 P1 102 组脱敏报告与汇总数据](mem-lab/reports/2026-12-21/README.md)，更新 [阶段性结论](mem-lab/RESULTS.zh-CN.md) 与 [审计修复记录](docs/audit-2026-12-21-p1.md)。

- **2026-12-20 评测可靠性审计**。修复办公题末位误判、损坏答卷与判分环境故障混淆、断点续跑重复请求、重试状态残留、记账失败重复计数及配对区间问题。记忆评测保留失败路径上的跨主体证据，校验逐题判词与报告归因。实验室回放核对证据归属、检索结果与写入回执，灵枢桥沿用统一的访问校验。比较新旧结果前请对所有实验臂统一重评。见[审计记录与复验范围](docs/audit-2026-12-20.md)。

- **记忆插件深度复测、流程修复与重测预检（`mem-lab`）**：修复灵枢回放隔离、写入回执与主库读取，新增 R2 修订题库与配对回放器（`revised_bank/`、`lingshu/`、`paired_recheck.py`）；在 `recheck/` 中修复密钥边界正则、ReMe 分片归属核验、跨会话路由与近期窗口边界、批处理引擎查询前提交校验、记录时钟指令及 256/1024 双档预算对照，并建立 1,036 组重测预检与离线验收工具；同步归档 [2026-12-19 阶段性脱敏报告与汇总数据](mem-lab/reports/2026-12-19/README.md) 并更新 [阶段性结论](mem-lab/RESULTS.zh-CN.md)。

- **PR #7 跨平台 CI 复验修复（2026-12-17）**：`bench/usage_proxy.py` 记账失败时先用 `_fatal_pending` 阻断新上游请求，错误标记关闭落盘后再发布 `fatal=True`，消除 Linux 上读到 `fatal=True` 但标记仍空的竞态；`tests/test_audit_remediation_meta.py` 与 `mem-bench/harness/lab_cli.py` 改用 `open(..., newline=...)` 兼容 Python 3.9；mem-bench CI/release 的 Ubuntu 24.04 job 在运行前按需执行 `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`，使 R-01/R-02 namespace jail 用例在 GitHub runner 真实执行，并在失败时上传 `modules.json` 与模块 `.log`；Linux 网络命名空间测试在缺少非特权 userns 时显式 skip（真实 jail 安装失败仍抛错）。GitHub Actions run `49961098411`（head `759e38b`）全部 10 项检查通过：mem-bench Ubuntu 559 pass/1 skip、Windows 548 pass/12 skip、双平台严格合并通过；根 pytest 3.12 695 pass/9 skip、3.9 693 pass/11 skip。详见 `docs/audit-remediation-v1.3.1.md` 第 4.2 节。

- 新增 [mem-lab 实验工具](mem-lab/README.md)，提供独立插件桥接、烟测完整性与边界复核、双人盲标、分歧裁决和两轮裁判校准。附 20 个系统的非正式汇总。评测数据、人工标签与签名材料由评测方独立保管。

- **独立记忆插件基准 [mem-bench v0.2.8](mem-bench/README.md)**：新增配对检索、生命周期、稳定性复测和五维评测，附十模块回归清单、公开样例与跨平台验收记录。根目录 pytest 在 Python 3.11+ 上检查独立入口；原有 DSH 题单、计分与命令不变。

### 行为变化与兼容性

- 本版相对已发布的 1.3.1 汇集 2026-12-17 至 23 日的未发布审计与实跑加固修订；判分器、题库和统计口径有变更，旧成绩先按 [未发布改动的迁移](README.md#从-130-升级到-131) 的说明用同一份新代码重评，不要与新成绩直接混比。历史账本不迁移、不改写；升级前备份运行目录。
- 新增的宿主内存准入默认关闭，示例配置开启；开启后低内存只暂停新派发，不会杀在途或自动重抽。同一实验续跑现在会拒绝并发、槽数或分片漂移，确需改变请登记新实验。
- 已发布版本、源码包结构和下载名改为 1.3.2；升级步骤见 [从 1.3.1 升级到 1.3.2](README.md#从-131-升级到-132)。
- 仍需遵守 1.3.1 已生效的判分基线：know-mmlupro-1706 为候补（reserve），不再与旧主测配对；`task_sha` 绑定题面、判分器与输入文件，同题号改题或换题库不沿用旧作答；`grading_id` 含判分器摘要，旧分须用同一评分标准重评。`_answers.bin` 是内部答案包，不属于可公开分发的归档材料。

## 1.3.1 — 2026-12-09 · v1.3.0 全面审计修复：判分与题库 G-01~G-24、运行与隔离 R-01~R-23、统计报告与发布 S-01~S-23，以及此前两轮深度审计的 21 项 P1/P2

本版合并了审计 P0 修复、三路后续修复（判分与题库、运行与隔离、统计报告与发布）及其集成，以及更早为 1.3.1 做的两轮深度审计修复（21 项 P1/P2，见本段末「v1.3.0 两轮深度审计修复」）。**从 1.3.0 升级前先读「行为变化与兼容性」**：套件成员、grading_id、默认值和若干落盘字段都有变化，旧成绩需 `grade --regrade` 后再与新成绩比较。

### 判分与题库

#### 判分执行与隔离

- **JS 题判分只用题目原始配置（G-01，`bench/grade.py`）**：答卷先拷进判分专用临时目录，任意层级的 `package.json`、`jest.config.*`、`babel.config.*`、`.babelrc*`、`.npmrc`、`jest.setup*`、`__mocks__`、`node_modules` 都不拷，题目自带的 `package.json` / `babel.config.js` / `.npmrc` 用原件补回；`node_modules` 一律挂判分器自己的 jest 工具包；jest 用 `--config` 显式传题目原始配置，加 `--no-watchman --runTestsByPath`，报告写在答卷目录之外。此前在 `package.json` 加 `jest.setupFilesAfterEnv`、或改 `babel.config.js` 挂插件删掉 `expect(...)`，原样起始代码就能判满分。
- **Python 编程题与工程题在干净目录里跑隐藏测试（G-02，`bench/grade.py`）**：任意层级的 `conftest.py`、`pytest.ini` / `.pytest.ini` / `tox.ini` / `setup.cfg` / `pyproject.toml`、`pytest.py`、`sitecustomize.py` / `usercustomize.py`、`*.pth`、`*.pyc` 都不拷；测试文件所在目录链上答卷自加的 `__init__.py` 也去掉。pytest 用判分器生成的空 ini（`-c`，只设 `pythonpath`）、`--rootdir`、`--noconftest`、`-p no:cacheprovider`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` 运行，启动前从 `sys.path` 去掉当前目录，结果改读写在答卷目录外的 `--junitxml`，要求有用例、无失败/错误/跳过。判分不再改动答卷目录本身。
- **被测代码判分时读不到本题隐藏测试（G-04，`bench/grade.py`、`bench/grade_runs.py`）**：编程题（LCB / Polyglot / 工程题）先在答案视图里把本题隐藏文件读进判分进程内存、算好 grading_id，视图随即删除，然后才起被测进程；期望输出与比对都只在判分进程里。被测进程只在一个只含答卷副本的临时目录里运行，LCB 每次只喂一组输入；`DSHB_KEY`、`DSHB_ANSWERS`、私有真值库路径、外部判分命令和各类密钥环境变量不传给被测进程。此前解法 glob 一下 `/tmp/dshb_grade/*/hidden/tests.json` 按输入查表就能 43/43 通过。
- **Docker 判分不再把题目视图挂进运行被测代码的容器（G-04）**：编程题的判分进程留在宿主机，被测代码在只挂判分临时目录（`/work`）的一次性断网容器里运行，由容器里的 `grade.py --exec-server`（可信小执行器）逐个起被测进程、回传输出和用时；容器里没有 `/task`、没有 `_answers.bin`。其它题型（不运行被测代码）照旧整个判分器进容器。宿主机模式另可设 `DSHB_GRADE_UID` 让被测进程换成另一个系统用户（判分进程须为 root）。
- **进程内改断言 / 改测试框架判错（G-23，`bench/grade.py`）**：单元测试型题目的测试文件末尾插入随机命名、随机字面量的哨兵用例（4 条必败、2 条必过；Python 用 `unittest` 断言和裸 `assert` 各一份，JS 插在同一个测试文件里）。被测代码若在导入时把 `TestCase.assert*` 换成空函数、改写 pytest 报告或把 `test()` 换成空函数，哨兵结果对不上，整题判错并在 detail 里标 `tampered` 与 `canary_problems`。哨兵不计入 passed / failed。
- **判分超时可辨认，超时用例按 CPU 时间重跑一次（下游 #1 / G-07）**：没有改成 grader_error（那样死循环答卷会被移出分母反而占便宜）。超时用例的 detail 带 `timeout=true`、`case`、`elapsed_s`、`cpu_s`、`limit_s` 和 `timeout_rerun`；墙钟超时的用例单独重跑一次（墙钟上限放宽到 3 倍），重跑的 CPU 时间不超过时限就算没超时，死循环仍判错。时限可用 `DSHB_GRADE_TIME_SCALE`、`config.json` 的 `grade_time_scale` 或 `grade_runs.py --time-scale` 调；`python bench/grade.py --calibrate` 测本机系数；系数≠1 时写进 grading_id。判分进程自身的异常（如 jest 装不上）仍走 grader_error。
- **LCB 函数题的结果走独立描述符（G-13）**：被测代码的 `print`（哪怕不换行）都进 /dev/null。此前 `print('dbg', end='')` 会让正确解判错。
- **LCB 标准输入题只在期望输出是小数时才按误差比较（G-14）**：期望整数 `40` 时答 `40.0` 判错（与 AtCoder 一致）。被测 Python 进程的标准输入输出统一按 UTF-8。

#### 判分口径

- **选择题抽取（G-15）**：作答标志（答案 / answer / final / 最终答案 / 选项…）之后取第一个选项字母；全文兜底时英语单词 I / A 与小写字母只在带括号时才算。“I choose B”“答案是 B，不是 G”不再判成歧义；“B 和 C 都不对”“I think B or G”仍判歧义。
- **整数抽取（G-16）**：只认独立的数（文件名、路径里的 `_33` 之类不算），整值小数 `1789.0` 算 1789；没有作答标志时依次看全文唯一、最后一行唯一。
- **表格题单元格比较（G-11）**：数值改用 `isclose(rel 1e-6, abs 0.005)`，不再先四舍五入到两位；`'12%'` 与 0.12、日期与 Excel 序列号互认。
- **表格题不再用 LibreOffice 重算（G-12）**：同一份答卷不再因机器装没装 soffice 判出不同结果；只写公式没缓存值的格按空值判，detail 标 `uncomputed_formula`。
- **表格题 frac 只在“应该改动的格”上算（G-22）**：原样交回输入不再得 0.99（office-ssb-37462 现在约 0），pass 判定不变。
- **会议纪要“简述”宽松匹配（G-05）**：责任人 + 截止日期严格匹配，事项简述与原文相似度 ≥ 0.6 即可；detail 列出没对上的条目和多交的条目。英文改写仍判错。
- **长链路“第 k 步新建的那个文件的文件名”接受原名与当前名（G-06）**：按题面重放新建 / 重命名 / 删除，原名和回忆时的当前名都算对（detail 标 `recall_current_name_lines`）。改判分不改题面，题目指纹不变。受影响 5 题：12-1、32-100、40-102、44-103（main）与 38-105（reserve，两处）。
- **INI 配置题支持行内注释（G-19）**：`debug = false ; prod` 按注释处理，关闭 `%` 插值。

#### 外部判分契约

- **Office-Bench v5 默认阈值改为 100（G-08，`bench/grade.py`、`bench/external_suite.py`）**：清单没写 `pass_q_min` 时满分才算通过；此前默认 0，`{"Q":0,"valid":true}` 也判通过。detail 记录实际阈值。
- **外部判分输出解析（G-17）**：新增 `{result_file}` 占位符，命令模板里有它时只读这个文件里的成绩；否则从 stdout 取最后一个带已知契约键的 JSON 对象。`passed` 契约只给 `score` 时必须同时给 `score_max`。
- **拒绝自相矛盾的成绩（G-18）**：`pass=true` 而 `frac=0`、`exact=false` 而 100 分、`exact=true` 而不到 100 分一律判无效（grader_error）。`pass=false` 而 `frac=1` 是正常情况，不拦。
- **结构兜底不进正确率（G-09，`bench/grade_runs.py`）**：`office_structural` 的结果记为 `graded=false`、`grade_status=structural_only`，结构是否通过记在 `structural_pass`；接上真值判分器后再跑 `grade` 会自动重评。

#### 泄漏自检

- **leakcheck 拆成两级（下游 #13、#3 的正则部分、G-20，`bench/leakcheck.py`）**：硬拦截词（答案 / 判分产物 / 题号 / 隐藏测试 / 私有真值库，路径分隔符算进去）任何位置命中都拦，补上了此前漏检的 `/tmp/dshb_grade/.../hidden/tests.json`、`AppData\Local\Temp\dshb_grade`、`tests.json`、`grade.py`、`score_one.py`、`private_root`、`expected_output`、`solution_ref.py`、`the correct option is`。软词（bench、ops、arms、presets、needle、lcb、manifest、task_id…）在题面和工作目录内容里仍需逐条放行，在运行环境里只提示不拦；路径里只认完整组件。`leakcheck.RX` 只含硬拦截，包目录 `dsh-bench-v1.3.x`、包内 `.venv` 不再被 doctor / `clean_env` 当成泄漏。

#### 题库、套件与参考解

- **office-ssb-414-20 判分区改为 `'Sheet1'!A1:A18`（G-03）**：金标准里 "Invoice No." 在 A1、A4:A18 全空，此前少删一行、或清空后在 A1 随便写字都能通过。`build_public.py` 增加 `SSB_POSITION_FIX`，重建题库时保留修正。（**更正 2026-12-17**：当时只核对了 golden 变化格与 `answer_position` 的差集，并未逐格扫描其余 19 道；后续审计 C-F01 实测 47766/50971/50916 三道 SSB 题的判分区域仍小于题面要求，修复与逐格比对口径见 Unreleased 的审计修复条目。）
- **office-ssb-105-24 判分区补上 K 列，改为 `'Open'!C2:C23,'Open'!K2:K23`**：题面要求 C、K 两列都替换，上游判分区只有 C 列。现在只换 C 或只换 K 都判错。
- **know-mmlupro-1706 移出主测到候补（G-10）**：上游标准答案 C（ex post facto）在现行美国法下已过时（Collins v. Youngblood、Ramos v. Louisiana）。不改上游答案，`role` 改为 `reserve`，`task.json` 新增 `role_note`；`tools/build_public.py` 的 `ROLE_OVERRIDE` 保证重建题库时保留。
- **全部 59 道编程题补参考解（下游 #10）**：答案包 `hidden/reference/` 放参考解（LCB 33、Polyglot Python 13、Polyglot JS 7、工程题 6；Exercism 题取自 Aider polyglot-benchmark 的官方 example，工程题取自 `audit_plugin_exec` 的独立修复，LCB 为独立实现并逐题过全部隐藏用例，含集成时补上的 code-lcb-abc398_g、code-lcb-arc191_d）。`selftest.py` 要求参考解必过，并新增“作弊答卷必须判错”：子目录 conftest 改报告、导入时改断言、package.json jest 钩子、导入时改 `test()`、LCB 解法读隐藏测试。
- **自审脚本覆盖全部办公族（G-24）**：`audit_office_exec.py` 补 budget / config / minutes 三族的独立解，有题却没有解题函数的族直接判失败；`tools/build_suites.py --help` 不再重写套件文件，新增 `--check`。

### 运行与隔离

#### 记账与计时

- **上游流式中途断开也记账（R-01）**：记账代理在上游已发出 `message_start` 后断开、超时，或 content-length 没收满就关连接时，照样写一行用量日志，带 `incomplete: true`、`upstream_error` 和截至断开时已解析到的 usage。阶段对账的上游错误率也把 `incomplete` 行算进去。
- **`/__tag` 需要令牌（R-08）**：每个记账代理启动时生成随机令牌，只保存在 runner 进程里；被测进程不带令牌改标签得到 403，标签不变，收尾时提示拒绝次数。`/__health` 不再返回当前标签。docker 代理通过 `--tag-token-env` 从环境变量读令牌。
- **补写推导出的缓存未命中 token（R-21，下游 #9）**：上游只返回 `prompt_tokens` 和缓存命中数时，用量日志另写 `derived.prompt_cache_miss_tokens`（= prompt_tokens − 命中数），标明是推导值，与上游原值分开放。
- **`wall_s` 只算最后一次成功尝试（R-03）**：熔断排队、供应商退避和之前失败的尝试分开记录，字段为 `queue_s`、`backoff_s`、`attempts_wall_s`、`attempt_windows`。

#### 中断、续跑与数据完整性

- **Windows 下 Ctrl+C 不再被记成 `exit1` 答错（R-02）**：中断收尾杀掉的进程先登记；`stop` 置位或进程在登记表里时一律记为 `interrupted`，不判分，续跑补跑。不依赖退出码。
- **中断竞态与关窗口（R-13）**：进程启动后立刻再查一次 `stop`；主线程等线程 join 完后再杀一轮；注册 `SIGBREAK`；Windows 上用 `SetConsoleCtrlHandler` 处理关窗口、注销和关机事件。
- **jsonl 截断不再卡住续跑，也不再吞掉下一条记录（R-06）**：新增 `integrity.iter_jsonl`（二进制读取、逐行解码，坏行跳过）与 `integrity.append_jsonl`（末尾不是换行先补换行，一次 `os.write` 写整行，再 `fsync`）。续跑、对账、smoke、forget、retry、status、calibrate 都改用这两个函数。
- **运行目录锁（R-16）**：`runs/` 下加独占锁 `_run.lock`（POSIX flock，Windows msvcrt）。同一目录同时跑第二个 bench 直接退出（退出码 2）并提示占用者。

#### 阶段对账与重跑

- **timeout / exitN 是有效样本（R-07）**：阶段对账把已判分的终态（ok / timeout / exitN）算作完成，按臂显示失败样本数；各臂失败样本比例相差超过 `failure_rate_warn_pp`（默认 10 个百分点）时提示，不判失败。
- **`retry` 默认只清 `provider_error`（R-07）**：要清 timeout/exitN 必须显式加 `--i-know-this-biases`，否则拒绝执行（退出码 2），文件不动。重跑后的新记录带 `resampled`。

#### 门禁与保真

- **setup 通行证（R-05）**：setup 全绿时写 `runs/_setup/verified_<实验id>.json`（各臂 dump 哈希与保真结果）。smoke/pre/stage1/stage2 开跑前要求当前实验 id 有通行证；setup 之后改覆盖层、插件或 DSH 版本，实验 id 变化，须重新 setup；确实要跳过用 `--unverified`，每条记录带 `unverified: true`。docker 模式做不了保真，不发通行证，开跑需要 `--unverified`。
- **保真比较补漏（R-09）**：config 双向比较（合成配置里多出来的键也会报）；工具面按预设自己声明的 mode 求期望值，PTC 执行器参数纳入比较；认不出的 `!!js` 条件两边是同一表达式才算一致；预设 dump 缓存按 DSH 版本和启动器指纹命名；`find_preset_file` 只在该臂自己的 profile 里查找，同名多份时拒绝判定；setup 调保真检查时透传 `--config` 和 `--dsh-version`。
- **放行表外置并按 DSH 版本分节（R-20，下游 #8）**：新增 `bench/fidelity_allow.yml`，保真检查按实际 `dsh --version` 选节，选不到就 fail-closed（返回 2）。每条放行必须写理由（reason）和复核版本（until）。
- **独立的“允许缺席”表（R-18，下游 #4）**：新增 `absent_allow`，与 `allow` 分开。`tool-office` 写入这张表；`skill-filesystem` 改为逐键放行，只放行 `customSkillDirs`。

#### 隔离

- **作答侧 JS 工具包与判分侧分开（R-04）**：env 模式下 JS 题工作目录里的 `node_modules` 链接到只读副本（`<state_root>/k<代号>/`），不再直接链接判分器使用的 `~/.cache/nodekit`；每次 JS 运行后核对指纹，有改动记为 `nodekit_tampered`（同时算 `leak_suspect`），副本作废、下一题重建。
- **`clean_env` 按前缀剥离 `DSHB_*` / `DSHBENCH_*`（R-12）**：经 docker 转发时同样剥离。
- **docker 隔离粒度（R-14）**：每个槽独立的 internal 网络 `wk-int-<端口>`，代理停止时一并删除；默认只把该臂 profile 只读挂进容器，`DSH_HOME` 本身是 tmpfs，其它臂 profile 与凭据文件不进容器（`docker_home_mount: rw` 可退回旧行为）；当前路由的密钥只写 `-e 名字`，值不出现在命令行或 `docker inspect` 里。
- **env + inline + 并行开跑前拒绝（R-15）**：env 模式下 `grading=inline` 只允许 `max_parallel=1`。
- **事后偷看筛查补盲区（R-11）**：别的运行的随机 ID 裸出现、越过两层 `..` 去找答卷文件、列出两层以上的父目录也算命中；文件按块全量扫描，不再只看最后 2 MB；命中证据写进 `leak_evidence`。
- **校准不再改写插件压测题（R-10）**：`calibrate --apply` 只改 role 为 main、reserve 或 dropped 的题。

#### 体检、配置与 setup

- **doctor 提示改准确，运行路径明确拦截（R-17，下游 #3）**：包根目录名命中关键词只给提示、不拦运行；`work_root`、`state_root`、`dsh_home`、dsh 启动程序和命令参数命中关键词或放在测试包目录下面，doctor 报 ✘，开跑前直接拒绝；单独指出被剥出 PATH 的包内 venv 并给出改法。
- **固定 reasoning effort（R-19，下游 #6）**：新增 `reasoning_effort` / `reasoning_efforts`，写入本次运行覆盖层的 `agent-default-model.config.reasoningEffort` 和模型条目的 `reasoningEfforts`（deepseek 路线只写前者）。固定后进入实验 id；没设置时实验 id 不变，运行记录写明“provider 默认档”。
- **doctor 题量口径（R-22，下游 #18）**：显示为“候选池 160 题（主测 103+候补 57）/ 题目目录共 170 题（另有 plugin_v1 套件 10 题）”。
- **setup 预装 JS 有进度、超时不崩（R-23，下游 #19）**：npm install 分 [1/3]~[3/3] 打印进度，每 15 秒一行心跳，日志写到 `npm-install.log`；超时默认 900 秒，可用 `DSHB_NPM_TIMEOUT` 调；超时或失败时提示并跳过预装，setup 不再带着 traceback 退出。

### 统计报告与发布

- **功效估计不再把观测通过率当真值（S-01，`bench/analyze.py`、`bench/sample_size.py`、`bench/html_report.py`）**：每题通过率改用 Jeffreys 平滑 `(k+0.5)/(n+1)` 代入模拟；配对题少于 20 道或任一臂每题少于 2 遍时不输出功效并写明原因；报告注明这是近似值。此前 quick 套件每臂 1 遍时功效恒为 1.00。
- **基线快照冻结事件级数据（S-02）**：快照记录带上 `events`，并写 `events_saved: true`；用旧快照对比时基线的事件列显示「快照未保存」，不再显示 0。
- **「裁切后返工率」只算读取（S-03，`bench/events.py`）**：只有读取类工具、首词是读取命令的 shell 段、代码里有读文件写法的 run_code 才算返工；普通文件按规范路径匹配，只有 spill 文件按基名匹配。
- **唯一主终点（S-04）**：报告读法提示改为「唯一主终点是配对 Δ正确率（题级 + 簇级）」，其余指标标为描述性；JSON 增加 `meta.primary_endpoint`。
- **评分卡多重比较校正（S-05 / 下游 #11，`bench/scorecard.py`、`bench/html_report.py`）**：新增 `--adjust none|holm|bonferroni`，给出各轴配对 bootstrap 的 p 值与校正后 p 值；校正时区间放宽到 Bonferroni 水平。默认 `none`，并在 scorecard.md、scorecard.json 和 HTML 报告头写明「未做多重比较校正，各轴仅作描述」。
- **CI 给「无参考解」题数设上限（S-06，`.github/workflows/ci.yml`、`release.yml`）**：`selftest` / `selftest-js` 解析 `no oracle=N`，超过上限即失败。全部编程题都有参考解后，上限 `SELFTEST_MAX_NO_ORACLE` / `SELFTEST_MAX_NO_ORACLE_SKIP_JS` 均为 0。
- **发版门禁（S-07 / S-17 / 下游 #7，`.github/workflows/release.yml`、`tools/check_package.py`）**：`check_package.py` 新增版本一致性检查（README「版本：」行、下载示例、标题、CHANGELOG 最新条目都要与 VERSION 一致），CI 的 package job 也跑；`--versions-only --release` 要求 CHANGELOG 顶部不能还是 Unreleased；`--require-ci-green <提交>` 要求该提交已有一次 ci.yml 运行全部 job 成功；工作流加 `actions: read`；发版前离线检查补上 rehearse 与无参考解上限。
- **非劣效最小样本门槛（S-08，`bench/analyze.py`）**：配对题少于 30 道或独立簇少于 10 个时写「样本不足，不下结论」；门槛可用 `--min-items` / `--min-clusters` 调整。quick 套件在 README 标明「只看方向」。
- **McNemar 改为按题聚合的符号检验（S-09）**：每题先把各遍取平均再做精确二项检验；表头改为「按题符号检验 b/c, p」，JSON 加 `mcnemar_unit: "item"`。
- **净正确率逐条机会校正（S-10）**：逐条计算 (对错−地板)/(1−地板) 后再平均，非选择题地板为 0。
- **先取最新记录再排除（S-11）**：同一 (臂, 题, 指纹, 第几遍) 先取 ts 最新的一条，再判断是否排除；被覆盖时报告告警。
- **币种与价表必须一致（S-12）**：currency 只接受 CNY / USD；USD 无美元价表、CNY 配美元价表无 `fx_usd_cny`、价表缺 cache_hit / cache_miss / output 都直接报错；报告头写明价表与汇率来源。
- **会话事件逐文件解析（S-13）**与**兜底裁切正则只用于压缩正文（S-14）**：主会话与子 agent 的 seq 不再互相吞掉 prune；日志里恰好有「pruned 1200 chars」不再记成裁切。
- **NaN / Infinity 不再让 HTML 空白（S-15）**：载荷与 JSON 输出先把 NaN / ±Inf 换成 null 再以 `allow_nan=False` 序列化；修复 HTML 读不到 scorecard.json（包在 `result` 里）的问题。
- **评分卡口径（S-16）**：非劣效参考线与区间水平取自 `--margin` / `--conf`；外部套件单列不并入综合分；`--weighting difficulty` 不给 `--pre` 直接报错；预跑成绩与报告同一口径过滤；各轴 Δ 增加簇级区间。
- **题量口径统一（S-18 / 下游 #14）**：全仓统一为「随包 170 = 候选池 160 + 插件压测 10；加 8 道 C-Eval = 178」；`check_package.py` 从 manifest 计算这几个数，README / THIRD-PARTY-DATA 里出现其它「1xx 道」即报错。
- **跨平台语法检查（S-19 / 下游 #17）**：改为 `python -m compileall -q bench tools tests`，CI 的 Windows job 也跑。
- **报告头写运行条件（S-20 / 下游 #12）**：每个臂写明 `max_parallel`、`slots_per_arm`、`slot_shards` 与 reasoning 档位；记录里没写时注明来源或「provider 默认档/未记录」；同臂不一致或各臂不同时告警。快照也保存这些字段。
- **注释版本号（S-21 / 下游 #15）**：统计 / 报告 / 打包代码注释里的内部版本号已去掉。
- **docs 改 ASCII 文件名（S-22 / 下游 #16）**：`设计.md` → `design.md`，`技术.md` → `technical.md`，`流程-校准.md` → `calibration-workflow.md`，`审计-v1.0.0.md` → `audit-v1.0.0.md`；新增 `docs/README.md` 对照。
- **第三方许可证全文（S-23）**：新增 `LICENSES/`（Apache-2.0、MIT-Exercism、MIT-MMLU-Pro、CC-BY-SA-4.0），发布包带上，`check_package.py` 检查仓库与 zip 都不缺；`LICENSE` 开头写明代码 MIT、tasks/ 第三方题按 NOTICE 各自许可。

### 集成（三路合并后的衔接修复）

- **`_verify_graded_results` 放行 `structural_only`**：G-09 的结构兜底记录（`graded=false`）不再被自动判分后的核对当成“没评完”。
- **jsonl 读取统一走 `integrity.iter_jsonl`**：判分（`grade_runs.py`）、报告（`analyze.py`）、预跑读取也改用它，截断的多字节尾行不再让读取或原地替换失败。
- **报告读运行链路的新字段**：`incomplete` 的请求按缺账处理并计入上游错误；`derived.*` 推导值不参与计价；`unverified`、`resampled` 与 `experiment.reasoning_effort_label` 进报告头；本地工具耗时用 `attempts_wall_s` 并扣除 `queue_s` / `backoff_s`。
- **旧 docs 文件名引用与 bench / tools / config 里的内部版本号清理**；`overlays/standard.patch.yml`、`overlays/native-ptc.patch.yml` 首行改为对齐 DSH 0.2.2 出厂预设（注释在实验 id 里被剥掉，实验 id 不变）。
- **CI**：无参考解上限降到 0；`selftest-js` 加跑 `pytest tests/test_audit_grade.py -k js`（`DSHB_REQUIRE_JS=1`）。
- **离线演练（`bench/mock/rehearse.py`）**：假 dsh、DSH_HOME、工作目录、状态目录放到包外，与真实部署要求一致，并断言 doctor 没有 ✘；mock 的 DSH 版本不在放行表里，保真检查仍 fail-closed。
- **文档**：README、THIRD-PARTY-DATA、docs/design.md、docs/calibration-workflow.md 的题量改为 v1-core 103 / full 113 / permissive 90、候补 57、知识 7，并写明新特性（通行证与 `--unverified`、retry 新默认、reasoning 档位、`docker_home_mount`、`failure_rate_warn_pp`、`DSHB_NPM_TIMEOUT`、`fidelity_allow.yml`、doctor 新文案、判分时限系数、判分隔离与哨兵、评分卡 `--adjust`、`--min-items/--min-clusters`）；`config.example.json` 增加 `grade_time_scale`。
- **测试**：新增 `tests/test_audit_p0.py`（28 项）、`tests/test_audit_grade.py`（74 项）、`tests/test_audit_run.py`（53 项）、`tests/test_audit_report.py`（39 项）、`tests/test_audit_integration.py`（集成衔接与文档口径）。`tests/test_core.py` 有几处断言随行为变化更新（套件题数 / 簇数、Q=92.5 且未写阈值不再通过、Docker 结构兜底记为未评分）。CI 的 `selftest-js` 以 `DSHB_REQUIRE_JS=1` 跑 JS 部分（缺 jest 视为失败）。

### 行为变化与兼容性

- **套件成员变化**：know-mmlupro-1706 由 main 改为 reserve。v1-core 104→103（独立簇 87→86）、full 114→113、permissive 91→90，quick 24 与 plugin-stress 10 不变；候选池仍是 160（主测 103 + 候补 57），随包 170、完整题单 178 不变。用旧套件跑出的成绩与新套件对比时，1706 不再配对。
- **task_sha（题目指纹）**：本轮除 office-ssb-414-20、office-ssb-105-24（判分区修正，P0）外没有变化；know-mmlupro-1706 改 role 与 G-06 改判分都不改指纹，历史作答可直接重评。
- **grading_id 全部变化**：`bench/grade.py` 改动（grading_id 含判分器文件摘要），加上 `tasks/_answers.bin` 重打包（59 道编程题新增 `hidden/reference/` 参考解），所有题的 grading_id 都与 1.3.0 不同。报告只配对同一评分标准的成绩，旧成绩先 `grade --regrade` 再与新成绩比较；用旧快照（`--baseline`）对比前也应在新判分器下重新导出。`grade_time_scale` ≠ 1 时 grading_id 另含系数。
- **新配置键**：`reasoning_effort`、`reasoning_efforts`（默认 null，不改变实验 id）、`docker_home_mount`（默认 `profile-ro`）、`failure_rate_warn_pp`（默认 10）、`grade_time_scale`（默认 null = 1）。新文件 `bench/fidelity_allow.yml`。
- **新默认值与行为**：`retry --status` 默认从 `provider_error,exit1` 改为 `provider_error`，清 timeout/exitN 须加 `--i-know-this-biases`；smoke/pre/stage1/stage2 没有 setup 通行证时拒绝开跑（`--unverified` 跳过），docker 模式必须加 `--unverified`；DSH 版本不在 `fidelity_allow.yml` 里时 setup 保真检查失败；docker 模式默认只读挂载本臂 profile；env + `grading=inline` 只允许 `max_parallel=1`；Office-Bench v5 未写 `pass_q_min` 时阈值为 100；结构兜底不再计入正确率；表格题不再用 LibreOffice 重算；评分卡默认不校正（`--adjust none`）；配对题 < 30 或簇 < 10 时不下非劣效结论；`check_package.py --versions-only --release` 在 CHANGELOG 顶部仍是 Unreleased 时失败。
- **新落盘字段**：用量日志 `incomplete`、`upstream_error`、`derived.prompt_cache_miss_tokens`；运行记录 `queue_s`、`backoff_s`、`attempts_wall_s`、`attempt_windows`、`interrupted` 状态、`unverified`、`resampled`、`nodekit_tampered`、`leak_evidence`、`experiment.reasoning_effort_label`；成绩 detail `timeout` / `case` / `elapsed_s` / `cpu_s` / `limit_s` / `timeout_rerun`、`tampered` / `canary_problems`、`uncomputed_formula`、`recall_current_name_lines`；成绩 `grade_status=structural_only` 与 `structural_pass`；快照 `events`、`events_saved` 与运行条件；报告 JSON `meta.primary_endpoint`、`mcnemar_unit`；`runs/_setup/verified_<实验id>.json`、`runs/_run.lock`；`task.json` 的 `role_note`。

### 已知残留

- **同进程单元测试的固有限制（G-04 / G-23）**：被测源码与测试在同一进程里，只针对某个测试类打补丁、或返回“永远相等”的对象，哨兵拦不住；宿主机判分不设 `DSHB_GRADE_UID` 时被测进程与判分进程同用户。相关回归测试是进程内单测，没有覆盖真正跨用户 / 跨容器的攻击。
- **R-11（事后偷看筛查）与 R-14（docker 隔离粒度）只部分修复**：筛查仍是启发式；docker 隔离改动与 Windows 专用改动（R-02 / R-13 / R-16 的 Windows 分支）未在真机上验证。
- **R-09 的 config 双向比较**可能在新 DSH 版本上报出此前不报的差异；**R-20 的放行表目前只有 DSH 0.2.2 一节**，换任何其它版本都会让 setup 保真检查失败，需要先登记。

### v1.3.0 两轮深度审计修复（21 项 P1/P2）

#### 第二轮审计修复（6 项 P1 + 4 项 P2）

- **跨题库重评范围与旧记录策略隔离（`bench/grade_runs.py`、`bench/bench.py`、`bench/external_suite.py`）**：评分与 `--regrade` 先按所选 `--tasks` 套件的 `task_sha` 指纹界定范围，再备份并仅替换范围内的成绩，避免另一套同题号题库改写历史结果；新增显式 `--legacy-unhashed {auto,include,skip}` 策略处理无指纹旧记录，并确保办公清单题在切换内置结构校验与 `--grader-cmd` 重评时指纹保持稳定。
- **跨臂比较、快照与评分卡纳入题目版本指纹（`bench/analyze.py`、`bench/snapshot.py`、`bench/scorecard.py`、`bench/bench.py`）**：`analyze.load()` 按 `(arm, task_id, task_sha, rep)` 去重保留多版本，`snapshot.py` 持久化每题 `task_sha`；报告、分歧题、评分卡与期中配对计数均严格按 `(task_id, task_sha)` 配对，同题号不同指纹时配对数为 0 并在报告和 JSON 中显式说明排除原因。
- **答案包清理原子移出与中断重试保护（`bench/answers.py`）**：写包校验并原子替换 `_answers.bin` 后，先将各题 `hidden/` 原子改名移入专用暂存目录 `.answers_cleanup/` 再递归删除，重试时优先清空暂存残留，区分中断清理残留与用户下一轮编辑，杜绝重试覆盖丢失答案。
- **空 `--only` 参数提前拒绝（`bench/bench.py`、`bench/run_bench.py`、`bench/grade_runs.py`）**：将 `--only`、`--arms`、`--prefix` 收紧为 `nargs="+"` 至少接收一个参数，同时在 `cmd_stage()` 保留对空集合的拒绝，在健康探测和调度前返回退出码 2。
- **费用总览、分维度与 HTML Pareto 图按覆盖率展示（`bench/analyze.py`、`bench/html_report.py`）**：总览与分维度新增记账覆盖率，完全缺账时输出 `null`/`-` 并在 HTML Pareto 成本图中跳过该点；部分缺账时按已知子集计算总额与单对费用并显式标注覆盖比例（同时修复 `html_report.py` 中 `renderTools()` 残留重复代码块）。
- **按协议校验完整输入/输出 token 字段（`bench/analyze.py`）**：区分显式 `0` 与字段缺失，按 OpenAI/DeepSeek/Anthropic 协议核对完整输入+输出计价字段组合；缺少输出或输入字段的 HTTP 2xx 请求保留请求数/耗时但标为缺账，不再产出虚假费用比。
- **答卷归档缺失计为评分错误并支持恢复补评（`bench/grade_runs.py`、`bench/bench.py`）**：应评作答缺失 `_logs/<rid>/work` 时写入 `grader_error="work_missing"`、返回退出码 1 且不占位 `done`；`_verify_graded_results()` 同时校验 `graded` 与 `status`，恢复归档后直接重跑 `grade` 即可补评并清理旧占位行。
- **阶段对账按本轮计划运行过滤上游错误率（`bench/bench.py`）**：`stage_summary()` 仅按本轮计划项选定的运行 `tag`/`rid` 计算上游非 2xx 比例门槛，并将目录累计请求作为附加信息单列展示。
- **冻结基线跨价表统一重算与披露（`bench/analyze.py`、`bench/snapshot.py`、`bench/scorecard.py`）**：快照补充记录币种 `currency`，加载 `--baseline` 时在报告与评分卡中统一按当前价表重算费用，单列保留快照历史账面金额 `cost_recorded`，并在基线说明中显式披露价表/币种变化。
- **Docker 判分支持外部办公清单套件（`bench/answers.py`、`bench/grade_runs.py`）**：`answers.view()` 按题目布局准备只读视图，为 `task_manifest.json + inputs/` 办公题生成不含宿主机其他路径的隔离视图，支持内置 `office_structural` 判分器通过 `--docker` 入口运行。

#### 第一轮审计修复（11 项 P1/P2）

- **Docker 容器归属隔离（`bench/isolation.py`、`bench/run_bench.py`、`bench/bench.py`）**：维护本进程实际创建的评测容器注册表 `OWNED_CONTAINERS`，退出钩子仅清理本进程登记过的容器，绝不枚举 `docker ps` 或误杀其他评测进程与无关项目的 `wk-*` 容器。
- **Docker 判分禁止静默回退宿主机（`bench/grade_runs.py`）**：同时指定 `--docker` 与外部判分器（`--grader-cmd` / `external_grader_cmd` / `external_cmd`）时明确拒绝执行并报错退出，按实际执行环境准确记录 `graded_on`。
- **答案包原子写入与写后校验（`bench/answers.py`）**：`pack()` 先写入同目录临时文件、`fsync` 并重新读取执行 `ZipFile.testzip()` 与条目完整性校验，原子替换 `_answers.bin` 成功后再清理源 `hidden/` 目录，避免写盘失败导致原始答案丢失。
- **演练目录防误删（`bench/mock/rehearse.py`）**：`--root` 指向已存在的非空目录或文件时直接拒绝并保留原文件，绝不对其执行 `shutil.rmtree`。
- **题面与输入指纹续跑核对（`bench/external_suite.py`、`bench/run_bench.py`、`bench/bench.py`）**：为每条作答/结果持久化 `task_sha`（覆盖题面、判分器与全部输入文件），跨外部套件或改题后同题号不再误复用旧作答。
- **缺 token 请求不再按 0 元计费（`bench/analyze.py`）**：分别追踪请求数/耗时与是否带有效 token 字段；仅记到 HTTP 200 与耗时但缺少 token 字段的样本保留耗时统计、健康度表如实记入缺账数，并从费用比/token 比中剔除，不再产出 `0.0` 费用比。
- **预跑空筛选快速报错（`bench/bench.py`、`bench/run_bench.py`）**：`pre` 在健康探针与启动代理前拦截空交集（如 `--suite plugin-stress --batch base`）并返回退出码 2；底层统一区分 `only is None` 与空集合 `set()`，杜绝静默扩成全库 170 题。
- **自动判分失败向上传播（`bench/bench.py`）**：`grading="after"` 下校验 `grade_runs_dir` 返回码并逐条核实应评作答均已落盘有效评分且无 `grader_error`，任一异常即返回失败；`smoke` 同步检查评分退出码。

#### P2 修复（统计口径、对账与文档）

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
- 判分临时目录权限收到 0700（同用户被测代码仍可读，见 docs/audit-v1.0.0.md §8 known issue）。
- frac 夹到 [0,1]；read() 拒绝设备文件并限 4 MB；lcb 失败结果补 got/expected。
- Ctrl+C / SIGTERM 不再把正在跑的题写成「答错」并被续跑跳过；退出时清理还活着的 wk-* 容器。
- calibrate 在没有 results 时直接报错，不再静默空转退出 0；--only 拼错题号报错；forget 改原子写。

## 1.0.0（2026-11-10）· 首个公开定版

从内部 `v1.9.1` 起，经过四个子审计（判分统计 / 任务数据 / 运行隔离 / 安全许可文档）与本机实测，
公开定版为 **DSH-Bench v1**。逐条见 `docs/audit-v1.0.0.md`。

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

见 `docs/audit-v1.0.0.md` 第 2、5 节：答卷措辞敏感（35% 的题）、答案键与密文同包、费用比两套口径、
超时按答错计、缺题被交集静默剔除、`leak_allow` 通配放行、测试可被 `conftest.py` 绕过、
`grade_runs` 不去重、设计功效 0.38（`margin=5` 配 `r=3`）、长任务簇不独立、办公维度题干与交付错位。

> 一句话：**这份包能跑、判得分，但在上面这些未修条目解决前，正确率差与费用比都还不该当结论引用。**
