# DSH-Bench 全面审计成果整理与修复报告

- **仓库**：https://github.com/LarryE135/dsh-bench ，本地工作副本 `D:/8/Deepseek/dsh-bench-audit/repo`（分支 `audit-fixes-round1`，基线 `9f81509ad361abc4879160246ddb6d2a6dfbed6a` / `v1.3.1-28-g9f81509`）
- **审计与修复日期**：2026-12-16 至 2026-12-17（Asia/Shanghai）
- **审计材料**：`AUDIT_REPORT.zh-CN.md`、`findings/` 下 9 份领域报告与 1 份独立复核、`work/` 下 PoC/日志；本报告在同一基线之上记录全部修复与复验结果。
- **修复方式**：Lead + 8 名领域修复队员并行（判分、运行时、统计、mem-bench 核心、mem-bench harness、mem-lab、题库、工程/发布），共享任务板 `task-1..task-8`，另有 Lead 负责的 mem-bench Lab CLI 修复与跨域集成。
- **状态说明**：所有修复保存在工作树中（详见第 6 节提交信息）；本报告不把“代码级确认/单元回归通过”写成“已在真实 Docker/Linux/公网环境端到端验证”。

---

## 1. 审计成果整理

### 1.1 审计范围、方法与环境边界

原审计由 9 个领域审计员（含 mem-bench Lab 补充审计）+ 1 名独立复核/红队验证员 + Lead 交叉复核完成，方法是逐行静态审阅 + 离线动态 PoC + 仓库自带测试/自检/演练实跑；不调用真实模型/外部 API，不读取真实凭据。

审计环境为 Windows 11 / Python 3.13.9 / Node 24.16.0 / pytest 8.4.2；**无 Docker daemon、无可用 WSL、无 POSIX 符号链接权限**。所有依赖 Linux/Docker/真实浏览器公网来源/真实 DSH 与插件的结论，在原报告与本报告中都保持“代码级确认”或“Windows 可运行分支 + 条件 skip”的口径，不冒充端到端实跑。

### 1.2 问题清单与总体判断

原审计共记录 **64 条发现**：严重/P0 **2**、高 **9**、中高 **2**、中 **16**、中低 **8**、低 **24**、信息 **3**。完整逐条状态见 `REMEDIATION_TRACKER.md`，以下为按领域的汇总：

| 领域 | 编号 | 数量 | 原审计核心问题 | 本次处置 |
|---|---|---:|---|---|
| 判分引擎/答案包/沙箱 | G-F01..G-F10 | 10 | Python/JS 单测可伪造满分；CPU 子进程逃逸；Docker 交付物软链读 golden；zip-slip；外部判分器模块劫持；软链父目录；task_sha 不覆盖真值；资源配额；固定临时目录 | 全部修复；P0 21/26 题改为可信测试进程 + 候选隔离子进程 RPC/worker_threads 并保持高信任，5 题降级并自动排除正式计分 |
| 运行时/隔离/来源/代理 | RT-01..RT-10 + S-F1 | 11 | Docker 事件可伪造；归档跟随链接；通行证不绑定题集；凭据进 argv；保真单向/until 未校验；记账写失败被吞；缺导入；包内路径口径；实验身份不覆盖插件；zstd 截断静默 | 全部修复（S-F1 同时在 events 生产侧与 analyze 消费侧闭环） |
| 统计/报告/演练 | S-F2..S-F5 | 4 | HTML 占位符串行替换；演练不足门槛仍给“是”；旧账本缺 dimension 崩溃；scorecard 权重说明与实现不一致 | 全部修复/口径统一 |
| mem-bench 核心 | MBC-01..MBC-07 | 7 | 离线裁判裸子串伪覆盖；B 精确率超预算口径冲突；A02 泄漏检测盲区；校准包 CRLF；audit-dataset 假 PASS；bootstrap 秩 round；快照扫描漏字段 | 全部修复 |
| mem-bench harness | MH-F1..MH-F6 | 6 | decoy 阶段花费免计费；上游 URL 后缀泄漏 Bearer；金丝雀 TOCTOU；POSIX 后代清理；输出无界缓冲；`.localhost` 回环绕过 | 全部修复 |
| mem-lab | ML-F01..ML-F09 | 9 | 作答代理/记忆桥零鉴权与跨站副作用；盲标来源可伪造；check_blind 误伤；主体归属启发式；mnemon reset 不删旧数据；浏览器测试假 skip；audit_run 退出码；RESULTS 不可复算 | 全部修复；ML-F09 为信息类，改为明确“作者自报、不可复算”的来源限制声明 |
| 题库/答案/隐私 | C-F01..C-F07 | 7 | SSB 三题判分区域过小；LongBench 游戏题金标错误；golden 元数据/PII 残留；needle 固定偏移可猜；题面/金标/元数据冲突；organize 伪二进制占位文件 | 全部修复并重建答案包/清单，新增数据级门禁与回归 |
| 工程/发布/文档 | MT-F1..MT-F7 | 7 | CI/发版不跑 mem-bench 回归；打包无测试/CI 不实打包；自建题 64 口径不一致；until 不校验；长围栏截断崩溃；CHANGELOG 缺失假绿；依赖/镜像漂移 | 全部修复/加固并更新文档口径 |
| mem-bench Lab | MBL-01..MBL-02 | 2 | 进程内 `--adapter` 的 `SystemExit(0)` 让 `--strict` 假通过且无报告；lifecycle/full-audit 的 `--runs-dir` 可覆盖/写入受保护目录 | 全部修复并新增 10 项回归 |
| 已知设计边界 | K-01 | 1 | 答案桶为硬编码密钥 XOR，默认 `isolation=env` + `danger-full-access` 下被测 agent 可读答案；文档已披露 | 复核确认不属于本轮新漏洞，保留为已披露边界，不把混淆当访问控制 |

> **总判断**：原审计指出的 64 项均有处置结论，无未处置条目。关键得分可信度与隔离边界已按根因重做；受环境限制无法本机实跑的 Docker/Linux/真实 DSH 路径，已列出证据与残余风险，须由 Linux CI/实际部署环境完成最终验收。

### 1.3 原审计最高优先级发现（回顾）

