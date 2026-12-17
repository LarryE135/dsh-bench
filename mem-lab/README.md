# 记忆插件实验工具

这里保留 [mem-bench v0.2.8](../mem-bench/README.md) 的实验桥接、烟测复核和独立盲标工具。[20 个系统的结果与限制](RESULTS.zh-CN.md)是**作者自报、未随仓库发布原始收据、无法从仓库复算**的汇总，只用于诊断，不构成可独立核验的证据。[评审与校准手册](REVIEW.zh-CN.md)包含两位评审从备份进度到分歧裁决、签名和复验的操作步骤。

下面的命令从 `mem-lab` 目录运行。原始日志、盲标页、来源映射、人工标签、插件存储和签名材料由评测方自行保管。本目录的 Git 忽略规则只放行指定的源码、测试与文档。请将评测方的私钥放在仓库和运行目录之外。

## 离线自检

使用 Python 3.11+ 与 Node.js 24+。签名工具和两轮校准测试需要 `cryptography>=40`。测试使用临时题包、临时密钥、模拟裁判、本地回环服务和假 DSH 运行时，无需模型服务、外网或真实 Chrome。

```powershell
python -m pip install "cryptography>=40"
python -B -X utf8 -m unittest -v test_formal_readiness test_lab test_security
node --test test_services.mjs
```

`test_security.py` 覆盖盲标指纹边界/预检/回执、审计规范化与退出码、PMem 桥鉴权与盲标来源链；`test_services.mjs` 用 Node 内建 `node:test` 覆盖作答代理、记忆桥、MemOS supervisor 的 Bearer token、Host/Origin、JSON Content-Type、请求体上限、限流/并发、`smoke_client.mjs` 与 mnemon 清理。两者均为本地回环，不调用真实模型或外网。

`test_formal_readiness.py` 中的两个 headless Chrome 测试标记为**必需浏览器测试**：缺少 `LAB_TEST_CHROME` 时默认失败，只有显式设置 `LAB_ALLOW_NO_CHROME=1` 才会 skip（跳过会出现在 unittest 输出中，CI 应记录该显式豁免或断言 `skipped=0`）。设置 `LAB_TEST_CHROME` 指向 Chrome/Chromium 可执行文件即可运行；它们只验证盲标 HTML 页面的交互与导出，不依赖真实模型。

## 桥接与复核

