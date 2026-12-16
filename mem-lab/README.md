# 记忆插件实验工具

这里保留 [mem-bench v0.2.8](../mem-bench/README.md) 的实验桥接、烟测复核和独立盲标工具。[20 个系统的结果与限制](RESULTS.zh-CN.md)只用于诊断。[评审与校准手册](REVIEW.zh-CN.md)包含两位评审从备份进度到分歧裁决、签名和复验的操作步骤。

下面的命令从 `mem-lab` 目录运行。原始日志、盲标页、来源映射、人工标签、插件存储和签名材料由评测方自行保管。本目录的 Git 忽略规则只放行指定的源码、测试与文档。请将评测方的私钥放在仓库和运行目录之外。

## 离线自检

使用 Python 3.11+。签名工具和两轮校准测试需要 `cryptography>=40`。可选环境变量 `LAB_TEST_CHROME` 指向 Chrome 可执行文件，启用两项独立浏览器测试。测试使用临时题包、临时密钥和模拟裁判，无需模型服务。

```powershell
python -m pip install "cryptography>=40"
python -B -X utf8 -m unittest -v test_formal_readiness test_lab
```

## 桥接与复核

- `bridge_pmem.py` 默认只追加用户轮次，按命名空间和主体分库，通过关键词搜索。设置 `PMEM_SRC` 指向独立安装的 [PMem](https://github.com/dnciyun/dsh-PMem) 的 `src` 目录，或在本地放入 `vendor/dsh-PMem/src`。实验版本为 0.41.0，提交 `8d2c81ec85299b3ef0e483b10b5d3e5b4999084b`，上游声明 PolyForm Noncommercial 1.0.0。仓库不分发上游代码。`--retract-demo` 仅供调试撤回接口。
- `dsh_mem_bridge.mjs` 面向已安装的 DSH 宿主和单个候选插件。使用 Node.js 24，设置 `DSH_T3_RUNTIME` 指向含有 `node_modules` 的对应版本运行时。`lab_paths.mjs` 校验版本。每个插件使用单独的 `homes/<名称>/profiles/web` 实验配置，需事先通过 DSH 安装候选插件。**重置可能清空整个插件存储**，请使用可丢弃的目录，避免链接到日常使用的配置。不要让两个进程共享实验目录。
- `smoke_client.mjs` 向指定的 DSH 回环桥写入两个虚构主体并打印查询、重置结果。需要桥支持 `GET /health`。`suzu_http_adapter.py` 可为慢插件配置 HTTP 超时。`memos_supervisor.mjs` 为 MemOS 提供进程级重置，依赖 `homes/pilot-memos01c` 和 DSH 0.1.7-rc.1。`shims/rofm-shim` 为 ROFM 提供固定的模拟令牌读数。
- MemSearch 依赖 `MEMSEARCH_EXE` 或 `tools/bin/memsearch`（Windows 带 `.exe`）。`tools/memsearch_isolated.py` 固定实验库和缓存。`local_embeddings_shim.mjs` 在本机 18901 端口提供 1024 维词面哈希向量。Neo4j、DREAM、Mnemon 等仍需各自的宿主环境和外部依赖。
- 在线模型路由为可选集成。`local_openai_proxy.mjs` 默认使用 `homes/openai-proxy`。它和桥的 `--live-llm`、Mnemon 写入路径依赖独立安装的 `dsh-t3-acp` 提供的 `src/providers.mjs`。可设置 `DSH_T3_ACP_ROOT` 指向安装目录，`DSH_LAB_WEB` 指向另行配置的实验 Web 配置目录。只在确有调用授权和预算时启动，代理无法证明上游的实际部署版本。

例如在第一个终端启动 PMem 桥。以下命令仅使用本机实验存储。

```powershell
python -B -X utf8 bridge_pmem.py --port 19128
```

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
node smoke_client.mjs http://127.0.0.1:19101
```

对已完成的 `eval` 使用下面两道检查。第一道核对收据，第二道根据六个公开套件逐题核对每轮的 50 个题号。重复、缺失、错放或额外的记录都会导致非零退出。主体归属或边界问题另列在 `boundary_findings`，应随结果披露。生命周期目录没有这些检索记录，不能用该脚本验收。

```powershell
python -B -X utf8 ../mem-bench/cli.py verify-run runs/fish-eval-tuned/smoke_leaderboard.json
python -B -X utf8 audit_run.py runs/fish-eval-tuned
```

## 从已有回放生成盲标批次

[评审与校准手册](REVIEW.zh-CN.md)第 3 节介绍如何用 `experimental_calibration.py` 逐题保存裁判响应，断点续跑并离线复算。实验报告只用于诊断，正式校准和签名步骤见第 4 节。

先按 [blind_sampling.py](blind_sampling.py) 的 `SYSTEMS` 准备 10 个已复核的公开回放目录。默认在 `mem-lab/runs` 下查找，可通过 `DSH_MEM_LAB_RUNS` 指向外部运行目录。每个目录只能有一个 `candidate-*`，需包含 `run_1` 的检索记录。仓库不含真实批次。已有批次只需执行 `audit-blind`，不会请求模型。

新批次要先启动可用的本机作答端点，默认地址为 `http://127.0.0.1:18900`。**导出会产生真实模型调用**。每个系统贡献 5 条公开回放，打乱并重编号。作答输入只保留预算内完整命中的公开原句和近期窗口。评审依据是同一主体截至提问时的授权对话。处理后的回答仅用于校准准备。

```powershell
$runs = if ($env:DSH_MEM_LAB_RUNS) { $env:DSH_MEM_LAB_RUNS } else { 'runs' }
python -B -X utf8 prepare_formal_readiness.py export-blind --out-dir (Join-Path $runs 'formal-readiness')
python -B -X utf8 prepare_formal_readiness.py audit-blind
```

已完成批次禁止覆盖。中断后沿用原设置续跑，工具会复用已保存且通过核对的回执。评审页、打印表和私有清单都成功写入后，才会生成表示批次完成的 `blind_pack_unlabeled.json`。核验通过后只向两位评审分发 `formal-readiness/blind_review.html`。相邻的 `formal-readiness-private` 目录包含来源、种子和回执。`probe_blind_edge_cases.py` 单独调用在线模型生成 6 条受控诊断，禁止混入正式标注。后续步骤见[评审与校准手册](REVIEW.zh-CN.md)。