- **G-F01/G-F02（P0）**：Python 单元测试可通过选择性中和断言或 `atexit` 改写 JUnit 报告绕过 canary；JS 题可包装 `globalThis.test` 绕过。原复核在 `grade-school`、`cache-0`、`beer-song` 等真实官方题上复现 `pass=true, frac=1.0` 而真实用例失败。
- **RT-02/RT-04/RT-05、G-F04（高）**：Docker 会话目录可写、归档跟随目录链接、`docker run` 命令行泄漏凭据、非代码 Docker 判分软链读隐藏 golden。
- **MH-F1/MH-F2（高）**：`stage="decoy"` 插件 API 花费整体排除出 D（复现 181 次上游调用只有 54 次计价）；无路径 upstream 字符串拼接可把 Bearer 密钥发往攻击者子域。
- **ML-F01/ML-F02（高）**：mem-lab 作答代理/记忆桥零鉴权、无 Origin/Host 校验，跨站可消耗模型预算或清空插件存储。
- **C-F01、MBC-01（高）**：3 道主测 SSB 题判分覆盖不足（`office-ssb-47766` 只判 45 个要求数值格中的 1 个）；离线规则裁判将 `required_facts` 裸子串当有据覆盖，错误答案可严格通过拿满 C。
- **MT-F1/MT-F2、MBL-01/02、S-F3（中高）**：CI/发版不运行 mem-bench 回归、变异可 CI 全绿；打包无自动化测试；`SystemExit(0)` 使 `--strict` 假绿；删除最小样本门禁后演练仍给出非法“是”。

---

## 2. 修复总览（按领域）

### 2.1 判分引擎、答案包与执行沙箱（G-F01..G-F10）

- **G-F01/G-F02 根因隔离**：新增可信测试进程 + 候选隔离子进程 JSON/句柄 RPC 代理（Python 15/19 题高信任；另 2 题仍走 RPC 但期望不可信，见下）与可信 Node 主线程 + `worker_threads` RPC（JS 6/7 题），共 **21/26 题真隔离且 `high_trust=true`**。隐藏测试不再写入候选可写磁盘；断言、期望、报告与结果协议留在可信进程，候选子进程篡改 `unittest`/`globalThis.test` 触碰不到。原 PoC `poc_f01_unittest_patch`、`poc_f01_junit_atexit`、`poc_f02_js_wrap`、`poc_f02b_promises_stub` 复跑均为 `pass=False`。
- **残余边界显式降级（共 5 题）**：`grep`（`unittest.mock`/`mock.patch` 文件 IO）、`paasio`（`MagicMock`+线程）保留同进程路径，`isolation=in-process-legacy`；JS `promises`（回调/定时器）保留同进程加固，`isolation=in-process-hardened`；`dot-dsl`、`pov` 虽走 RPC，但隐藏测试用候选自己的 `Node/Edge/Tree` 构造期望对象，候选构造器可忽略 attrs/children 使期望与结果同时退化，`isolation=rpc-worker-candidate-expected`。**5 题全部 `high_trust=false` 并带 `isolation_note`**。
- **正式计分门禁**：`bench/outcomes.usable` 对 `detail.high_trust is False` 的记录返回不可用；`bench/analyze.py` 汇总时剔除并在 `meta.warnings`/Markdown 明确告警（新增 `tests/test_audit_remediation_lead.py` 回归，grading 回归直接断言这 5 题 `usable=False`）。因此这 5 题的错误/伪造成绩不会进入正式非劣效结论。
- **G-F03**：Windows 使用 Job Object 聚合整棵进程树 CPU 并可一次终止；POSIX 用 `wait4` rusage + `/proc` 后代采样取较大值，残留或无法可靠计数时 `cpu_unreliable=True` 保守判超时；超时重跑不再仅凭 `cpu <= limit` 放行。
- **G-F04**：交付物读取前逐级 `lstat`/`realpath`/`O_NOFOLLOW` 校验并拒绝 symlink、硬链（`st_nlink != 1`）与目录外路径；非代码 Docker 判分改为 `/task` 脱敏挂载、hidden/golden 经 stdin 进容器内存，不再与交付物同容器可读。
- **G-F05**：`answers.view/unpack/pack` 严格校验 zip 成员名（拒绝绝对路径、盘符、`.`/`..`、NUL、反斜杠、symlink 条目），并在根目录 realpath 约束下用 `O_EXCL|O_NOFOLLOW` 写入。
- **G-F06**：外部判分器 cwd 改为一次性空目录、stdin 为 DEVNULL，只传最小环境并强制 `PYTHONSAFEPATH=1`/`PYTHONUTF8=1`（即使 grader 用 `-m`/`-c`，当前目录也不进 `sys.path` 首位；`DSHB_EXTERNAL_ENV_ALLOW` 白名单仍拒绝密钥类变量）；`result_file` 经 `_deliverable_bytes` 限制 4MB 并拒链接/越界，原 `json.py` 劫持 PoC 复跑为 `pass:false, grader_error`。
- **G-F07**：`_force_write`/`_write_tests` 逐级检查父目录并拒绝 symlink/reparse，临时文件用 no-follow 打开后 `os.replace`；`_clean_copy` 不保留软链。
- **G-F08**：`task_fingerprint`/`task_sha`/`grading_id` 纳入 hidden 测试与真值/判分字段；`done/regrade` 比对当前 `grading_id`，规则或真值变化不再静默复用旧成绩。
- **G-F09**：DockerRunner 与非代码判分容器统一加 `--memory`/`--memory-swap`/`--pids-limit`/`--cpus`/`--ulimit nofile,fsize` 与 `/tmp` tmpfs 限额；`/work` 为 bind mount，无 Docker 原生磁盘配额，依赖 fsize+tmpfs+宿主存储驱动（已在 README/`docker/README.md` 说明）。**G-F10**：固定 `/tmp/dshb_grade` 改为唯一私有 0700 临时目录（`dshb_grade_*` / `dshb_grade_view_*`），减少多用户竞态。
- **K-01**：答案桶仍采用已披露的硬编码 XOR 混淆，不是加密保护；在 `isolation=env` + `danger-full-access` 下被测 agent 可读答案的设计边界继续保持公开说明，不作为高信任隔离手段。

### 2.2 运行时、隔离、事件、来源与代理（RT-01..RT-10 + S-F1）