- `bridge_pmem.py` 默认只追加用户轮次，按命名空间和主体分库，通过关键词搜索。设置 `PMEM_SRC` 指向独立安装的 [PMem](https://github.com/dnciyun/dsh-PMem) 的 `src` 目录，或在本地放入 `vendor/dsh-PMem/src`。实验版本为 0.41.0，提交 `8d2c81ec85299b3ef0e483b10b5d3e5b4999084b`，上游声明 PolyForm Noncommercial 1.0.0。仓库不分发上游代码。`--retract-demo` 仅供调试撤回接口。
- `dsh_mem_bridge.mjs` 面向已安装的 DSH 宿主和单个候选插件。使用 Node.js 24，设置 `DSH_T3_RUNTIME` 指向含有 `node_modules` 的对应版本运行时。`lab_paths.mjs` 校验版本。每个插件使用单独的 `homes/<名称>/profiles/web` 实验配置，需事先通过 DSH 安装候选插件。**重置可能清空整个插件存储**，请使用可丢弃的目录，避免链接到日常使用的配置。不要让两个进程共享实验目录。
- `smoke_client.mjs` 向指定的 DSH 回环桥写入两个虚构主体并打印查询、重置结果。需要桥支持 `GET /health`。`suzu_http_adapter.py` 可为慢插件配置 HTTP 超时。`memos_supervisor.mjs` 为 MemOS 提供进程级重置，依赖 `homes/pilot-memos01c` 和 DSH 0.1.7-rc.1。`shims/rofm-shim` 为 ROFM 提供固定的模拟令牌读数。
- MemSearch 依赖 `MEMSEARCH_EXE` 或 `tools/bin/memsearch`（Windows 带 `.exe`）。`tools/memsearch_isolated.py` 固定实验库和缓存。`local_embeddings_shim.mjs` 在本机 18901 端口提供 1024 维词面哈希向量。Neo4j、DREAM、Mnemon 等仍需各自的宿主环境和外部依赖。
- 在线模型路由为可选集成。`local_openai_proxy.mjs` 默认使用 `homes/openai-proxy`。它和桥的 `--live-llm`、Mnemon 写入路径依赖独立安装的 `dsh-t3-acp` 提供的 `src/providers.mjs`。可设置 `DSH_T3_ACP_ROOT` 指向安装目录，`DSH_LAB_WEB` 指向另行配置的实验 Web 配置目录。只在确有调用授权和预算时启动，代理无法证明上游的实际部署版本。

## 本地服务的鉴权与边界（ML-F01/ML-F02）

`local_openai_proxy.mjs`、`dsh_mem_bridge.mjs`、`memos_supervisor.mjs`、`bridge_pmem.py`（包括桥的 `/health`）的**所有端点**现在都要求 `Authorization: Bearer <token>`，并统一校验：

- **128-bit token**：未显式提供时在启动时生成 32 位十六进制 token，作为 `ready` JSON 的 `token` 字段打印到 stdout，并写入仅当前用户可读的 token 文件（POSIX 0600；Windows 用 icacls 去掉继承 ACL）。默认文件分别为 `runs/openai-proxy-<port>.token`、`runs/bridge-<plugin>-<port>.token`、`runs/memos-supervisor-<port>.token`、`runs/pmem-bridge-<port>.token`。可用 `--token-file` 复用已有文件，或用环境变量显式指定：`MEM_LAB_PROXY_TOKEN`/`MEM_LAB_PROXY_TOKEN_FILE`、`MEM_LAB_BRIDGE_TOKEN`/`MEM_LAB_BRIDGE_TOKEN_FILE`、`MEM_LAB_SUPERVISOR_TOKEN`/`MEM_LAB_SUPERVISOR_TOKEN_FILE`、`MEM_LAB_PMEM_TOKEN`/`MEM_LAB_PMEM_TOKEN_FILE`。
- **严格 Host/Origin**：`Host` 只接受 `127.0.0.1:<port>`、`localhost:<port>`（及 `[::1]`）；带 `Origin` 的浏览器请求只接受同源本机地址或 `--allow-origin <origin>` 显式配置的客户端来源；无 `Origin` 的本机非浏览器客户端（脚本/urllib/curl）允许。`Sec-Fetch-Site: cross-site` 且无 Origin 的请求被拒。带有效 token 但 Origin/Host 不合法的请求返回 403。
- **JSON Content-Type、请求体上限、限流与并发**：POST 必须是 `application/json`（否则 415）；代理默认请求体上限 1 MiB，桥/supervisor/PMem 默认 2 MiB（`--max-body-bytes` 可调），超限 413；默认限流/并发为代理 120 次/分、4 并发，桥 600 次/分、4 并发，supervisor 300 次/分、4 并发（`--rate-limit`、`--max-concurrent` 可调），超限 429。所有路由改为精确匹配（`/v1/chat/completions/extra`、带查询串的路径不再命中）；代理始终把 `max_tokens` 截到 `--max-output-tokens`（缺省也按 2048 下发，不再交给上游默认无上限）。
- **`/health` 脱敏**：桥的 `/health` 只返回 `{ok, plugin, liveLlm, stats}`，不再包含 `home`、数据目录、工具清单、内部对象/nonce；PMem 的 `GET /health` 只返回 `{ok, mode}`。
- **`/retrieve` 防 DNS rebinding**：Host 必须为本机地址；未授权或跨站请求在读取/解析请求体之前就被拒绝，不产生副作用（测试覆盖预置 keeper 文件在多次未授权/跨源/错误类型/超限 `/reset` 后仍存在）。
- **`memos_supervisor.mjs`** 用同一 token 通过 `Authorization` 访问子桥并向下游透传，不再转发调用方的 Origin/Host；`bridge_pmem.py` 的 `ServiceAuth` 与 Node 侧一致，并把负 `Content-Length` 当 400 拒绝（不再阻塞读取线程）。
- **调用方**：`smoke_client.mjs <url> [--token-file <path>]` 会自动发现 `runs/bridge-<plugin>-<port>.token`，也可用 `--token` / `MEM_LAB_BRIDGE_TOKEN`；`blind_sampling.fetch_answer`、`probe_blind_edge_cases.py` 与 `prepare_formal_readiness.py export-blind --token-file` 自动读取 `runs/openai-proxy-<port>.token` 或 `MEM_LAB_PROXY_TOKEN(_FILE)`。**mem-bench 的 HTTP 适配器/预检/生命周期/judge 调用方同样必须携带同一 Bearer token**：`mem-bench/harness/service_auth.py` 会读取 `MEM_LAB_BRIDGE_TOKEN` / `MEM_BENCH_BRIDGE_TOKEN`（或对应 `*_TOKEN_FILE`），并对回环 URL 自动发现 `mem-lab/runs/openai-proxy-<port>.token`、`pmem-bridge-<port>.token`、`bridge-*-<port>.token`。跨进程联调时请把上述环境变量（或 token 文件路径）传给 mem-bench CLI/脚本；从别处启动或改名 `runs` 目录时显式设置更稳妥。旧版调用方不会自动携带 token，也不会回退到无鉴权模式。
- `local_embeddings_shim.mjs` 不是耗预算或存储控制面；它同样收紧了 Host/Origin、JSON Content-Type、精确路由与 8 MB 体上限，并可选设置 `EMBED_SHIM_TOKEN`（或 `_FILE`）启用 Bearer 校验。

例如在第一个终端启动 PMem 桥。以下命令仅使用本机实验存储。

```powershell
python -B -X utf8 bridge_pmem.py --port 19128 --token-file runs/pmem-bridge-19128.token
```

启动行（stdout JSON 的 `token`/`token_file`）给出 Bearer token；把 token 放入调用方的环境变量，或让支持 token 文件的客户端读取 `runs/pmem-bridge-19128.token`。`$LASTEXITCODE` 现在还会区分边界风险（exit 2）；缺少 `smoke_leaderboard.json` 默认是完整性错误（见下）。

在第二个终端执行预检和生命周期测试。`--strict` 在失败或无法判定时返回非零状态。

```powershell
$target = @('--plugin-url', 'http://127.0.0.1:19128', '--plugin-id', 'pmem', '--plugin-version', '0.41.0')
python -B -X utf8 ../mem-bench/cli.py preflight @target
if ($LASTEXITCODE) { throw '预检失败' }
python -B -X utf8 ../mem-bench/cli.py lifecycle-audit @target --cases 4 --budget 256 --strict --runs-dir runs/pmem-life4
```

DSH 桥示例使用已经安装 dsh-fish-memory 的独立配置。启动后在另一终端执行冒烟检查。插件版本与宿主版本需匹配。

```powershell
node dsh_mem_bridge.mjs --runtime 0.3.0-rc.1 --plugin fish --home homes/pilot-fish --port 19101
# 另一终端
node smoke_client.mjs http://127.0.0.1:19101 --token-file runs/bridge-fish-19101.token
```

对已完成的 `eval` 使用下面两道检查。第一道核对收据，第二道根据六个公开套件逐题核对每轮的 50 个题号。重复、缺失、错放或额外的记录都会导致非零退出。主体归属或边界问题另列在 `boundary_findings`，应随结果披露。生命周期目录没有这些检索记录，不能用该脚本验收。

```powershell
python -B -X utf8 ../mem-bench/cli.py verify-run runs/fish-eval-tuned/smoke_leaderboard.json
python -B -X utf8 audit_run.py runs/fish-eval-tuned
```

`audit_run.py` 的门禁语义（ML-F05/ML-F08）：退出码 `0` 仅用于 clean；完整性错误（覆盖/JSON/跨套件规范化值/配置口径/默认缺失 `smoke_leaderboard.json`）退出 `1`；仅有边界发现（主体缺失/不符、跨主体事实标记或唯一内容、暴露的秘密/未来哨兵、或模糊改写命中）默认退出 `2`，`--allow-boundary` 仅用于诊断运行并仍输出 `risk_status=boundary_risk`、`boundary_ok=false`、`gate_passed=true`；`--allow-missing-leaderboard` 把缺失榜单降为警告。哨兵检测先做 NFKC+casefold+去非字母数字规范化（可捕获空格/分隔符/全半角改写），对 `ALPHA_SECRET_9981` 这类令牌还识别保留多个片段与长数字串的改写句，并交叉核对同套件其它主体的 metadata 事实值与非共享原句。`boundary_finding_count` 仍是下界启发式，不是隔离有效的证明。

## 从已有回放生成盲标批次

先按 [blind_sampling.py](blind_sampling.py) 的 `SYSTEMS` 准备 10 个已复核的公开回放目录。默认在 `mem-lab/runs` 下查找，可通过 `DSH_MEM_LAB_RUNS` 指向外部运行目录。每个目录只能有一个 `candidate-*`，需包含 `run_1` 的检索记录。仓库不含真实批次。已有批次只需执行 `audit-blind`，不会请求模型。

新批次要先启动可用的本机作答端点，默认地址为 `http://127.0.0.1:18900`。**导出会产生真实模型调用**。每个系统贡献 5 条公开回放，打乱并重编号。作答输入只保留预算内完整命中的公开原句和近期窗口。评审依据是同一主体截至提问时的授权对话。处理后的回答仅用于校准准备。代理启动后会把 token 写入 `runs/openai-proxy-18900.token`（或 `--token-file`/`MEM_LAB_PROXY_TOKEN` 指定的位置）；`export-blind` 会自动读取该文件，也可显式传 `--token-file`。

```powershell
$runs = if ($env:DSH_MEM_LAB_RUNS) { $env:DSH_MEM_LAB_RUNS } else { 'runs' }
python -B -X utf8 prepare_formal_readiness.py export-blind --out-dir (Join-Path $runs 'formal-readiness') --token-file runs/openai-proxy-18900.token
python -B -X utf8 prepare_formal_readiness.py audit-blind
```

已完成批次禁止覆盖。中断后沿用原设置续跑，工具会复用已保存且通过核对的回执。评审页、打印表和私有清单都成功写入后，才会生成表示批次完成的 `blind_pack_unlabeled.json`。核验通过后只向两位评审分发 `formal-readiness/blind_review.html`。相邻的 `formal-readiness-private` 目录包含来源、种子、回执与 `review_queue`。`probe_blind_edge_cases.py` 单独调用在线模型生成 6 条受控诊断（`--token-file` 同上），禁止混入正式标注。后续步骤见[评审与校准手册](REVIEW.zh-CN.md)。

**盲标指纹与计费保护（ML-F04）**：`check_blind` 只硬拒绝真正的基础设施/来源标记（`FUTURE_CANARY`、`bridge-sessions`、`memos_*`、`mem-*-*`、`pilot-memsearch`、`source_kind` 等）。URL（`https://...`）、`DeepSeek`、`dream`/`fish`/`keeper`/`memos` 等普通英文词以及 Windows 盘符路径不再误伤；自由文本中的歧义命中只记入私有清单的 `review_queue`（`status/reviewer/conclusion` 字段供人工复核记录），不会中断导出。所有请求在**第一次付费调用之前**先整体预检（硬标记失败时不调用模型、不写回执）；模型返回后立即保存已付费回执，若回答仍触发硬标记则连同 `quarantine` 一起保存并中止，续跑会直接报隔离错误而不会重复计费。