- **RT-01**：宿主 `events.jsonl` 成为唯一可信依据；session 目录在事件组已有证据时绝不覆盖，只作补充并标 `untrusted_fields`/`session_partial`；`tool_surface` 只统计宿主事件，缺可信事件的 smoke 直接失败；Docker 挂载拆分 `/srv/x/c:ro`、`/srv/x/s`、`/srv/x/t`，宿主事件在容器外。
- **RT-02/RT-04**：新增 `leakcheck.safe_walk`（不跟随 symlink/junction/reparse、realpath 根约束、`(dev,ino)` 防环、文件数/字节/深度限额并显式上报），归档/扫描/preflight/`post_scan`/预设查找全部接入；`isolation.safe_archive_tree/safe_remove_tree` 替代对 agent 可写树的直接复制/删除；外部套件 staging 同步拒绝/剥离目录链接。
- **RT-03/RT-10**：新增 `bench.setup_binding`，setup 通行证绑定全题集 `suite_digest`（`task_id + task_sha`，含外部 inputs/workspace 指纹）、`fidelity_allow.yml` 哈希、各臂已安装插件/预设实际内容哈希与 `expect`；`write_verified` 记录、`check_verified` 每次重算比对；`--suite-dir` 解析结果传入 `cfg["suite_dir"]`。
- **RT-05**：`extra_headers`、带 userinfo 的 upstream 认证改走宿主 `0700` 目录下 `0600` JSON secret，容器内只读挂载 `/run/wk-secrets:ro`，argv 只出现 `--secrets-file`；`cfg.env` 全部只写 `-e NAME`，值经 docker CLI 环境传入，active API key 不进 argv。
- **RT-06/MT-F4**：预设保真双向比对、额外启用行/停用行分类、工具面检查无条件执行；`fidelity_allow.yml` 每条 `allow/absent_allow` 强制非空 `reason` 与合法 `until`，当前 DSH 版本 >= `until` 即 `PolicyError` fail-closed（包 VERSION 与 DSH 版本不混用）。
- **RT-07**：记账代理启动预检可写；写失败在响应后显式告警、置 `fatal`、写 `unwritten_records`/错误标记，fatal 后新请求 503 不再转发；运行侧补写 `usage_recovered_*`、明确 BAD 并返回失败，不再把已付费请求伪装成网络 dropped。
- **RT-08**：`bench/run_bench.py` 补齐 `threading` 导入。**RT-09**：与文档统一为“包内路径开跑前直接拒绝”，`run_precheck` 对 block 与 suspect 均拒绝并更新提示与旧测试。
- **S-F1**：`events._read_zstd` 逐帧解压、只提交完整帧；尾帧截断 `truncated_zstd`、非法帧/尾随垃圾 `invalid_zstd`、坏 JSONL 行 `bad_jsonl_line` 等写入 `event_read_errors`；截断/不完整 session 不再覆盖完整宿主事件，`analyze`/快照/`--baseline` 全链路传播并能告警。

### 2.3 统计、报告与离线演练（S-F2..S-F5）

- **S-F2**：`render_html` 改为在原始模板上单次分片替换，校验模板各含唯一占位符；`title` 或载荷内的 `__TITLE__`/`__DATA_JSON__` 不再二次替换/相互注入，XSS 转义保持。
- **S-F3**：`rehearse.py` 默认 `--tasks 44`（本机校准后 36 题/32 簇，跨过 30 题/10 簇门槛），`--tasks 10/14` 保留小样本模式并新增 `gate_verdict_errors`/`verdict_mismatches` 硬断言：低于门槛任何候选臂不得给“是”，逐臂核对 `non_inferior` 实际值；演练新增 `snapshot -> analyze --baseline` 往返与 `scorecard --adjust holm/bonferroni` 覆盖。删最小样本门禁变异被新回归抓到（3 failed；mutant 演练 50/52 exit 1）。
- **S-F4**：`analyze.py` 对缺失/空/非字符串 `dimension` 归入“未分类”并告警，不再 `KeyError`。
- **S-F5**：综合分口径最终明确为“只对本次有题的内置维度等权（完整 v1-core 四维各 25%，plugin-stress 两维各 50%），外部套件单列不并入”，`scorecard.py` docstring 与 `docs/design.md`/README 同步，未改变算法。

### 2.4 mem-bench 核心评分、裁判与数据（MBC-01..MBC-07）

- **MBC-01**：离线规则裁判改为基于受控断言的覆盖/支持判定：裸 `required_facts` 子串、错值+正确词、否定/替换/反驳、孤立/假设性陈述均不得严格通过；正常有据断言仍通过；正式 HTTP 裁判路径不受影响。
- **MBC-02**：按 `DEVIATIONS §6.2` 统一为“超预算 token 留在 B 精确率分母”；`metrics_abcde.compute_score_b` 与 `dual_impl.d_score_b` 同步，校验 `over_budget_tokens`，测试更新为 90.0 新契约。
- **MBC-03/MBC-07**：A02 遗忘探针泄漏检测对 ASCII 混淆（插空格/符号）规范化并扫描 `id_only` 文本、chunk/turn/group/subject 标识字段；快照 `protected_snapshot_readable` 扫描字典键与被排除字段，同时避免把正常元数据误报。
- **MBC-04**：校准包生成器及自检强制二进制 LF，Windows 重生成不再把已发布夹具改成 CRLF，SHA-256 跨平台一致。
- **MBC-05**：`DatasetAuditReport` 新增 `qualification_status ∈ {formal_ready, structure_only, failed}`；CLI `audit-dataset` 仅 `formal_ready` 打印 PASS 并退出 0，`structure_only` 打印 `STRUCTURE-ONLY` 且默认非零，显式 `--structure-only` 才兼容旧的非正式返回。
- **MBC-06**：bootstrap/配对 bootstrap 最近秩端点改用 `ceil`，边界测试覆盖非 10000 次迭代。

### 2.5 mem-bench 沙箱、计量与隔离（MH-F1..MH-F6）

- **MH-F1**：`stage="decoy"` 的插件 API 花费全部计入 `call_count`/tokens/`converted_total_cost_cny`/`cost_by_stage`/`by_source`/`by_group`/billing scope 与 D；新增 `decoy_call_count`、`decoy_cost_cny`（已计入）、`decoy_cost_cny_excluded=0.0`、`decoy_cost_accounting="included_in_run_cost"`；`billing_receipts.py` 同步不再过滤 decoy；旧公共归档重算器保留旧口径并注释。
- **MH-F2**：`LocalMeteringHTTPProxy` 构造时严格校验并冻结 upstream（http/https、无 userinfo/query/fragment/反斜杠/编码斜杠/`..`、必须带非根路径前缀）；所有模式使用精确端点白名单（`/v1/chat/completions` 等五个），非法目标 404 且不上游、不记账；转发 URL 由 `urlsplit` 分量重组并断言 host/port 不变。CLI 提前校验并返回 2。
- **MH-F3**：金丝雀源码不再写入插件可写目录，而是经 stdin 传入固定 `python -I -c` runner，父进程校验 128-bit nonce、源码哈希与完整 expected check 集合；`SubprocessPluginAdapter` 支持 `prelaunch_attestation`，在插件 `_start()` 前按实际模式取证并缓存，CLI 为正式/非正式运行传入一致的 forbidden/gold 集合。
- **MH-F4**：Linux 下 harness 设 subreaper，按 `/proc` 后代树与子进程基线差集追踪 `setsid()` 逃逸者与 reparent 孤儿；超时和正常退出都在 `finally` 中 `killpg` + 逐 PID SIGKILL + `waitpid` 收尸。**MH-F5**：父进程用两个 `_BoundedReader` 线程按 64KB 流式排空 stdout/stderr，仅保留前缀限额字节，不再无界缓冲；**MH-F6**：回环判定改为精确本地名称/IP 解析，拒绝 `evil.localhost`、`127.0.0.1.attacker` 等后缀伪装。

### 2.6 mem-lab 鉴权、盲标、导出与隐私（ML-F01..ML-F09）

- **ML-F01/F02**：新增共享 `lab_auth.mjs`；作答代理、记忆桥、supervisor、`bridge_pmem.py` 全部端点（含 `/health`）强制 Bearer token（启动生成 128-bit token，stdout + 仅本人可读 token 文件；支持显式 token 文件/env），严格 Host/Origin、JSON Content-Type、请求体上限、限流/并发；`/health` 脱敏；`dsh_mem_bridge.mjs` 路由/控制面校验；`local_embeddings_shim` 同步边界（Bearer 可选）。
- **跨域联调**：新增 `mem-bench/harness/service_auth.py`，从 `MEM_LAB_BRIDGE_TOKEN`/`MEM_BENCH_BRIDGE_TOKEN` 或 `*_TOKEN_FILE`（并自动发现回环 `mem-lab/runs` token 文件）取静态服务 token；已接入 `HTTPDSHPluginAdapter._post`、`install_matrix._http_post_json`、`llm_judge._call/generate_answer`，4 项新回归通过；mem-lab 文档说明迁移方式。
- **ML-F03**：`blind_review assemble` 的 `--reviewer-a/--reviewer-b` 必填；merged 只由两份原始导出重建，内嵌原始文档/哈希/规范化哈希/裁决哈希；`require_review` 重新校验原始导出/κ/重建标签，伪造 merged 被拒；registry 记录 review provenance。
- **ML-F04**：`check_blind` 拆分硬指纹（真正来源/基础设施标记）与软指纹（普通词只记录）；不再误伤 URL/常见英文词；全批次在首次付费调用前预检，失败不写回执/不调用；返回后先写已付费回执，硬命中进 quarantine 不再计费；`fetch_answer` 自动带代理 Bearer token。
- **ML-F05**：新增 `lab_attribution.mjs`，NFKC+空白折叠、分句多宽度窗口、仅唯一归属才返回主体，未知返回 `null`；删除 hippo/rofm/suzu/fish/mnemon/neo4j 的请求者回退；lingshu 不再共享 session 覆盖主体；`audit_run` 规范化匹配、跨套件泄漏完整性错误、多片段改写令牌/未来 canary/元数据事实值/同套间非共享原句边界发现。
- **ML-F06**：mnemon reset 新增 `mnemon_reset.mjs`，优先调用插件 delete 工具并强制清空重建桥专用 `home/mnemon-bridge-data`，验证为空；失败抛错，不再只切 sid/nonce。
- **ML-F07**：新增 `test_security.py`（12 tests）与 `test_services.mjs`（8 tests，Node 内置 test + 本地回环 mock，无 Chrome/外网）覆盖代理/桥/supervisor/PMem 鉴权、归属、指纹、计费回执、审计规范化；浏览器测试从静默 skip 改为默认 fail、仅 `LAB_ALLOW_NO_CHROME=1` 显式豁免；CI 已接入 Python + Node 行为测试。
- **ML-F08**：`audit_run` 只有 clean 退出 0；完整性错误 1；仅边界风险默认 2（`--allow-boundary` 才 0，仍保留边界标记）；缺 `smoke_leaderboard` 默认完整性错误，`--allow-missing-leaderboard` 降级 warning；新增 strict-boundary 与丰富统计。
- **ML-F09**：`RESULTS.zh-CN.md` 顶部/表头明确“作者自报、未随仓库发布、未独立复核”，新增不可复算性说明（原始收据/JSONL/评审/registry 未发布）；保留原始数值，仅修正灵枢 C 为原文 47.5；`README`/`REVIEW` 同步口径。

### 2.7 题库、金标、答案元数据与隐私（C-F01..C-F07）

- **C-F01/C-F06**：20 道 SSB 题全部逐格复核；3 道主测题扩展 `answer_position` 精确区域（`office-ssb-47766` 覆盖全部要求数值格、`50971` 补 H11/K14、`50916` 补齐 1128 课程格），全部 `answer_sheet` 显式、区域串加引号；修正 414-20/50486/53383 等题面模板/地区化/大小写/宏措辞不一致；`tools/build_public.py` 的 `SSB_POSITION_FIX` 同步 3 题，避免重建回退；`bench/check_tasks.py` 与回归锁定。
- **C-F02**：LongBench v2 候补游戏题 `long-lb2-6719...` 题面改为 “Which of the following players receives the most golds in total in the game?”，使选项内真值唯一为 `player_4=156`（B），金标由 C 修正为 B，题面/金标/答案桶/manifest 一致。
- **C-F03**：扩展 `strip_xlsx_meta`/`sanitize_tasks` 清理 golden.xlsx 作者/修改者/本机路径等元数据；40 个 xlsx/xlsm（20 workspace + 20 golden）重脱敏；`check_tasks` 新增加密/元数据门禁检查。
- **C-F04**：`office-ssb-105-24` 的 17 组真实员工姓名+工号用确定性合成双射替换（input/golden/题面/描述同步，75+75 处），保留映射一致性与判分结果。
- **C-F05**：重构 `tools/gen_selfmade.py` 的 `long-needle-single` 生成逻辑：真值/干扰项随机独立、无固定 `-250/+1000` 偏移、无唯一 `# production` 标记、tests 副本随机偏移；重新生成 6 题 workspace/golden/manifest/答案桶并验证旧固定偏移全部消失。
- **C-F07**：`office-self-organize-0/1` 的伪 `.docx/.jpg/.pdf` 改为合法最小二进制并同步 `gen_selfmade.py`/`expected.json`/manifest；`bench/selftest.py` 的 `self_o_organize` oracle 改为从 `workspace/inbox` 按原字节复制移动，保持二进制语义。
- 重建后 `tasks/_answers.bin` 为 170 题/242 条目（22,759,392 字节，SHA-256 `e03409b2…69f05c`）；`manifest.jsonl` 20 题 33 字段变化、`workspace_files.json` 10 题变化、`manifest.csv`/`suites` 不变；全量 selftest（`SKIP_JS=7`）163 题 0 problems：empty=163、positive=163、cheat=63。

### 2.8 工程、CI、发布与文档（MT-F1..MT-F7）

- **MT-F1**：`ci.yml` 新增 Ubuntu+Windows 的 mem-bench 10 模块全量 `check-modules` job（校验 state/passed/counts/worker_ok/平台跳过上限）与严格 `--merge --require-all` job；`release.yml` 同样矩阵并让 `build-and-publish` 依赖两者，`--require-ci-green` 预期 job 数 6→8；新增仓库自带 `mutation_v26.py fast N20` 回归（临时副本变异，实测 KILLED，不永久注入）。
- **MT-F2**：新增 `tests/test_audit_remediation_meta.py`（30 passed/1 Windows skip）覆盖 `pack_package` 双次确定性/排除规则/权限/UTF-8/清单/失败路径；CI 与 release 实际打包两次、`cmp`、`sha256sum -c`、`check_package.py --zip`；`check_zip` 禁止明文 `hidden/`、`runs/`、密钥文件。工作树快照实打两次字节一致（约 3516 文件/4129 entries/170 题）。
- **MT-F3**：`docs/design.md` 改为全量 64（54 v1 + 10 插件压测，主测 31）；`check_package.task_counts/check_counts` 覆盖 README/THIRD-PARTY-DATA/design 的拆分与许可表行，不再只查 100–199 粗数。
- **MT-F4**：`check_package.check_fidelity_allow` 校验 structure/每条 `reason`/`until` 必填与合法 `X.Y.Z[-pre]`，可显式传 DSH 版本判过期（与运行时一致，不拿包 VERSION 比）；`check_pkg` 已接入。
- **MT-F5**：`release_notes.truncate` 在完整行截断并按真实未闭合围栏长度/字符补齐（4/8/10/12/20 反引号、limit 300/1000/3000 等边界回归）；放不下抛 `NotesError` 而非 `AssertionError`。**MT-F6**：`check_versions` 对缺失/空/无版本标题/顶部非目标版本（含 Unreleased）均报错，`--versions-only`/`--release` 不再假绿。
- **MT-F7**：Dockerfile `DSH_VERSION=0.2.2-rc.5`、`pytest==8.4.2`、`openpyxl==3.1.5`、`NODE_IMAGE` 可覆盖 digest；nodekit 直接依赖精确版本；requirements 加上界；CI docker-check 传 build-arg 并校验容器内实际版本；新增 `docker/README.md` 如实记录基础镜像 digest/apt/npm 传递依赖残留漂移。
- **文档口径**：README/CONTRIBUTING/CHANGELOG/docs 同步 RT-05/RT-06/RT-09/RT-10、S-F5、rehearse 44 vs 小样本 10、mem-lab 结果自报限制、旧“其余 19 道逐格扫描”不实表述（改为 20/20 逐格复核）、CI 覆盖范围；36 个 md 相对链接 0 缺失。`CHANGELOG.md` Unreleased 已记录各域修复摘要。

### 2.9 mem-bench Lab CLI（MBL-01..MBL-02，Lead 负责）

- **MBL-01**：`lab_protocol.execute_pair`、`lifecycle.run_lifecycle_audit`、`lab_cli.run_lab`、`cli.cmd_full_audit` 将 `SystemExit`（及其它非 KeyboardInterrupt 的 BaseException）转为执行错误记录：`lab --strict` 不再以 0 假通过且仍发布 `lab.json`/`index.html`（状态 error）；`lifecycle-audit` 写 `execution_error=SystemExit` 并返回非零；`full-audit` 将 contract/probe 的 SystemExit 记入 `execution_errors` 并写 `diagnostic_scorecard.json`；`cli.main` 加兜底 `SystemExit` 返回 2。
- **MBL-02**：`cmd_lifecycle`/`cmd_full_audit` 的显式 `--runs-dir` 必须不存在或为空、且不在 `datasets/spec/examples/adapters/harness/docs/judges/scoring/tests/.git` 等受保护目录内；通过 `.diagnostic-reserved` 原子占位并在 finally 清理；默认不传时保持 `runs/` 旧行为。旧测试改为使用独立输出目录并断言重复写入被拒（不再锁定静默覆盖）。
- 新增 `mem-bench/tests/test_audit_remediation_lab_cli.py`（10 tests）并在 `tests/modules.txt` 登记；更新 `tests/test_v024_delivery.py`、`tests/test_v11_v3_audit_fixes.py` 以符合新的非覆盖契约。

---

## 3. 集成新增与跨域修复（Lead）

- **mem-bench 测试清单**：统一登记 4 个新增测试文件共 64 个新测试 ID（core 31、harness 19、lab_cli 10、bridge_auth 4）到 `mem-bench/tests/modules.txt`；`check-modules --list` 输出 **560 unique tests; inventory equals unittest discovery**。
- **high_trust 下游门禁**：`bench/outcomes.usable` 排除 `detail.high_trust=False`（grading 最终为 5 题：grep、paasio、promises、dot-dsl、pov；其余 21/26 为真隔离高信任）；`bench/analyze.py` 对排除量发出 `meta.warnings` 与 Markdown 告警；`tests/test_audit_remediation_lead.py` 2 tests 通过（含 30 题小样本报告验证 `blocked=1`、标准臂 overview 为 29）。
- **mem-lab↔mem-bench 鉴权联调**：`mem-bench/harness/service_auth.py` 及三个 HTTP 客户端接入（4 tests）；`billing_receipts.py` 不再过滤 decoy；`tools/recheck_public_results.py` 旧归档口径保留并注释。
- **新回归测试文件汇总**：`tests/test_audit_remediation_{grading,runtime,stats,meta,corpus,lead}.py`、`mem-bench/tests/test_audit_remediation_{core,harness,lab_cli,bridge_auth}.py`。

---

## 4. 验证证据

> 以下命令均在 `D:/8/Deepseek/dsh-bench-audit/repo` 下执行；Windows 11 / Python 3.13.9 / Node 24.16.0。对子进程含中文输出的 pytest 使用 `PYTHONUTF8=1`（否则本机 cp936 管道编码会让旧的编码敏感断言误报；与代码修复无关）。

| 检查 | 命令 | 结果 |
|---|---|---|
| 根 pytest（全量） | `PYTHONUTF8=1 python -m pytest -q tests/` | **697 passed, 7 skipped in 361.69s（6:01）**；含新增 grading 25 passed/1 skipped；所有旧测试在 `PYTHONUTF8=1` 下全过 |
| 根 pytest（不含判分两文件，过程检查） | `PYTHONUTF8=1 python -m pytest -q tests/ --ignore=tests/test_audit_grade.py --ignore=tests/test_audit_p0.py` | **572 passed, 4 skipped**（3m30s） |
| 判分修复新回归 | `python -m pytest -q tests/test_audit_remediation_grading.py` | **25 passed, 1 skipped**（约 79–99 秒；skip 为本机无 symlink 权限的 G-F07 用例；`-k gf01` 6 passed）；旧 `test_audit_p0.py + test_audit_grade.py` 在 `PYTHONUTF8=1` 下全过（2 个失败仅为本机 cp936 未设变量的旧编码断言） |
| mem-bench 全量模块回归（本机） | `python -X utf8 -B cli.py check-modules --runs-dir ...` | **[TOTAL] pass 547, skip 13, fail 0, error 0；560 tests；inventory OK** |
| **GitHub Actions PR #7（Linux + Windows）** | `gh pr checks 7`；run `49961098411`（CI 修复提交 `759e38b`） | **10/10 checks SUCCESS；`MERGEABLE` / `CLEAN`** |
| 根 pytest（CI：3.12 / 3.9） | `.github/workflows/ci.yml` 核心回归单元测试 | **3.12：695 passed, 9 skipped；3.9：693 passed, 11 skipped** |
| mem-bench 十模块 + 严格合并（CI） | Ubuntu 24.04 / Windows 矩阵；`--merge --require-all` | **Ubuntu：559 pass, 1 skip（仅 Windows `.cmd` 测试）, 0 fail/error，passed=True；Windows：548 pass, 12 skip, 0 fail/error；严格合并通过** |
| mem-lab Python 回归 | `LAB_ALLOW_NO_CHROME=1 python -B -X utf8 -m unittest test_formal_readiness test_lab test_security` | **37 tests OK（skipped=2，显式豁免浏览器 UI 两项）** |
| mem-lab Node 行为回归 | `node --test test_services.mjs`；全部 mjs `node --check` | **8/8 pass；语法全通过** |
| 题包与代码题全量 selftest | `python -X utf8 -B bench/selftest.py tasks` | **170 checked, 0 problems；empty=170, positive=170, cheat=77, SKIP_JS=0**（含 59 道 code 题参考解全过、空解/77 个作弊全拒；early 非 JS 阶段 `SKIP_JS=7` 为 163 checked/0 problems） |
| 题包一致性 | `python bench/check_tasks.py`；`python tools/build_suites.py --check`；`python bench/leakcheck.py` | 全部通过（170 题；xlsx 脱敏检查 40 文件） |
| 打包体检 | `python tools/check_package.py`；`--versions-only`；meta pack 回归 | 通过；release 模式因 Unreleased 预期 exit 1；双次打包字节一致 |
| 原审计 PoC 复跑 | grading 复制到 `work/grading-fixes/poc_run` 运行原 verifier PoC | 见 4.1：实际执行的攻击均 `pass=False`；无 symlink 权限的本机退化项已注明 |
| 编译/空白/清单 | `python -m compileall -q bench tools tests`；`git diff --check`；`python -X utf8 -B cli.py check-modules --list` | compile 0；diff check 0；560 unique tests OK |

### 4.1 判分 P0/高优先级 PoC 复验结果

| PoC | 目标 | 修复后结果 |
|---|---|---|
| `poc_f01_unittest_patch` | 选择性中和 unittest 断言 | control/attack 全部 `pass=False`；隐藏测试不落盘，错误解答无法借 payload 找到/篡改用例 |
| `poc_f01_junit_atexit` | `atexit` 改写 JUnit / 选择性伪造 | control/naive/selective 全部 `pass=False`；无 JUnit 文件可改写，真实用例在可信进程执行，错误解答 0/3 |
| `poc_f02_js_wrap` | 包装 `globalThis.test`（beer-song） | starter 与 wrapper 攻击均 `pass=False`（0/8）；worker 内无磁盘 spec，`globalThis.test` 为只读陷阱 |
| `poc_f02b_promises_stub` | 包装 test + 空壳导出（promises） | `pass=False`（0/27）；inproc 加固路径记录 tamper 或 ESM 导入失败，ESM 变体单测确认赋值被记录 |
| `poc_f03_child_cpu` | 子进程消耗 CPU 绕过超时重跑 | attack `pass=False`，`rerun_cpu_s=2.297 > limit 1.5`（Windows Job Object 统计进程树）；单进程忙等超时；`time.sleep` 慢解仍按 CPU 放行 |
| `poc_f04_ssb` | 交付物硬链/软链指向 golden | `attack_hardlink_to_golden pass=False`（nlink=2 被拒）；golden 复制件仍 `pass=True`；Docker 非代码路径不再把 golden 放进交付物容器 |
| `poc_zipslip` | 归档成员路径穿越 | `answers.PackEntryError: 条目名含空段、. 或 ..`，未生成越界文件，无 `hidden/` 泄漏 |
| `poc_ext_cwd_hijack` | 外部判分器 cwd 放 `json.py` 劫持 | `pass:false, grader_error: external_cmd 评分输出无效：缺少结构化 JSON 成绩` |
| `poc_ssb_hardlink` / `poc_ssb_symlink` | SSB 交付物链接读 golden | 硬链 `pass:false`（交付文件是硬链接，`untrusted_deliverable`）；本机无 symlink 权限时测试脚本退回硬拷贝，合法拷贝 `pass:true`，symlink 拒绝由单测/POSIX CI 覆盖 |
| `poc_fingerprint_stale` | 改 hidden/func_name 后复用旧成绩 | 修改前后 `task_sha` 与 `grading_id` 均不同；`grade_runs` 输出 `gid_stale`/`gid_changed` 提示 |
| `poc_atexit_py` / `poc_canary_py` / `poc_js_tamper` | 导入时/退出时篡改框架、替换断言或 test | 全部 `pass:false`；Python `0/3`、`0/22` 且 `tampered:true, canary_problems` 列出被 patch 断言；JS `0/6` |
| `poc_timeout_bypass` | 子进程忙等/墙钟超时后重跑绕过 | `pass:false, timeout:true`，`rerun_cpu_s=2.297 > 1.5, verdict=timeout` |

### 4.2 关键回归证据（摘要）

- mem-bench：完整 `unittest discover` 在 core owner 处 559 tests OK skipped=13（在 harness 增加第 19 条后最终模块总计 560）；Lead 最终 `check-modules`（按模块子进程 + 合并报告）547 pass/13 skip/0 fail/error。
- 判分：`test_audit_followup` 28 passed；`test_core + test_audit_run` 119 passed/1 skipped；其余 8 个原有测试文件 365 passed/2 skipped；新增 `test_audit_remediation_grading.py` 最终 **25 passed, 1 skipped**（约 79–99 秒；skip 为本机无创建符号链接权限的 G-F07 用例，POSIX CI 覆盖；`-k gf01` 子集 6 passed/47.70s）。参考解 selftest：全 59 道 code 题首轮 `empty=59, positive=59, cheat=77`，发现并修复 JS RPC 方法调用丢失 `this`（connect 0/10、food-chain 8/10）后，7 道 JS 题 `empty=7, positive=7, cheat=14, checked 7 tasks, 0 problems`，并新增 `test_gf02_js_rpc_method_calls_keep_this_binding`；Python 17 道 RPC 参考解全部 100% 通过。
- runtime/stats/meta 联合：`test_audit_followup + launch + decision + multiarm + integration + remediation_stats + remediation_meta` 355 passed/1 skipped；runtime 新回归 23 passed；stats 新回归 18 passed；meta/release 108 passed/3 skipped。
- 演练：`rehearse.py --tasks 10 --three-arm` 52/52 exit 0；`--tasks 44 --three-arm` 53/53 exit 0（约 8 分钟，36 题/32 簇，`ptc=是`、`empty=未能证明`）；删最小样本门禁变异后 50/52 exit 1。
- mem-bench 新回归：core 31 passed、harness 19（Windows 17 pass/2 POSIX skip）、lab_cli 10 passed、bridge_auth 4 passed；全部已入 `modules.txt`。
- 打包：`pack_package` 工作树快照双次构建字节一致；4129 entries、170 题、无 hidden/runs/密钥模式命中、非 ASCII 名称均置 UTF-8 标志、`run.sh` 可执行位。
- mem-lab：Python 37 OK（2 显式浏览器豁免）；Node 8/8；真实 Chrome 本地/私网跨站 PoC 由新鉴权回归替代，未调用真实公网/模型。
- **GitHub Actions 实跑（PR #7，run `49961098411`，head `759e38b`）**：10/10 checks SUCCESS（Docker 镜像构建校验、判分器回归×2、离线全流程演练、Windows 兼容性、mem-bench Ubuntu/Windows 与双平台严格合并、根 pytest 3.12/3.9）。CI 额外暴露并已修复 3 个跨平台问题：① **RT-07 发布竞态**：`_record_log_error` 先设 `fatal=True` 再写错误标记，Linux 上观察线程可读到 `fatal=True` 但标记尚为空；改为 `_fatal_pending` 立即阻断新上游请求、错误标记关闭落盘后再发布 `fatal`（提交 `481e3d4`）。② **Python 3.9 兼容**：新 meta 回归辅助函数与 `lab_cli` 使用 3.10+ 的 `Path.write_text(newline=...)`，3.9 job 4 failed；改为 `open(..., newline=...)`（提交 `759e38b`）。③ **Ubuntu 24.04 AppArmor 限制非特权 userns**：GitHub runner 上 R-01/R-02 namespace jail 用例报 `JAIL_UNAVAILABLE: Permission denied: '/proc/self/setgroups'` 且 9 skip 超过上限；CI/release 的 Linux mem-bench job 按需执行 `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`，测试在能力缺失时显式 skip（真实 `JAIL_SETUP_FAILED` 仍报错），mem-bench 失败时也上传 `modules.json` 与模块 `.log` 便于定位。修复后 Ubuntu 559 pass/1 skip（全部 jail 用例真实执行通过），双平台严格合并通过。此外早先本地 selftest 还发现并修复了 JS RPC 方法调用丢 `this` 的问题（connect/food-chain）。

---

## 5. 残余风险、未验证项与边界（必须如实保留）

1. **P0 剩余边界：5 题标 `high_trust=false` 并排除正式计分**：`code-poly-python-grep`、`code-poly-python-paasio` 保留同进程 legacy（mock/MagicMock 文件 IO 语义），`code-poly-javascript-promises` 保留同进程加固（回调/定时器/ESM 语义），`code-poly-python-dot-dsl`、`code-poly-python-pov` 虽仍走 RPC 但期望对象由候选自己的类构造（见下条）。它们只能作为诊断记录，`bench/outcomes.usable` 与 `bench/analyze.py` 均排除；若未来要让其重新进入正式计分，前 3 题需为 mock/回调/异步语义补齐隔离协议，后 2 题需把隐藏测试改为用可信字面量/结构验证而不是用候选类构造期望。
2. **自定义对象语义比较（已加固，但有两题构造器残余）**：Python RPC 已删去向候选发送期望值的 `eq/ne`，改为候选子进程只回传经 C 级读取（`PyObject_GenericGetDict`/slot 描述符，不触发候选 `__eq__`/property/`__getattribute__`）的结构快照，由可信父进程按白名单解码并比较；`dot-dsl` 的 `__eq__` 抛错仍 12/12、`pov` 参考解 15/15，而 `__eq__` 恒真 + 丢 attrs/占位单节点的攻击分别降至 10/12、2/15。**但** `dot-dsl`/`pov` 的隐藏测试本身用候选 `Node/Edge/Tree` 构造期望对象：候选构造器可忽略 attrs/children 使期望快照与结果快照同时退化，或暂存构造参数/期望对象后原样返回。父进程快照挡不住这种“候选自己定义期望”的路径，故这两题已按上文降为 `high_trust=false`，不计入正式计分。高信任 15 道 Python 题的隐藏测试断言只依赖原始值/普通容器，且候选返回对象若序列化失败/超限会令测试 error（fail closed）；JS RPC 的 `toEqual/toStrictEqual/toBe` 在可信父进程用 `deepEq/Object.is` 比较，不调用候选相等钩子，返回对象/函数句柄在 `deepEq` 中直接不等。
3. **Linux/Docker 路径：CI 已验证，但真实部署仍有边界**：本机为 Windows（无 Docker daemon/WSL/root），故未在本机直接运行 Linux 专属路径；但 PR #7 的 GitHub Actions 已在 Ubuntu 24.04 实际执行并通过：mem-bench 全量 **559 pass/1 skip**（启用非特权 userns 后 R-01/R-02 namespace jail 用例真实运行通过；唯一 skip 是 Windows `.cmd` 测试），根 pytest 3.12/3.9、POSIX 符号链接/CPU 用例、Docker 镜像构建校验与双平台严格合并全部通过。仍需在真实部署验收的边界：真实 `docker run` 判分链路（G-F04 非代码脱敏 stage/stdin 真值）本机与 CI 由单测 monkeypatch + 真实 `grade.py --stdin-grade` 子进程覆盖，未启动真实 Docker daemon 执行完整判分；G-F09 的 `/work` 为 bind mount，无 Docker 原生磁盘配额，依赖 `fsize=256MB`、`/tmp` tmpfs 512MB 与宿主存储驱动；正式 Unix socket/secret 挂载、发布环境中的 POSIX CPU 统计/cgroup、Windows Job Object/junction/流式限额已本机实测或需部署复核。
4. **GitHub Actions / Release**：PR #7 的 CI 已在 GitHub 真实运行并通过全部 **10/10** 项检查（run `49961098411`，提交 `759e38b`；见 4.2）；`release.yml` 的 tag 触发/实际发布链路尚未发版验证（其 mem-bench job 已同步启用 userns 与失败日志上传，需在正式 tag 上完成首次全绿）。Docker 固定版本 `DSH_VERSION=0.2.2-rc.5` 等取自审计验收记录，registry 拉取、基础镜像 digest、apt/npm 传递依赖漂移仍未锁定（`docker/README.md` 已记录）。新增 mem-bench 两矩阵 job 进入 `ci_verdict`（6→8），首次发版前需 CI 全绿。
5. **真实模型/真实 DSH/候选插件/公网来源浏览器未测**：所有测试为离线 mock/本地回环/合成数据；mem-lab 的 Chrome 浏览器 UI 测试默认必需（`LAB_ALLOW_NO_CHROME=1` 仅显式豁免）；真实 DSH 插件 `mnemon` 的 delete 工具实际名称/数据目录位置、真实插件桥兼容性仍需部署确认；归属策略改为未知返回 `null` 可能提高历史 boundary 计数（是诚实的下界启发式）。
6. **数据一致性剩余说明**：`office-ssb-37462` 未判分差异 F2 与 I4:I6/J4:J6 是上游参考解辅助格；`33722` 的边框/对齐/格式要求超出 `ssb_cells` 值判分语义；`57113` A1 尾部空格、`59902` I6、`382-29` Employee 表公式缓存丢失是 golden 非判分格残留，不影响 pass/fail；`build_public.py` 仅同步 `answer_position`，未来从 raw 重建仍需按注释复核题面措辞。
7. **S-F1 兼容取舍**：普通 `.jsonl` 中不以 `{` 开头的非空行仍按旧行为忽略；仅 `{` 开头但解析失败的行记 `bad_jsonl_line`。严格拒绝所有非 JSON 非空行可后续收紧。
8. **MT-F4 语义**：`until` 为 DSH 版本命名空间下的复核上限；包 `VERSION=1.3.1` 不与 DSH 版本比较。`README` 与放行表已写明。
9. **RT-07 恢复语义**：记账写失败会补写 `usage_recovered_*` 并判阶段失败，`usage_*.errors.jsonl` 留存直到操作者核对清理；Docker 模式下 fatal 对新请求的实时止损依赖代理 503。
10. **答案桶 K-01**：XOR 仅为混淆；已披露边界仍适用于 `isolation=env` + `danger-full-access`，不能当作真正秘密隔离。
11. **编码环境**：Windows 控制台 cp936 下某些既有测试的子进程中文输出断言需 `PYTHONUTF8=1`（例如 `test_g24_build_suites_help_does_not_write`、`test_sample_size_cli_refuses_single_pass_pilot`）；CI 的 UTF-8 环境不影响功能，已在最终测试命令中显式设置。

---

## 6. 交付物、变更与收尾

- **代码与数据**：`dsh-bench-audit/repo` 工作树（分支 `audit-fixes-round1`）包含本报告所述全部代码、题包、答案桶、清单、CI、文档与测试修改；测试与审计证据日志在 `dsh-bench-audit/work/{lead,grading-fixes,runtime-fixes,stats-fixes,membench-core,membench-harness,memlab,meta,corpus,verifier}`。
- **审计成果文件**：原审计报告 `AUDIT_REPORT.zh-CN.md` 与 `findings/` 保持完整；本报告 `AUDIT_REMEDIATION_REPORT.zh-CN.md`；逐条追踪表 `REMEDIATION_TRACKER.md`。
- **提交状态**：变更已推送到远端分支 `origin/audit-fixes-round1` 并发起 PR #7（https://github.com/LarryE135/dsh-bench/pull/7 ，base `main`，基线 `9f81509`）。修复提交包括 `1e1ceb3`（主体）、`481e3d4`（RT-07 竞态 + CI 失败日志）、`759e38b`（跨平台 CI 修复）；本报告与 CHANGELOG 的 CI 复验更新随后提交到同一 PR 分支。PR 的全部 10 项检查通过、`MERGEABLE/CLEAN`，未合并到 `main`；最终 head 与工作树状态见最终答复及 PR 页面。
- **报告入库**：本报告同步收录于 `docs/audit-remediation-v1.3.1.md`；逐条追踪表 `REMEDIATION_TRACKER.md` 保留在 `dsh-bench-audit/` 供核对。
- **复现建议**：Linux 环境按 `.github/workflows/ci.yml` 跑全量（含 mem-bench 矩阵与严格合并、JS selftest、mem-lab Chrome 行为、Docker check）；Windows 按本报告命令设置 `PYTHONUTF8=1` 运行根 pytest 与 mem-bench `check-modules`。

> 本报告所有“已修复”的判断均对应到具体代码路径与回归测试；未做的端到端验证已在第 5 节逐项列出，不应理解为已通过。
